"""Exercise the actual launcher branches without a VPS, credentials or traffic."""
import shutil
import subprocess
from pathlib import Path

import pytest

RUNNER_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scangrade-deploy.sh"
RUNNER = RUNNER_PATH.read_text(encoding="utf-8")
BASH = shutil.which("bash")
SHA = "a" * 40


def execute(code, inputs):
    if not BASH:
        pytest.skip("bash is required to test the launcher")
    return subprocess.run([BASH, "-c", "set -u\n" + code], text=True,
                          capture_output=True, env=inputs, timeout=10)


@pytest.mark.parametrize("return_code", [0, 1, 127])
def test_invalid_or_unavailable_verifier_stops_before_any_checkout_write(return_code):
    block = RUNNER.split("if ! EVIDENCE_OUT=$(verify_isolated_release 2>&1); then", 1)[1]
    block = "if ! EVIDENCE_OUT=$(verify_isolated_release 2>&1); then" + block.split(
        'log "new commit on origin/', 1)[0]
    result = execute("""
log() { :; }
preflight_write() { printf '%s:%s:%s\n' "$PREFLIGHT_GATE" "$PREFLIGHT_EXIT" "$PREFLIGHT_DETAIL"; }
verify_isolated_release() { echo 'synthetic verifier diagnostic'; return "$VERIFIER_RC"; }
""" + block + '\nprintf "would continue\\n"\n',
                     {"AFTER_FULL": SHA, "VERIFIER_RC": str(return_code)})
    if return_code == 0:
        assert result.returncode == 0 and result.stdout == "would continue\n"
    else:
        assert result.returncode == 14
        assert result.stdout == "isolated_evidence_refused:14:synthetic verifier diagnostic\n"


@pytest.mark.parametrize(("current", "rc", "healthy", "reason"), [
    (SHA, 0, 1, ""),
    ("c" * 40, 0, 0, "deployed commit differs"),
    (SHA, 1, 0, "signed isolated evidence no longer valid"),
])
def test_signed_candidate_and_checkout_must_still_match_before_success(current, rc, healthy, reason):
    block = RUNNER.split("# ── Signed isolated release evidence after reload", 1)[1]
    block = block.splitlines(keepends=True)[1:]
    block = "".join(block).split('\nif [ "$HEALTHY" = "1" ]; then\n  RUN_STEP="done"', 1)[0]
    result = execute("""
as_owner() { echo "$CURRENT"; }
verify_isolated_release() { echo 'synthetic verifier diagnostic'; return "$VERIFIER_RC"; }
HEALTHY=1
FAIL_REASON=""
FAIL_DETAIL=""
""" + block + '\nprintf "%s:%s:%s\\n" "$HEALTHY" "$FAIL_REASON" "$FAIL_DETAIL"\n',
                  {"AFTER_FULL": SHA, "CURRENT": current, "VERIFIER_RC": str(rc), "REPO": "unused"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(str(healthy) + ":")
    assert reason in result.stdout
    if rc:
        assert "synthetic verifier diagnostic" in result.stdout


def test_the_attested_object_is_the_object_merged():
    check = RUNNER.index("PREFLIGHT_GATE=isolated_evidence_refused")
    merge = RUNNER.index('merge --ff-only --quiet "$AFTER_FULL"')
    verify_again = RUNNER.index("Signed isolated release evidence after reload")
    publish = RUNNER.index('RUN_STEP="done"', verify_again)
    assert check < merge < verify_again < publish
    assert "loadtest_concurrent.py" not in RUNNER
    assert "deploy/claims_gate.py" not in RUNNER
    assert "deploy/perf_gate.py" not in RUNNER
