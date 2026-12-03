import json
import subprocess
from types import SimpleNamespace

import pytest

from deploy import check_essay_release as check

SHA = "9" * 40


def test_absent_engine_marks_each_language(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda _: None)
    assert check.model_readiness() == dict.fromkeys(check.LANGUAGES, "engine_missing")


def test_models_are_probed_not_just_listed(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda _: "/usr/bin/tesseract")
    probes = []

    def run(argv, **kwargs):
        assert kwargs["check"] and kwargs["timeout"] == 6
        if argv[-1] == "--list-langs":
            return SimpleNamespace(stdout="List of available languages:\neng\nara\nchi_sim\n")
        assert kwargs["input"] == check.PROBE_IMAGE
        lang = argv[4]
        probes.append(lang)
        if lang == "ara":
            raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.model_readiness() == {
        "eng": "loads", "ind": "model_missing", "ara": "model_cannot_load", "chi_sim": "loads"}
    assert probes == ["eng", "ara", "chi_sim"]


def test_slow_ocr_engine_fails_closed(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda _: "/usr/bin/tesseract")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, 6)

    monkeypatch.setattr(check.subprocess, "run", timeout)
    assert check.model_readiness() == dict.fromkeys(check.LANGUAGES, "engine_error")


@pytest.fixture
def verifier(monkeypatch, tmp_path):
    root = tmp_path / "evidence"
    candidate = root / SHA
    candidate.mkdir(parents=True)
    monkeypatch.setattr(check, "EVIDENCE_ROOT", root)
    monkeypatch.setattr(check, "VERIFIER", tmp_path / "trusted" / "verifier.py")
    monkeypatch.setattr(check, "PYTHON", tmp_path / "python3")
    check.VERIFIER.parent.mkdir()
    check.PYTHON.touch()
    return candidate


def test_never_accepts_short_sha_or_path():
    for attempt in ("aa12", "../../etc/shadow", "F" * 40):
        with pytest.raises(ValueError):
            check.evidence_readiness(attempt)


def test_verifier_and_both_files_are_required(verifier):
    assert check.evidence_readiness(SHA) == "trusted_verifier_missing"
    check.VERIFIER.touch()
    (verifier / "report.json").touch()
    assert check.evidence_readiness(SHA) == "signed_evidence_missing"


@pytest.mark.parametrize("passes", [True, False])
def test_runs_only_installed_verifier_with_exact_sha(verifier, monkeypatch, passes):
    check.VERIFIER.touch()
    (verifier / "report.json").touch()
    (verifier / "report.sig").touch()

    def run(argv, **kwargs):
        assert argv == [
            str(check.PYTHON), "-I", str(check.VERIFIER), SHA,
            str(verifier / "report.json"), str(verifier / "report.sig")]
        assert kwargs["check"] and kwargs["timeout"] == 20
        if not passes:
            raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.evidence_readiness(SHA) == ("verified" if passes else "evidence_rejected")


def test_ocr_only_explicitly_does_not_verify_release(monkeypatch, capsys):
    monkeypatch.setattr(check, "model_readiness", lambda: dict.fromkeys(check.LANGUAGES, "loads"))
    assert check.main(["--ocr-only"]) == 0
    assert json.loads(capsys.readouterr().out)["isolated_evidence"] == "not_checked"


def test_candidate_does_not_pass_with_missing_evidence(monkeypatch, capsys):
    monkeypatch.setattr(check, "model_readiness", lambda: dict.fromkeys(check.LANGUAGES, "loads"))
    monkeypatch.setattr(check, "evidence_readiness", lambda _: "signed_evidence_missing")
    assert check.main(["--candidate", SHA]) == 1
    assert json.loads(capsys.readouterr().out)["checks_pass"] is False
