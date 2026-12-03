"""One row per student per exam, whatever its status.

`submissions` carries ``submissions_student_exam_unique`` on
``(student_id, exam_id)``, and the constraint counts **every** status. Two writes
in ``student.py`` used to ask a narrower question — "is there a *draft* row?" —
and INSERT when the answer was no. A ``retracted`` row is neither a draft nor a
live attempt (``max_attempts`` excludes it on purpose, which is exactly why the
exam comes back into the exam list), so the INSERT collided and the student could
not submit at all: a 500 carrying the raw Postgres text of ``duplicate key value
violates unique constraint "submissions_student_exam_unique"``.

These functions ask the constraint's question instead: *is there a row for this
(student, exam)?* If there is, that row **is** the submission, and a re-sit after
an approved retraction is written into it. What that costs is recorded honestly
below: the voided attempt's answers are replaced, because there is no second row
to hold them. The record of the retraction itself survives — ``retract_request``
and ``retract_approve`` are audit-log entries keyed by submission id
(``app/services/audit_service.py``), not fields of this row.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.utils.logger import get_logger

logger = get_logger("submission_service")

# An attempt that stands. Never overwritten: a duplicate submit answers
# "already submitted" instead.
LIVE_STATUSES = ("submitted", "graded", "published")
# A sitting the server locked pending its pupil's own recovery code. It *stands*
# like a live attempt, and for a stronger reason: being outside `LIVE_STATUSES`
# alone is not enough, because `open_sitting` reopens any status that is neither
# live nor an open draft by rewriting it to `draft` with a fresh `started_at`.
# That would both bypass the lock and move the one input the deadline is derived
# from, restarting a timer the pupil has already partly spent.
LOCKED_STATUS = "locked_pending_resume"
#: Statuses `open_sitting` must return untouched, and `sitting_target` must never
#: write a finished attempt into.
STANDING_STATUSES = LIVE_STATUSES + (LOCKED_STATUS,)
# A row that may be reused: the sitting continues, or a voided attempt is reopened.
# The exam relation is embedded because the attempt summary is scoped to a school
# and this is the read that tells it which one.
ROW_COLUMNS = "id,status,started_at,exam_id,student_id,exams(school_id)"


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def sitting_rows(supabase, exam_id, student_id, *, include_answers=False):
    """Every row this student has for this exam — at most one, by the constraint."""
    return (
        supabase.table("submissions")
        .select(f"{ROW_COLUMNS},answers" if include_answers else ROW_COLUMNS)
        .eq("exam_id", exam_id)
        .eq("student_id", student_id)
        .execute()
        .data
        or []
    )


def sitting_target(rows):
    """The row a finished attempt is written into, or ``None`` if none may be.

    A draft first — the ordinary path — then any row whose status is not live, so
    a retracted attempt is reused rather than collided with. A live row yields
    ``None``: that attempt already stands and must not be overwritten, which is
    the caller's cue to answer "already submitted".
    """
    if not rows:
        return None
    for row in rows:
        if row.get("status") == "draft":
            return row
    for row in rows:
        if row.get("status") not in STANDING_STATUSES:
            return row
    return None


def open_sitting(supabase, exam_id, student_id, *, include_answers=False):
    """Return ``(row, opened)`` for the sitting this student has on this exam.

    ``opened`` is True when this call created the row or reopened a voided one.
    An open draft keeps the ``started_at`` it already carries — the timer has to
    survive a refresh, which is the whole reason the stamp is stored — and a row
    in a live status is returned untouched: whether the exam may be taken again is
    the route's judgement, not this function's.
    """
    rows = sitting_rows(supabase, exam_id, student_id, include_answers=include_answers)
    row = rows[0] if rows else None
    if row is None:
        created = (
            supabase.table("submissions")
            .insert({
                "exam_id": exam_id,
                "student_id": student_id,
                "answers": {},
                "score": 0,
                "max_score": 100,
                "status": "draft",
                "started_at": _stamp(),
            })
            .execute()
            .data
            or []
        )
        if created:
            _record_started(supabase, created[0].get("id"))
            return created[0], True
        # The API answered without a representation; the row exists either way.
        rows = sitting_rows(supabase, exam_id, student_id, include_answers=include_answers)
        if rows:
            _record_started(supabase, rows[0].get("id"))
        return (rows[0] if rows else {}), True
    if row.get("status") in STANDING_STATUSES:
        return row, False
    if row.get("status") == "draft" and row.get("started_at"):
        return row, False
    patch = {"status": "draft", "started_at": _stamp()}
    if row.get("status") == "retracted":
        # A fresh sitting. The voided answers are replaced because the constraint
        # leaves no second row to hold them (see the module docstring).
        patch["answers"] = {}
    supabase.table("submissions").update(patch).eq("id", row["id"]).execute()
    _record_started(supabase, row["id"])
    return {**row, **patch}, True


def _record_started(supabase, attempt_id):
    """One `attempt_started` event, lazily imported so the writer cannot cycle.

    `attempt_status` imports this module for its status vocabulary, so the import
    lives inside the function: the audit trail is worth a lazy import, not a
    circular one. Best-effort — a missing event must never cost a sitting.
    """
    try:
        from app.services import attempt_status
        attempt_status.record_event(supabase, attempt_id, "attempt_started")
    except Exception:  # noqa: BLE001
        logger.warning("could not record attempt_started for %s", attempt_id)


def _school_of(row):
    """The school id of a row read with ``exams(school_id)`` embedded."""
    exams = row.get("exams")
    if isinstance(exams, list):
        exams = exams[0] if exams else None
    if isinstance(exams, dict):
        return exams.get("school_id")
    return None


def _record_summary(supabase, row, exam_id, student_id, submission):
    """Measure the sitting now that it has ended — best-effort, by design.

    Losing a summary is a gap in a dashboard; losing the submission is a lost
    exam. So this never raises into the caller, and it is skipped entirely when
    the row was read without the exam relation: an unscoped summary would be a
    page that cannot say whose sitting it describes.
    """
    if not isinstance(row, dict) or "exams" not in row:
        return
    try:
        from app.services import attempt_summary
        attempt_summary.record_for_attempt(
            supabase,
            attempt_id=row.get("id"),
            exam_id=exam_id,
            student_id=student_id,
            school_id=_school_of(row),
            sitting_ms=attempt_summary.sitting_ms_for(row, submission),
        )
    except Exception:  # noqa: BLE001 — derived data must never cost a submission
        logger.exception(
            "Could not record the attempt summary for exam=%s user=%s", exam_id, student_id
        )


_NO_EXPECTED_REVISION = object()


def finish_sitting(supabase, exam_id, student_id, submission, rows=None, closing=False,
                   *, expected_revision=_NO_EXPECTED_REVISION):
    """Write a finished attempt into this (student, exam)'s row.

    Returns the id written to, or ``"already_submitted"`` when a live attempt owns
    the row and nothing was written. Pass ``rows`` when the caller has already read
    them: the ordinary path then costs no extra query.

    An insert is only ever attempted when no row exists, and a unique-violation
    there is not a failure — it means another tab (or the offline poll) created the
    row in between, so the write goes into that row instead. That is the whole
    point: the student pressed Send twice, and the answer is one recorded
    submission, not a 500.

    ``closing`` is the clock's own door, and only the deadline sweep and the lock
    screen use it. `sitting_target` refuses a `locked_pending_resume` row so a stray
    submit cannot overwrite the paper the lock is holding; but the *clock* still
    ends that sitting, and the pupil must not be held out of a paper that is over.
    Closing a locked row writes the closed result into it — the same one writer, the
    same mark scheme, no second PATCH-vs-POST decision.
    """
    rows = sitting_rows(supabase, exam_id, student_id) if rows is None else rows
    if closing and expected_revision is not _NO_EXPECTED_REVISION:
        row = next((item for item in rows if item.get("status") in ("draft", LOCKED_STATUS)), None)
        if row is None:
            return "already_submitted"
        query = (supabase.table("submissions").update(submission)
                 .eq("id", row["id"]).eq("status", row["status"]))
        if expected_revision is None:
            query = query.is_("answers->>_rev", "null")
        else:
            query = query.eq("answers->>_rev", str(expected_revision))
        if not query.execute().data:
            return None
        _record_summary(supabase, row, exam_id, student_id, submission)
        return row["id"]
    target = sitting_target(rows)
    if target is not None:
        supabase.table("submissions").update(submission).eq("id", target["id"]).execute()
        _record_summary(supabase, target, exam_id, student_id, submission)
        return target["id"]
    if rows:
        if closing:
            locked = [r for r in rows if r.get("status") == LOCKED_STATUS]
            if locked:
                supabase.table("submissions").update(submission).eq(
                    "id", locked[0]["id"]).execute()
                _record_summary(supabase, locked[0], exam_id, student_id, submission)
                return locked[0]["id"]
        # The only row this student has for this exam is a live attempt.
        return "already_submitted"
    try:
        created = supabase.table("submissions").insert(submission).execute().data or []
        if created:
            _record_summary(supabase, created[0], exam_id, student_id, submission)
            return created[0].get("id")
        return None
    except Exception as exc:  # noqa: BLE001 — re-raised unless it is the collision
        if "23505" not in str(exc) and "duplicate key" not in str(exc):
            raise
        target = sitting_target(sitting_rows(supabase, exam_id, student_id))
        if target is None:
            return "already_submitted"
        supabase.table("submissions").update(submission).eq("id", target["id"]).execute()
        _record_summary(supabase, target, exam_id, student_id, submission)
        return target["id"]
