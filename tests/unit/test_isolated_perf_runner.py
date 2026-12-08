"""The isolated performance runner (deploy/isolated-runner/): guards, report, signer, wiring.

Nothing here starts PostgreSQL, Redis or the app; the full job is exercised on a runner (see
docs/ISOLATED_PERFORMANCE_RUNNER.md). These tests hold the parts that decide what is refused,
what is reported and what gets signed.
"""
import base64
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from deploy.isolated_perf_verifier import verify

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "deploy" / "isolated-runner"
JOB = RUNNER / "job"
WORKFLOW = ROOT / ".github" / "workflows" / "isolated-perf-runner.yml"
WREF = "sugeng-riyanto/scanGrade/.github/workflows/isolated-perf-runner.yml@refs/heads/main"


def _load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


sys.path.insert(0, str(JOB))
rip = _load("run_isolated_perf", JOB / "run_isolated_perf.py")
stk = sys.modules["stack"]
apply_schema = sys.modules["apply_schema"]
signer = _load("sgperf_sign_report", RUNNER / "linux" / "sign-report")


# ── wiring ───────────────────────────────────────────────────────────────────

def test_workflow_is_dispatch_only_main_only_and_pinned():
    text = WORKFLOW.read_text(encoding="utf-8")
    wf = yaml.safe_load(text)
    on = wf.get("on", wf.get(True))
    assert set(on) == {"workflow_dispatch"}, "no push, pull_request or fork trigger may reach the runner"
    assert set(on["workflow_dispatch"]["inputs"]) == {"candidate_sha", "baseline_sha"}
    assert wf["permissions"] == {"contents": "read", "id-token": "write"}
    (job,) = wf["jobs"].values()
    assert job["runs-on"] == ["self-hosted", "linux", "isolated-perf"]
    assert job["environment"] == "isolated-perf"
    assert "secrets." not in text
    assert "refs/heads/main" in text
    for use in re.findall(r"uses:\s*(\S+)", text):
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", use), f"{use} is not pinned to a commit"
    assert "persist-credentials: false" in text
    assert "python3 -I deploy/isolated-runner/job/run_isolated_perf.py" in text


def test_powershell_tool_paths_match_the_job():
    ps = (RUNNER / "Set-IsolatedRunnerPolicy.ps1").read_text(encoding="utf-8")
    block = re.search(r"\$ToolPaths = @\((.*?)\)", ps, re.S).group(1)
    assert tuple(re.findall(r"'([^']+)'", block)) == rip.TOOL_PATHS


def test_powershell_copies_every_linux_file_that_exists():
    ps = (RUNNER / "IsolatedRunner.Common.ps1").read_text(encoding="utf-8")
    block = re.search(r"\$script:LinuxFiles = @\((.*?)\)", ps, re.S).group(1)
    files = re.findall(r"'([^']+)'", block)
    assert files and all((RUNNER / f).is_file() for f in files)
    referenced = set(re.findall(r'"\$HERE/([\w.-]+)"', (RUNNER / "linux" / "setup-distro.sh").read_text()))
    assert referenced <= {Path(f).name for f in files}


def test_powershell_never_echoes_the_registration_token():
    for name in ("Setup-IsolatedRunner.ps1", "Remove-IsolatedRunner.ps1"):
        ps = (RUNNER / name).read_text(encoding="utf-8")
        assert "Read-Host -AsSecureString" in ps and "ZeroFreeBSTR" in ps
        assert not re.search(r"Write-(Host|Output|Verbose)[^\n]*\$plain", ps)
        assert "Start-Transcript" not in ps
    sh = (RUNNER / "linux" / "register-runner.sh").read_text(encoding="utf-8")
    assert "ACTIONS_RUNNER_INPUT_TOKEN" in sh and "--token" not in sh


