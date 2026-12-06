#!/usr/bin/python3
"""Isolated STAGING renewal provider; never targets or edits shared ingress."""
from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import time

HOST = "scanmeet-media.scangrade.web.id"
ROOT = Path("/var/lib/scanmeet-tls-stage")
SOCKET = "/run/scanmeet-tls-stage-provider.sock"
CERTBOT = Path("/usr/bin/certbot")
LISTENERS = Path("/usr/local/libexec/scanmeet-tls-stage-listeners")
ACME = "https://acme-staging-v02.api.letsencrypt.org/directory"
ACCOUNT = Path("accounts/acme-staging-v02.api.letsencrypt.org/directory")
ACCOUNT_FILES = ("private_key.json", "regr.json", "meta.json")
STAGE_PORTS = (14443, 15349)
CHALLENGE_PORT = 18080
OK, NOT_DUE, UNAVAILABLE, ACQUIRE_FAILED, INSTALL_FAILED = (0, 10, 20, 21, 22)
CODES = {OK, NOT_DUE, UNAVAILABLE, ACQUIRE_FAILED, INSTALL_FAILED}
CLIENT_TIMEOUT = {b"probe": 7, b"renew": 145}
SERVER_TIMEOUT = {b"probe": 5, b"renew": 113}
ROLLBACK_TIMEOUT = 14
MAGIC = b"ISOLATED_STAGE_V1\n"
GENERATION = re.compile(r"releases/g-[0-9a-f]{32}\Z")
ACCOUNT_ID = re.compile(r"[0-9a-f]{32}\Z")
DAY = 86400


class Refused(Exception):
    pass


class Budget:
    def __init__(self, seconds, alive=lambda: True):
        self.deadline, self.alive = time.monotonic() + seconds, alive

    def remaining(self, maximum):
        result = min(maximum, self.deadline - time.monotonic())
        if result <= 0 or not self.alive():
            raise Refused
        return result


def protected(path, uid=0, *, directory=False, private=False, executable=False):
    value = path.lstat()
    if (value.st_uid != uid or value.st_mode & (0o077 if private else 0o022)
            or not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode))
            or (executable and (value.st_mode & (stat.S_ISUID | stat.S_ISGID)
                                or not value.st_mode & stat.S_IXUSR))):
        raise Refused
    return value


def executable(path):
    for parent in path.parents:
        protected(parent, directory=True)
    protected(path, executable=True)


def run_command(args, budget, maximum):
    """One bounded subprocess group, no shell, hooks, inherited secrets or output."""
    deadline = time.monotonic() + budget.remaining(maximum)
    child = subprocess.Popen(args, shell=False, start_new_session=True, cwd="/",
                             env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": str(ROOT)},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    try:
        while True:
            seconds = budget.remaining(deadline - time.monotonic())
            # Do not reap the leader before killing its process group; this
            # makes PID/group-ID reuse impossible in the cleanup window.
            result = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if result is not None and result.si_pid:
                return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status
            time.sleep(min(seconds, 0.1))
    finally:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=1)


