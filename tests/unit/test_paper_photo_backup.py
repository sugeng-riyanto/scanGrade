import json
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from flask import current_app
from PIL import Image

from app.services.paper_answer_images import backup_zip


EXAM = {"id": "exam-a", "total_questions": 1}
ATTEMPT = "attempt-a"
PATHS = [f"paper-answers/exam-a/{ATTEMPT}/{i}/{'0'*32}.png" for i in (-1, 0)]
PAPER = {"id": ATTEMPT, "student_id": "pupil-a", "is_published": True, "teacher_feedback": {
    "scores": {"0": 8}, "comments": {"0": "Reviewed"},
    "paper_images": {"-1": [{"path": PATHS[0], "reviewed_transcript": "F = ma"}],
                     "0": [{"path": PATHS[1], "transcript": "OCR"}]},
}}


def test_zip_preserves_full_packet_and_question_with_no_storage_urls():
    blob = BytesIO()
    Image.new("RGB", (20, 20), "white").save(blob, format="PNG")
    data = dict.fromkeys(PATHS, blob.getvalue())
    storage = SimpleNamespace(storage=SimpleNamespace(
        from_=lambda _: SimpleNamespace(download=data.__getitem__)))
    with backup_zip(storage, EXAM, PAPER, [0]) as package, ZipFile(package) as arc:
        assert arc.testzip() is None
        assert arc.read("Semua-lembar/paper-1.png") == blob.getvalue()
        assert arc.read("Soal-001/paper-1.png") == blob.getvalue()
        assert b"Teacher-reviewed transcript" in arc.read("Semua-lembar/Transkripsi.md")
        assert b"Unverified OCR draft" in arc.read("Soal-001/Transkripsi.md")
        meta = json.loads(arc.read("Hasil-Koreksi.json"))
        assert len(meta["photos"]) == 2 and meta["scores"] == {"0": 8}
        assert meta["submission_id"] == ATTEMPT
        assert "paper-answers/" not in json.dumps(meta)


def test_missing_or_wrong_pupil_storage_reference_does_not_return_zip():
    denied = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: SimpleNamespace(
        download=lambda path: b"" if path in PATHS else pytest.fail("foreign path accessed"))))
    with pytest.raises(ValueError):
        backup_zip(denied, EXAM, PAPER, [0])
    other = {**PAPER, "id": "attempt-other"}
    with pytest.raises(ValueError):
        backup_zip(denied, EXAM, other, [0])


def test_route_download_is_private_and_scoped(app, monkeypatch):
    from inspect import unwrap

    from app.routes import teacher
    from app.services import paper_answer_images

    route = unwrap(teacher.essay_review_photo_backup)
    monkeypatch.setattr(teacher, "get_supabase", lambda: None)
    monkeypatch.setattr(teacher, "_essay_exchange_scope",
                        lambda *_: (EXAM, [], {"id": "class-a"}, [PAPER], None))
    monkeypatch.setattr(paper_answer_images, "backup_zip",
                        lambda _, exam, paper, indexes: BytesIO(b"backup"))
    with app.test_request_context("/?class_id=class-a"):
        response = route("exam-a", ATTEMPT)
        assert response.headers["Cache-Control"] == "private, no-store"
        assert "Cadangan_Foto_exam-a_attempt-.zip" in response.headers["Content-Disposition"]
        response.close()
        assert route("exam-a", "attempt-other")[1] == 404
        assert any(link.endpoint == "teacher.essay_review_photo_backup"
                   for link in current_app.url_map.iter_rules())
