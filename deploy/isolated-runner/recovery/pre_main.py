"""Offline release recovery rehearsal. Does not measure, sign, or deploy."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}\Z")
REF = re.compile(r"refs/remotes/origin/release-approved/[a-z0-9][a-z0-9-]{0,63}\Z")
ACTOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")
FIELDS = frozenset(("profile", "candidate_sha", "baseline_sha", "workflow_sha",
                    "release_ref", "author", "reviewers", "approved_at", "expires_at"))
MAX_REVIEW_SECONDS = 14400


class Refused(ValueError):
    pass


def git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("could not verify trusted Git checkout") from exc


def verify(repo: Path, manifest: dict, *, candidate: str, baseline: str,
           workflow: str, now: int) -> None:
    if not isinstance(manifest, dict) or set(manifest) != FIELDS or manifest["profile"] != "rehearsal-only":
        raise Refused("invalid rehearsal manifest")
    pair = (candidate, baseline, workflow)
    if any(not isinstance(v, str) or not SHA.fullmatch(v) for v in pair):
        raise Refused("full lowercase commit hashes required")
    if candidate == baseline or pair != tuple(
        manifest[k] for k in ("candidate_sha", "baseline_sha", "workflow_sha")
    ):
        raise Refused("manifest does not bind the exact candidate, baseline and workflow")
    ref, author, reviewers = (manifest[k] for k in ("release_ref", "author", "reviewers"))
    if not isinstance(ref, str) or not REF.fullmatch(ref):
        raise Refused("must name one dedicated release-approval ref")
    if not isinstance(author, str) or not ACTOR.fullmatch(author):
        raise Refused("invalid author identity")
    if not isinstance(reviewers, list) or not 2 <= len(reviewers) <= 8 or any(
        not isinstance(v, str) or not ACTOR.fullmatch(v) for v in reviewers
    ):
        raise Refused("need two reviewer identities")
    distinct = {v.lower() for v in reviewers}
    if len(distinct) != len(reviewers) or author.lower() in distinct:
        raise Refused("reviewers must be distinct from each other and author")
    start, end = manifest["approved_at"], manifest["expires_at"]
    if type(start) is not int or type(end) is not int or not (
        start <= now < end <= start + MAX_REVIEW_SECONDS
    ):
        raise Refused("review window absent, expired or longer than four hours")
    if git(repo, "rev-parse", "--verify", "HEAD^{commit}") != workflow:
        raise Refused("trusted checkout is not the specified workflow")
    if git(repo, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}") != baseline:
        raise Refused("baseline differs from the recorded main tip")
    if git(repo, "rev-parse", "--verify", ref + "^{commit}") != candidate:
        raise Refused("release reference moved or does not point to the approved exact candidate")
    git(repo, "merge-base", "--is-ancestor", baseline, candidate)


QA_REF = re.compile(r"refs/remotes/origin/qa/[a-z0-9][a-z0-9-]{0,63}\Z")


def verify_qa(repo: Path, *, ref: str, candidate: str, baseline: str) -> None:
    """Diagnostic lane only: pin separate QA and main tips without approvals."""
    if not QA_REF.fullmatch(ref):
        raise Refused("QA mode requires a dedicated QA ref, not main")
    if candidate == baseline or any(not SHA.fullmatch(v) for v in (candidate, baseline)):
        raise Refused("require separate full candidate and baseline commit hashes")
    if git(repo, "rev-parse", "--verify", ref + "^{commit}") != candidate:
        raise Refused("QA ref does not point to the requested candidate")
    if git(repo, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}") != baseline:
        raise Refused("comparison baseline no longer matches main")
    git(repo, "merge-base", "--is-ancestor", baseline, candidate)


def refuse_duplicate_fields(pairs):
    data = {}
    for k, v in pairs:
        if k in data:
            raise Refused("duplicate manifest field")
        data[k] = v
    return data


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trusted-checkout", type=Path, required=True)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--qa-ref", help="Check a QA ref before merge; never verifies a release")
    for key in ("candidate", "baseline", "workflow"):
        p.add_argument("--" + key, required=key != "workflow")
    a = p.parse_args(argv)
    try:
        if a.qa_ref is not None:
            if a.manifest is not None or a.workflow is not None:
                raise Refused("choose either QA preflight or release rehearsal, not both")
            verify_qa(a.trusted_checkout, ref=a.qa_ref, candidate=a.candidate, baseline=a.baseline)
            print("QA_READY: exact candidate pinned before main; NOT_RELEASE_EVIDENCE")
            return 0
        if a.manifest is None or a.workflow is None:
            raise Refused("rehearsal requires --manifest and --workflow")
        raw = a.manifest.read_bytes()
        if len(raw) > 8192:
            raise Refused("rehearsal manifest too large")
        m = json.loads(raw, object_pairs_hook=refuse_duplicate_fields)
        verify(a.trusted_checkout, m, candidate=a.candidate, baseline=a.baseline,
               workflow=a.workflow, now=int(time.time()))
    except (OSError, ValueError) as exc:
        print(f"REHEARSAL_REFUSED: {exc}", file=sys.stderr)
        return 1
    print("REHEARSAL_OK: commit binding checked; human approvals not authenticated; NOT_RELEASE_EVIDENCE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
