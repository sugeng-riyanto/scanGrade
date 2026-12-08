#!/usr/bin/env python3
"""The isolated performance job: baseline vs candidate on disposable loopback resources,
then a signed report that deploy/isolated_perf_verifier.py accepts.

    python3 deploy/isolated-runner/job/run_isolated_perf.py \
        --candidate <40-hex> --baseline <40-hex> --out <artifact dir> \
        [--config /etc/scangrade-perf-runner/config.json]

    python3 deploy/isolated-runner/job/run_isolated_perf.py --print-tooling-revision

What it does, in order, stopping at the first refusal (exit 3) or infrastructure error (2):

 1. guards: full SHAs, both reachable from main, runner config pinned to this tooling
    revision and to the policy port, signer key = the public key the release host trusts,
    the app user cannot reach anything off the box, the policy port is free;
 2. for the baseline, then the candidate: a fresh checkout of the SHA, a venv from its own
    requirements, a fresh PostgreSQL + Redis + PostgREST + gateway on 127.0.0.1, the repo
    schema, the app under gunicorn on 127.0.0.1:<policy port> as the app user, /health must
    serve that exact SHA, synthetic teachers and pupils (provision_loadtest.py);
 3. measurement with the repo's own tools, copied from THIS (trusted) checkout, never the
    candidate's: perf_gate.py makes the baseline run the baseline and compares the candidate
    with it; claims_gate.py re-measures the candidate's published capacity rung;
    autosave_readback.py writes an answer, reloads, and reads it back;
 4. report.json (the verifier's schema, plus context), signed by the runner-local signer
    only when every check passed, then verified with the repo verifier before upload.

Exit: 0 passed and signed; 1 measured and failed (unsigned report); 2 could not run;
3 refused by a guard.
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRUSTED = HERE.parents[2]          # the checkout of the trusted workflow revision
sys.path.insert(0, str(HERE))
import stack as stk  # noqa: E402

REPOSITORY = "sugeng-riyanto/scanGrade"
SHA_RE = re.compile(r"[0-9a-f]{40}")
# Everything that decides what is measured and what is signed. The tooling revision is the
# last commit that touched any of these; the release host pins it in policy.json.
TOOL_PATHS = (".github/workflows/isolated-perf-runner.yml", "deploy/isolated-runner/job",
              "deploy/perf_gate.py", "deploy/claims_gate.py", "loadtest_concurrent.py",
              "deploy/isolated_perf_verifier.py")
# Copied from the trusted checkout into the run; the measured commit's copies are never run.
TOOL_FILES = ("loadtest_concurrent.py", "deploy/perf_gate.py", "deploy/claims_gate.py",
              "deploy/isolated_perf_verifier.py")
# Pinned measurement shape (changing any of these changes the tooling revision).
PERF_SESSIONS, PERF_TEACHERS, PERF_DURATION = 20, 2, 20.0     # deploy/perf_gate.py defaults
CLAIMS_TEACHERS, CLAIMS_DURATION = 1, 30.0                    # deploy/claims_gate.py defaults
READBACK_TEACHERS = 1                                          # one guru the probes never use
# Not in requirements.txt, but gunicorn.conf.py's worker_class is gevent. OWNER DECISION:
# set this to the version production runs (`/opt/scangrade/.venv/bin/pip show gevent`).
APP_EXTRA_PIP = ("gevent==26.9.0",)
FORBIDDEN_HOSTS = ("scangrade.web.id",)
# provision_loadtest.py's synthetic roster password: public in the repo, but roster
# credentials stay out of evidence (docs/ISOLATED_PERFORMANCE_GATE_PROPOSAL.md).
ROSTER_PASSWORD = "LoadTest123!"


class Refused(Exception):
    """A guard said no. Nothing is signed."""


class CannotRun(Exception):
    """Infrastructure failed. Nothing is signed."""


def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%SZ')}] {msg}", flush=True)


def sh(cmd, cwd=None, env=None, timeout=1800, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise CannotRun(f"{' '.join(map(str, cmd[:3]))} failed ({r.returncode}): {(r.stderr or r.stdout)[-400:]}")
    return r


def git(*args, cwd=TRUSTED, check=True):
    return sh(["git", "-C", str(cwd), *args], check=check).stdout.strip()


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tooling_revision(root=TRUSTED):
    rev = git("log", "-1", "--format=%H", "HEAD", "--", *TOOL_PATHS, cwd=root)
    if not SHA_RE.fullmatch(rev or ""):
        raise Refused("cannot determine the tooling revision")
    dirty = git("status", "--porcelain", "--", *TOOL_PATHS, cwd=root)
    if dirty:
        raise Refused(f"the trusted tooling has local changes: {dirty[:200]}")
    return rev


# ── guards ───────────────────────────────────────────────────────────────────

def load_config(path):
    p = Path(path)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"runner config {p} unreadable: {e}")
    if TRUSTED in p.resolve().parents:
        raise Refused("the runner config must live outside the checkout")
    need = ("repository", "port", "pg_bin", "redis_server", "postgrest_bin", "python", "app_user",
            "sign_command", "public_key", "policy", "work_root", "gunicorn_workers",
            "require_egress_block", "main_ref")
    missing = [k for k in need if k not in cfg]
    if missing:
        raise Refused(f"runner config lacks {missing}")
    if cfg["repository"] != REPOSITORY:
        raise Refused(f"runner config is for {cfg['repository']}, not {REPOSITORY}")
    pol = cfg["policy"]
    if not isinstance(pol, dict) or int(pol.get("port", -1)) != int(cfg["port"]):
        raise Refused("runner config port differs from its policy port")
    if TRUSTED in Path(cfg["public_key"]).resolve().parents:
        raise Refused("the public key copy must live outside the checkout")
    return cfg


def check_shas(candidate, baseline, main_ref):
    for name, sha in (("candidate", candidate), ("baseline", baseline)):
        if not SHA_RE.fullmatch(sha or ""):
            raise Refused(f"{name} must be a full 40-character lowercase SHA")
    if candidate == baseline:
        raise Refused("candidate and baseline are the same commit")
    for name, sha in (("candidate", candidate), ("baseline", baseline)):
        if sh(["git", "-C", str(TRUSTED), "cat-file", "-e", f"{sha}^{{commit}}"], check=False).returncode:
            raise Refused(f"{name} {sha} is not a commit in this checkout")
        if sh(["git", "-C", str(TRUSTED), "merge-base", "--is-ancestor", sha, main_ref], check=False).returncode:
            raise Refused(f"{name} {sha} is not on {main_ref}")


def check_loopback_env(env, where):
    for k, v in env.items():
        for host in FORBIDDEN_HOSTS:
            if host in v:
                raise Refused(f"G-PROD: {where} {k} names {host}")
        for m in re.finditer(r"[a-z]+://(?:[^@/\s]*@)?([^/:\s]+)", v):
            if m.group(1) != "127.0.0.1":
                raise Refused(f"G-LOOPBACK: {where} {k} points at {m.group(1)}")


def signer_public_key(cfg):
    r = sh(cfg["sign_command"] + ["--public"], timeout=30, check=False)
    if r.returncode:
        raise Refused(f"the signer is not available: {r.stderr.strip()[-200:]}")
    return r.stdout


def pem_body(text):
    return "".join(l.strip() for l in text.splitlines() if l and not l.startswith("-----"))


def preflight(cfg, revision):
    facts = {}
    pol = cfg["policy"]
    if pol.get("workflow_revision") != revision:
        raise Refused(f"runner policy pins workflow_revision {pol.get('workflow_revision')}, "
                      f"but this tooling is {revision}; update policy.json on BOTH the release host "
                      "and this runner after the reviewed change is merged")
    trusted_pub = Path(cfg["public_key"]).read_text(encoding="utf-8")
    if pem_body(signer_public_key(cfg)) != pem_body(trusted_pub):
        raise Refused("the signer's key is not the public key the release host trusts")
    pg = sh([str(Path(cfg["pg_bin"]) / "postgres"), "--version"]).stdout.strip()
    if not re.search(r"\) %s\." % int(cfg.get("pg_major", 16)), pg):
        raise Refused(f"PostgreSQL {cfg.get('pg_major', 16)}.x required, found {pg}")
    rd = sh([cfg["redis_server"], "--version"]).stdout.strip()
    if f"v={cfg.get('redis_version_prefix', '7.4.')}" not in rd:
        raise Refused(f"Redis {cfg.get('redis_version_prefix', '7.4.')}x required, found {rd}")
    pr = sh([cfg["postgrest_bin"], "--version"], check=False).stdout.strip()
    if cfg.get("postgrest_version", "12.2.3") not in pr:
        raise Refused(f"PostgREST {cfg.get('postgrest_version', '12.2.3')} required, found {pr}")
    if not Path("/usr/bin/openssl").exists():
        raise Refused("/usr/bin/openssl is required (the verifier uses it)")
    if stk.port_in_use(int(cfg["port"])):
        raise Refused(f"127.0.0.1:{cfg['port']} is already in use")
    app = stk.AppUser(cfg["app_user"] or None, cfg["python"])
    if cfg["app_user"] and cfg["app_user"] == os.environ.get("USER"):
        raise Refused("the app user must differ from the runner user")
    blocked = app.egress_blocked()
    if cfg["require_egress_block"] and not blocked:
        raise Refused("the app user can reach the internet; install the egress block (setup-distro.sh)")
    facts.update(postgres=pg, redis=rd, postgrest=pr, egress_blocked_for_app_user=blocked,
                 app_user=cfg["app_user"] or "(same as runner: test mode)",
                 python=sh([cfg["python"], "--version"]).stdout.strip(),
                 kernel=platform.release(), cpus=os.cpu_count(),
                 mem_total_kb=int(re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text()).group(1)))
    return facts


# ── build ────────────────────────────────────────────────────────────────────

def make_tools(run_dir, cfg):
    tools = run_dir / "tools"
    for rel in TOOL_FILES:
        dst = tools / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(TRUSTED / rel, dst)
    # launch_env.py runs as the app user, which cannot read the runner's home (0750).
    launcher = tools / "launch_env.py"
    shutil.copy2(HERE / "launch_env.py", launcher)
    launcher.chmod(0o644)
    tools.chmod(0o755)
    stk.LAUNCHER = launcher
    venv = Path(cfg["work_root"]) / "tools-venv"
    marker = venv / ".sgperf-complete"
    req = HERE / "tools-requirements.txt"
    if not marker.exists() or marker.read_text() != sha256_file(req):
        shutil.rmtree(venv, ignore_errors=True)
        sh([cfg["python"], "-m", "venv", str(venv)])
        sh([str(venv / "bin" / "pip"), "install", "-q", "-r", str(req)], timeout=1800)
        marker.write_text(sha256_file(req))
    cfg["_tools_python"] = str(venv / "bin" / "python")
    return tools


def app_venv(src, cfg):
    """A venv per (requirements.txt, extras, interpreter), reused across runs. The runner owns
    it; the app user can only read it, so a measured commit cannot alter the next one's."""
    req = (src / "requirements.txt").read_bytes()
    pyver = sh([cfg["python"], "-c", "import sys;print(sys.version)"]).stdout
    key = hashlib.sha256(req + "\n".join(APP_EXTRA_PIP).encode() + pyver.encode()).hexdigest()[:24]
    venv = Path(cfg["work_root"]) / "venvs" / key
    marker = venv / ".sgperf-complete"
    if not marker.exists():
        shutil.rmtree(venv, ignore_errors=True)
        venv.parent.mkdir(parents=True, exist_ok=True)
        sh([cfg["python"], "-m", "venv", str(venv)])
        sh([str(venv / "bin" / "pip"), "install", "-q", "-r", str(src / "requirements.txt"), *APP_EXTRA_PIP],
           timeout=3600)
        marker.write_text(key)
    return venv, key