def test_job_hook_admits_only_the_reviewed_workflow():
    hook = RUNNER / "linux" / "job-started-hook.sh"
    bash = shutil.which("bash")
    good = {"GITHUB_REPOSITORY": "sugeng-riyanto/scanGrade", "GITHUB_REPOSITORY_ID": "1249745644",
            "GITHUB_WORKFLOW_REF": WREF, "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "PATH": "/usr/bin:/bin"}
    def run(**over):
        env = dict(good, **over)
        for k in ("SYSTEMROOT", "SystemRoot", "TEMP", "TMP"):   # Git Bash on Windows needs these
            if k in os.environ:
                env[k] = os.environ[k]
        return subprocess.run([bash, str(hook)], env=env, capture_output=True, text=True).returncode
    assert run() == 0
    assert run(GITHUB_EVENT_NAME="pull_request") == 1
    assert run(GITHUB_REF="refs/pull/7/merge") == 1
    assert run(GITHUB_WORKFLOW_REF=WREF.replace("isolated-perf-runner", "evil")) == 1
    assert run(GITHUB_WORKFLOW_REF=WREF.replace("refs/heads/main", "refs/heads/dev")) == 1
    assert run(GITHUB_REPOSITORY="someone/scanGrade") == 1
    assert run(GITHUB_REPOSITORY_ID="1") == 1


def test_hook_and_signer_pin_the_same_identity():
    hook = (RUNNER / "linux" / "job-started-hook.sh").read_text(encoding="utf-8")
    assert signer.EXPECTED["repository_id"] in hook
    assert signer.EXPECTED["workflow_ref"] == signer.EXPECTED["job_workflow_ref"] == WREF
    assert signer.REPOSITORY == rip.REPOSITORY
    assert signer.AUDIENCE == rip.OIDC_AUDIENCE


def test_policy_template_matches_the_runner_example():
    tpl = json.loads((RUNNER / "release-host" / "policy.template.json").read_text())
    cfg = json.loads((RUNNER / "runner.config.example.json").read_text())
    assert tpl == cfg["policy"]
    assert tpl["port"] == cfg["port"]


# ── guards ───────────────────────────────────────────────────────────────────

def _cfg(tmp_path, **over):
    cfg = json.loads((RUNNER / "runner.config.example.json").read_text())
    cfg["public_key"] = str(tmp_path / "runner.pub")
    cfg.update(over)
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg))
    return p


def test_load_config_accepts_the_example(tmp_path):
    assert rip.load_config(_cfg(tmp_path))["port"] == 8030


@pytest.mark.parametrize("bad", ["inside", "port", "repo", "missing", "pub_inside", "garbage"])
def test_load_config_refuses(tmp_path, bad):
    if bad == "inside":
        path = JOB / "test-config-should-not-exist.json"
        path.write_text(_cfg(tmp_path).read_text())
        try:
            with pytest.raises(rip.Refused):
                rip.load_config(path)
        finally:
            path.unlink()
        return
    if bad == "garbage":
        p = tmp_path / "config.json"
        p.write_text("{")
    elif bad == "port":
        p = _cfg(tmp_path, port=8031)
    elif bad == "repo":
        p = _cfg(tmp_path, repository="someone/else")
    elif bad == "pub_inside":
        p = _cfg(tmp_path, public_key=str(JOB / "runner.pub"))
    else:
        cfg = json.loads(_cfg(tmp_path).read_text())
        del cfg["sign_command"]
        p = tmp_path / "config.json"
        p.write_text(json.dumps(cfg))
    with pytest.raises(rip.Refused):
        rip.load_config(p)


@pytest.mark.parametrize("cand,base", [("abc", "b" * 40), ("A" * 40, "b" * 40), ("a" * 40, "a" * 40),
                                       ("a" * 41, "b" * 40), ("", "b" * 40)])
def test_check_shas_refuses_malformed(cand, base):
    with pytest.raises(rip.Refused):
        rip.check_shas(cand, base, "HEAD")


def test_check_shas_refuses_unknown_commits():
    head = rip.git("rev-parse", "HEAD", check=False)
    if not re.fullmatch(r"[0-9a-f]{40}", head or ""):
        pytest.fail("the test needs a git checkout")
    with pytest.raises(rip.Refused, match="not a commit"):
        rip.check_shas("0123456789abcdef0123456789abcdef01234567", head, "HEAD")


