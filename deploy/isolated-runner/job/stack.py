"""One disposable stack per measured commit, all on 127.0.0.1, all torn down afterwards.

    PostgreSQL (fresh cluster, password auth)   <- repo schema + migrations (apply_schema.py)
    Redis      (fresh, no persistence, password)
    PostgREST  (pinned binary)                  -> PostgreSQL
    gateway.py (GoTrue/Storage shim + /rest/v1)  -> PostgREST, PostgreSQL
    the app    (gunicorn + gevent, the commit's own gunicorn.conf.py values)

Infrastructure runs as the runner user. Everything that executes the measured commit's code
(the app and its seeding script) runs as the separate `app_user`, whose outbound traffic
the runner host blocks except on loopback, and which cannot read the signing key.
"""
import ast
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# The app user must be able to read the launcher. The trusted checkout lives in the runner
# user's 0750 home, so the job copies it into the run directory and points this at the copy.
LAUNCHER = HERE / "launch_env.py"
from jwtlite import jwt_encode  # noqa: E402
import apply_schema  # noqa: E402

# gunicorn.conf.py values copied from the measured commit, when they are plain literals.
# bind, workers and the log/tmp paths are the runner's (loopback port, equal worker count,
# a writable private directory); everything else is what production runs.
GUNICORN_KEYS = ("backlog", "worker_class", "worker_connections", "threads", "timeout",
                 "graceful_timeout", "keepalive", "max_requests", "max_requests_jitter",
                 "preload_app", "loglevel", "access_log_format", "limit_request_line",
                 "limit_request_fields", "limit_request_field_size")


class StackError(RuntimeError):
    pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_get(url, timeout=5):
    if not url.startswith("http://127.0.0.1:"):
        raise StackError(f"refusing a non-loopback URL: {url}")
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def wait_http(url, timeout=120, proc=None):
    t = time.time()
    while time.time() - t < timeout:
        if proc is not None and proc.poll() is not None:
            raise StackError(f"process for {url} exited with {proc.returncode}")
        try:
            return http_get(url, timeout=3)[0]
        except urllib.error.HTTPError as e:
            return e.code
        except (OSError, urllib.error.URLError):
            time.sleep(0.4)
    raise StackError(f"timeout waiting for {url}")


def gunicorn_literals(path):
    """Plain literal assignments from a gunicorn.conf.py, without executing it."""
    out = {}
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return out
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in GUNICORN_KEYS:
                try:
                    out[name] = ast.literal_eval(node.value)
                except ValueError:
                    pass
    return out


class AppUser:
    """Runs commands as the separate app user (sudo -n -u USER), or as this user in a test."""

    def __init__(self, user, python="/usr/bin/python3"):
        self.user, self.python = user, python

    def prefix(self):
        return ["sudo", "-n", "-u", self.user, "--"] if self.user else []

    def popen(self, cmd, env, cwd, log_path):
        log = open(log_path, "ab")
        p = subprocess.Popen(self.prefix() + [self.python, "-I", str(LAUNCHER),
                                              "--cwd", str(cwd), "--"] + cmd,
                             stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
        p.stdin.write(json.dumps(env).encode())
        p.stdin.close()
        return p

    def run(self, cmd, env, cwd, log_path, timeout):
        p = self.popen(cmd, env, cwd, log_path)
        try:
            return p.wait(timeout)
        except subprocess.TimeoutExpired:
            self.kill_all(p)
            raise StackError(f"{cmd[:2]} timed out after {timeout}s")

    def mkdir(self, path):
        subprocess.run(self.prefix() + ["mkdir", "-p", "-m", "0700", str(path)], check=True)

    def read(self, path, limit=200_000):
        """Bytes of a file the app user owns (its logs), or b"" when absent."""
        r = subprocess.run(self.prefix() + ["tail", "-c", str(limit), str(path)], capture_output=True)
        return r.stdout if r.returncode == 0 else b""

    def remove_contents(self, path):
        """Delete what the app user created under `path` (the runner cannot). A same-user
        test run owns everything already, so there is nothing to hand over."""
        if not self.user:
            return
        subprocess.run(self.prefix() + ["find", str(path), "-mindepth", "1", "-user", self.user,
                                        "-delete"], capture_output=True)

    def kill_all(self, proc=None):
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM) if not self.user else proc.terminate()
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                pass
        if self.user:
            subprocess.run(self.prefix() + ["pkill", "-KILL", "-u", self.user], capture_output=True)
        elif proc is not None and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)

    def egress_blocked(self):
        """True when the app user cannot open a TCP connection off the box."""
        probe = ("import socket,sys\n"
                 "for h,p in (('1.1.1.1',443),('8.8.8.8',53),('140.82.112.3',443)):\n"
                 "    try:\n"
                 "        socket.create_connection((h,p),4).close(); sys.exit(10)\n"
                 "    except OSError: pass\n")
        r = subprocess.run(self.prefix() + [self.python, "-I", "-c", probe], capture_output=True, timeout=60)
        return r.returncode == 0


