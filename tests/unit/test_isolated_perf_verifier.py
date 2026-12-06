import json
import subprocess

import pytest
from deploy.isolated_perf_verifier import REPO, verify


@pytest.mark.parametrize("failure", ["", "live", "sha", "old", "missing", "untrusted",
                                     "unsigned_edit", "latency", "partial", "db", "claims"])
def test_signed_evidence(tmp_path, failure):
    sha = "a" * 40
    revision = "b" * 40
    policy = dict(workflow_revision=revision, port=8030, max_age_seconds=3600,
                  min_sessions=22, max_p95_ms=1500)
    (tmp_path / "policy.json").write_text(json.dumps(policy))
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)
    openssl("genpkey", "-algorithm", "ED25519", "-out", "signer")
    openssl("pkey", "-in", "signer", "-pubout", "-out", "runner.pub")
    if failure == "untrusted":
        openssl("genpkey", "-algorithm", "ED25519", "-out", "signer")
    report = tmp_path / "report"
    sig = tmp_path / "sig"
    data = dict(schema=1, repository=REPO, candidate=sha, workflow_revision=revision,
                target="isolated-loopback", base_url="http://127.0.0.1:8030",
                database="isolated-postgres", cache="isolated-redis", verdict="passed",
                finished_at=9999, sessions=22, verified_sessions=22, requests=220,
                errors=0, p95_ms=500, browser_autosave_readback=True, baseline_gate_passed=True, claims_gate_passed=True)
    data.update({"claims": dict(claims_gate_passed=False), "live": dict(base_url="https://scangrade.web.id"), "sha": dict(candidate="c"*40),
                 "old": dict(finished_at=1), "latency": dict(p95_ms=1501),
                 "partial": dict(verified_sessions=21), "db": dict(database="memory")}.get(failure, {}))
    report.write_text(json.dumps(data))
    openssl("pkeyutl", "-sign", "-inkey", "signer", "-rawin", "-in", "report", "-out", "sig")
    if failure == "missing":
        report.unlink()
    if failure == "unsigned_edit":
        report.write_bytes(report.read_bytes() + b" ")
    if failure:
        with pytest.raises((ValueError, OSError, subprocess.CalledProcessError)):
            verify(sha, report, sig, tmp_path, 10000)
    else:
        verify(sha, report, sig, tmp_path, 10000)