@pytest.mark.parametrize("value,ok", [
    ("http://127.0.0.1:8030", True), ("postgresql://" + "u:p" + "@127.0.0.1:5432/db", True), ("plain", True),
    ("https://scangrade.web.id/x", False), ("redis://:pw@localhost:6379/0", False),
    ("https://example.supabase.co", False), ("http://10.0.0.5:80", False),
])
def test_check_loopback_env(value, ok):
    if ok:
        rip.check_loopback_env({"X": value}, "test")
    else:
        with pytest.raises(rip.Refused):
            rip.check_loopback_env({"X": value}, "test")


# ── report ───────────────────────────────────────────────────────────────────

POLICY = {"workflow_revision": "c" * 40, "port": 8030, "max_age_seconds": 86400,
          "min_sessions": 50, "max_p95_ms": 4900}


def _report(**change):
    nums = {"sessions": 51, "verified_sessions": 51, "identity_checked": 51, "identity_wrong": 0,
            "logins_ok": 51, "requests": 1149, "errors": 0, "p95_ms": 40.8, "p50_ms": 13.0,
            "error_rate_pct": 0.0, "claims_verdict": "ok"}
    base_f = {"perf_exit": 0, "perf_record": {"verdict": "baseline"}, "readback": {"passed": True, "exit": 0}}
    cand_f = {"perf_exit": 0, "perf_record": {"verdict": "pass"}, "claims_exit": 0,
              "readback": {"passed": True, "exit": 0, "steps": [{"step": "write"}]}}
    for k, v in change.items():
        where, key = k.split("__")
        {"nums": nums, "base": base_f, "cand": cand_f}[where][key] = v
    a = SimpleNamespace(candidate="a" * 40, baseline="b" * 40, run_url="")
    cfg = {"policy": POLICY, "port": 8030, "gunicorn_workers": 3}
    return rip.build_report(a, cfg, "c" * 40, time.time() - 60, {}, base_f, cand_f, nums, 50)


def test_build_report_passes_with_every_gate_and_fits_the_verifier_schema():
    r = _report()
    assert r["verdict"] == "passed"
    assert r["baseline_gate_passed"] and r["claims_gate_passed"] and r["browser_autosave_readback"]
    assert (r["target"], r["database"], r["cache"]) == ("isolated-loopback", "isolated-postgres", "isolated-redis")
    assert r["base_url"] == "http://127.0.0.1:8030"
    assert len(json.dumps(r, indent=1, sort_keys=True)) < 65536


@pytest.mark.parametrize("change", [
    {"base__perf_record": {"verdict": "pass"}}, {"cand__perf_record": {"verdict": "fail"}},
    {"cand__perf_exit": 1}, {"cand__claims_exit": 1}, {"nums__claims_verdict": "divergent"},
    {"cand__readback": {"passed": False, "exit": 0}}, {"cand__readback": {"passed": True, "exit": 1}},
    {"nums__sessions": 49}, {"nums__verified_sessions": 50}, {"nums__errors": 1},
    {"nums__identity_wrong": 1}, {"nums__logins_ok": 50}, {"nums__p95_ms": 4900.1},
    {"nums__p95_ms": None}, {"nums__requests": 10},
])
def test_build_report_fails_closed(change):
    assert _report(**change)["verdict"] == "failed"


def test_claims_numbers_reads_the_measured_block(tmp_path):
    ep = {"n": 10, "p50": 5.0, "p95": 30.0}
    doc = {"verdict": "ok", "measured": {
        "sessions_launched": 51, "identity_ok": 51, "identity_checked": 51, "identity_wrong": {},
        "logins_ok": 51, "logins_failed": 0, "requests_total": 900, "rate_limited_429": 1,
        "server_errors_5xx": 2, "transport_errors": 3, "error_rate_pct": 0.6,
        "per_endpoint": {"GET /student/dashboard": ep, "GET /teacher/exams": dict(ep, p95=41.5),
                         "GET /health": dict(ep, p95=999.0)}}}
    p = tmp_path / "claims.json"
    p.write_text(json.dumps(doc))
    n = rip.claims_numbers(p, ROOT)
    assert (n["sessions"], n["verified_sessions"], n["requests"], n["errors"]) == (51, 51, 900, 6)
    assert n["p95_ms"] == 41.5 and n["claims_verdict"] == "ok"


