#!/usr/bin/env python3
"""Read-only release checks: OCR runtime and the installed evidence verifier.

Does not install models, sign evidence, call the public app, or start a deploy.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

LANGUAGES = ("eng", "ind", "ara", "chi_sim")
EVIDENCE_ROOT = Path("/var/lib/scangrade/isolated-perf")
VERIFIER = Path("/etc/scangrade/isolated-perf/verifier.py")
PYTHON = Path("/usr/bin/python3")

# This tiny synthetic gray image only checks that each model initializes. An
# empty OCR result is expected and is not a test of recognition accuracy.
PROBE_IMAGE = b"P5\n96 48\n255\n" + b"\xff" * (96 * 48)


def model_readiness():
    executable = shutil.which("tesseract")
    if not executable:
        return {lang: "engine_missing" for lang in LANGUAGES}
    try:
        listing = subprocess.run([executable, "--list-langs"], capture_output=True,
                                 check=True, timeout=6, text=True)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return {lang: "engine_error" for lang in LANGUAGES}
    installed = {line.strip() for line in listing.stdout.splitlines()}
    status = {}
    for lang in LANGUAGES:
        if lang not in installed:
            status[lang] = "model_missing"
            continue
        try:
            subprocess.run([executable, "stdin", "stdout", "-l", lang, "--psm", "6"],
                           input=PROBE_IMAGE, capture_output=True, timeout=6, check=True)
        except (OSError, subprocess.SubprocessError):
            status[lang] = "model_cannot_load"
        else:
            status[lang] = "loads"
    return status


def evidence_readiness(candidate):
    if not re.fullmatch(r"[a-f0-9]{40}", candidate):
        raise ValueError("provide the exact 40-character release SHA")
    root = EVIDENCE_ROOT / candidate
    report, signature = root / "report.json", root / "report.sig"
    try:
        if not VERIFIER.is_file() or not PYTHON.is_file():
            return "trusted_verifier_missing"
        if not report.is_file() or not signature.is_file():
            return "signed_evidence_missing"
        # Same invocation as deploy/scangrade-deploy.sh. Never substitute
        # the verifier from the candidate checkout or trust console output.
        subprocess.run([str(PYTHON), "-I", str(VERIFIER), candidate,
                        str(report), str(signature)], check=True,
                       capture_output=True, timeout=20)
    except PermissionError:
        return "evidence_unreadable"
    except subprocess.CalledProcessError:
        return "evidence_rejected"
    except (OSError, subprocess.TimeoutExpired):
        return "verifier_error"
    return "verified"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--candidate", help="exact commit that production will verify")
    target.add_argument("--ocr-only", action="store_true",
                        help="check OCR on this host, without claiming release readiness")
    args = parser.parse_args(argv)
    if args.candidate and not re.fullmatch(r"[a-f0-9]{40}", args.candidate):
        parser.error("--candidate must be the exact 40-character release SHA")

    models = model_readiness()
    evidence = "not_checked" if args.ocr_only else evidence_readiness(args.candidate)
    checks_pass = all(status == "loads" for status in models.values()) and (
        args.ocr_only or evidence == "verified")
    print(json.dumps({"candidate": args.candidate, "ocr_models": models,
                      "isolated_evidence": evidence, "checks_pass": checks_pass}, sort_keys=True))
    return 0 if checks_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
