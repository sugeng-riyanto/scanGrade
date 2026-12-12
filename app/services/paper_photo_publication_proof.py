"""A deterministic publication-proof adapter; storage and routing are separate.

Only a trusted, atomic teacher-publish reader may construct a publication.
This module never writes a timestamp, changes access, or deletes a photo.
"""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import math

from app.services.essay_exchange import mapping
from app.services.paper_answer_images import MAX_IMAGES, MAX_TRANSCRIPT, records
from app.services.student_paper_photos import _scoped_photos


@dataclass(frozen=True)
class Snapshot:
    report_json: str
    report_revision: str
    photo_revision: str


@dataclass(frozen=True)
class PublicationRecord:
    """Record read from the trusted transaction that actually published."""

    school_id: str
    exam_id: str
    submission_id: str
    student_id: str
    report_revision: str
    photo_revision: str
    published_at: datetime
    report_json: str


@dataclass(frozen=True)
class ScheduledPhotoView:
    deadline_at: datetime
    show_reminder: bool
    photos_available: bool


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _digest(data):
    return sha256(data.encode("utf-8")).hexdigest()


def snapshot_for_pupil(submission, **viewer):
    """Build an independent minimum result snapshot, or reject the whole set.

    Caller needs a separate durable-report attestation before using this
    snapshot in scheduling. A reviewed text transcript alone cannot attest
    that a diagram, annotation or work requiring the original was preserved.
    """
    scoped = list(_scoped_photos(submission, **viewer))
    if not scoped:
        return None
    exam = submission.get("exam") or submission.get("exams")
    feedback = mapping(submission.get("teacher_feedback"))
    groups = mapping(feedback.get("paper_images"))
    if any(not isinstance(group, list) or len(group) > MAX_IMAGES for group in groups.values()):
        return None
    if sum(map(len, groups.values())) != len(scoped):
        # A malformed entry or out-of-range/cross-attempt path must not make a
        # partial snapshot look complete.
        return None
    paths = []
    reviewed = []
    for photo, index, path in scoped:
        entry = records(feedback, index)[photo.page_number - 1]
        transcript = entry.get("reviewed_transcript")
        if (not isinstance(transcript, str) or not transcript.strip()
                or len(transcript) > MAX_TRANSCRIPT):
            return None
        # An ink revision can invalidate the attestation that the correction
        # stands without the photo. Bind it by hash without exposing its data.
        try:
            ink_revision = _digest(_canonical(entry.get("teacher_ink") or []))
        except (ValueError, TypeError, OverflowError):
            return None
        paths.append((index, path, ink_revision))
        reviewed.append({"question_number": photo.question_number,
                         "page_number": photo.page_number, "text": transcript})
    if len({path for _, path, _ in paths}) != len(paths):
        return None
    final_score = submission.get("final_score")
    if (type(final_score) not in {int, float} or not math.isfinite(final_score)):
        return None
    try:
        report = _canonical({
            "v": 1,
            "school_id": str(exam["school_id"]),
            "exam_id": str(submission["exam_id"]),
            "submission_id": str(submission["id"]),
            "student_id": str(submission["student_id"]),
            "title": str(exam.get("title") or ""),
            "total_questions": int(exam.get("total_questions") or 0),
            "total_points": exam.get("total_points"),
            "question_rubrics": mapping(exam.get("question_rubrics")),
            "published_score": final_score,
            "scores": mapping(feedback.get("scores")),
            "comments": mapping(feedback.get("comments")),
            "reviewed_paper": reviewed,
        })
        photos = _canonical(paths)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    return Snapshot(report, _digest(report), _digest(photos))


def scheduled_view(submission, *, publication, now, planner, publication_type,
                   school_opt_in=False, durable_report_verified=False,
                   review_on_hold=True, **viewer):
    """Use #144's planner only after matching the recorded report and photos.

    A None response means no authoritative scheduled view; a caller must not
    invent a deadline or treat it as a successful authorized scheduled view.
    The caller must load trusted state (never accept it from HTTP parameters).
    """
    if (not isinstance(publication, PublicationRecord) or school_opt_in is not True
            or durable_report_verified is not True or review_on_hold is not False):
        return None
    current = snapshot_for_pupil(submission, **viewer)
    if not current or (publication.report_revision, publication.photo_revision, publication.report_json) != (
            current.report_revision, current.photo_revision, current.report_json):
        return None
    exam = submission.get("exam") or submission.get("exams")
    expected = {
        "school_id": str(exam["school_id"]), "exam_id": str(submission["exam_id"]),
        "submission_id": str(submission["id"]), "student_id": str(submission["student_id"]),
        "report_revision": current.report_revision, "photo_revision": current.photo_revision,
    }
    observed = {field: getattr(publication, field) for field in expected}
    if observed != expected:
        return None
    plan = planner(
        publication=publication_type(**observed, published_at=publication.published_at),
        **expected, now=now, school_opt_in=school_opt_in,
        durable_report_verified=durable_report_verified, review_on_hold=review_on_hold,
    )
    if plan is None or (plan.exam_id, plan.submission_id) != (
            expected["exam_id"], expected["submission_id"]):
        return None
    return ScheduledPhotoView(plan.expires_at, plan.show_reminder, not plan.deletion_due)