def gate_env(run_dir):
    no_intent = run_dir / "no-rebaseline-intent"
    no_intent.write_text("", encoding="utf-8")
    # A declared re-baseline intent would let the candidate skip the comparison. The run is
    # always a plain comparison: point the gate at an empty intent file.
    return {"PATH": "/usr/bin:/bin", "HOME": str(run_dir), "LANG": "C.UTF-8",
            "PERF_REBASELINE_INTENT": str(no_intent)}


def run_tool(cmd, log_path, env, timeout):
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    Path(log_path).write_text((r.stdout or "") + (r.stderr or ""), encoding="utf-8")
    return r.returncode


def last_evidence(path):
    try:
        lines = [l for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
        return json.loads(lines[-1]) if lines else None
    except (OSError, ValueError):
        return None


def checkout(sha, src):
    """A standalone depth-1 checkout of exactly `sha` inside the run directory.

    Not a `git worktree`: a worktree's metadata and objects stay in the trusted checkout,
    which lives in the runner user's 0750 home, so the app user could not read them and the
    app's own `git rev-parse HEAD` (its /health commit) would fail. Fetched by SHA from the
    local trusted repository; nothing goes over the network.
    """
    src.mkdir(parents=True)
    sh(["git", "-C", str(src), "init", "-q"])
    sh(["git", "-C", str(src), "fetch", "-q", "--depth", "1", "--no-tags",
        "--upload-pack", "git -c uploadpack.allowAnySHA1InWant=true upload-pack",
        f"file://{TRUSTED}", sha], timeout=600)
    sh(["git", "-C", str(src), "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD"])


def measure(label, sha, cfg, run_dir, tools, raw, rung, baseline_file, secrets_sink):
    """One full stack for one commit. Returns the facts the report needs."""
    work = run_dir / label
    src = work / "src"
    work.mkdir(parents=True)
    out = raw / label
    out.mkdir(parents=True)
    checkout(sha, src)
    st = None
    facts = {"sha": sha}
    try:
        if git("rev-parse", "HEAD", cwd=src) != sha:
            raise Refused(f"G-SHA: the {label} worktree is not at {sha}")
        venv, key = app_venv(src, cfg)
        facts["venv_key"] = key
        app = stk.AppUser(cfg["app_user"] or None, cfg["python"])
        st = stk.Stack(label, sha, src, venv, cfg, work, int(cfg["port"]), app, log)
        log(f"{label}: bringing up the stack at {sha[:12]}")
        facts["stack"] = st.up()
        check_loopback_env(st.app_env, f"{label} app env")
        base = f"http://127.0.0.1:{cfg['port']}"
        n_students = max(rung, PERF_SESSIONS) + 5
        n_teachers = max(PERF_TEACHERS, CLAIMS_TEACHERS) + READBACK_TEACHERS
        log(f"{label}: seeding {n_students} synthetic pupils and {n_teachers} teachers")
        rc = st.run_app_script([str(venv / "bin" / "python"), "provision_loadtest.py",
                                str(n_students), str(n_teachers)], "seed.log", 1800)
        roster = src / ".freebuff" / "lt_roster.json"
        accounts = json.loads(roster.read_text(encoding="utf-8")) if roster.exists() else []
        n_m = sum(1 for a in accounts if a.get("role") == "murid")
        n_g = sum(1 for a in accounts if a.get("role") == "guru")
        facts["seed"] = {"exit": rc, "murid": n_m, "guru": n_g}
        if rc or n_m < n_students or n_g < n_teachers:
            raise CannotRun(f"{label}: seeding gave {n_m} murid / {n_g} guru (exit {rc})")
        private_roster = work / "roster.json"           # never uploaded
        shutil.copy(roster, private_roster)

        env = gate_env(run_dir)
        py = cfg["_tools_python"]
        log(f"{label}: perf gate ({PERF_SESSIONS} sessions, {PERF_DURATION:.0f}s)")
        facts["perf_exit"] = run_tool(
            [py, str(tools / "deploy" / "perf_gate.py"), "--harness", str(tools / "loadtest_concurrent.py"),
             "--roster", str(private_roster), "--base", base, "--sessions", str(PERF_SESSIONS),
             "--teachers", str(PERF_TEACHERS), "--duration", str(PERF_DURATION),
             "--baseline-file", str(baseline_file), "--evidence-file", str(out / "perf-evidence.jsonl"),
             "--commit", sha, "--json-out", str(out / "perf.json")],
            out / "perf-gate.log", env, 1800)
        facts["perf_record"] = last_evidence(out / "perf-evidence.jsonl")
        if label == "candidate":
            log(f"candidate: claims gate ({rung} sessions, {CLAIMS_DURATION:.0f}s)")
            facts["claims_exit"] = run_tool(
                [py, str(tools / "deploy" / "claims_gate.py"), "--page", str(src / "app" / "templates" / "landing.html"),
                 "--harness", str(tools / "loadtest_concurrent.py"), "--roster", str(private_roster),
                 "--base", base, "--teachers", str(CLAIMS_TEACHERS), "--duration", str(CLAIMS_DURATION),
                 "--json-out", str(out / "claims.json"), "--evidence-file", str(out / "claims-evidence.jsonl")],
                out / "claims-gate.log", env, 1800)
        log(f"{label}: autosave write, reload and readback")
        rb_env = dict(env, SGPERF_SERVICE_KEY=st.app_env["SUPABASE_SERVICE_KEY"])
        rc = run_tool([py, str(HERE / "autosave_readback.py"), "--base", base,
                       "--rest", st.app_env["SUPABASE_URL"], "--roster", str(private_roster)],
                      out / "readback.json", rb_env, 600)
        try:
            facts["readback"] = json.loads((out / "readback.json").read_text(encoding="utf-8").strip().splitlines()[-1])
        except (ValueError, IndexError):
            facts["readback"] = {"passed": False, "error": "unreadable output"}
        facts["readback"]["exit"] = rc
    finally:
        if st is not None:
            secrets_sink.extend(st.secrets)   # redacted from every uploaded file, even on failure
            try:
                facts["stopped"] = st.down()
            finally:
                for name in ("seed.log", "app-error.log", "app-launch.log", "postgres.log", "gateway.log",
                             "postgrest.log", "redis.log"):
                    p = work / "logs" / name
                    if p.exists():
                        shutil.copy(p, out / name)
        (work / "roster.json").unlink(missing_ok=True)
        shutil.rmtree(src, ignore_errors=True)
    return facts


# ── report ───────────────────────────────────────────────────────────────────

def claims_numbers(claims_json, tools):
    sys.path.insert(0, str(tools / "deploy"))
    import claims_gate as cg  # the trusted copy
    doc = json.loads(Path(claims_json).read_text(encoding="utf-8"))
    m = doc.get("measured") or {}          # claims_gate --json-out wraps the harness summary
    lat = cg.claim_latency(m)
    errors = (int(m.get("rate_limited_429") or 0) + int(m.get("server_errors_5xx") or 0)
              + int(m.get("transport_errors") or 0) + int(m.get("logins_failed") or 0))
    return {"sessions": int(m.get("sessions_launched") or 0),
            "verified_sessions": int(m.get("identity_ok") or 0),
            "identity_checked": int(m.get("identity_checked") or 0),
            "identity_wrong": len(m.get("identity_wrong") or {}),
            "logins_ok": int(m.get("logins_ok") or 0),
            "requests": int(m.get("requests_total") or 0), "errors": errors,
            "p95_ms": float(lat.p95_ms) if lat else None, "p50_ms": float(lat.p50_ms) if lat else None,
            "error_rate_pct": m.get("error_rate_pct"), "claims_verdict": doc.get("verdict")}


def build_report(a, cfg, revision, started, env_facts, base_f, cand_f, nums, rung):
    perf = cand_f.get("perf_record") or {}
    baseline_gate = (base_f.get("perf_exit") == 0 and (base_f.get("perf_record") or {}).get("verdict") == "baseline"
                     and cand_f.get("perf_exit") == 0 and perf.get("verdict") == "pass")
    claims = cand_f.get("claims_exit") == 0 and nums.get("claims_verdict") == "ok"
    readback = bool((cand_f.get("readback") or {}).get("passed")) and cand_f["readback"].get("exit") == 0
    pol = cfg["policy"]
    ok_numbers = (nums["p95_ms"] is not None and nums["sessions"] >= max(1, int(pol["min_sessions"]))
                  and nums["verified_sessions"] == nums["sessions"] == nums["identity_checked"]
                  == nums["logins_ok"] and nums["identity_wrong"] == 0 and nums["errors"] == 0
                  and nums["requests"] >= nums["sessions"] and nums["p95_ms"] <= float(pol["max_p95_ms"]))
    passed = baseline_gate and claims and readback and ok_numbers
    finished = time.time()
    return {
        "schema": 1, "repository": REPOSITORY, "candidate": a.candidate,
        "workflow_revision": revision, "target": "isolated-loopback",
        "base_url": f"http://127.0.0.1:{cfg['port']}", "database": "isolated-postgres",
        "cache": "isolated-redis", "verdict": "passed" if passed else "failed",
        "started_at": round(started, 3), "finished_at": round(finished, 3),
        "sessions": nums["sessions"], "verified_sessions": nums["verified_sessions"],
        "requests": nums["requests"], "errors": nums["errors"],
        "p95_ms": nums["p95_ms"] if nums["p95_ms"] is not None else -1,
        "claims_gate_passed": claims, "browser_autosave_readback": readback,
        "baseline_gate_passed": baseline_gate,
        # context below; the verifier ignores it, a reader needs it
        "baseline": a.baseline,
        "finished_at_iso": datetime.fromtimestamp(finished, timezone.utc).isoformat(timespec="seconds"),
        "run": {"id": os.environ.get("GITHUB_RUN_ID"), "attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                "url": a.run_url or None, "runner": os.environ.get("RUNNER_NAME"),
                "workflow_sha": os.environ.get("GITHUB_WORKFLOW_SHA")},
        "measurement": {
            "claims_rung_sessions": rung, "claims_exit": cand_f.get("claims_exit"),
            "claims_p50_ms": nums["p50_ms"], "claims_error_rate_pct": nums["error_rate_pct"],
            "perf_baseline_exit": base_f.get("perf_exit"), "perf_candidate_exit": cand_f.get("perf_exit"),
            "perf_candidate_verdict": perf.get("verdict"), "perf_shape": [PERF_SESSIONS, PERF_TEACHERS, PERF_DURATION],
            "readback_method": "HTTP session through the app routes (no JavaScript engine)",
            "readback_steps": [s["step"] for s in (cand_f.get("readback") or {}).get("steps", [])],
            "baseline_readback_passed": bool((base_f.get("readback") or {}).get("passed")),
            "policy": {k: pol[k] for k in ("min_sessions", "max_p95_ms", "max_age_seconds", "port")},
        },
        "environment": dict(env_facts, gunicorn_workers=int(cfg["gunicorn_workers"]),
                            app_config="DevelopmentConfig (plain-HTTP loopback cookies), same for both runs",
                            app_extra_pip=list(APP_EXTRA_PIP)),
        "deviations": [
            "auth and storage are loopback shims (gateway.py); REST is real PostgREST over real PostgreSQL",
            "schema.sql circular FK applied in two steps; two migrations skip duplicate policies",
            "one subject + one teacher assignment written through REST for the readback (marked D)",
        ],
    }


OIDC_AUDIENCE = "scangrade-isolated-perf"


def oidc_token(cfg):
    """The job's GitHub OIDC token (permissions: id-token: write). The signer verifies it, so a
    workflow from any other ref, event or environment cannot obtain a signature. A stand-in
    test run without GitHub reads a locally minted token from `test_oidc_token_file`, which
    the real signer rejects (it only trusts GitHub's published keys)."""
    url, bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if url and bearer:
        import urllib.parse
        import urllib.request
        sep = "&" if "?" in url else "?"
        req = urllib.request.Request(f"{url}{sep}audience={urllib.parse.quote(OIDC_AUDIENCE)}",
                                     headers={"Authorization": f"bearer {bearer}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["value"]
    test = cfg.get("test_oidc_token_file")
    if test:
        return Path(test).read_text(encoding="utf-8").strip()
    raise CannotRun("no OIDC token: the workflow needs `permissions: id-token: write`")


def sign_and_verify(cfg, report_path, sig_path, tools, candidate):
    payload = report_path.read_bytes()
    token = oidc_token(cfg)
    r = subprocess.run(cfg["sign_command"] + ["--sign"], input=token.encode() + b"\n" + payload,
                       capture_output=True, timeout=60)
    if r.returncode or not r.stdout:
        raise CannotRun(f"the signer refused: {r.stderr.decode(errors='replace')[-300:]}")
    sig_path.write_bytes(r.stdout)
    sys.path.insert(0, str(tools / "deploy"))
    import isolated_perf_verifier as v  # the trusted copy, same code the release host installs
    with tempfile.TemporaryDirectory() as tmp:
        trust = Path(tmp)
        (trust / "policy.json").write_text(json.dumps(cfg["policy"]), encoding="utf-8")
        shutil.copy(cfg["public_key"], trust / "runner.pub")
        v.verify(candidate, report_path, sig_path, trust, time.time())


def redact(root, secrets_list):
    vals = sorted({s for s in secrets_list if s and len(s) >= 12}, key=len, reverse=True)
    for p in Path(root).rglob("*"):
        if not p.is_file():
            continue
        data = p.read_bytes()
        new = data
        for s in vals:
            new = new.replace(s.encode(), b"[redacted]")
        if new != data:
            p.write_bytes(new)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--candidate")
    ap.add_argument("--baseline")
    ap.add_argument("--out")
    ap.add_argument("--config", default="/etc/scangrade-perf-runner/config.json")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--print-tooling-revision", action="store_true")
    a = ap.parse_args(argv)
    if a.print_tooling_revision:
        print(tooling_revision())
        return 0
    if not (a.candidate and a.baseline and a.out):
        ap.error("--candidate, --baseline and --out are required")
    out = Path(a.out)
    raw = out / "raw"
    started = time.time()
    secrets_seen = [ROSTER_PASSWORD]
    run_dir = None
    try:
        cfg = load_config(a.config)
        revision = tooling_revision()
        wsha = os.environ.get("GITHUB_WORKFLOW_SHA")
        if wsha and git("rev-parse", "HEAD") != wsha:
            raise Refused("the trusted checkout is not the workflow's own commit")
        check_shas(a.candidate, a.baseline, cfg["main_ref"])
        log(f"tooling revision {revision}; candidate {a.candidate}; baseline {a.baseline}")
        env_facts = preflight(cfg, revision)
        log(f"preflight ok: {env_facts['postgres']}; {env_facts['redis'].split()[2]}; "
            f"egress blocked for app user: {env_facts['egress_blocked_for_app_user']}")
        out.mkdir(parents=True, exist_ok=False)
        raw.mkdir()
        Path(cfg["work_root"]).mkdir(parents=True, exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=cfg["work_root"]))
        run_dir.chmod(0o755)
        tools = make_tools(run_dir, cfg)
        sys.path.insert(0, str(tools / "deploy"))
        import claims_gate as cg
        cand_landing = git("show", f"{a.candidate}:app/templates/landing.html")
        page = run_dir / "candidate-landing.html"
        page.write_text(cand_landing, encoding="utf-8")
        limit, rungs = cg.parse_claims(page)
        rung = cg.rung_for(limit, rungs).students
        log(f"candidate landing page advertises {rung} concurrent students")
        baseline_file = run_dir / "perf-baseline.json"
        base_f = measure("baseline", a.baseline, cfg, run_dir, tools, raw, rung, baseline_file, secrets_seen)
        if baseline_file.exists():
            shutil.copy(baseline_file, raw / "baseline" / "perf-baseline.json")
            if json.loads(baseline_file.read_text()).get("commit") != a.baseline:
                raise Refused("the perf baseline does not belong to the baseline commit")
        cand_f = measure("candidate", a.candidate, cfg, run_dir, tools, raw, rung, baseline_file, secrets_seen)
        nums = claims_numbers(raw / "candidate" / "claims.json", tools) if (raw / "candidate" / "claims.json").exists() \
            else {"sessions": 0, "verified_sessions": 0, "identity_checked": 0, "identity_wrong": 0, "logins_ok": 0,
                  "requests": 0, "errors": 0, "p95_ms": None, "p50_ms": None, "error_rate_pct": None,
                  "claims_verdict": None}
        report = build_report(a, cfg, revision, started, env_facts, base_f, cand_f, nums, rung)
        (raw / "facts.json").write_text(json.dumps({"baseline": base_f, "candidate": cand_f}, indent=1, default=str),
                                        encoding="utf-8")
        payload = json.dumps(report, indent=1, sort_keys=True).encode()
        if len(payload) > 65536:
            raise CannotRun("report.json would exceed the verifier's 64 KiB limit")
        redact(raw, secrets_seen)
        (out / "report.json").write_bytes(payload)
        log(f"verdict: {report['verdict']} (baseline_gate={report['baseline_gate_passed']}, "
            f"claims={report['claims_gate_passed']}, readback={report['browser_autosave_readback']}, "
            f"sessions={report['sessions']}/{report['verified_sessions']}, errors={report['errors']}, "
            f"p95={report['p95_ms']} ms)")
        if report["verdict"] != "passed":
            log("not signed: the report did not pass")
            return 1
        sign_and_verify(cfg, out / "report.json", out / "report.sig", tools, a.candidate)
        log("signed, and the signature verifies with deploy/isolated_perf_verifier.py and the pinned policy")
        sums = {p.relative_to(out).as_posix(): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}
        (out / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sums.items()), encoding="utf-8")
        return 0
    except Refused as e:
        log(f"REFUSED: {e}")
        return 3
    except (CannotRun, stk.StackError, subprocess.SubprocessError, OSError) as e:
        log(f"COULD NOT RUN: {type(e).__name__}: {e}")
        return 2
    finally:
        if raw.is_dir():
            redact(raw, secrets_seen)
        if run_dir is not None:
            shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
