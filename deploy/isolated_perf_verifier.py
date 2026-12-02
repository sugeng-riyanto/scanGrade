"""Verify a detached Ed25519 signature issued by the isolated performance runner."""
import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Install outside the candidate checkout. Only the release administrator may write here.
TRUST = Path("/etc/scangrade/isolated-perf")
REPO = "sugeng-riyanto/scanGrade"


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid measurement")
    return value


def verify(candidate, report, signature, trust, now):
    if not re.fullmatch("[0-9a-f]{40}", candidate):
        raise ValueError("full candidate SHA required")
    policy = json.loads((trust / "policy.json").read_bytes())
    # Verify a private snapshot, then parse exactly the bytes verified.
    payload = report.read_bytes()
    if not 0 < len(payload) <= 65536:
        raise ValueError("invalid report size")
    openssl = shutil.which("openssl", path="/usr/bin:/bin" if sys.platform.startswith("linux") else None)
    if openssl is None:
        raise ValueError("OpenSSL is unavailable")
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "report"
        snapshot.write_bytes(payload)
        subprocess.run([openssl, "pkeyutl", "-verify", "-pubin",
                        "-inkey", str(trust / "runner.pub"), "-rawin", "-in", str(snapshot),
                        "-sigfile", str(signature)], check=True, capture_output=True, timeout=10)
    data = json.loads(payload)
    for key, expected in {
        "schema": 1, "repository": REPO, "candidate": candidate,
        "workflow_revision": policy["workflow_revision"], "target": "isolated-loopback",
        "base_url": "http://127.0.0.1:" + str(policy["port"]),
        "database": "isolated-postgres", "cache": "isolated-redis", "verdict": "passed",
    }.items():
        if data[key] != expected:
            raise ValueError(f"unexpected {key}")
    if not re.fullmatch("[0-9a-f]{40}", policy["workflow_revision"]):
        raise ValueError("unversioned workflow")
    if not 0 <= now - number(data["finished_at"]) <= number(policy["max_age_seconds"]):
        raise ValueError("expired or future evidence")
    sessions = number(data["sessions"])
    if (sessions < max(1, number(policy["min_sessions"])) or data["verified_sessions"] != sessions
            or number(data["errors"]) != 0 or number(data["requests"]) < sessions
            or number(data["p95_ms"]) > number(policy["max_p95_ms"])
            or data["claims_gate_passed"] is not True or data["browser_autosave_readback"] is not True or data["baseline_gate_passed"] is not True):
        raise ValueError("required measurements failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate")
    parser.add_argument("report", type=Path)
    parser.add_argument("signature", type=Path)
    args = parser.parse_args()
    try:
        verify(args.candidate, args.report, args.signature, TRUST, time.time())
    except (OSError, ValueError, KeyError, TypeError, OverflowError, subprocess.SubprocessError) as exc:
        sys.exit(f"isolated performance evidence refused: {exc}")