def write_new(path, value, mode=0o600):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          mode), "wb") as target:
        target.write(value)
        target.flush()
        os.fsync(target.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def context(ca):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.hostname_checks_common_name = False
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    return ctx


def leaf(session, days=7):
    parsed = session.getpeercert()
    if (parsed.get("subjectAltName") != (("DNS", HOST),)
            or ssl.cert_time_to_seconds(parsed["notAfter"]) - time.time() < days * DAY):
        raise Refused
    return hashlib.sha256(session.getpeercert(binary_form=True)).digest()


def check_candidate(chain, key, ca, days=7):
    """A real TLS handshake without a network socket, including key matching."""
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.minimum_version = ssl.TLSVersion.TLSv1_2
    server_context.load_cert_chain(str(chain), str(key))
    sin, sout, cin, cout = (ssl.MemoryBIO() for _ in range(4))
    server = server_context.wrap_bio(sin, sout, server_side=True)
    client = context(ca).wrap_bio(cin, cout, server_hostname=HOST)
    done = [False, False]
    for _ in range(24):
        for index, (session, outgoing, other_input) in enumerate(
                ((client, cout, sin), (server, sout, cin))):
            if not done[index]:
                try:
                    session.do_handshake()
                    done[index] = True
                except ssl.SSLWantReadError:
                    pass
            if outgoing.pending:
                other_input.write(outgoing.read())
        if all(done):
            return leaf(client, days)
    raise Refused


class Stage:
    def __init__(self, root=ROOT, *, uid=0, runner=run_command, validate_executable=executable):
        self.root, self.uid, self.run, self.check_executable = root, uid, runner, validate_executable
        self.releases, self.active = root / "releases", root / "current"
        self.pending, self.ca = root / "pending.json", root / "staging-ca.pem"
        self.webroot, self.account = root / "webroot", root / "staging-account"

    def secure(self, path, **kw):
        return protected(path, self.uid, **kw)

    def bounded_file(self, path, size, private=False):
        if not 0 < self.secure(path, private=private).st_size <= size:
            raise Refused
        return path

    def challenge(self, budget):
        directory = self.webroot / ".well-known" / "acme-challenge"
        for path in (self.webroot, directory.parent, directory):
            self.secure(path, directory=True)
        proof = secrets.token_urlsafe(24).encode("ascii")
        path = directory / secrets.token_urlsafe(24)
        write_new(path, proof, 0o644)
        try:
            for host, expected in ((HOST, True), ("invalid.example", False)):
                conn = http.client.HTTPConnection("127.0.0.1", CHALLENGE_PORT,
                                                  timeout=budget.remaining(1))
                try:
                    conn.request("GET", "/.well-known/acme-challenge/" + path.name,
                                 headers={"Host": host})
                    response = conn.getresponse()
                    match = response.status == 200 and response.read(len(proof) + 1) == proof
                    if match != expected:
                        raise Refused
                finally:
                    conn.close()
        finally:
            path.unlink()

    def preflight(self, budget):
        for folder in (self.root, self.releases, self.account):
            self.secure(folder, directory=True, private=True)
        if self.pending.exists() or self.pending.is_symlink():
            raise Refused
        ready_file = self.bounded_file(self.root / "isolated-staging-approved", len(MAGIC), True)
        if ready_file.read_bytes() != MAGIC:
            raise Refused
        self.bounded_file(self.ca, 256 * 1024)
        control = self.bounded_file(self.account / "id", 33, True).read_text(encoding="ascii").strip()
        if not ACCOUNT_ID.fullmatch(control):
            raise Refused
        for name in ACCOUNT_FILES:
            self.bounded_file(self.account / name, 128 * 1024, True)
        self.check_executable(CERTBOT)
        self.check_executable(LISTENERS)
        self.challenge(budget)
        if self.run([str(LISTENERS), "probe"], budget, 1.5) != 0:
            raise Refused
        return control

    def acquire(self, account, attempt, budget):
        """Fresh Certbot directories contain only the approved staging account.
        Do not read existing CLI config or renewal files containing hooks.
        """
        if not ACCOUNT_ID.fullmatch(account):
            raise Refused
        config, work, logs = (attempt / name for name in ("config", "work", "logs"))
        for folder in (config, work, logs):
            folder.mkdir(mode=0o700)
        isolated_account = config / ACCOUNT / account
        isolated_account.mkdir(parents=True, mode=0o700)
        for name in ACCOUNT_FILES:
            source = self.bounded_file(self.account / name, 128 * 1024, True)
            write_new(isolated_account / name, source.read_bytes())
        ini = attempt / "empty.ini"
        write_new(ini, b"")
        args = [str(CERTBOT), "certonly", "--config", str(ini),
                "--config-dir", str(config), "--work-dir", str(work), "--logs-dir", str(logs),
                "--server", ACME, "--account", account, "--webroot", "--webroot-path", str(self.webroot),
                "--preferred-challenges", "http", "--cert-name", HOST, "-d", HOST,
                "--non-interactive", "--no-directory-hooks"]
        if self.run(args, budget, 77) != 0:
            raise Refused
        archive, line = config / "archive" / HOST, config / "live" / HOST
        for part in (archive.parent, archive, line.parent, line):
            self.secure(part, directory=True, private=True)
        files = []
        for name, limit in (("fullchain", 256 * 1024), ("privkey", 64 * 1024)):
            target = (line / (name + ".pem")).resolve(strict=True)
            if target.parent != archive or not re.fullmatch(name + r"[1-9][0-9]*\.pem", target.name):
                raise Refused
            files.append(self.bounded_file(target, limit, name == "privkey"))
        return tuple(files)

    def active_generation(self):
        try:
            value = self.active.lstat()
        except FileNotFoundError:
            return None
        if value.st_uid != self.uid or not stat.S_ISLNK(value.st_mode):
            raise Refused
        target = os.readlink(self.active)
        if not GENERATION.fullmatch(target):
            raise Refused
        self.secure(self.root / target, directory=True, private=True)
        return target

    def select(self, target):
        if target is None:
            self.active.unlink(missing_ok=True)
        else:
            if not GENERATION.fullmatch(target):
                raise Refused
            temp = self.root / ("replace-" + secrets.token_hex(16))
            try:
                temp.symlink_to(target)
                os.replace(temp, self.active)
            finally:
                temp.unlink(missing_ok=True)
        sync_dir(self.root)

    def validate_release(self, directory, days=7):
        chain = self.bounded_file(directory / "fullchain.pem", 256 * 1024, True)
        key = self.bounded_file(directory / "privkey.pem", 64 * 1024, True)
        return check_candidate(chain, key, self.ca, days)

    def verify_listeners(self, expected, budget):
        ctx = context(self.ca)
        for port in STAGE_PORTS:
            with socket.create_connection(("127.0.0.1", port), timeout=budget.remaining(2)) as conn:
                with ctx.wrap_socket(conn, server_hostname=HOST) as session:
                    if leaf(session) != expected:
                        raise Refused

    def listener_command(self, verb, budget):
        if verb not in {"reload", "quiesce"} or self.run([str(LISTENERS), verb], budget, 7) != 0:
            raise Refused

    def rollback(self, old):
        budget = Budget(ROLLBACK_TIMEOUT)
        self.select(old)
        if old is None:
            self.listener_command("quiesce", budget)
            for port in STAGE_PORTS:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=budget.remaining(1)):
                        raise Refused
                except ConnectionRefusedError:
                    continue
        else:
            self.listener_command("reload", budget)
            self.verify_listeners(self.validate_release(self.root / old), budget)
        self.pending.unlink()
        sync_dir(self.root)

    def publish(self, candidate, digest, old, budget):
        if not GENERATION.fullmatch(candidate):
            raise Refused
        budget.remaining(1)
        write_new(self.pending, json.dumps({"previous": old, "candidate": candidate}).encode("ascii"))
        sync_dir(self.root)
        try:
            self.select(candidate)
            self.listener_command("reload", budget)
            self.verify_listeners(digest, budget)
            budget.remaining(1)
        except Exception:
            # Keep the marker if rollback cannot be independently confirmed.
            self.rollback(old)
            raise
        self.pending.unlink()
        sync_dir(self.root)

    def request(self, verb, budget):
        if verb not in CLIENT_TIMEOUT:
            return UNAVAILABLE
        try:
            account = self.preflight(budget)
            if verb == b"probe":
                return OK
            old = self.active_generation()
            if old:
                try:
                    self.verify_listeners(self.validate_release(self.root / old, 21), budget)
                    return NOT_DUE
                except (Refused, ValueError, OSError):
                    pass
        except (Refused, ValueError, OSError, http.client.HTTPException, subprocess.SubprocessError):
            return UNAVAILABLE
        try:
            with tempfile.TemporaryDirectory(prefix="acme-attempt-", dir=self.root) as temp:
                try:
                    chain, key = self.acquire(account, Path(temp), budget)
                    digest = check_candidate(chain, key, self.ca)
                except (Refused, ValueError, OSError, subprocess.SubprocessError):
                    return ACQUIRE_FAILED
                budget.remaining(1)
                new = self.releases / ("g-" + secrets.token_hex(16))
                new.mkdir(mode=0o700)
                write_new(new / "fullchain.pem", chain.read_bytes())
                write_new(new / "privkey.pem", key.read_bytes())
                sync_dir(new)
                sync_dir(self.releases)
                if self.validate_release(new) != digest:
                    raise Refused
                self.publish("releases/" + new.name, digest, old, budget)
                return OK
        except (Refused, ValueError, OSError, subprocess.SubprocessError):
            return INSTALL_FAILED