def test_redact_removes_secrets_from_raw_evidence(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "seed.log").write_text("password LoadTest123! and key abcdefghijklmnop ok")
    rip.redact(tmp_path, [rip.ROSTER_PASSWORD, "abcdefghijklmnop", "short"])
    text = (tmp_path / "a" / "seed.log").read_text()
    assert "LoadTest123!" not in text and "abcdefghijklmnop" not in text
    assert text.count("[redacted]") == 2


# ── helpers the stack relies on ──────────────────────────────────────────────

def test_gunicorn_literals_reads_the_repo_config_without_running_it():
    lit = stk.gunicorn_literals(ROOT / "gunicorn.conf.py")
    assert lit.get("worker_class") == "gevent"
    assert "bind" not in lit and "workers" not in lit   # the job sets these itself


def test_schema_adaptation_still_matches_the_repo():
    old, _new = apply_schema.ADAPT["schema.sql"]
    assert old in (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8")
    for name in apply_schema.KNOWN_FAILURES:
        assert (ROOT / "supabase" / "migrations" / name).is_file()


def test_readback_parses_the_recovery_answers():
    rb = sys.modules.get("autosave_readback") or _load("autosave_readback", JOB / "autosave_readback.py")
    page = 'x\n    const SG_RECOVERY_ANSWERS = {"q1": {"text": "marker-123", "_rev": 2}};\ny'
    assert rb.recovered(page) == {"q1": {"text": "marker-123", "_rev": 2}}
    assert rb.recovered("no recovery here") is None
    assert rb.recovered("const SG_RECOVERY_ANSWERS = {broken;\n") is None


# ── signer ───────────────────────────────────────────────────────────────────

def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@pytest.fixture
def oidc(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    n = key.public_key().public_numbers()
    to_b = lambda i: i.to_bytes((i.bit_length() + 7) // 8, "big")
    jwks = tmp_path / "jwks.json"
    jwks.write_text(json.dumps({"keys": [{"kty": "RSA", "kid": "k1", "n": _b64(to_b(n.n)), "e": _b64(to_b(n.e))}]}))
    monkeypatch.setenv("SGPERF_SIGNER_TEST_JWKS", str(jwks))
    now = int(time.time())
    base = {"iss": signer.ISSUER, "aud": signer.AUDIENCE, "repository": "sugeng-riyanto/scanGrade",
            "repository_id": "1249745644", "ref": "refs/heads/main", "workflow_ref": WREF,
            "job_workflow_ref": WREF, "event_name": "workflow_dispatch", "environment": "isolated-perf",
            "runner_environment": "self-hosted", "run_id": "4242", "workflow_sha": "d" * 40,
            "actor": "sugeng-riyanto", "iat": now, "nbf": now, "exp": now + 300}

    def mint(drop=(), signing_key=key, alg="RS256", **over):
        claims = {k: v for k, v in dict(base, **over).items() if k not in drop}
        h = _b64(json.dumps({"alg": alg, "kid": "k1"}).encode())
        p = _b64(json.dumps(claims).encode())
        s = signing_key.sign(f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{h}.{p}.{_b64(s)}"
    return mint


def test_signer_accepts_the_reviewed_workflow(oidc):
    claims = signer.verify_oidc(oidc(), time.time())
    assert claims["run_id"] == "4242"
    assert signer.verify_oidc(oidc(aud=["other", signer.AUDIENCE]), time.time())


@pytest.mark.parametrize("over", [
    {"workflow_ref": WREF.replace("refs/heads/main", "refs/heads/feature")},
    {"job_workflow_ref": "sugeng-riyanto/scanGrade/.github/workflows/other.yml@refs/heads/main"},
    {"ref": "refs/pull/1/merge"}, {"event_name": "pull_request"}, {"environment": "production"},
    {"runner_environment": "github-hosted"}, {"repository": "fork/scanGrade"},
    {"repository_id": "1"}, {"aud": "sigstore"}, {"iss": "https://evil.example"},
    {"exp": int(time.time()) - 10}, {"nbf": int(time.time()) + 3600},
])
def test_signer_refuses_other_tokens(oidc, over):
    with pytest.raises(signer.Refused):
        signer.verify_oidc(oidc(**over), time.time())


def test_signer_refuses_forged_and_malformed_tokens(oidc):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for token in (oidc(signing_key=other), oidc(alg="HS256"), oidc(drop=("environment",)), "a.b", "x.y.z"):
        with pytest.raises((signer.Refused, ValueError)):
            signer.verify_oidc(token, time.time())


def _passed_report(run_id="4242", workflow_sha="d" * 40, **over):
    r = _report()
    r["run"] = {"id": run_id, "workflow_sha": workflow_sha}
    r.update(over)
    return json.dumps(r, indent=1, sort_keys=True).encode()


@pytest.mark.parametrize("payload", [
    _passed_report(run_id="1"), _passed_report(workflow_sha="e" * 40), _passed_report(verdict="failed"),
    _passed_report(base_url="https://scangrade.web.id"), _passed_report(database="memory"),
    _passed_report(candidate="short"), b"", b"x" * 70000,
], ids=["other-run", "other-workflow-sha", "failed", "live-url", "memory-db", "bad-sha", "empty", "oversize"])
def test_signer_refuses_reports_that_did_not_pass_or_name_another_run(payload):
    claims = {"run_id": "4242", "workflow_sha": "d" * 40}
    with pytest.raises((signer.Refused, ValueError)):
        signer.check_report(payload, claims)


def test_signer_end_to_end_signature_verifies_with_the_release_verifier(tmp_path, oidc, monkeypatch):
    openssl = shutil.which("openssl")
    assert openssl, "openssl is required (the verifier uses it too)"
    monkeypatch.setattr(signer, "OPENSSL", openssl)
    priv = ed25519.Ed25519PrivateKey.generate()
    keyfile = tmp_path / "runner.key"
    keyfile.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    (tmp_path / "runner.pub").write_bytes(priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    (tmp_path / "policy.json").write_text(json.dumps(POLICY))
    monkeypatch.setenv("SGPERF_SIGNING_KEY", str(keyfile))
    monkeypatch.setenv("SGPERF_SIGNER_AUDIT", str(tmp_path / "audit.log"))
    payload = _passed_report()
    stdout = io.BytesIO()
    monkeypatch.setattr(sys, "argv", ["sign-report", "--sign"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(oidc().encode() + b"\n" + payload)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=stdout))
    assert signer.main() == 0
    (tmp_path / "report.json").write_bytes(payload)
    (tmp_path / "report.sig").write_bytes(stdout.getvalue())
    verify("a" * 40, tmp_path / "report.json", tmp_path / "report.sig", tmp_path, time.time())
    assert "candidate=" + "a" * 40 in (tmp_path / "audit.log").read_text()

    # a refused token signs nothing
    out2 = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(oidc(event_name="push").encode() + b"\n" + payload)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=out2))
    assert signer.main() == 3 and out2.getvalue() == b""


def test_each_commit_gets_a_standalone_checkout_the_app_user_can_read(tmp_path):
    """Not a worktree: a worktree's .git points into the trusted checkout, which lives in the
    runner user's 0750 home, so the app (another user) could not read its own commit."""
    head = rip.git("rev-parse", "HEAD")
    src = tmp_path / "src"
    rip.checkout(head, src)
    assert (src / ".git").is_dir()
    assert rip.git("rev-parse", "HEAD", cwd=src) == head
    assert rip.git("status", "--porcelain", cwd=src) == ""


def test_the_app_launcher_is_not_read_from_the_trusted_checkout():
    src = (JOB / "stack.py").read_text(encoding="utf-8")
    assert 'str(HERE / "launch_env.py")' not in src and "str(LAUNCHER)" in src
    assert "stk.LAUNCHER = launcher" in (JOB / "run_isolated_perf.py").read_text(encoding="utf-8")
