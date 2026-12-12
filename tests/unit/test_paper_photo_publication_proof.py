from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from app.services.paper_photo_publication_proof import (
    PublicationRecord, scheduled_view, snapshot_for_pupil,
)


PUBLISHED = datetime(2026, 12, 5, 12, 43, tzinfo=timezone.utc)
VIEWER = dict(viewer_id="s", viewer_role="murid", viewer_school_id="school")
PATH = "paper-answers/exam/sub/-1/" + "0" * 32 + ".jpg"


def row():
    return {
        "id": "sub", "exam_id": "exam", "student_id": "s", "status": "published",
        "is_published": True, "final_score": 75, "graded_at": "old-and-irrelevant",
        "exams": {"id": "exam", "school_id": "school", "total_questions": 1,
                  "title": "Physics", "question_rubrics": {"0": {"text": "Compare speed"}}},
        "teacher_feedback": {
            "scores": {"0": 3}, "comments": {"0": "Check the unit"},
            "paper_images": {"-1": [{"path": PATH, "reviewed_transcript": "v = 3 m/s",
                                      "transcript": "unapproved OCR", "teacher_ink": "private ink"}]},
        },
    }


def publication_for(data):
    proof = snapshot_for_pupil(data, **VIEWER)
    return PublicationRecord(
        school_id="school", exam_id="exam", submission_id="sub", student_id="s",
        report_revision=proof.report_revision, photo_revision=proof.photo_revision,
        published_at=PUBLISHED, report_json=proof.report_json,
    )


@dataclass
class PlannerPublication:
    school_id: str
    exam_id: str
    submission_id: str
    student_id: str
    report_revision: str
    photo_revision: str
    published_at: datetime


@dataclass
class PlannerResult:
    exam_id: str
    submission_id: str
    expires_at: datetime
    show_reminder: bool
    deletion_due: bool


def example_planner(*, publication, now, **kwargs):
    """Stub for standalone #146 tests, replace with #144 planner after composing."""
    assert publication.published_at == PUBLISHED
    assert kwargs["photo_revision"] == publication.photo_revision
    assert kwargs["report_revision"] == publication.report_revision
    exp = publication.published_at + timedelta(days=21)
    return PlannerResult("exam", "sub", exp, exp - timedelta(days=3) <= now < exp, now >= exp)


def view(data, *, publication=None, now=PUBLISHED, planner=example_planner, **kwargs):
    options = dict(VIEWER, school_opt_in=True, durable_report_verified=True, review_on_hold=False)
    options.update(kwargs)
    return scheduled_view(data, publication=publication, now=now, planner=planner,
                          publication_type=PlannerPublication, **options)


def test_durable_minimum_uses_review_only_and_has_no_image_dependency():
    data = row()
    proof = snapshot_for_pupil(data, **VIEWER)
    text = json.loads(proof.report_json)
    assert text["published_score"] == 75
    assert text["reviewed_paper"][0]["text"] == "v = 3 m/s"
    assert "private ink" not in proof.report_json
    assert "unapproved OCR" not in proof.report_json and "paper-answers" not in proof.report_json
    data["teacher_feedback"]["paper_images"]["-1"][0].pop("reviewed_transcript")
    assert snapshot_for_pupil(data, **VIEWER) is None
    assert json.loads(proof.report_json)["comments"]["0"] == "Check the unit"


def test_corrupt_or_out_of_range_objects_cannot_be_ignored():
    for bad_group in ({"0": [{}]}, {"300": [{"path": PATH}]},
                      {"0": [{"path": PATH.replace("/sub/", "/wrong/")}]}, {"0": "not a list"}):
        data = row()
        data["teacher_feedback"]["paper_images"].update(bad_group)
        assert snapshot_for_pupil(data, **VIEWER) is None


@pytest.mark.parametrize("offset,reminder,available", [
    (timedelta(days=18, microseconds=-1), False, True),
    (timedelta(days=18), True, True),
    (timedelta(days=21, microseconds=-1), True, True),
    (timedelta(days=21), False, False),
    (timedelta(days=30), False, False),  # a late view does not restart the clock
])
def test_window_tracks_the_exact_publication_clock(offset, reminder, available):
    data = row()
    v = view(data, publication=publication_for(data), now=PUBLISHED + offset)
    assert v.deadline_at == PUBLISHED + timedelta(days=21)
    assert v.show_reminder == reminder and v.photos_available == available


def test_missing_scope_stale_revision_unverified_report_or_hold_never_schedule():
    data = row()
    p = publication_for(data)
    assert view(data) is None
    for override in ({"viewer_id": "other"}, {"viewer_school_id": "other"},
                     {"viewer_role": "guru"}, {"school_opt_in": False},
                     {"durable_report_verified": False}, {"review_on_hold": True}):
        assert view(data, publication=p, **override) is None
    for forged in (replace(p, school_id="other"), replace(p, exam_id="other"),
                   replace(p, submission_id="other"), replace(p, student_id="other"),
                   replace(p, report_json="{}"), replace(p, photo_revision="elsewhere")):
        assert view(data, publication=forged) is None
    data["teacher_feedback"]["paper_images"]["-1"][0]["path"] = PATH.replace("0" * 32, "1" * 32)
    assert view(data, publication=p) is None
    data = row()
    data["teacher_feedback"]["paper_images"]["-1"][0]["teacher_ink"] = "changed correction"
    assert view(data, publication=p) is None
    data = row()
    data["teacher_feedback"]["comments"]["0"] = "new conclusion"
    assert view(data, publication=p) is None
    data = row()
    data["status"] = "graded"
    data["is_published"] = False
    assert view(data, publication=p) is None
