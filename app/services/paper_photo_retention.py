"""Pure retention decisions. No storage calls, scheduling, or live deletion."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from app.services.paper_answer_images import PAPER_PACKET, valid_path


@dataclass(frozen=True)
class FinalReportPublication:
    """Server publication for the exact durable result and photo-set revisions."""

    school_id: str
    exam_id: str
    submission_id: str
    student_id: str
    report_revision: str
    photo_revision: str
    published_at: datetime


@dataclass(frozen=True)
class RetentionPlan:
    exam_id: str
    submission_id: str
    reminder_at: datetime
    expires_at: datetime
    show_reminder: bool
    zip_available: bool
    deletion_due: bool


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def plan(*, publication, school_id, exam_id, submission_id, student_id,
         report_revision, photo_revision, now, school_opt_in=False,
         durable_report_verified=False, review_on_hold=True):
    """Return no lifecycle plan unless the exact current result qualifies.

    A missing plan never authorizes deletion or a timed closure of the existing
    manual ZIP. The caller must obtain publication and policy state server-side.
    """
    if (not isinstance(publication, FinalReportPublication) or school_opt_in is not True
            or durable_report_verified is not True or review_on_hold is not False
            or not _aware(now) or not _aware(publication.published_at)):
        return None
    expected = (school_id, exam_id, submission_id, student_id, report_revision, photo_revision)
    if (not all(isinstance(item, str) and item for item in expected)
            or expected != (publication.school_id, publication.exam_id, publication.submission_id,
                            publication.student_id, publication.report_revision, publication.photo_revision)):
        return None
    now = now.astimezone(timezone.utc)
    published = publication.published_at.astimezone(timezone.utc)
    if published > now:
        return None
    expires = published + timedelta(days=21)
    reminder = expires - timedelta(days=3)
    return RetentionPlan(exam_id, submission_id, reminder, expires, reminder <= now < expires,
                         now < expires, now >= expires)


def scoped_originals(*, exam_id, submission_id, indexes, groups):
    """Validate all original paths before handing an exact list to a dry run.

    Refuse incomplete or malformed metadata rather than silently skipping a
    group. Never expand a directory or accept paths belonging to another pupil.
    """
    def identifier(value):
        return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value)

    if not identifier(exam_id) or not identifier(submission_id) or not isinstance(groups, dict):
        raise ValueError("Invalid paper photo metadata.")
    indexes = tuple(indexes)
    if any(type(index) is not int or index < 0 for index in indexes):
        raise ValueError("Invalid paper photo indexes.")
    allowed = {str(i): i for i in (PAPER_PACKET, *indexes)}
    paths = set()
    for key, photos in groups.items():
        if key not in allowed or not isinstance(photos, list):
            raise ValueError("Unknown paper photo group.")
        for photo in photos:
            path = photo.get("path") if isinstance(photo, dict) else None
            if not valid_path(exam_id, submission_id, allowed[key], path):
                raise ValueError("Unscoped paper photo.")
            paths.add(path)
    return tuple(sorted(paths))


def dry_run(*, lifecycle, exam_id, submission_id, indexes, groups):
    """List candidate originals only. Does not delete files or evict caches."""
    if not isinstance(lifecycle, RetentionPlan) or not lifecycle.deletion_due:
        return ()
    if (exam_id, submission_id) != (lifecycle.exam_id, lifecycle.submission_id):
        raise ValueError("Retention plan belongs to another submission.")
    return scoped_originals(exam_id=exam_id, submission_id=submission_id,
                            indexes=indexes, groups=groups)