def peer_is(connection, uid):
    _, peer_uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == peer_uid


def serve(stage, listener, worker_uid):
    while True:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(0.5)
            try:
                if not peer_is(conn, worker_uid):
                    continue
                verb = conn.recv(16)
                if verb not in SERVER_TIMEOUT:
                    continue
                poll = select.poll()
                poll.register(conn, select.POLLHUP | select.POLLRDHUP | select.POLLERR)
                budget = Budget(SERVER_TIMEOUT[verb], lambda: not poll.poll(0))
                result = stage.request(verb, budget)
                conn.sendall(str(result if result in CODES else UNAVAILABLE).encode("ascii"))
            except Exception:
                continue  # No worker, process or certificate error details leave this boundary.


def client(verb):
    if verb not in CLIENT_TIMEOUT or os.geteuid() == 0:
        return UNAVAILABLE
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
            conn.settimeout(CLIENT_TIMEOUT[verb])
            conn.connect(SOCKET)
            if not peer_is(conn, 0):
                return UNAVAILABLE
            conn.sendall(verb)
            result = conn.recv(8)
            return next((code for code in CODES if result == str(code).encode("ascii")), UNAVAILABLE)
    except OSError:
        return UNAVAILABLE


def main(argv):
    if argv in (["probe"], ["renew"]):
        return client(argv[0].encode("ascii"))
    if (argv != ["serve"] or os.geteuid() != 0 or os.environ.get("LISTEN_FDS") != "1"
            or os.environ.get("LISTEN_PID") != str(os.getpid())):
        return UNAVAILABLE
    try:
        for parent in STATE.parents:
            protected(parent, directory=True)
        protected(STATE, directory=True, private=True)
        fd = os.open(STATE / "provider.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            protected(STATE / "provider.lock", private=True)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with socket.socket(fileno=3) as listener:
                if (listener.family != socket.AF_UNIX or listener.type != socket.SOCK_SEQPACKET
                        or listener.getsockname() != SOCKET):
                    return UNAVAILABLE
                serve(Stage(), listener, pwd.getpwnam("scanmeet-tls-worker").pw_uid)
        finally:
            os.close(fd)
    except Exception:
        return UNAVAILABLE
    return OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
