import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from pre_main import Refused, verify, verify_qa


class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Synthetic Fixture")
        self.git("commit", "--allow-empty", "-qm", "baseline")
        self.base = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("commit", "--allow-empty", "-qm", "candidate")
        self.candidate = self.git("rev-parse", "HEAD")
        self.ref = "refs/remotes/origin/release-approved/pilot"
        self.git("update-ref", self.ref, self.candidate)
        self.git("checkout", "-q", "--detach", self.base)
        self.now = int(time.time())
        self.m = dict(profile="rehearsal-only", candidate_sha=self.candidate,
                      baseline_sha=self.base, workflow_sha=self.base,
                      release_ref=self.ref, author="fixture-author",
                      reviewers=["fixture-reviewer-a", "fixture-reviewer-b"],
                      approved_at=self.now-1, expires_at=self.now+1800)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def check(self, manifest):
        verify(self.repo, manifest, candidate=self.candidate, baseline=self.base,
               workflow=self.base, now=self.now)

    def test_exact_before_main(self):
        self.check(self.m)
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), self.base)

    def test_qa_checks_unmerged_candidate_without_approval(self):
        ref = "refs/remotes/origin/qa/scanmeet"
        self.git("update-ref", ref, self.candidate)
        cmd = [sys.executable, str(HERE / "pre_main.py"), "--trusted-checkout", str(self.repo),
               "--qa-ref", ref, "--candidate", self.candidate, "--baseline", self.base]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        self.assertIn("NOT_RELEASE_EVIDENCE", result.stdout)
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), self.base)
        self.assertFalse((self.repo / "report.sig").exists())

    def test_qa_rejects_moved_ref_and_main_as_target(self):
        ref = "refs/remotes/origin/qa/scanmeet"
        self.git("update-ref", ref, self.base)
        for tested_ref in (ref, "refs/remotes/origin/main"):
            with self.subTest(ref=tested_ref), self.assertRaises(Refused):
                verify_qa(self.repo, ref=tested_ref, candidate=self.candidate, baseline=self.base)

    def test_bad_manifest(self):
        for update in (
            {"candidate_sha": self.base}, {"workflow_sha": self.candidate},
            {"baseline_sha": self.candidate}, {"expires_at": self.now},
            {"expires_at": self.now+14401}, {"approved_at": True},
            {"profile": "production"}, {"release_ref": "refs/remotes/origin/main"},
            {"reviewers": ["fixture-author", "fixture-reviewer-b"]},
            {"reviewers": ["fixture-reviewer-a", "FIXTURE-REVIEWER-A"]},
        ):
            with self.subTest(update=update), self.assertRaises(Refused):
                self.check(dict(self.m, **update))

    def test_ref_moved(self):
        self.git("update-ref", self.ref, self.base)
        with self.assertRaises(Refused):
            self.check(self.m)

    def test_main_moved(self):
        self.git("update-ref", "refs/remotes/origin/main", self.candidate)
        with self.assertRaises(Refused):
            self.check(self.m)

    def test_cli_no_release_evidence(self):
        p = self.repo / "fixture.json"
        p.write_text(json.dumps(self.m))
        cmd = [sys.executable, str(HERE / "pre_main.py"), "--trusted-checkout", str(self.repo),
               "--manifest", str(p), "--candidate", self.candidate, "--baseline", self.base,
               "--workflow", self.base]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        self.assertIn("NOT_RELEASE_EVIDENCE", result.stdout)
        p.write_text(p.read_text().replace('"rehearsal-only"', '"rehearsal-only", "profile":"rehearsal-only"'))
        result = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate", result.stderr)
        self.assertFalse((self.repo / "report.sig").exists())


if __name__ == "__main__":
    unittest.main()