class Stack:
    def __init__(self, label, sha, src, venv, cfg, work, port, app_user, log):
        self.label, self.sha, self.src, self.venv = label, sha, Path(src), Path(venv)
        self.cfg, self.work, self.port, self.app, self.log = cfg, Path(work), port, app_user, log
        self.procs, self.app_proc = [], None
        self.secrets = []
        self.info = {"label": label, "sha": sha}

    # ── helpers ──
    def _secret(self, n=32):
        s = secrets.token_urlsafe(n)
        self.secrets.append(s)
        return s

    def _spawn(self, name, cmd, env):
        log = open(self.work / "logs" / f"{name}.log", "wb")
        p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        self.procs.append((name, p))
        return p

    def _private(self, path, text):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)

    # ── bring-up ──
    def up(self):
        (self.work / "logs").mkdir(parents=True, exist_ok=True)
        (self.work / "secret").mkdir(mode=0o700, exist_ok=True)
        if port_in_use(self.port):
            raise StackError(f"policy port 127.0.0.1:{self.port} is already in use; the runner is not isolated")
        t0 = time.time()
        base_env = {"PATH": "/usr/bin:/bin", "HOME": str(self.work), "LANG": "C.UTF-8"}

        # PostgreSQL
        pg_bin = Path(self.cfg["pg_bin"])
        pgdata, pgsock = self.work / "pgdata", self.work / "secret" / "pgsock"
        pgsock.mkdir(mode=0o700)
        pg_pw, auth_pw = self._secret(), self._secret()
        pwfile = self.work / "secret" / "pgpw"
        self._private(pwfile, pg_pw + "\n")
        subprocess.run([str(pg_bin / "initdb"), "-D", str(pgdata), "-U", "postgres", "-E", "UTF8",
                        "--locale=C.UTF-8", "--auth-host=scram-sha-256", "--auth-local=scram-sha-256",
                        f"--pwfile={pwfile}"], check=True, capture_output=True, env=base_env)
        pwfile.unlink()
        pg_port = free_port()
        with open(pgdata / "postgresql.conf", "a", encoding="utf-8") as f:
            f.write(f"\nlisten_addresses = '127.0.0.1'\nport = {pg_port}\n"
                    f"unix_socket_directories = '{pgsock}'\nmax_connections = 200\n")
        (pgdata / "pg_hba.conf").write_text(
            "local all all scram-sha-256\nhost all all 127.0.0.1/32 scram-sha-256\n", encoding="utf-8")
        r = subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-l", str(self.work / "logs" / "postgres.log"),
                            "-w", "-t", "60", "start"], capture_output=True, env=base_env)
        if r.returncode:
            raise StackError(f"postgres did not start: {r.stderr.decode()[-300:]}")
        self.pg = (pg_bin, pgdata)
        self.info["postgres_port"] = pg_port
        schema = apply_schema.apply(self.src, pg_port, pg_pw, self.work / "secret")
        rp = subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(pg_port), "-U", "postgres", "-X", "-q", "-c",
                             f"ALTER ROLE authenticator PASSWORD '{auth_pw}'"],
                            env={**base_env, "PGPASSWORD": pg_pw}, capture_output=True)
        if rp.returncode:
            raise StackError("could not set the authenticator password")
        self.info["schema"] = schema["summary"] | {"known_failures": schema["known_failures"],
                                                   "adaptations": schema["adaptations"],
                                                   "buckets": schema["buckets"]}

        # Redis
        redis_pw, redis_port = self._secret(), free_port()
        (self.work / "redis").mkdir()
        rconf = self.work / "secret" / "redis.conf"
        self._private(rconf, f"bind 127.0.0.1\nport {redis_port}\nprotected-mode yes\nsave \"\"\n"
                             f"appendonly no\ndir {self.work / 'redis'}\nrequirepass {redis_pw}\n"
                             "enable-debug-command no\nenable-module-command no\nenable-protected-configs no\n")
        self._spawn("redis", [self.cfg["redis_server"], str(rconf)], base_env)
        self._wait_port(redis_port, "redis")
        self.info["redis_port"] = redis_port

        # PostgREST + gateway
        jwt_secret = self._secret(48)
        now = int(time.time())
        service = jwt_encode({"role": "service_role", "iss": "isolated-runner", "iat": now, "exp": now + 86400}, jwt_secret)
        anon = jwt_encode({"role": "anon", "iss": "isolated-runner", "iat": now, "exp": now + 86400}, jwt_secret)
        self.secrets += [service, anon]
        prest_port, gw_port = free_port(), free_port()
        pconf = self.work / "secret" / "postgrest.conf"
        self._private(pconf, f'db-uri = "postgres://authenticator:{auth_pw}@127.0.0.1:{pg_port}/postgres"\n'
                             f'db-schemas = "public"\ndb-anon-role = "anon"\njwt-secret = "{jwt_secret}"\n'
                             f'server-host = "127.0.0.1"\nserver-port = {prest_port}\ndb-pool = 10\n')
        p = self._spawn("postgrest", [self.cfg["postgrest_bin"], str(pconf)], base_env)
        wait_http(f"http://127.0.0.1:{prest_port}/", 60, p)
        tools_py = self.cfg["_tools_python"]
        p = self._spawn("gateway", [tools_py, "-I", str(HERE / "gateway.py")], {
            **base_env, "LS_GW_PORT": str(gw_port),
            "LS_PG_DSN": f"host=127.0.0.1 port={pg_port} user=postgres password={pg_pw} dbname=postgres",
            "LS_POSTGREST_PORT": str(prest_port), "LS_JWT_SECRET": jwt_secret,
            "LS_STORAGE_DIR": str(self.work / "storage")})
        wait_http(f"http://127.0.0.1:{gw_port}/__calls", 60, p)

        # the app, as the app user
        appstate = self.work / "appstate"
        appstate.mkdir()
        appstate.chmod(0o1777)   # sticky drop box: the app user owns what it creates inside
        for d in ("logs", "tmp"):
            self.app.mkdir(appstate / d)
        fb = self.src / ".freebuff"   # provision_loadtest.py writes its roster here
        fb.mkdir(exist_ok=True)
        fb.chmod(0o777)
        base = f"http://127.0.0.1:{self.port}"
        self.app_env = {
            "PATH": f"{self.venv}/bin:/usr/bin:/bin", "HOME": str(appstate), "LANG": "C.UTF-8",
            "TMPDIR": str(appstate / "tmp"), "PYTHONDONTWRITEBYTECODE": "1",
            "FLASK_ENV": "development", "APP_URL": base,
            "SUPABASE_URL": f"http://127.0.0.1:{gw_port}", "SUPABASE_SERVICE_KEY": service,
            "SUPABASE_ANON_KEY": anon, "SECRET_KEY": self._secret(), "FLASK_SECRET_KEY": self._secret(),
            "REDIS_URL": f"redis://:{redis_pw}@127.0.0.1:{redis_port}/0",
            "SMTP_EMAIL": "", "SENTRY_DSN": "",
            "GUNICORN_WORKERS": str(self.cfg["gunicorn_workers"]),
        }
        g = gunicorn_literals(self.src / "gunicorn.conf.py")
        g.update(bind=f"127.0.0.1:{self.port}", workers=int(self.cfg["gunicorn_workers"]),
                 worker_tmp_dir=str(appstate / "tmp"), accesslog=str(appstate / "logs" / "access.log"),
                 errorlog=str(appstate / "logs" / "error.log"))
        gconf = self.work / "gunicorn.isolated.py"
        gconf.write_text("".join(f"{k} = {v!r}\n" for k, v in sorted(g.items())), encoding="utf-8")
        gconf.chmod(0o644)
        self.info["gunicorn"] = g
        self.app_proc = self.app.popen([str(self.venv / "bin" / "gunicorn"), "wsgi:app", "-c", str(gconf)],
                                       self.app_env, self.src, self.work / "logs" / "app-launch.log")
        wait_http(f"{base}/health", 240, self.app_proc)
        self.info["health"] = self.check_commit(base)
        self.info["up_seconds"] = round(time.time() - t0, 1)
        return self.info

    def _wait_port(self, port, name, timeout=30):
        t = time.time()
        while time.time() - t < timeout:
            if port_in_use(port):
                return
            time.sleep(0.2)
        raise StackError(f"{name} did not listen on 127.0.0.1:{port}")

    def check_commit(self, base, samples=6):
        """Every sampled worker must serve exactly the commit being measured."""
        seen = []
        for _ in range(samples):
            try:
                st, body = http_get(f"{base}/health", 10)
            except urllib.error.HTTPError as e:
                st, body = e.code, e.read()
            data = json.loads(body or b"{}")
            full = ((data.get("commit") or {}).get("full_commit") or "")
            seen.append(full)
            if full != self.sha:
                raise StackError(f"G-SHA: /health on {base} served {full or 'no commit'}, expected {self.sha}")
            time.sleep(0.2)
        return {"samples": len(seen), "full_commit": self.sha, "status": data.get("status")}

    def run_app_script(self, cmd, log_name, timeout):
        return self.app.run(cmd, self.app_env, self.src, self.work / "logs" / log_name, timeout)

    # ── tear-down ──
    def down(self):
        stopped = []
        if self.app_proc is not None:
            self.app.kill_all(self.app_proc)
            stopped.append("app")
        for name, p in reversed(self.procs):
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.wait(15)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait(5)
            stopped.append(name)
        if getattr(self, "pg", None):
            pg_bin, pgdata = self.pg
            subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-m", "fast", "-w", "stop"],
                           capture_output=True)
            stopped.append("postgres")
        shutil.rmtree(self.work / "secret", ignore_errors=True)
        appstate = self.work / "appstate"
        if appstate.is_dir():
            (self.work / "logs" / "app-error.log").write_bytes(self.app.read(appstate / "logs" / "error.log"))
            self.app.remove_contents(appstate)
        self.app.remove_contents(self.src)   # e.g. the roster provision_loadtest.py wrote
        if port_in_use(self.port):
            raise StackError(f"127.0.0.1:{self.port} still answers after tear-down")
        return stopped
