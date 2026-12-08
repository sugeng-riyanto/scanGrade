#!/usr/bin/env python3
"""Markdown summary of an isolated performance evidence directory (for $GITHUB_STEP_SUMMARY)."""
import json
import sys
from pathlib import Path

FIELDS = ("candidate", "baseline", "workflow_revision", "verdict", "sessions", "verified_sessions",
          "requests", "errors", "p95_ms", "claims_gate_passed", "browser_autosave_readback",
          "baseline_gate_passed", "finished_at_iso")


def main(evidence_dir):
    d = Path(evidence_dir)
    print("### Isolated performance evidence")
    report = d / "report.json"
    if not report.is_file():
        print("No report was produced; see the job log (refused or could not run).")
        return
    data = json.loads(report.read_text(encoding="utf-8"))
    for k in FIELDS:
        print(f"- **{k}**: `{data.get(k)}`")
    if (d / "report.sig").is_file():
        print("- signed: yes. Import it on the release host with "
              "`deploy/isolated-runner/release-host/import-evidence.sh`.")
    else:
        print("- signed: **no** (only a passed report is signed)")


if __name__ == "__main__":
    main(sys.argv[1])
