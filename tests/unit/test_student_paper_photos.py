"""Scope and privacy tests for student result photo attachments."""
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from app.services import student_paper_photos as service


VIEWER = dict(viewer_id="pupil-1", viewer_role="murid", viewer_school_id="school-1")
PACKET = "paper-answers/exam-1/attempt-1/-1/" + "a" * 32 + ".jpg"
QUESTION = "paper-answers/exam-1/attempt-1/0/" + "b" * 32 + ".png"


def result(**changes):
    attempt = dict(id="attempt-1", exam_id="exam-1", student_id="pupil-1",
                   status="published", is_published=True,
                   exams=dict(id="exam-1", total_questions=2, school_id="school-1"),
                   teacher_feedback=dict(paper_images={
                       "-1": [{"path": PACKET, "teacher_ink": "private", "transcript": "private"}],
                       "0": [{"path": QUESTION}],
                       "1": [{"path": QUESTION.replace("/attempt-1/", "/attempt-2/")}],
                       "9": [{"path": QUESTION.replace("/0/", "/9/")}],
                   }))
    attempt.update(changes)
    return attempt


def test_lists_only_packet_and_scoped_question_photos():
    photos = service.available_photos(result(), **VIEWER)
    assert [(x.question_number, x.page_number) for x in photos] == [(None, 1), (1, 1)]
    assert "paper-answers" not in repr(photos)
    assert "private" not in repr(photos)
    assert service.find_photo(result(), photos[0].asset_id, **VIEWER) == (-1, PACKET)
    assert service.find_photo(result(), photos[1].asset_id, **VIEWER) == (0, QUESTION)
    assert service.find_photo(result(teacher_feedback={}), photos[1].asset_id, **VIEWER) is None
    assert service.find_photo(result(), QUESTION, **VIEWER) is None


@pytest.mark.parametrize("updates,viewer_changes", [
    ({"status": "draft"}, {}),
    ({"is_hidden": True}, {}),
    ({"status": "retracted"}, {}),
    ({"status": "graded", "is_published": False}, {}),
    ({"student_id": "pupil-2"}, {}),
    ({"exams": {"id": "exam-1", "school_id": "school-2"}}, {}),
    ({"exams": {"id": "exam-2", "school_id": "school-1"}}, {}),
    ({}, {"viewer_id": None}),
    ({}, {"viewer_role": "guru"}),
    ({}, {"viewer_school_id": None}),
])
def test_denies_unpublished_mismatched_or_wrong_role(updates, viewer_changes):
    viewer = dict(VIEWER, **viewer_changes)
    assert service.available_photos(result(**updates), **viewer) == []
    known_token = service.available_photos(result(), **VIEWER)[0].asset_id
    assert service.find_photo(result(**updates), known_token, **viewer) is None


def test_reencodes_without_exif():
    fixture = BytesIO()
    image = Image.new("RGB", (18, 26), (1, 5, 9))
    exif = Image.Exif()
    exif[270] = "private location"
    exif[274] = 6
    image.save(fixture, format="JPEG", exif=exif)
    with Image.open(service.pupil_image(fixture.getvalue())) as pupil:
        assert pupil.size == (26, 18)
        assert not pupil.getexif()
        assert b"private location" not in pupil.info.get("exif", b"")


def test_invalid_photo_format_is_rejected():
    source = BytesIO()
    Image.new("RGB", (10, 10)).save(source, format="GIF")
    with pytest.raises(ValueError):
        service.pupil_image(source.getvalue())


def test_result_image_endpoint_checks_scope_and_prevents_cache(monkeypatch):
    from flask import Flask, g
    from app.routes import student

    app = Flask(__name__)
    app.testing = True
    row = result()
    viewer = dict(id="pupil-1", role="murid", school="school-1")
    # Test only the endpoint function beneath login_required; authentication is
    # covered by the project's existing suite.
    app.add_url_rule("/results/<submission_id>/photos/<asset_id>",
                     view_func=student.result_paper_photo.__wrapped__)

    @app.before_request
    def identify():
        g.user_id = viewer["id"]
        g.user_role = viewer["role"]
        g.user_school_id = viewer["school"]

    filters = {}
    opened = []

    class Query:
        def select(self, _):
            return self

        def eq(self, key, value):
            filters[key] = value
            return self

        def maybe_single(self):
            return self

        def execute(self):
            return SimpleNamespace(data=row)

    monkeypatch.setattr(student, "get_supabase", lambda: SimpleNamespace(table=lambda _: Query()))
    fixture = BytesIO()
    Image.new("RGB", (12, 10)).save(fixture, format="JPEG")

    def original(_db, exam_id, submission, index, photo):
        opened.append((exam_id, submission, index, photo))
        return fixture.getvalue(), "image/jpeg"

    monkeypatch.setattr(service.paper_answer_images, "original", original)
    token = service.available_photos(row, **VIEWER)[0].asset_id
    url = "/results/attempt-1/photos/" + token
    with app.test_client() as client:
        assert client.get(url).status_code == 404
        assert opened == []
        app.config["STUDENT_PAPER_PHOTOS_PREVIEW"] = True
        assert client.get(url).status_code == 404
        assert opened == []
        app.config["STUDENT_PAPER_PHOTOS_PREVIEW_SCHOOLS"] = {"school-1"}
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert response.mimetype == "image/jpeg"
        assert filters == {"id": "attempt-1", "student_id": "pupil-1"}
        assert opened == [("exam-1", "attempt-1", -1, {"path": PACKET})]
        viewer["id"] = "pupil-2"
        assert client.get(url).status_code == 404
        viewer["id"] = "pupil-1"
        viewer["school"] = "school-2"
        assert client.get(url).status_code == 404
        viewer["school"] = "school-1"
        assert client.get(url.replace("attempt-1", "attempt-2")).status_code == 404
        assert len(opened) == 1


def test_student_policy_notice_starts_at_teacher_publication():
    from pathlib import Path
    from jinja2 import Environment

    template = (Path(__file__).resolve().parents[2] /
                "app/templates/student/result_detail.html").read_text(encoding="utf-8")
    start = template.index("        {% if released and answer_photos")
    end = template.index("        <!-- PRINT: Summary table -->", start)
    section = Environment(autoescape=True).from_string(template[start:end])
    data = dict(
        submission={"id": "attempt-1"},
        answer_photos=[SimpleNamespace(asset_id="a" * 64, question_number=None, page_number=1)],
        url_for=lambda _route, **kwargs: "/photos/" + kwargs["asset_id"],
    )
    visible = section.render(released=True, is_hidden=False, **data)
    assert "guru memublikasikan hasil final" in visible
    assert "your teacher publishes the final result" in visible
    assert "hari ke-22" in visible and "belum aktif" in visible
    assert "tiga hari sebelumnya" in visible
    assert "pertama membuka" not in visible and "first open" not in visible
    assert "/photos/" not in section.render(released=False, is_hidden=False, **data)
    assert "/photos/" not in section.render(released=True, is_hidden=True, **data)
