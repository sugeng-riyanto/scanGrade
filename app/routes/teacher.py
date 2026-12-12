import json
import math
import io
import os
import re
import logging
import dataclasses
from uuid import uuid4

from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.datastructures import FileStorage
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from flask import Blueprint, jsonify, render_template, request, redirect, url_for, flash, g, send_file, current_app
from app.utils.auth import (teacher_or_admin_required, teacher_required, get_supabase,
                            login_required, role_required, subscription_write_required,
                            login_door_for, filing_school_for_request)
from app.utils.cache import cache_get, cache_set, cache_delete
from app.utils import failure
from app.utils.helpers import read_with_retry, row_or_none
from app.decorators.security import require_school_access
from app.decorators.subscription import require_subscription
from app.decorators.year_lock import open_year_required
from app.services.subscription_service import check_feature_limit, exam_quota
from app.utils.exam_access import (
    ACCESS_MANAGE, ACCESS_READ, can_manage_exam, can_read_exam, exam_class_ids,
    managed_exam, EXAM_OK, EXAM_MISSING, EXAM_UNVERIFIABLE, EXAM_DENIED_ELSEWHERE,
)
from app.services.export_service import export_to_xlsx, export_to_pdf
from app.services import result_order
from app.services.answer_sheet_generator import generate_answer_sheet
from app.services.question_types import (
    CHOICE_MODE_SINGLE, CHOICE_OPTIONS, KEY_MODE_LOST, KEY_MODE_NARROW, KEY_STALE,
    KIND_CHOICE, KIND_DRAG,
    KIND_ESSAY, KIND_MATCH, KIND_MATRIX, KIND_NUMERIC, MCQ, MCQ_MULTI, public_options,
    KIND_TRUE_FALSE,
    ambiguous_choice_keys, answer_letters,
    canonical_type, choice_mode, default_weights, describe_answer,
    essay_marker,
    grade_answer, has_answer, is_essay, is_objective, key_has_answer, key_mode_drift, key_state,
    normalise_key,
    objective_result, question_kind, scheme_in,
)
from app.services.essay_text import essay_answer_text
from app.services import exam_management, exam_scoring
from app.services import mark_scheme
from app.services import assignments as assignments_service
from app.services import exam_media
from app.services import exam_targets
from app.services import assessment_periods
from app.services import grading_annotations
from app.services import grading_assist
from app.services import exam_codes
from app.services import attempt_timeline
from app.services import invigilation
from app.services import invigilation_matrix
from app.services import session_review
from app.services import seb_door_log, seb_service
from app.services import teacher_assignments as ta_service
from app.services import grade_weighting
from app.services import subject_kkm as kkm_service
from app.services.anti_cheat_service import (
    events_for_exam, events_for_student, leaving_summary, recorded_violations,
)
from app.services.pdf_service import upload_pdf
from app.services import pdf_service
from app.services.audit_service import log_activity
from app.utils.req_cache import (invalidate_school, invalidate_teacher_assignments,
                                 school_classes, school_row, school_subjects,
                                 teacher_assignments_for, teacher_dashboard_key)
from app.utils import exam_window
from app.utils import denials
from app.services import (analysis_frameworks, analysis_report, analysis_scope,
                          exam_report, item_analysis)
from app.services.subject_service import (subject_usage, usage_confirmation_needed,
                                          usage_message)

logger = logging.getLogger(__name__)

teacher_bp = Blueprint("teacher", __name__)


# ── Who may act on an exam ───────────────────────────────────────────────────
#
# ``require_school_access`` proves a row belongs to the caller's school. That is
# NOT the same as being allowed to recalculate, unpublish or export it, and it
# says nothing about a submission id at all. Routes that take an id therefore go
# through the two helpers below, which apply one rule everywhere:
# the exam's owner, or the admin of its school.


def _wants_json():
    """True when the caller expects a JSON answer rather than a redirect.

    A browser asks for ``text/html`` and a real form submit arrives as
    ``application/x-www-form-urlencoded``; both are better served by a redirect
    with a flash message. A fetch/XHR sends ``*/*`` with no form body, and an
    API caller asks for ``application/json`` explicitly — those must get a 403
    they can read, because a 302 followed to an HTML page looks like success
    and hides the refusal.
    """
    accept = request.headers.get("Accept") or ""
    if request.is_json or "application/json" in accept:
        return True
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.form:
        return True
    return False


#: The sentences live in `app/utils/denials.py`, with the tone rule. One place,
#: because the tone drifts a sentence at a time and this is the file a refusal is
#: reported from.
NO_EXAM_ACCESS = denials.NO_EXAM_ACCESS
NO_SUBMISSION_ACCESS = denials.NO_SUBMISSION_ACCESS


def _off_calendar_message(period) -> str:
    """The sentence a teacher reads when their window escapes the running period.

    It names the period and its dates, because "outside the running period" is not
    actionable without them: the teacher either moves the window or asks the deputy
    to widen the calendar, and both need to see what the calendar currently says.
    """
    period = period or {}
    name = period.get("name") or ""
    start = period.get("start_date") or ""
    end = period.get("end_date") or ""
    window = f" ({name}: {start}\u2013{end})" if name or start or end else ""
    return ("Jendela ujian berada di luar periode penilaian yang berjalan"
            f"{window}. Sesuaikan tanggal ujian, atau minta wakil kepala sekolah "
            "menyesuaikan kalender penilaian.")
NO_SUCH_EXAM = denials.NO_SUCH_EXAM


def _exam_list_url():
    if g.get("user_role") == "admin_sekolah":
        return "/admin-sekolah/invigilation/exams"
    return "/teacher/exams"


def _deny(message, as_json, redirect_to="/teacher/exams"):
    if as_json:
        return jsonify({"error": message}), 403
    flash(message, "error")
    return redirect(redirect_to)


def _school_names(supabase, *school_ids):
    """The names of these schools, `""` for one that could not be read.

    Only ever called on a refusal that has to name where to move to, which is why a
    lookup that fails leaves the sentence shorter instead of turning a refusal into a 500
    — the same reason a count that fails is not a refusal in the quota reader.
    """
    wanted = [str(school_id).strip() for school_id in school_ids
              if str(school_id or "").strip()]
    names = {}
    if wanted:
        try:
            rows = (supabase.table("schools").select("id,name")
                    .in_("id", wanted).execute().data or [])
            names = {str(row.get("id")): row.get("name") or "" for row in rows}
        except Exception:
            current_app.logger.warning("school names for a refusal failed", exc_info=True)
    return [names.get(str(school_id or "").strip(), "") for school_id in school_ids]


def _guard_exam(supabase, exam_id, columns="id,teacher_id,school_id", as_json=True,
                redirect_to="/teacher/grading", access=ACCESS_MANAGE):
    """Return ``(exam, None)`` when the caller may act on it, else ``(None, response)``.

    ``columns`` is passed through, so a route can fetch everything it needs and let
    the guard pay for the lookup — no second query just to check permission.

    A failed lookup DENIES. A permission check that raises answers 500, which
    keeps the data safe but hides the cause and looks like a broken feature; the
    failure is logged and the caller is told access could not be confirmed.

    The lookup and the rule are `exam_access.managed_exam` — the *same* function
    the API guard uses — so a teacher route and a scan route cannot end up asking
    two slightly different questions about the same paper.

    ``access`` is which question is asked. The default is `ACCESS_MANAGE`, and a route
    that only *reports* on a paper — a print, an export, a preview, an analysis — passes
    `ACCESS_READ`, because a paper's own author may read it from any of their schools.
    A write attempted from another of the author's schools is refused with both schools
    named: `EXAM_DENIED_ELSEWHERE` is the one refusal that has a next step.
    """
    exam, verdict = managed_exam(
        supabase, exam_id, g.user_id, g.get("user_role"), g.get("user_school_id"),
        columns, access,
    )
    if verdict == EXAM_OK:
        return exam, None
    if verdict == EXAM_UNVERIFIABLE:
        return None, _deny(denials.CANNOT_VERIFY_EXAM, as_json, redirect_to)
    if verdict == EXAM_MISSING:
        if as_json:
            return None, (jsonify({"error": NO_SUCH_EXAM}), 404)
        flash(NO_SUCH_EXAM, "error")
        return None, redirect(redirect_to)
    if verdict == EXAM_DENIED_ELSEWHERE:
        # The paper is the caller's own; the session is standing in another of their
        # schools. Name both schools, because the way forward *is* the sentence.
        paper, acting = _school_names(supabase, exam.get("school_id"),
                                      g.get("user_school_id"))
        return None, _deny(denials.other_school_paper(paper, acting), as_json, redirect_to)
    return None, _deny(NO_EXAM_ACCESS, as_json, redirect_to)


def _publication_state(existing, action):
    """``{"status":…, "is_published":…}`` for an edit, given what the row held.

    The edit door used to rebuild these two fields from the *submitted action*:
    ``"is_published": action == "publish"``. The builder's ordinary Save button
    posts ``save_active``, so a teacher who reopened a published paper to fix a
    typo and pressed Save wrote ``is_published = False`` over it — the paper left
    every pupil's list, and the pupils still sitting it were refused on their next
    sync, because `exam_sitting_allowed` requires ``is_published``. The control a
    teacher reaches for most was the one that withdrew the exam.

    The rule every other toggle here follows: **a save preserves the paper's
    publication; only an explicit publish changes it.** A draft stays a draft (Save
    must not publish by accident), and ``action == "publish"`` — the button that
    says "Publish & Send to Classes" — publishes.
    """
    if action == "publish":
        return {"status": "active", "is_published": True}
    # A save preserves both fields exactly as the row held them: a published paper
    # stays published and active, a draft stays a draft. Save is the neutral verb;
    # publishing and the visibility toggle are the two doors that change this.
    return {
        "status": (existing or {}).get("status") or "draft",
        "is_published": bool((existing or {}).get("is_published")),
    }


def _exam_save_refused(autosave, message):
    """Answer a builder save that was refused part-way through.

    A browser post has always gotten the flash and the redirect it can read. An
    autosave must never navigate: it answers JSON so the sentence lands beside
    the field the teacher is editing instead of replacing the page with an exam
    list they did not ask for.
    """
    if autosave or _wants_json():
        return jsonify({"ok": False, "error": message}), 400
    flash(message, "error")
    return redirect(request.referrer or "/teacher/exams")


def _exam_publish_refusal(title, subject_id, class_ids, count, question_types, answer_key):
    """Validate the builder's publish action before writing the exam or targets."""
    missing = []
    if not (title or "").strip():
        missing.append(("Isi judul ujian / Enter an exam title", "title"))
    if not subject_id:
        missing.append(("Pilih mata pelajaran / Select a subject", "subject_id"))
    if not class_ids:
        missing.append(("Pilih kelas tujuan / Select a destination class", "class_ids"))
    if count < 1:
        missing.append(("Tambahkan minimal satu soal / Add at least one question", ""))
    else:
        unkeyed = []
        for i in range(count):
            index = str(i)
            question_type = question_types.get(index, MCQ)
            if is_objective(question_type) and not key_has_answer(question_type, answer_key.get(index)):
                unkeyed.append(str(i + 1))
        if unkeyed:
            numbers = ", ".join(unkeyed)
            missing.append((f"Lengkapi kunci jawaban / Complete the answer key ({numbers})", ""))
    if not missing:
        return None
    message = " · ".join(text for text, _ in missing)
    if _wants_json():
        return jsonify({"ok": False, "error": message, "field": missing[0][1]}), 400
    return _exam_save_refused(False, message)


def _owned_draft(supabase, draft_id, school_id, user_id):
    """The caller's own un-published draft with this id, or ``None``.

    Autosave is a create-then-update loop: the first save mints the row, every
    later one writes it, and the id travels in the page. That id is untrusted
    input, so a row that is not this school's, not this teacher's, or already
    published is not a draft to keep writing. ``None`` makes the caller mint a
    fresh row rather than write somebody else's paper.
    """
    if not draft_id:
        return None
    try:
        rows = (supabase.table("exams")
                .select("id,teacher_id,school_id,status,is_published")
                .eq("id", draft_id).limit(1).execute().data or [])
    except Exception:
        current_app.logger.warning("draft lookup failed for %s", draft_id, exc_info=True)
        return None
    row = rows[0] if rows else None
    if not row:
        return None
    if str(row.get("school_id") or "") != str(school_id or ""):
        return None
    if str(row.get("teacher_id") or "") != str(user_id or ""):
        return None
    if row.get("is_published") or (row.get("status") or "draft") != "draft":
        return None
    return row


_TARGET_SAVE_FAILED = "Pilihan peserta belum tersimpan. Muat ulang daftar dan coba lagi."


def _sync_exam_targets(supabase, exam_id, class_ids, form, *, year_id=None):
    """Save explicit participant choices and acknowledge only a confirmed write."""
    if not form.get("target_present"):
        return {}
    if form.get("target_roster_students") is not None and class_ids and not form.get("target_loaded"):
        return {"error": "Daftar peserta belum dimuat. Muat ulang sebelum menyimpan."}
    try:
        sid = g.get("user_school_id")
        return exam_targets.sync_from_form(
            supabase, exam_id, sid, class_ids, form, set_by=g.user_id, year_id=year_id)
    except ValueError as exc:
        if str(exc) == "roster_changed":
            return {"error": "Daftar kelas berubah. Muat ulang sebelum menyimpan peserta."}
        if str(exc) == "no_participants":
            return {"error": "Pilih minimal satu peserta sebelum memublikasikan."}
        current_app.logger.warning("could not parse exam targets for %s", exam_id, exc_info=True)
        return {"error": _TARGET_SAVE_FAILED}
    except Exception:
        current_app.logger.warning("could not sync exam targets for %s", exam_id, exc_info=True)
        return {"error": _TARGET_SAVE_FAILED}


def _preserve_published_classes(old_classes, data, form, *, autosave):
    """Only an explicit save may change the class audience of a published exam."""
    if autosave or ("class_ids" not in form and not form.get("target_present")):
        data["class_ids"] = old_classes
    return set(old_classes) != set(map(str, data["class_ids"]))


def _sync_before_class_change(db, exam_id, class_ids, form, *, year_id):
    """Confirm the participant selection before publishing a new class audience."""
    if (not form.get("target_present") or not form.get("target_loaded")
            or form.get("target_roster_students") is None):
        return {"error": "Muat daftar peserta sebelum menyimpan perubahan kelas."}
    # This exam is already public. Validate a nonempty selection just as on publish.
    validated = form.copy()
    validated["action"] = "publish"
    result = _sync_exam_targets(db, exam_id, class_ids, validated, year_id=year_id)
    if result.get("skipped"):
        return {"error": _TARGET_SAVE_FAILED}
    return result


def _target_save_refused(exam_id, message):
    if _wants_json():
        return jsonify(ok=False, exam_id=exam_id, error=message), 409
    flash(message, "error")
    return redirect(url_for("teacher.exam_detail", exam_id=exam_id) + "#exam-participants")


def _activate_after_participants(db, exam_id, school_id, publication):
    try:
        result = (db.table("exams").update(publication).eq("id", exam_id)
                  .eq("school_id", school_id).eq("status", "draft").execute())
        return bool(result.data)
    except Exception:
        current_app.logger.exception("could not publish exam after participant save")
        return False


def _question_media_from_form(i):
    """The media question ``i`` carries, as the builder posts it.

    Two shapes meet here. A pasted link is ``audio_<i>``/``youtube_<i>``, as it has
    always been. An uploaded file is ``media_file_<i>`` — a storage path this app
    minted when the teacher dropped the file on the builder — and it is accepted
    only when it sits under **this paper's** prefix. That check is the whole reason
    the path is read from the form at all: without it a hand-written post could
    point a question at an object belonging to another school, and every pupil
    sitting that paper would then be handed a token for it.

    The paper is the route's own, read from Flask's routing rather than from a form
    field — a caller who could choose the prefix could choose whose object a
    question points at. The create route (``/exams/new``) has no such argument and
    so cannot attach an uploaded file at all: the builder turns its upload control
    on once the paper has been saved, which is the only point at which a prefix
    exists to check.

    Both save paths — the create in ``exam_form`` and the update in ``exam_detail``
    — call this unchanged, so the two cannot come to disagree about what a question's
    media is.
    """
    media = {}
    exam_id = (request.view_args or {}).get("exam_id")
    hosted = (request.form.get(f"media_file_{i}") or "").strip()
    if hosted and exam_id and hosted.startswith(f"{exam_id}/"):
        media["file"] = hosted
        kind = (request.form.get(f"media_kind_{i}") or "audio").strip().lower()
        media["kind"] = kind if kind in exam_media.KINDS else "audio"
        name = (request.form.get(f"media_name_{i}") or "").strip()
        if name:
            media["name"] = name[:120]
    audio_url = (request.form.get(f"audio_{i}") or "").strip()
    youtube_url = (request.form.get(f"youtube_{i}") or "").strip()
    if audio_url:
        media["audio"] = audio_url
    if youtube_url:
        media["youtube"] = youtube_url
    # How many times this question's media may be played, total. Stored beside the
    # media so it cannot drift onto another question. The clamp lives in the
    # service (`media_plays.limit_for`), so a hand-posted number cannot raise the
    # allowance above the menu, and an absent field reads as the default of one.
    if media:
        from app.services import media_plays
        media["plays"] = media_plays.limit_for(
            {"plays": request.form.get(f"media_plays_{i}")})
    return media


def _relocate_question_media(supabase, from_exam_id, to_exam_id, question_audio):
    """Move a duplicated paper's uploaded media under the copy's own prefix.

    Duplicating a paper copies ``question_audio`` verbatim, so the copy starts out
    pointing at the original's storage paths. Playback would still work — a token
    names a path, not a layout — but the *next save* of the copy refuses those
    paths (a question may only point at its own paper's prefix, see
    ``_question_media_from_form``), and the copy would lose its audio with no
    message anywhere. So the objects are copied across while duplicating, and a
    file that cannot be copied is dropped — a question showing nothing is a state
    the builder can explain, while a question pointing at a half-copied path is
    not.
    """
    if not isinstance(question_audio, dict) or not question_audio:
        return question_audio
    prefix = f"{from_exam_id}/"
    relocated = {}
    for key, entry in question_audio.items():
        if not isinstance(entry, dict):
            relocated[key] = entry
            continue
        copied = dict(entry)
        audio_path = exam_media.private_audio_path(entry.get("audio"), from_exam_id)
        copy_failed = False
        for field, source in (("file", entry.get("file")), ("audio", audio_path)):
            if not isinstance(source, str) or not source.startswith(prefix):
                continue
            target = f"{to_exam_id}/{source[len(prefix):]}"
            try:
                exam_media.ensure_bucket(supabase)
                supabase.storage.from_(exam_media.MEDIA_BUCKET).copy(source, target)
            except Exception as exc:
                current_app.logger.warning("could not copy question media %s -> %s: %s",
                                           source, target, exc)
                copy_failed = True
                copied.pop(field, None)
                continue
            copied[field] = target if field == "file" else exam_media.PRIVATE_AUDIO_PREFIX + target
        if not copy_failed or any(copied.get(field) for field in ("file", "audio", "youtube")):
            relocated[key] = copied
    return relocated


#: What `_guard_submission` reads by default — the row identity and the owning exam.
GUARDED_SUBMISSION_COLUMNS = "id,exam_id,student_id,exams(id,teacher_id,school_id)"


def _guard_submission(supabase, submission_id, as_json=True,
                      redirect_to="/teacher/results",
                      columns=GUARDED_SUBMISSION_COLUMNS):
    """Same, for a submission id — resolves the owning exam first.

    ``columns`` is passed through the way `_guard_exam`'s is: a route that needs
    more of the row asks for it here rather than paying a second read of the same
    row. The columns the guard itself needs are the caller's responsibility to
    keep — passing a set without `exams(...)` denies everyone, which is the safe
    direction to get this wrong in but a silent one. The queue's answer endpoint
    is the caller that does this: it needs `answers`, and reading the row twice to
    learn what the guard had already fetched is one avoidable round-trip on a
    request a teacher waits for.
    """
    try:
        sub = row_or_none(
            supabase.table("submissions")
            .select(columns)
            .eq("id", submission_id).maybe_single().execute()
        )
    except Exception:
        logger.exception("Access check failed for submission %s", submission_id)
        return None, _deny("Tidak dapat memverifikasi akses ke submission ini", as_json, redirect_to)
    if not sub:
        if as_json:
            return None, (jsonify({"error": "Submission tidak ditemukan"}), 404)
        flash("Submission tidak ditemukan", "error")
        return None, redirect(redirect_to)
    exam = sub.get("exams") or {}
    if not can_manage_exam(g.user_id, g.get("user_role"), g.get("user_school_id"), exam):
        logger.warning("Denied submission access: submission=%s user=%s", submission_id, g.user_id)
        return None, _deny(NO_SUBMISSION_ACCESS, as_json, redirect_to)
    sub["_exam"] = exam
    return sub, None


def _extract_mcq_answer(student_ans):
    """The letter inside the offline `{"answer": …}` wrapper, or the bare value."""
    if isinstance(student_ans, dict):
        return student_ans.get("answer", "")
    return student_ans or ""


def _is_mcq_correct(student_ans, key_val):
    """Kept as a name for callers that only ever mean a choice question.

    The rule itself is `question_types.grade_answer`, because the same comparison
    written out here was written out in six other places — and every one of them
    classified a true/false question as an essay.
    """
    return grade_answer(MCQ, key_val, student_ans)


def _apply_mark_scheme(question_types, total_questions, question_weights):
    """The scheme's own points, computed on the server.

    The builder keeps a JavaScript copy of the mark-scheme arithmetic so the running
    total moves while a teacher types. That copy is only a *preview*: if it could
    write marks, a stale cached page — or a form edited in devtools — would decide
    what a paper is worth, and the browser and the stored scores would drift apart
    with nothing to show for it. The authority is `app/services/mark_scheme.py`, and
    this is the one place the two exam-saving routes consult it.

    A paper *without* a scheme is returned untouched. That is not politeness: a
    result here is recomputed from the stored answers whenever marks are published
    or recalculated, so applying a rule to an old exam would move marks already in
    students' hands.
    """
    scheme = scheme_in(question_weights)
    if not scheme:
        return question_weights
    return mark_scheme.weights_for(
        question_types,
        total_questions,
        by_type=scheme.get("by_type"),
        partial=bool(scheme.get("partial")),
        existing=question_weights,
    )


JSON_COLUMNS = ("answer_key", "question_types", "question_weights", "question_pages",
               "question_cognitive", "question_audio", "question_canvas", "question_stimuli")


def _json_fields(row):
    """A row's JSON columns as objects. PostgREST returns `jsonb` parsed and a
    text column as a string, and which one arrives depends on the column's type in
    a given project — so every reader of an exam row has to do this, and doing it
    in four places is how one of them ends up with a `str` in its hands."""
    for field in JSON_COLUMNS:
        value = row.get(field)
        if isinstance(value, str):
            try:
                row[field] = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                row[field] = {}
    return row


def _recalculate_scores(exam_id):
    """Rewrite every marked submission's score from the exam's current key.

    The arithmetic is `app/services/exam_scoring` now — the same function the
    answer-key page asks what a save *would* do. A preview and a writer that each
    computed the mark themselves is how the number a teacher agreed to stops being
    the number a pupil gets. What is left here is the I/O: load the paper, load the
    marked papers, write each one back.
    """
    supabase = get_supabase()
    loaded = exam_scoring.load_parts(supabase, exam_id)
    if not loaded:
        return
    _exam, parts = loaded
    subs = exam_scoring.load_marked(supabase, exam_id)
    if not subs:
        return
    # Build update list — all scoring in Python, then parallel DB writes
    updates = []
    for sub in subs:
        final, score = exam_scoring.rescore(sub, parts=parts)
        updates.append((sub["id"], sub.get("student_id"), score, final))
    # Parallel DB updates — 300 subs / 20 threads ≈ 3s instead of 60s serial
    def _update_one(item):
        sub_id, student_id, sc, fs = item
        try:
            supabase.table("submissions").update({"score": sc, "final_score": fs}).eq("id", sub_id).execute()
            if student_id:
                cache_delete(f"dash:v5:{student_id}")
            return True
        except Exception as exc:
            logger.warning("_recalculate_scores: failed sub %s: %s", sub_id, exc)
            return False
    max_workers = min(len(updates), 20)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return sum(not ok for ok in pool.map(_update_one, updates))


#: How a question's type reads in a spreadsheet export. A kind, not a type, so
#: the three new objective types do not each need a row here.
_QUESTION_KIND_LABELS = {
    KIND_CHOICE: "MCQ",
    KIND_TRUE_FALSE: "True/False",
    KIND_MATCH: "Matching",
    KIND_DRAG: "Drag & drop",
    KIND_ESSAY: "Essay",
}


def _as_dict(value) -> dict:
    """A jsonb column can come back as a JSON *string*.

    `exams.answer_key` is written with `json.dumps(...)`, so the column holds a
    JSON string inside jsonb and PostgREST returns it as one. Every reader in this
    file guards for that separately; this names it once.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    """The list-valued counterpart of :func:`_as_dict` (`pdf_page_urls`)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return []
    return value if isinstance(value, list) else []


def _drawn_pages(ans) -> int:
    """How many pages of one answer carry a drawing or a written note.

    The queue asks "did this pupil answer with the pen", and the two ways that
    comes back are `canvas` (the ink) and `textBoxes` (a note typed onto the
    sheet). A page that carries an empty string for one and nothing for the other
    is a page the pupil opened, not a page they answered on — the exam page writes
    a `pages` entry for a visited page too, so counting keys would mark every
    question drawn.
    """
    if not isinstance(ans, dict):
        return 0
    pages = ans.get("pages") or {}
    if not isinstance(pages, dict):
        return 0
    drawn = 0
    for pd in pages.values():
        if not isinstance(pd, dict):
            continue
        if pd.get("canvas"):
            drawn += 1
        elif any(isinstance(b, dict) and str(b.get("text") or "").strip()
                 for b in (pd.get("textBoxes") or [])):
            drawn += 1
    return drawn


def _normalise_exam_json(exam_data: dict) -> dict:
    """Parse the jsonb columns the exam builder reads before it sees them.

    `question_pages` is written with `json.dumps`, so it arrives as a JSON
    *string*; the builder does `question_pages[i]` for each question, and
    indexing a string by `'0'`..`'9'` returns a **character**. The exam-edit form
    therefore showed `{`, `"`, `0`, `"` … in the page fields — five pages of
    nonsense that the teacher could not even recognise as wrong, and that saving
    wrote back over the real mapping. A page range that has turned into `"{"`
    parses to no pages at all, which silently stops the student's paper from
    turning.
    """
    for field in ("question_types", "answer_key", "question_weights", "question_pages",
                  "question_audio", "question_canvas", "question_texts",
                  "question_cognitive"):
        if isinstance(exam_data.get(field), str):
            exam_data[field] = _as_dict(exam_data.get(field))
    if isinstance(exam_data.get("pdf_page_urls"), str):
        exam_data["pdf_page_urls"] = _as_list(exam_data.get("pdf_page_urls"))
    return exam_data


def _cognitive_levels() -> dict:
    """The cognitive labels the builder posted, kept to the vocabulary.

    A key the vocabulary does not know is dropped rather than stored. The column
    is read by a report that groups questions into LOTS/MOTS/HOTS bands, and an
    unrecognised level would be counted in none of them while still looking
    labelled — a silent hole in a measurement. A question nobody labelled is
    simply absent from the mapping, which is the honest shape: "not labelled
    yet" is a fact `item_analysis` states out loud, and the alternative (guessing
    the level from the question's type) would invent the very thing the
    framework is asked to measure.

    Read from `request.form` rather than taken as an argument so the two routes
    that save an exam cannot parse it two different ways.
    """
    raw = request.form.get("question_cognitive", "")
    try:
        posted = json.loads(raw) if raw else {}
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(posted, dict):
        return {}
    out = {}
    for key, value in posted.items():
        found = analysis_frameworks.level(value if isinstance(value, str) else None)
        if found is not None:
            out[str(key)] = found.key
    return out


def _answer_key_gap(exam: dict) -> dict | None:
    """How short this exam's key falls, or None when there is nothing to say.

    Returns the objective question count, how many of them the key answers, how
    many it does not, and the highest score a student can still reach. The numbers
    come from `question_types.objective_result` — the same function that marks the
    paper — so a card built from this cannot disagree with the mark a pupil is
    given, which is the whole point of measuring it here instead of re-deriving it.

    Both the empty key and the *partly filled* one are reported, and they used to be
    treated differently on purpose: the card's sentence was "scores will be 0", and a
    partial key did not do that — it did something worse. It paid a student 100 out
    of a paper that was two-tenths marked, because the scoring routes divided by the
    number of answers the key happened to contain. That denominator is gone (see
    `objective_result`), so the two situations are now the same defect with different
    numbers, and both get a card that states its own number.
    """
    qtypes = _as_dict(exam.get("question_types"))
    key = _as_dict(exam.get("answer_key"))
    # Index the scorer over the questions this exam actually has: its own count, or
    # one past the highest index its type map names — a type map longer than
    # `total_questions` would otherwise be silently uncounted, and a key that covers
    # those questions would look short.
    named = [int(i) for i in qtypes if str(i).lstrip("-").isdigit() and int(i) >= 0]
    span = max([int(exam.get("total_questions") or 0)] + [i + 1 for i in named])
    result = objective_result(qtypes, key, {}, span, exam.get("question_scoring"))
    if not result.out_of or not result.unkeyed:
        return None
    return {"objective": result.out_of, "keyed": result.keyed,
            "unkeyed": len(result.unkeyed), "ceiling": result.ceiling}


def _needs_answer_key(exam: dict) -> bool:
    """Is the "scores will be 0" card actually true of this exam?

    It is true when the exam has objective questions and the key answers **none**
    of them: an unkeyed objective question is scored wrong by `objective_result`, so
    every student scores 0 on that half however well they answered — which is
    exactly what the card claims.

    It used to be `if not exam.get("answer_key")`, read off a row that never
    carried the column. Commit fb9aef2 trimmed this route's `select("*")` to an
    explicit column list and left `answer_key` out, so every exam with an MCQ
    question was reported as missing its key — permanently, and nothing a teacher
    did could clear it.

    A *partly* filled key is not this card's case: it does not produce 0, it
    produces a lower ceiling, and it has its own card (`_partial_answer_key`) that
    puts that ceiling in a number. Two situations, two sentences, neither of them a
    lie — which is what the previous split got wrong when the partial case was
    silently fine.
    """
    gap = _answer_key_gap(exam)
    return bool(gap) and gap["keyed"] == 0


def _partial_answer_key(exam: dict) -> bool:
    """Does this exam have objective questions the key does not answer — but some it does?"""
    gap = _answer_key_gap(exam)
    return bool(gap) and gap["keyed"] > 0


def _has_ambiguous_key(exam: dict) -> bool:
    """Does this exam hold a single-answer question whose key names several letters?

    The old-data state: legal before this app had the multiple-answer exception, and
    the grader read such a key as *any of these* — so the question silently asked for
    one of several. `question_types.ambiguous_choice_keys` is the same selection the
    review panel lists, so a paper cannot be flagged on one page and invisible on the
    other.
    """
    return bool(_ambiguous_questions(_json_fields(dict(exam))))


def _needs_class_assignment(exam: dict) -> bool:
    """Is this exam invisible to every pupil because no class was picked?

    An exam is offered to the classes the teacher assigned it to and to nobody
    else (`exam_access.class_assignment_allows`), so an active, visible exam with
    no classes reaches no one — the teacher sees it in their own list and the
    pupils see nothing, with nothing anywhere saying why.

    The test is deliberately narrow: only an exam the teacher has *published and
    activated* is a surprise, because that is the state in which they expect a
    class to be answering it. A draft nobody can reach is not news.

    Same lesson as `_needs_answer_key` above: `class_ids` has to be in this
    route's column list, or this card is permanent and nothing the teacher does
    can clear it.
    """
    return bool(exam.get("is_published")) and exam.get("status") == "active" \
        and not exam_class_ids(exam)


def _invalidate_teacher_dashboard(owner_id=None) -> None:
    """Refresh the writer and the exam owner's dashboard in the acting school."""
    school_id = g.get("user_school_id")
    for user_id in dict.fromkeys((g.user_id, owner_id or g.user_id)):
        try:
            cache_delete(teacher_dashboard_key(user_id, school_id))
        except Exception:
            pass


@teacher_bp.route("/dashboard")
@teacher_or_admin_required
def dashboard():
    supabase = get_supabase()
    # Try cache first (20s TTL). Keyed by the school as well as the teacher: the
    # classes, subjects, assignments and duties below are read for the *active*
    # NPSN, so a per-teacher key served the previous school's page after a switch.
    cache_key = teacher_dashboard_key(g.user_id, g.get("user_school_id"))
    cached = cache_get(cache_key)
    if cached:
        return render_template("teacher/dashboard.html", **cached)

    # `answer_key` is here because the "no answer key" card below reads it:
    # leaving a column out of the list while the code below still reads it made
    # that warning permanent. See _needs_answer_key().
    # `class_ids` is here for the same reason `answer_key` is: the "no class"
    # card below reads it, and a column missing from this list would make that
    # warning permanent. See _needs_class_assignment().
    # Retried, unlike the rest of this page: Supabase drops keep-alive
    # connections and this read threw `RemoteProtocolError: Server disconnected`
    # straight out of the view — measured on the running server, the dashboard
    # answered its error page on 2 of 5 loads while nothing was wrong. A retry is
    # what `read_with_retry` exists for, and this is the page a teacher opens
    # first.
    school_id = g.get("user_school_id")

    school_filter = ("eq", school_id) if school_id else ("is", "null")
    res = read_with_retry(lambda: supabase.table("exams").select("id,title,subject,question_types,answer_key,total_questions,status,is_published,created_at,start_at,question_canvas,question_audio,class_ids,school_id,require_seb,seb_config_key").eq("teacher_id", g.user_id)
                          .filter("school_id", *school_filter)
                          .order("created_at", desc=True).execute())
    exams = res.data or []

    exam_ids = [e["id"] for e in exams]
    total_students = 0
    all_scores = []
    pending_grading = 0
    upcoming_exams = []
    grading_progress = {}
    exams_no_key = []
    exams_partial_key = []
    #: The lowest ceiling among the partly keyed exams: the honest single number for
    #: a card that has to fit in one sentence. Reporting the best of them would
    #: understate what the situation costs the weakest paper.
    partial_key_ceiling = 0
    # Both warnings are computed inside `if exam_ids`, so they need a default for
    # the teacher who has no exams yet — the template reads them unconditionally.
    exams_unassigned = []
    # Read unconditionally by the template, like the two warnings above — computed
    # inside `if exam_ids`, so the teacher with no exams yet needs a default.
    exams_ambiguous_key = []
    # Assigned inside `if exam_ids` below, but the class-analytics section always
    # reads it — a teacher with zero exams got UnboundLocalError (500) otherwise.
    subs = []

    if exam_ids:
        subs = read_with_retry(lambda: supabase.table("submissions").select("student_id,score,final_score,status,exam_id").in_("exam_id", exam_ids).execute()).data or []
        unique_students = set(s["student_id"] for s in subs)
        total_students = len(unique_students)
        all_scores = [float(s.get("final_score") or s.get("score") or 0) for s in subs if s.get("final_score") or s.get("score")]

        # Count submissions that need manual grading (submitted/draft but exam has essay questions)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for e in exams:
            eid = e["id"]
            exam_subs = [s for s in subs if s.get("exam_id") == eid]
            graded = sum(1 for s in exam_subs if s.get("status") in ("graded", "published"))
            total = len(exam_subs)
            if total > 0:
                grading_progress[eid] = {"graded": graded, "total": total}

            # Check if exam has essay questions that need grading
            qt = e.get("question_types")
            if isinstance(qt, str):
                try: qt = json.loads(qt)
                except: qt = {}
            # Pending grading is about *teacher-marked* questions, so ask which
            # questions a teacher has to mark rather than which ones are not MCQ.
            has_essay = any(is_essay(v) for v in (qt.values() if isinstance(qt, dict) else [])) if qt else False
            if has_essay:
                ungraded = [s for s in exam_subs if s.get("status") in ("submitted", "draft")]
                pending_grading += len(ungraded)

            # Upcoming exams (start in future but within 7 days)
            start_at = e.get("start_at")
            if start_at:
                try:
                    if isinstance(start_at, str):
                        start_dt = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
                    else:
                        start_dt = start_at
                    days_until = (start_dt - now).days
                    if 0 <= days_until <= 7 and e.get("status") == "active":
                        upcoming_exams.append(e)
                except:
                    pass

        # Exams the warning on the card is true about: MCQ questions, no answer
        # set to score them with, so the students' MCQ score is 0.
        exams_no_key = [e for e in exams if _needs_answer_key(e)]
        # Exams whose key answers *some* objective questions but not all. They do not
        # score 0, so they are not the card above; they score a ceiling, and the card
        # for them says what it is.
        exams_partial_key = [e for e in exams if _partial_answer_key(e)]
        ceiling = min((_answer_key_gap(e)["ceiling"] for e in exams_partial_key),
                      default=0)
        # A whole number when it is one, so a full paper's 100 does not print as
        # "100.0" beside a partial one's "42.5".
        partial_key_ceiling = int(ceiling) if float(ceiling).is_integer() else ceiling
        # Live exams that reach nobody: no class ticked, so no pupil can see them.
        exams_unassigned = [e for e in exams if _needs_class_assignment(e)]
        # Papers carrying the old two-letter key on a one-answer question. It is not
        # a mark that is wrong — it is a mark that could be read two ways, and only
        # the owner can say which one was meant.
        exams_ambiguous_key = [e for e in exams if _has_ambiguous_key(e)]

    # ── Class Analytics ──
    # Per-exam performance breakdown (sorted by avg — hardest first)
    exam_stats = []
    for e in exams:
        eid = e["id"]
        exam_subs = [s for s in subs if s.get("exam_id") == eid]
        scores = [float(s.get("final_score") or s.get("score") or 0) for s in exam_subs if s.get("final_score") or s.get("score")]
        if scores:
            exam_stats.append({
                "title": e.get("title", "-")[:25],
                "avg": round(sum(scores) / len(scores), 1),
                "min": min(scores),
                "max": max(scores),
                "count": len(scores),
            })
    exam_stats.sort(key=lambda x: x["avg"])

    # Student improvement tracking (first vs latest score)
    student_improvement = []
    student_scores_map = {}
    for s in sorted(subs, key=lambda x: x.get("submitted_at", "")):
        sid = s.get("student_id")
        sc = s.get("final_score") if s.get("final_score") is not None else s.get("score")
        if sid and sc:
            if sid not in student_scores_map:
                student_scores_map[sid] = {"first": float(sc), "latest": float(sc)}
            else:
                student_scores_map[sid]["latest"] = float(sc)
    for sid, sc in student_scores_map.items():
        diff = sc["latest"] - sc["first"]
        student_improvement.append({"student_id": sid, "first": sc["first"], "latest": sc["latest"], "diff": round(diff, 1)})
    student_improvement.sort(key=lambda x: x["diff"], reverse=True)

    # `teachers.id` *is* `profiles.id`, so the session's own id is the teacher's id —
    # no lookup, and no page can ask for someone else's duties.
    board = (invigilation.teacher_board(get_supabase(), school_id, g.user_id)
             if school_id else {"tasks": [], "exam_ids": set(), "pending_requests": []})

    # Assignments, classes and subjects are the same on every dashboard load and
    # the last two are identical for every teacher in the school, so they come
    # from the shared cache. A teacher who assigns a class invalidates their own
    # list at the write, so this is not a delay they can observe.
    classes = school_classes(school_id)
    subjects = school_subjects(school_id)
    assignments = teacher_assignments_for(g.user_id, school_id)

    user_name = g.user_name or g.user_email or ""
    avg_score = round(sum(all_scores) / len(all_scores), 1) if all_scores else "-"

    template_data = {
        "dashboard_school": school_row(school_id) or {},
        "exams": exams, "total_students": total_students,
        "avg_score": avg_score, "all_scores": all_scores, "user_name": user_name,
        "assignments": assignments, "classes": classes, "subjects": subjects,
        "exams_no_key": exams_no_key, "exams_partial_key": exams_partial_key,
        "partial_key_ceiling": partial_key_ceiling,
        "exams_unassigned": exams_unassigned,
        "exams_ambiguous_key": exams_ambiguous_key,
        "pending_grading": pending_grading, "upcoming_exams": upcoming_exams,
        "grading_progress": grading_progress,
        "exam_stats": exam_stats[:6],
        "student_improvement": student_improvement[:5],
        # The invigilation duties ride on this page's own 20-second per-teacher
        # cache, so the reads behind them happen once per teacher per 20 seconds
        # rather than once per load. A teacher with no duty pays one read (the
        # assignment lookup, which comes back empty).
        "seb_exams": [
            {"id": exam["id"], "title": exam["title"]}
            for exam in exams
            if exam.get("school_id") == g.get("user_school_id")
            and exam.get("require_seb") and exam.get("seb_config_key")
        ][:20],
        "invigilation_tasks": board["tasks"],
        "invigilation_requests": board["pending_requests"],
    }
    try:
        cache_set(cache_key, template_data, ttl=20)
    except Exception:
        pass
    return render_template("teacher/dashboard.html", **template_data)


@teacher_bp.route("/templates")
@teacher_or_admin_required
def exam_templates():
    """Exam template marketplace — browse and copy templates."""
    supabase = get_supabase()
    school_id = g.get("user_school_id")
    templates = []
    if school_id:
        templates = supabase.table("exams") \
            .select("id,title,subject,total_questions,question_types,description,teacher_id,created_at") \
            .eq("is_template", True) \
            .order("created_at", desc=True) \
            .execute().data or []
    return render_template("teacher/templates.html", templates=templates, school_id=school_id)


def _builder_pdf_signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="exam-builder-pdf")


def _builder_pdf_receipt(token, purpose):
    try:
        data = _builder_pdf_signer().loads(token, max_age=86400)
    except BadData:
        raise ValueError("Referensi PDF kedaluwarsa atau tidak valid.") from None
    if (data["purpose"], data["user"], data["school"]) != (
        purpose, g.user_id, g.get("user_school_id")
    ):
        raise ValueError("Referensi PDF tidak berlaku untuk sekolah aktif.")
    return data


@teacher_bp.route("/exams/render-uploaded-pdf", methods=["POST"])
@teacher_or_admin_required
def render_uploaded_pdf():
    """Retry rendering the same upload without rerunning extraction or classification."""
    try:
        source = _builder_pdf_receipt(request.form.get("pdf_token", ""), "source")
        local_pdf = pdf_service.local_path_for_url(source["url"])
        if not local_pdf:
            return jsonify({"error": "PDF tersimpan tidak ditemukan."}), 404
        with open(local_pdf, "rb") as file:
            result = pdf_service.upload_pdf(FileStorage(file, filename="exam.pdf"), source["id"])
        from pathlib import Path
        staged_md = Path(local_pdf).with_suffix(".md")
        if staged_md.is_file():
            pdf_service.save_markdown(result["pdf_path"], staged_md.read_bytes())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    except Exception:
        current_app.logger.exception("Could not render builder PDF")
        return jsonify({"error": "Pratinjau PDF gagal dibuat. Coba lagi."}), 503
    fields = {"pdf_url": result["pdf_path"], "pdf_page_urls": result["page_urls"]}
    receipt = _builder_pdf_signer().dumps({**source, **fields, "purpose": "pages"})
    return jsonify({"pdf_receipt": receipt, "page_urls": result["page_urls"]})


def _builder_pdf_fields(form):
    token = form.get("pdf_upload_token")
    receipt = form.get("pdf_render_receipt")
    if not token and not receipt:
        if form.get("pdf_preview_url"):
            raise ValueError("Formulir PDF lama. Buka ulang editor sebelum menyiapkan PDF.")
        return {}
    if not receipt:
        raise ValueError("Pratinjau PDF belum siap. Selesaikan penyiapan PDF dahulu.")
    source = _builder_pdf_receipt(token or "", "source")
    rendered = _builder_pdf_receipt(receipt, "pages")
    if source["id"] != rendered["id"]:
        raise ValueError("Pratinjau PDF belum cocok dengan unggahan ini.")
    fields = {key: rendered[key] for key in ("pdf_url", "pdf_page_urls")}
    if not all(pdf_service.local_path_for_url(url)
               for url in [fields["pdf_url"], *fields["pdf_page_urls"]]):
        raise ValueError("Halaman PDF belum lengkap. Coba siapkan pratinjau lagi.")
    return fields


@teacher_bp.route("/exams/parse-pdf", methods=["POST"])
@teacher_or_admin_required
def exam_parse_pdf():
    """Upload PDF → markdown → AI classification (MCQ vs Essay) → preview."""
    try:
        if "pdf" not in request.files:
            return jsonify({"error": "Tidak ada file PDF"}), 400
        pdf_file = request.files["pdf"]
        raw = pdf_file.read()
        if len(raw) > 50 * 1024 * 1024:
            return jsonify({"error": "PDF terlalu besar. Maksimal 50MB"}), 413

        ai_mode = request.form.get("ai_mode", "false") == "true"
        use_vision = request.form.get("use_vision", "false") == "true"

        # Step 1: PDF → Clean Markdown
        try:
            from app.services.pdf_parser import pdf_to_markdown, classify_with_ai, classify_heuristic, generate_preview_html, generate_answer_key, is_scanned_pdf, question_pages
        except ImportError:
            return jsonify({"error": "Library tidak tersedia. Jalankan: pip install pymupdf"}), 500

        # Get API key for Gemini Vision if needed
        vision_api_key = ""
        if use_vision:
            try:
                from app.services.ai_service import _get_active_key
                vision_key = _get_active_key(g.user_id)
                if vision_key and vision_key.get("provider") == "gemini":
                    vision_api_key = vision_key.get("api_key", "")
                elif vision_key:
                    # Try to find a gemini key
                    supabase = get_supabase()
                    gemini_keys = supabase.table("teacher_ai_keys").select("*").eq("teacher_id", g.user_id).eq("provider", "gemini").limit(1).execute().data
                    if gemini_keys:
                        vision_api_key = gemini_keys[0].get("api_key", "")
            except:
                pass

        parsed = pdf_to_markdown(raw, use_vision=use_vision, vision_api_key=vision_api_key, lang=request.form.get("lang", "en"))
        if parsed.get("error"):
            return jsonify({"error": parsed["error"]}), 422

        questions = None
        ai_used = False
        answer_key_generated = False
        answer_key = {}
        answer_key_error = ""
        key = None

        # Step 2 & 3: AI processing (only in AI mode)
        if ai_mode:
            try:
                from app.services.ai_service import _get_active_key
                key = _get_active_key(g.user_id)
            except Exception as e:
                current_app.logger.warning("Failed to get AI key: %s", e)

            # Step 2: Classify questions
            try:
                if key and key.get("api_key"):
                    questions = classify_with_ai(
                        parsed["markdown"],
                        api_key=key["api_key"],
                        provider=key.get("provider", "groq"),
                    )
                    if questions and len(questions) > 0:
                        ai_used = True
            except Exception as e:
                current_app.logger.warning("AI classification failed: %s", e)

            if not questions:
                questions = classify_heuristic(parsed["markdown"])

            # Step 2b: the page each question is printed on. The document was
            # already split into pages before classification — the teacher asking
            # for it by hand was asking for an answer the parser had thrown away.
            # Every question this cannot locate simply keeps no page, and the
            # builder's field stays empty for the teacher to fill as before.
            question_pages(questions, parsed.get("pages") or [])

            parsed["questions"] = questions
            parsed["mcq_count"] = sum(1 for q in questions if is_objective(q.get("type")))
            parsed["essay_count"] = sum(1 for q in questions if is_essay(q.get("type")))

            # Step 3: Generate answer key
            try:
                if key and key.get("api_key"):
                    current_app.logger.info("Generating answer key with provider: %s", key.get("provider"))
                    ak = generate_answer_key(
                        parsed["markdown"], questions,
                        api_key=key["api_key"],
                        provider=key.get("provider", "groq"),
                        lang=request.form.get("lang", "en"))
                    if ak and len(ak) > 0:
                        if "_error" in ak:
                            answer_key_error = ak["_error"]
                        else:
                            answer_key = ak
                            answer_key_generated = True
                            current_app.logger.info("Answer key generated: %d answers", len(ak))
                    else:
                        current_app.logger.warning("Answer key returned empty")
                else:
                    answer_key_error = "Belum ada API key aktif. Atur di Pengaturan AI."
            except Exception as e:
                answer_key_error = f"Gagal: {str(e)[:100]}"
                current_app.logger.error("Answer key gen error: %s", e, exc_info=True)
        else:
            # Manual mode: no AI, just empty questions
            questions = parsed.get("questions", [])
            parsed["questions"] = questions
            parsed["mcq_count"] = 0
            parsed["essay_count"] = 0

        upload_id = f"upload-{uuid4().hex}"
        pdf_url = f"/static/uploads/exams/temp_{upload_id}.pdf"
        upload_dir = os.path.join(current_app.static_folder, "uploads", "exams")
        os.makedirs(upload_dir, exist_ok=True)
        with open(os.path.join(upload_dir, os.path.basename(pdf_url)), "xb") as file:
            file.write(raw)
        pdf_service.save_markdown(pdf_url, parsed["markdown"].encode("utf-8"))
        pdf_token = _builder_pdf_signer().dumps({
            "purpose": "source", "user": g.user_id, "school": g.get("user_school_id"),
            "url": pdf_url, "id": upload_id,
        })

        # Step 4: Generate rubrics for essay questions
        lang = request.form.get("lang", "en")
        for q in questions or []:
            if q.get("type") == "essay":
                try:
                    from app.services.rubric_generator import generate_rubric
                    q["rubric"] = generate_rubric(q.get("text", ""), lang=lang)
                except Exception as e:
                    current_app.logger.warning("Rubric skipped: %s", e)

        preview = generate_preview_html(parsed)
        return jsonify({
            "success": True,
            "ai_classified": ai_used,
            "answer_key_generated": answer_key_generated,
            "answer_key": answer_key,
            "answer_key_error": answer_key_error,
            "markdown": parsed["markdown"][:500000],
            "page_count": parsed["page_count"],
            "mcq_count": parsed["mcq_count"],
            "essay_count": parsed["essay_count"],
            "questions": questions,
            "preview_html": preview,
            "pdf_url": pdf_url,
            "pdf_token": pdf_token,
            "pdf_id": pdf_url.split("/")[-1].replace(".pdf", "").replace("temp_", "") if pdf_url else "",
        })
    except Exception as e:
        current_app.logger.error("parse-pdf error: %s", e, exc_info=True)
        return jsonify({"error": f"Gagal memproses PDF: {str(e)[:200]}"}), 500


@teacher_bp.route("/exams/generate-key", methods=["POST"])
@teacher_or_admin_required
def exam_generate_key():
    """Generate answer key for already-uploaded PDF (on-demand). Also classifies if needed."""
    from app.services.pdf_parser import generate_answer_key, classify_heuristic
    data = request.get_json() or {}
    markdown = data.get("markdown", "")
    questions = data.get("questions", [])
    lang = data.get("lang", "en")
    if not markdown:
        return jsonify({"error": "No markdown provided"}), 400

    # Classify questions if not provided
    if not questions:
        questions = classify_heuristic(markdown)
        if not questions:
            return jsonify({"error": "Tidak dapat mendeteksi soal dari PDF"}), 422

    from app.services.ai_service import _get_active_key
    key = _get_active_key(g.user_id)
    if not key or not key.get("api_key"):
        return jsonify({"error": "Belum ada API key aktif. Atur di Pengaturan AI."}), 400

    try:
        ak = generate_answer_key(markdown, questions, api_key=key["api_key"], provider=key.get("provider", "groq"), lang=lang)
        if ak and "_error" in ak:
            return jsonify({"error": ak["_error"]}), 429
        if ak and len(ak) > 0:
            return jsonify({"success": True, "answer_key": ak, "answer_key_generated": True, "questions": questions})
        current_app.logger.error("generate_answer_key returned empty for user %s. questions=%d, markdown=%d chars, provider=%s",
                                 g.user_id, len(questions), len(markdown), key.get("provider", "groq"))
    except Exception as e:
        current_app.logger.error("generate_answer_key exception: %s", str(e)[:500])
        return jsonify({"error": str(e)[:200]}), 500
    return jsonify({"error": "Gagal generate key"}), 500


@teacher_bp.route("/exams/parse-pdf/markdown", methods=["POST"])
@teacher_or_admin_required
def exam_pdf_markdown():
    """Return PDF as clean markdown text for download."""
    if "pdf" not in request.files:
        return jsonify({"error": "No PDF"}), 400
    raw = request.files["pdf"].read()
    from app.services.pdf_parser import pdf_to_markdown
    result = pdf_to_markdown(raw)
    if result.get("error"):
        return jsonify({"error": result["error"]}), 422
    return result["markdown"], 200, {"Content-Type": "text/markdown; charset=utf-8"}


@teacher_bp.route("/exams/export-scan", methods=["POST"])
@teacher_or_admin_required
def export_scan_results():
    """Export AI scan results as XLSX."""
    data = request.get_json() or {}
    questions = data.get("questions", [])
    fmt = data.get("format", "xlsx")

    if not questions:
        return jsonify({"error": "Tidak ada data"}), 400

    if fmt == "xlsx":
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Scan AI"

        header_font = Font(bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(start_color="4338CA", end_color="4338CA", fill_type="solid")
        thin = Border(left=Side(style="thin"), right=Side(style="thin"), top=Side(style="thin"), bottom=Side(style="thin"))

        headers = ["No", "Tipe", "Teks Soal", "Rubrik"]
        for col, h in enumerate(headers, 1):
            c = ws.cell(row=1, column=col, value=h)
            c.font = header_font; c.fill = header_fill; c.alignment = Alignment(horizontal="center"); c.border = thin

        for i, q in enumerate(questions, 1):
            rubric_text = ""
            if q.get("rubric"):
                rubric_text = "; ".join(f"{r.get('kriteria','')} ({r.get('bobot',0)}%)" for r in q["rubric"])
            kind = question_kind(q.get("type"))
            row = [i, _QUESTION_KIND_LABELS.get(kind, "Essay"), q.get("text", ""), rubric_text]
            for col, val in enumerate(row, 1):
                c = ws.cell(row=i + 1, column=col, value=val)
                c.border = thin
                c.alignment = Alignment(wrap_text=True, vertical="top")

        ws.column_dimensions["A"].width = 5
        ws.column_dimensions["B"].width = 10
        ws.column_dimensions["C"].width = 60
        ws.column_dimensions["D"].width = 50

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        as_attachment=True, download_name="scan_ai.xlsx")

    return jsonify({"error": "Format tidak didukung"}), 400


def _builder_defaults(supabase, teacher_id, subjects, classes) -> dict:
    """What the exam builder may pre-fill for this teacher, and nothing more.

    Progressive disclosure is only honest if what it pre-fills is *derivable*, so
    every default here has a source rather than a guess:

    * a subject/class is pre-selected only when the teacher has exactly **one**
      available. With a choice to make, the field is left empty — a wrong guess is
      worse than an empty field (`unassigned_class_ids` already fails closed for
      the same reason);
    * the duration is the one this teacher set on their **last paper**, falling back
      to the app's own **60 minutes** when they have never built one, when the read
      fails, or when that last paper was left Unlimited.

    **Why the last duration, and why not Unlimited with it.** A teacher who always
    gives ninety minutes gives ninety minutes; retyping it every paper is friction,
    and a remembered value is a fact about *this teacher's own* work rather than a
    school-wide guess — so it is pre-filled like the sole subject/class, and the
    page marks it `otomatis` and clears the mark the moment the teacher touches the
    field (see `test_exam_builder_defaults.py`). An earlier version of this helper
    dropped the memory and always answered 60. But the loss was real and one-sided:
    the value is visible, editable and labelled, so the teacher is never misled,
    while the constant cost every teacher with a fixed paper length a retype on every
    paper. The one thing that is deliberately **not** inherited is `0` — Unlimited is
    a choice made about *one* paper, and carrying it into the next would open a paper
    with no duration at all, which is the single state the timing pipeline cannot
    enforce.

    The read is scoped to this teacher and ordered, because the memory is a claim
    about *their* work: an unscoped read would pre-fill from another teacher's
    paper, and an unordered one from whichever row the database happened to return
    first.

    An unscoped caller (admin) usually has many subjects/classes, so they get no
    pre-selection and keep full manual control.
    """
    defaults = {"subject_id": None, "class_ids": [], "duration_minutes": 60}
    if len(subjects) == 1 and subjects[0].get("id"):
        defaults["subject_id"] = subjects[0]["id"]
    if len(classes) == 1 and classes[0].get("id"):
        defaults["class_ids"] = [classes[0]["id"]]
    try:
        last = (supabase.table("exams").select("duration_minutes")
                .eq("teacher_id", teacher_id).order("created_at", desc=True)
                .limit(1).execute().data or [])
        remembered = last[0].get("duration_minutes") if last else None
        # Truthiness is the test on purpose: `None` is "no paper yet" and `0` is
        # Unlimited, and neither is a duration to carry into the next paper.
        if remembered:
            defaults["duration_minutes"] = remembered
    except Exception:
        # A failed read must not cost the teacher a page; the 60 default stands.
        logger.warning("duration default lookup failed for %s", teacher_id)
    return defaults


def _builder_scope(supabase, sid):
    """What the exam builder may offer: subjects, classes, and subject→classes.

    One helper for both builder doors (create and edit), because they were scoping
    Target Classes **differently** — the create page unioned every class the
    teacher was assigned to *any* subject, and the edit page offered the whole
    school's classes — and either way a teacher could tick a class the admin had
    not assigned for that subject, only to be refused on save.

    A scoped role (a guru, a head of school or their deputy) is bounded by their
    own **active** assignment pairs, read through the one reader the rest of the
    app uses (`teacher_assignments_for`): a class appears for a subject only when
    the admin assigned that pair, and a pair the admin removed is not offered
    back. An admin runs the school and is not scoped at all — every subject and
    class, with `classes_by_subject` left `None` so the page does not filter.
    """
    subjects, classes = [], []
    classes_by_subject: dict = {}
    if not sid:
        return subjects, classes, classes_by_subject
    if assignments_service.is_scoped_role(g.get("user_role")):
        try:
            rows = teacher_assignments_for(g.user_id, sid)
        except Exception:
            current_app.logger.warning("Failed to fetch teacher assignments")
            rows = []
        for a in rows:
            subj, cls = a.get("subjects"), a.get("classes")
            if subj and subj.get("id") and subj not in subjects:
                subjects.append(subj)
            if cls and cls.get("id") and cls not in classes:
                classes.append(cls)
            if subj and cls and subj.get("id") and cls.get("id"):
                bucket = classes_by_subject.setdefault(str(subj["id"]), [])
                if str(cls["id"]) not in bucket:
                    bucket.append(str(cls["id"]))
        return subjects, classes, classes_by_subject
    # Unscoped: an admin reads the whole school. `classes_by_subject = None`
    # tells the page not to filter the grid.
    subjects = supabase.table("subjects").select("*").eq("school_id", sid).order("name").execute().data or []
    classes = supabase.table("classes").select("*").eq("school_id", sid).order("name").execute().data or []
    return subjects, classes, None


def _recorded_violations_for_builder(supabase, exam_row, exam_id) -> int:
    """How many rows the builder's warning has to name — 0 for a monitored paper.

    Read **only** when the paper is switched off. On a monitored paper there is no
    switch to warn about (the card cannot show the warning at all), and a read on
    every page open to compute a number nobody will see is the round-trip this
    codebase keeps paying for — see the round-trip budget in AGENTS.md.

    `anti_cheat_service.enabled` stays the switch's one reader and
    `anti_cheat_service.recorded_violations` the log's, so this function decides
    *whether to ask*, never what the answer means.
    """
    from app.services.anti_cheat_service import enabled as anti_cheat_on

    if anti_cheat_on(exam_row):
        return 0
    return recorded_violations(supabase, exam_id)


# The plan's exam allowance is *not* a decorator here, and that is the point: this
# one route both mints a paper and writes a paper that already exists, so a check on
# the door charged every draft save, every edit and every publish to a quota that is
# about creating exams. It is asked in the POST handler, only where the row is new —
# see the `_owned_draft` branch below.
@teacher_bp.route("/exams/new", methods=["GET", "POST"])
@subscription_write_required
@teacher_or_admin_required
def exam_form():
    supabase = get_supabase()
    school_admin = g.get("user_role") == "admin_sekolah"
    teacher_id = g.user_id
    teachers = []
    if school_admin:
        sid = g.get("user_school_id")
        if not sid:
            return _deny(NO_EXAM_ACCESS, _wants_json())
        if request.method == "GET":
            teachers = ta_service.staff_directory(supabase, sid)
        chosen = request.form.get("teacher_id") if request.method == "POST" else None
        if chosen and chosen != g.user_id:
            if not ta_service.teacher_in_school(supabase, sid, chosen):
                return _deny(NO_EXAM_ACCESS, _wants_json())
            teacher_id = chosen
    if request.method == "GET":
        supabase = get_supabase()
        sid = g.get("user_school_id")
        # The admin's own matrix scopes both lists: a class is offered for a
        # subject only when the admin assigned that pair (`_builder_scope`).
        subjects, classes, classes_by_subject = _builder_scope(supabase, sid)
        now = datetime.now(timezone(timedelta(hours=g.get("tz_offset", 7))))
        default_start = now.replace(hour=7, minute=30, second=0, microsecond=0)
        if default_start < now:
            default_start += timedelta(days=1)
        return render_template("teacher/exam_form.html", exam=None,
                               default_exam_start=default_start.strftime("%Y-%m-%dT%H:%M"), subjects=subjects, classes=classes,
                               exam_teachers=teachers, school_admin=school_admin,
                               classes_by_subject=classes_by_subject,
                               grade_components=_grade_components_by_subject(supabase, sid),
                               option_letters=list(CHOICE_OPTIONS),
                               builder_defaults=_builder_defaults(supabase, g.user_id, subjects, classes))

    # ── the builder's background save ─────────────────────────────────────────
    # It posts the same body as an explicit save but must not navigate, and a
    # create page carries the id of the draft it has already minted so its second
    # save writes that row instead of minting a duplicate. Read first, because the
    # refusals below answer differently for an autosave.
    action = request.form.get("action", "save_draft")
    autosave = action == "autosave"
    draft_id = (request.form.get("draft_id") or "").strip() or None
    title = request.form.get("title")
    subject = request.form.get("subject")
    subject_id = request.form.get("subject_id") or None
    class_ids = request.form.getlist("class_ids")
    # The dropdown is scoped; the write must be too, or the scoping is just a
    # suggestion the browser is free to disagree with. Admins are not scoped.
    if assignments_service.is_scoped_role(g.get("user_role")):
        # The grant is per-year, like the dropdown and the dashboard: a pair the
        # admin assigned only for a past year no longer authorises a new paper.
        _year_name = (ta_service.active_school_year(
            supabase, g.get("user_school_id")) or {}).get("name")
        _unassigned = assignments_service.unassigned_class_ids(
            supabase, g.user_id, g.get("user_school_id"), subject_id, class_ids,
            year_name=_year_name)
        if _unassigned:
            # 403 for a programmatic caller, so the refusal is legible instead of
            # arriving as a redirect it follows to a page that looks fine; a
            # browser form post gets the error it can read.
            if _wants_json():
                return jsonify({"error": "Anda tidak ditugaskan untuk kelas terpilih"}), 403
            flash("Anda tidak ditugaskan untuk kelas terpilih. Hubungi admin sekolah.", "error")
            return redirect(request.referrer or "/teacher/exams/new")
    is_template = request.form.get("is_template", "false") == "true"
    source_exam_id = request.form.get("source_exam_id") or None
    max_attempts = int(request.form.get("max_attempts", 1))
    publish_mode = request.form.get("publish_mode", "manual")
    total_questions = int(request.form.get("total_questions", 10))
    if total_questions < 0 or (total_questions == 0 and action not in ("autosave", "publish")):
        return _exam_save_refused(autosave, "Minimal 1 soal")
    duration_minutes = int(request.form.get("duration_minutes", 60))
    passing_score = int(request.form.get("passing_score", 70))
    description = request.form.get("description", "")
    # Both ends of the window go through one converter, so the start and the end
    # cannot end up on different clocks — the one mistake here that would move a
    # deadline by seven hours without anything looking wrong.
    tz_off = g.get("tz_offset", 7)
    # Publishing does **not** clear the schedule. This used to read
    # `if action == "publish": start_at = None`, so a paper a teacher scheduled for
    # tomorrow opened the moment it was published, and the "Starts (scheduled)"
    # field the form offers meant nothing. The window is the assignment: students
    # reach the paper from `start_at` until `end_at` (the window end), so clearing
    # the start is exactly what made those two ends unenforceable.
    start_at = exam_window.to_utc_iso(request.form.get("start_at", ""), tz_off)
    # The assignment window end: the last instant a student may *begin*. The
    # duration is counted from each student's own start and may run past it (the
    # form says so on the field); `auto_submit_on_window_end` is the switch that
    # makes the window end the deadline instead.
    end_at = exam_window.to_utc_iso(request.form.get("end_at", ""), tz_off)
    auto_submit_on_window_end = request.form.get("auto_submit_on_window_end") == "true"
    _start_dt, _end_dt = exam_window.parse_dt(start_at), exam_window.parse_dt(end_at)
    if _start_dt and _end_dt and _end_dt <= _start_dt:
        return _exam_save_refused(autosave, "Batas akhir ujian harus setelah waktu mulai")
    # The calendar: a window outside the running assessment period is a paper filed
    # against a date the school never opened. The period names itself in the refusal,
    # and a school with no running period keeps the behaviour it had.
    _period, _off_calendar = assessment_periods.window_outside_running_period(
        supabase, g.get("user_school_id"), start_at, end_at, tz_off)
    if _off_calendar:
        return _exam_save_refused(autosave, _off_calendar_message(_period))
    # Tag the paper with the period it belongs to, so results can be grouped and
    # compared by period across a year. At a write door the running period is the
    # only one a window may sit in (the check above refuses the rest), and an empty
    # window has nothing to place, so the running period stands in for it.
    assessment_period_id = (_period or {}).get("id")

    question_types = json.loads(request.form.get("question_types", "{}"))
    answer_key = json.loads(request.form.get("answer_key", "{}"))
    if action == "publish":
        refusal = _exam_publish_refusal(
            title, subject_id, class_ids, total_questions, question_types, answer_key)
        if refusal is not None:
            return refusal
    question_weights = json.loads(request.form.get("question_weights", "{}"))
    # A stimulus is a container, not a question: it carries no type, no key and no
    # marks, so it is stored beside the others rather than becoming a seventh kind
    # of row. Each sub-question keeps its own type and its own points, which is why
    # the mark scheme needs no new bucket for it.
    try:
        question_stimuli = json.loads(request.form.get("question_stimuli", "{}"))
    except json.JSONDecodeError:
        question_stimuli = {}
    if not isinstance(question_stimuli, dict):
        question_stimuli = {}
    # The marks a paper is scored by are decided by _apply_mark_scheme, never by
    # whatever the page posted (it posts a preview of the same numbers).
    question_weights = _apply_mark_scheme(question_types, total_questions, question_weights)
    question_audio = {}
    question_canvas = {}
    # A paper is *born* monitored — the safe default — and the switch is not this
    # form's to make: `exams.anti_cheat_enabled` is the school's own flag and the
    # builder offers no control for it. The edit door below preserves whatever the
    # row already holds rather than writing this default back over it.
    anti_cheat_enabled = True   # the school switches a paper off, not this form
    penalty_per_violation = int(request.form.get("penalty_per_violation", 5))
    max_violations = int(request.form.get("max_violations", 5))
    auto_submit_on_max = request.form.get("auto_submit_on_max") == "true"
    fullscreen_required = False
    randomize_questions = request.form.get("randomize_questions", "false") == "true"
    randomize_options = request.form.get("randomize_options", "false") == "true"
    watermark_name = request.form.get("watermark_name") == "true"
    block_copy_paste = request.form.get("block_copy_paste") == "true"
    block_right_click = request.form.get("block_right_click") == "true"
    block_screenshot = request.form.get("block_screenshot", "false") == "true"
    allow_calculator = request.form.get("allow_calculator", "false") == "true"
    # The lock-on-violation settings the builder now exposes. `lock_pending_resume`
    # is the opt-in `resume_code.decide` reads; `resume_code_limit` is copied onto
    # the sitting when it opens. 0 means "never unlock automatically — send the
    # pupil to their teacher", and the cap keeps a fat-fingered number out of the
    # column.
    lock_pending_resume = request.form.get("lock_pending_resume") == "true"
    try:
        resume_code_limit = int(request.form.get("resume_code_limit", 2))
    except (TypeError, ValueError):
        resume_code_limit = 2
    resume_code_limit = max(0, min(10, resume_code_limit))
    for i in range(total_questions):
        qtype = question_types.get(str(i))
        # A canvas overlay is for a question the student answers by writing on the
        # paper. That is the essay family, and only the essay family — the three
        # new objective types are answered with a tap, and painting a canvas over
        # their part of the paper would cover the question.
        if is_essay(qtype):
            question_canvas[str(i)] = True
        media = _question_media_from_form(i)
        if media:
            question_audio[str(i)] = media

    grade_component_id = _resolve_grade_component(
        supabase, g.get("user_school_id"), request.form.get("grade_component_type_id"))
    # ── the school this paper is filed under ───────────────────────────────────
    # A create is a tenant decision, so it goes through the authority rather than
    # through whatever `g.user_school_id` happens to hold: the answer is the school
    # this request is *verified* in, or a refusal. Before this, the row was written
    # with `g.user_school_id`, which for a teacher whose active NPSN is not the one
    # their profile names meant the paper — and the weighting and results that follow
    # its `school_id` — landed in the home school. See
    # `app/services/school_membership.py::filing_school`.
    school_id, _school_error = filing_school_for_request(
        requested_school_id=request.form.get("school_id"))
    if _school_error:
        return _exam_save_refused(autosave, _school_error)
    # Date the paper to the running year, so the pupil dashboard can scope scores to
    # the class a pupil is in this year, and a closed year stays read-only.
    active_year_id = (ta_service.active_school_year(
        supabase, g.get("user_school_id")) or {}).get("id")
    try:
        pdf_fields = _builder_pdf_fields(request.form)
    except ValueError as exc:
        return _exam_save_refused(autosave, str(exc))
    data = {
        **pdf_fields,
        "teacher_id": teacher_id,
        "school_id": school_id,
        "title": title,
        "subject": subject,
        "subject_id": subject_id,
        "class_ids": class_ids,
        "start_at": start_at,
        "end_at": end_at,
        "assessment_period_id": assessment_period_id,
        "auto_submit_on_window_end": auto_submit_on_window_end,
        "is_template": is_template,
        "source_exam_id": source_exam_id,
        "max_attempts": max_attempts,
        "publish_mode": publish_mode,
        "question_pages": request.form.get("question_pages", "{}"),
        "question_cognitive": _cognitive_levels(),
        "total_questions": total_questions,
        "duration_minutes": duration_minutes,
        "passing_score": passing_score,
        "description": description,
        "status": "active" if action in ("save_active", "publish") else "draft",
        "is_published": action == "publish",
        "publish_mode": "auto" if action == "publish" else publish_mode,
        "answer_key": answer_key,
        "question_types": question_types,
        "question_weights": question_weights,
        "question_audio": question_audio,
        "question_canvas": question_canvas,
        "question_stimuli": question_stimuli,
        "anti_cheat_enabled": anti_cheat_enabled,
        "penalty_per_violation": penalty_per_violation,
        "max_violations": max_violations,
        "auto_submit_on_max": auto_submit_on_max,
        "fullscreen_required": fullscreen_required,
        "randomize_questions": randomize_questions,
        "randomize_options": randomize_options,
        "watermark_name": watermark_name,
        "block_copy_paste": block_copy_paste,
        "block_right_click": block_right_click,
        "block_screenshot": block_screenshot,
        "allow_calculator": allow_calculator,
        "lock_pending_resume": lock_pending_resume,
        "resume_code_limit": resume_code_limit,
        "grade_component_type_id": grade_component_id,
        "school_year_id": active_year_id,
    }
    # A draft save writes the row the page already holds; a paper never saved mints
    # one. `_owned_draft` decides, so a `draft_id` naming another school's paper —
    # or a published one — is ignored rather than written.
    draft_row = _owned_draft(supabase, draft_id, g.get("user_school_id"), teacher_id)
    # A paper's school is decided when it is minted, and this door cannot move it. Not a
    # promise, an arrangement: `school_id` above comes from `filing_school_for_request`,
    # which answers the school this request is *verified* in and refuses a form field
    # naming any other (`FILING_OTHER_SCHOOL`), and `_owned_draft` finds a draft only
    # under that same school — so the value an edit writes is the paper's own by
    # construction, and `exam_detail` (which keeps the row's own school and writes one
    # only for a row that has none) has no second version of this rule to disagree with.
    # Asserted in `tests/unit/test_cross_school_reads.py`.
    # A minted paper spends the school's year; a paper that already exists does not,
    # whatever the save is called (draft, save, publish). `school_id` here is the
    # school this request is *verified* in, so the allowance is charged to the tenant
    # the paper is actually filed under — see `filing_school_for_request` above.
    if school_admin and draft_id and not draft_row:
        return _deny(NO_EXAM_ACCESS, _wants_json())
    if not draft_row:
        allowed, refusal = check_feature_limit(school_id, "create_exam")
        if not allowed:
            return _exam_save_refused(autosave, refusal)
    try:
        points = exam_management.parse_points(request.form.get("total_points", 100))
    except ValueError as exc:
        return _exam_save_refused(autosave, str(exc))
    if points != 100 or (draft_row and request.form.get("total_points")):
        data["total_points"] = points
    # Keep the new paper private until its credentials and matching Config Key exist.
    setup_seb = not draft_row and request.form.get("require_seb") == "true"
    pending_publication = ({"status": data["status"], "is_published": data["is_published"]}
                           if request.form.get("target_present") and data["is_published"] else None)
    if setup_seb or pending_publication:
        publish_state = ({"status": "draft", "is_published": False} if pending_publication
                         else {"status": data["status"], "is_published": data["is_published"]})
        data.update(status="draft", is_published=False)
    try:
        if draft_row:
            res = supabase.table("exams").update(data, returning="minimal").eq("id", draft_row["id"]).execute()
            exam_id = draft_row["id"]
        else:
            res = supabase.table("exams").insert(data).execute()
            # A paper that is not a draft save is *minted* here, and the id every
            # door below needs (the audit entry, the roster sync, the upload, the
            # autosave's own answer) comes off the row this insert just created.
            # Leaving it to the `except` branch alone meant a first save of a new
            # paper died on `UnboundLocalError` — measured, not theorised: the
            # calendar suite's "inside the window" case reaches exactly this line.
            exam_id = res.data[0]["id"]
    except Exception:
        if "total_points" in data:
            return _exam_save_refused(autosave, "Total poin gagal disimpan.")
        for key in ["question_weights", "question_texts", "question_stimuli", "anti_cheat_enabled", "penalty_per_violation", "max_violations", "auto_submit_on_max", "fullscreen_required", "randomize_questions", "randomize_options", "watermark_name", "block_copy_paste", "block_right_click", "block_screenshot", "allow_calculator", "lock_pending_resume", "resume_code_limit", "grade_component_type_id", "school_year_id", "subject_id", "class_ids", "start_at", "end_at", "assessment_period_id", "auto_submit_on_window_end", "is_template", "source_exam_id", "max_attempts", "publish_mode", "question_pages", "question_cognitive"]:
            data.pop(key, None)
        if draft_row:
            res = supabase.table("exams").update(data, returning="minimal").eq("id", draft_row["id"]).execute()
            exam_id = draft_row["id"]
        else:
            res = supabase.table("exams").insert(data).execute()
            exam_id = res.data[0]["id"]
    if setup_seb:
        try:
            issued = seb_service.issue(
                supabase, {**data, **res.data[0]},
                start_url=seb_service.start_url(exam_id), actor_id=g.user_id,
            )
            if not issued.get("ok"):
                raise RuntimeError("SEB credential issuance failed")
            enabled = supabase.table("exams").update(
                {**publish_state, "require_seb": True},
            ).eq("id", exam_id).eq("school_id", school_id).execute()
            if not enabled.data:
                raise RuntimeError("Could not enable SEB for the new exam")
        except Exception:
            current_app.logger.exception("SEB setup failed for new exam %s", exam_id)
            try:
                supabase.table("exams").delete().eq("id", exam_id).eq(
                    "school_id", school_id
                ).eq("status", "draft").eq("require_seb", False).execute()
            except Exception:
                current_app.logger.exception("Could not clear incomplete SEB draft %s", exam_id)
            return _exam_save_refused(autosave, "seb_issue_failed")
    # Logged once, when the row is minted. An autosave that keeps writing the same
    # draft is not a new paper, and a "created" entry every few seconds would bury
    # the one that matters.
    if not draft_row:
        log_activity("create", "exam", exam_id, new_data={"title": title, "subject": subject, "total_questions": total_questions,
                               "teacher_id": teacher_id, "start_at": start_at, "total_points": points}, user_id=g.user_id)
    # The builder's background save stops here. Everything below — the weight-gap
    # flash, the legacy PDF upload, the publish side effects and the redirect — belongs
    # to a *reported* save; an autosave answers JSON and writes the paper's own
    # fields, nothing else. The per-pupil roster sync waits for the explicit save
    # too: a background write every few seconds is the load it must not become.
    if school_admin and autosave:
        _invalidate_teacher_dashboard(teacher_id)
    if autosave:
        return jsonify({"ok": True, "exam_id": exam_id})
    targets = _sync_exam_targets(supabase, exam_id, class_ids, request.form, year_id=active_year_id)
    if targets.get("error"):
        return _target_save_refused(exam_id, targets["error"])
    if pending_publication and not _activate_after_participants(
            supabase, exam_id, school_id, pending_publication):
        return _target_save_refused(exam_id, "Peserta tersimpan, tetapi ujian masih draf. Coba publikasikan lagi.")
    # The paper is now filed under a component; if the subject does not weight it,
    # say so while the teacher is still looking at the choice. Silent in the
    # non-gap cases (uncategorised, no policy) — see `_flash_weight_gap`.
    _flash_weight_gap(grade_weighting.paper_weight_gap(
        supabase, g.get("user_school_id"), subject_id, grade_component_id,
        active_year_id))
    # Handle PDF upload inline
    pdf_file = request.files.get("pdf")
    if pdf_file and pdf_file.filename:
        try:
            from app.services.pdf_service import upload_pdf
            result = upload_pdf(pdf_file, exam_id)
            supabase.table("exams").update({
                "pdf_url": result["pdf_path"],
                "pdf_page_urls": result["page_urls"],
            }).eq("id", exam_id).execute()
        except Exception as e:
            current_app.logger.error(f"PDF upload failed: {e}")
    # If action is publish, also publish scores automatically
    if action == "publish":
        try:
            _recalculate_scores(exam_id)
            supabase.table("submissions").update({"is_published": True, "status": "published"}).eq("exam_id", exam_id).execute()
        except Exception:
            pass
        flash("✅ Ujian berhasil dipublikasikan! Siswa sekarang bisa mengerjakan.", "success")
    else:
        flash("✅ Ujian berhasil disimpan.", "success")
    # A new exam is a new row on the dashboard, including its own "no answer key"
    # card if it has MCQ questions.
    _invalidate_teacher_dashboard(teacher_id)
    if action == "publish" and _wants_json():
        return jsonify({"ok": True, "redirect": url_for("teacher.my_exams")})
    return redirect(_exam_list_url() if action == "publish" else f"/teacher/exams/{exam_id}")


@teacher_bp.route("/api/exam-roster")
@teacher_or_admin_required
def exam_roster():
    """The pupils of the classes a teacher picked, for the Target Classes roster.

    Loaded on demand rather than shipped with the form: a school with twenty
    classes and six hundred pupils would otherwise embed every roster in the page
    before the teacher has chosen a single class. One request per class selection.
    """
    supabase = get_supabase()
    sid = g.get("user_school_id")
    class_ids = [c for c in (request.args.getlist("class_id")
                             or request.args.getlist("class_ids")) if c]
    exam_id = request.args.get("exam_id") or ""
    empty = {"classes": [], "totals": {"selected": 0, "total": 0}}
    if not sid or not class_ids:
        return jsonify(empty)

    from app.services import subject_participation
    exam = None
    if exam_id:
        exam, refusal = _guard_exam(supabase, exam_id, columns="id,teacher_id,school_id,school_year_id,target_mode")
        if refusal is not None:
            return refusal
    subject_id = request.args.get("subject_id") or ""
    year = ta_service.active_school_year(supabase, sid)
    year_id = (exam or {}).get("school_year_id") or (year or {}).get("id")
    # A scoped teacher may only draw a roster from their own assigned classes —
    # the same line the write side enforces, since a page is not a guard.
    if assignments_service.is_scoped_role(g.get("user_role")):
        if subject_id:
            unassigned = assignments_service.unassigned_class_ids(
                supabase, g.user_id, sid, subject_id, class_ids, year_name=(year or {}).get("name"))
        else:
            # Older screens sent only a class. Retain the same-school assigned
            # class check for them; only a subject/class pair can load defaults.
            allowed = ta_service.assigned_class_ids(supabase, sid, g.user_id, (year or {}).get("name"))
            unassigned = set(class_ids) - {str(cid) for cid in allowed}
        if unassigned:
            return jsonify({"error": "Anda tidak ditugaskan untuk kelas terpilih"}), 403

    names = {}
    try:
        rows = (supabase.table("classes").select("id, name, grade_level")
                .eq("school_id", sid).in_("id", class_ids).execute().data or [])
        names = {str(r["id"]): r for r in rows if r.get("id")}
    except Exception:
        current_app.logger.warning("roster: class names read failed", exc_info=True)

    if not set(class_ids) <= set(names):
        return jsonify(error="Kelas tidak tersedia di sekolah ini."), 403
    roster = exam_targets.roster_for_classes(supabase, sid, class_ids, year_id)
    try:
        targets = exam_targets.targets_for_exam(supabase, exam_id, strict=True)
        excluded = (subject_participation.excluded_pairs(supabase, sid, year_id, subject_id, class_ids)
                    if not exam_id and subject_id else set())
    except Exception:
        current_app.logger.exception("exam participant checklist unavailable")
        return jsonify(error="Daftar peserta belum tersedia. Coba lagi."), 503
    submitted = exam_targets.submission_statuses(supabase, exam_id) if exam_id else {}

    grouped: dict = {}
    for entry in roster:
        cid = str(entry.get("class_id") or "")
        stu = str(entry.get("student_id") or "")
        if not cid or not stu:
            continue
        target = targets.get(stu) or {}
        if (exam or {}).get("target_mode") == "students":
            included = target.get("status") == exam_targets.INCLUDED
        else:
            included = target.get("status") != exam_targets.EXCLUDED and (cid, stu) not in excluded
        grouped.setdefault(cid, []).append({
            "student_id": stu,
            "full_name": entry.get("full_name") or "-",
            "included": included,
            "reason": target.get("reason") or "",
            "submitted": submitted.get(stu) in exam_targets.SUBMITTED_STATUSES,
        })

    classes = []
    for cid, students in grouped.items():
        info = names.get(cid) or {}
        classes.append({
            "class_id": cid,
            "class_name": info.get("name") or info.get("grade_level") or "-",
            "students": sorted(students, key=lambda s: s["full_name"].lower()),
        })
    classes.sort(key=lambda c: c["class_name"].lower())
    total = sum(len(c["students"]) for c in classes)
    selected = sum(1 for c in classes for s in c["students"] if s["included"])
    return jsonify({"classes": classes,
                    "totals": {"selected": selected, "total": total}})


@teacher_bp.route("/exams/<exam_id>", methods=["GET", "POST", "DELETE"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def exam_detail(exam_id):
    supabase = get_supabase()
    # This route edits AND deletes, and DELETE here bypassed the check added to
    # /exams/<id>/delete — require_school_access alone let any teacher at the
    # school remove a colleague's exam. Owner or school admin only.
    exam_row, err = _guard_exam(supabase, exam_id, columns="*", as_json=_wants_json())
    if err:
        return err
    if request.method == "DELETE":
        if exam_management.has_sittings(supabase, exam_id):
            return _deny(exam_management.SITTING_LOCKED, True)
        try:
            supabase.table("exams").delete().eq("id", exam_id).execute()
        except Exception as exc:
            if "exam_sitting_started" in str(exc):
                return _deny(exam_management.SITTING_LOCKED, True)
            raise
        log_activity("delete", "exam", exam_id, user_id=g.user_id)
        _invalidate_teacher_dashboard(exam_row["teacher_id"])
        return jsonify({"success": True})
    if request.method == "GET":
        exam_data = _normalise_exam_json(exam_row)
        exam_data.setdefault("question_weights", {})
        sid = g.get("user_school_id")
        # Same scoping as the create door — the edit page used to offer the whole
        # school's classes, which is how a teacher could tick a class the admin
        # never assigned and be refused on save.
        subjects, classes, classes_by_subject = _builder_scope(supabase, sid)
        # An uploaded file is previewed from the app, never from Storage, so the
        # builder is handed the same kind of URL a pupil's page gets — minted for
        # *this* teacher, since the preview is theirs. A copy: `with_media_urls`
        # never touches what is stored, and the token must not be saved back into
        # the row (it would be expired long before anyone read it again).
        exam_data["question_audio"] = exam_media.with_media_urls(
            exam_data.get("question_audio"), subject=g.user_id, exam_id=exam_id)
        # The saved per-pupil list, so the roster opens on the state it was left in
        # rather than resetting to "everyone ticked" (which would silently undo an
        # exclusion the teacher made).
        saved_targets = exam_targets.targets_for_exam(supabase, exam_id)
        # The paper's own year decides its weights (a mark already reported was
        # decided by the weights in force then), so read the stored year first and
        # fall back to the running one. The banner keeps the loss visible after
        # the save-time flash is gone.
        component_gap = grade_weighting.paper_weight_gap(
            supabase, sid, exam_data.get("subject_id"),
            exam_data.get("grade_component_type_id"),
            exam_data.get("school_year_id")
            or (ta_service.active_school_year(supabase, sid) or {}).get("id"))
        # The school's switch, and what it does *not* undo: a paper that is switched
        # off keeps every violation row it already recorded, so the anti-cheat card
        # says how many there are rather than implying the record was cleared. Asked
        # once, and only for a paper that is off — `_recorded_violations_for_builder`.
        recorded_violation_count = _recorded_violations_for_builder(
            supabase, exam_row, exam_id)
        return render_template("teacher/exam_form.html", exam=exam_data, subjects=subjects, classes=classes,
                               classes_by_subject=classes_by_subject,
                               school_admin=g.get("user_role") == "admin_sekolah",
                               sitting_started=exam_management.has_sittings(supabase, exam_id),
                               roster_locked=bool(exam_row.get("is_published") and
                                   (not exam_window.parse_dt(exam_row.get("start_at")) or
                                    exam_window.parse_dt(exam_row.get("start_at")) <= datetime.now(timezone.utc))),
                               saved_targets=saved_targets,
                               component_gap=component_gap,
                               recorded_violations=recorded_violation_count,
                               grade_components=_grade_components_by_subject(supabase, sid),
                               option_letters=list(CHOICE_OPTIONS),
                               builder_defaults=_builder_defaults(supabase, g.user_id, subjects, classes))

    # ── the builder's background save ─────────────────────────────────────────
    # It posts the same body as an explicit save but must not navigate, and a
    # create page carries the id of the draft it has already minted so its second
    # save writes that row instead of minting a duplicate. Read first, because the
    # refusals below answer differently for an autosave.
    action = request.form.get("action", "save_draft")
    autosave = action == "autosave"
    draft_id = (request.form.get("draft_id") or "").strip() or None
    title = request.form.get("title")
    subject = request.form.get("subject")
    subject_id = request.form.get("subject_id") or None
    class_ids = request.form.getlist("class_ids")
    # The dropdown is scoped; the write must be too, or the scoping is just a
    # suggestion the browser is free to disagree with. Admins are not scoped.
    if assignments_service.is_scoped_role(g.get("user_role")):
        # The grant is per-year, like the dropdown and the dashboard: a pair the
        # admin assigned only for a past year no longer authorises a new paper.
        _year_name = (ta_service.active_school_year(
            supabase, g.get("user_school_id")) or {}).get("name")
        _unassigned = assignments_service.unassigned_class_ids(
            supabase, g.user_id, g.get("user_school_id"), subject_id, class_ids,
            year_name=_year_name)
        if _unassigned:
            # 403 for a programmatic caller, so the refusal is legible instead of
            # arriving as a redirect it follows to a page that looks fine; a
            # browser form post gets the error it can read.
            if _wants_json():
                return jsonify({"error": "Anda tidak ditugaskan untuk kelas terpilih"}), 403
            flash("Anda tidak ditugaskan untuk kelas terpilih. Hubungi admin sekolah.", "error")
            return redirect(request.referrer or "/teacher/exams/new")
    is_template = request.form.get("is_template", "false") == "true"
    source_exam_id = request.form.get("source_exam_id") or None
    max_attempts = int(request.form.get("max_attempts", 1))
    publish_mode = request.form.get("publish_mode", "manual")
    total_questions = int(request.form.get("total_questions", 10))
    if total_questions < 0 or (total_questions == 0 and action not in ("autosave", "publish")):
        return _exam_save_refused(autosave, "Minimal 1 soal")
    duration_minutes = int(request.form.get("duration_minutes", 60))
    passing_score = int(request.form.get("passing_score", 70))
    description = request.form.get("description", "")
    # Both ends of the window go through one converter, so the start and the end
    # cannot end up on different clocks — the one mistake here that would move a
    # deadline by seven hours without anything looking wrong.
    tz_off = g.get("tz_offset", 7)
    # Publishing does **not** clear the schedule. This used to read
    # `if action == "publish": start_at = None`, so a paper a teacher scheduled for
    # tomorrow opened the moment it was published, and the "Starts (scheduled)"
    # field the form offers meant nothing. The window is the assignment: students
    # reach the paper from `start_at` until `end_at` (the window end), so clearing
    # the start is exactly what made those two ends unenforceable.
    start_at = exam_window.to_utc_iso(request.form.get("start_at", ""), tz_off)
    # The assignment window end: the last instant a student may *begin*. The
    # duration is counted from each student's own start and may run past it (the
    # form says so on the field); `auto_submit_on_window_end` is the switch that
    # makes the window end the deadline instead.
    end_at = exam_window.to_utc_iso(request.form.get("end_at", ""), tz_off)
    auto_submit_on_window_end = request.form.get("auto_submit_on_window_end") == "true"
    _start_dt, _end_dt = exam_window.parse_dt(start_at), exam_window.parse_dt(end_at)
    if _start_dt and _end_dt and _end_dt <= _start_dt:
        return _exam_save_refused(autosave, "Batas akhir ujian harus setelah waktu mulai")
    # The calendar: a window outside the running assessment period is a paper filed
    # against a date the school never opened. The period names itself in the refusal,
    # and a school with no running period keeps the behaviour it had.
    _period, _off_calendar = assessment_periods.window_outside_running_period(
        supabase, g.get("user_school_id"), start_at, end_at, tz_off)
    if _off_calendar:
        return _exam_save_refused(autosave, _off_calendar_message(_period))
    # Tag the paper with the period it belongs to, so results can be grouped and
    # compared by period across a year. At a write door the running period is the
    # only one a window may sit in (the check above refuses the rest), and an empty
    # window has nothing to place, so the running period stands in for it.
    assessment_period_id = (_period or {}).get("id")

    question_types = json.loads(request.form.get("question_types", "{}"))
    answer_key = json.loads(request.form.get("answer_key", "{}"))
    if action == "publish":
        refusal = _exam_publish_refusal(
            title, subject_id, class_ids, total_questions, question_types, answer_key)
        if refusal is not None:
            return refusal
    question_weights = json.loads(request.form.get("question_weights", "{}"))
    # A stimulus is a container, not a question: it carries no type, no key and no
    # marks, so it is stored beside the others rather than becoming a seventh kind
    # of row. Each sub-question keeps its own type and its own points, which is why
    # the mark scheme needs no new bucket for it.
    try:
        question_stimuli = json.loads(request.form.get("question_stimuli", "{}"))
    except json.JSONDecodeError:
        question_stimuli = {}
    if not isinstance(question_stimuli, dict):
        question_stimuli = {}
    # The marks a paper is scored by are decided by _apply_mark_scheme, never by
    # whatever the page posted (it posts a preview of the same numbers).
    question_weights = _apply_mark_scheme(question_types, total_questions, question_weights)
    question_audio = {}
    question_canvas = {}
    # The school's own switch, **preserved** rather than re-armed. This used to be
    # hard-coded `True`, and the form posted a matching hidden `value="true"` — so a
    # paper the school had switched off came back monitored at the next save, while
    # the card on this page read "Always on". Nothing this form posts may decide it:
    # the stored value travels through, and `anti_cheat_service.enabled` is the one
    # reader of it — the log, the ladder, the count and the resume lock all ask it.
    from app.services.anti_cheat_service import enabled as anti_cheat_on
    anti_cheat_enabled = anti_cheat_on(exam_row)
    penalty_per_violation = int(request.form.get("penalty_per_violation", 5))
    max_violations = int(request.form.get("max_violations", 5))
    auto_submit_on_max = request.form.get("auto_submit_on_max") == "true"
    fullscreen_required = False
    randomize_questions = request.form.get("randomize_questions", "false") == "true"
    randomize_options = request.form.get("randomize_options", "false") == "true"
    watermark_name = request.form.get("watermark_name") == "true"
    block_copy_paste = request.form.get("block_copy_paste") == "true"
    block_right_click = request.form.get("block_right_click") == "true"
    block_screenshot = request.form.get("block_screenshot", "false") == "true"
    allow_calculator = request.form.get("allow_calculator", "false") == "true"
    # The lock-on-violation settings the builder now exposes. `lock_pending_resume`
    # is the opt-in `resume_code.decide` reads; `resume_code_limit` is copied onto
    # the sitting when it opens. 0 means "never unlock automatically — send the
    # pupil to their teacher", and the cap keeps a fat-fingered number out of the
    # column.
    lock_pending_resume = request.form.get("lock_pending_resume") == "true"
    try:
        resume_code_limit = int(request.form.get("resume_code_limit", 2))
    except (TypeError, ValueError):
        resume_code_limit = 2
    resume_code_limit = max(0, min(10, resume_code_limit))
    for i in range(total_questions):
        qtype = question_types.get(str(i))
        # A canvas overlay is for a question the student answers by writing on the
        # paper. That is the essay family, and only the essay family — the three
        # new objective types are answered with a tap, and painting a canvas over
        # their part of the paper would cover the question.
        if is_essay(qtype):
            question_canvas[str(i)] = True
        media = _question_media_from_form(i)
        if media:
            question_audio[str(i)] = media

    # What the paper *is*, not what this save happened to say. The dict below used
    # to carry `is_published: action == "publish"`, and the builder's ordinary Save
    # posts `save_active` — so editing a published exam withdrew it from every pupil
    # still sitting it. A save now preserves the publication the row already had;
    # only the explicit publish button (or the visibility toggle) changes it. See
    # `_publication_state`.
    publication = _publication_state(exam_row, action)
    grade_component_id = _resolve_grade_component(
        supabase, g.get("user_school_id"), request.form.get("grade_component_type_id"))
    # ── the school this paper is filed under ───────────────────────────────────
    # A paper's school is a fact about the paper, and a save may not restate it: the
    # row keeps what it has, so editing a paper can never move it into another
    # school's weighting and results (which is exactly what writing the caller's own
    # school into every save used to do). The one exception is a row that has no
    # school at all — a paper written before the column was filled — and repairing it
    # is a write, so it goes through the same verified authority as a create.
    filing_school_id = None
    if not exam_row.get("school_id"):
        filing_school_id, _school_error = filing_school_for_request()
        if _school_error:
            return _exam_save_refused(autosave, _school_error)
    # Date the paper to the running year, so the pupil dashboard can scope scores to
    # the class a pupil is in this year, and a closed year stays read-only.
    active_year_id = (ta_service.active_school_year(
        supabase, g.get("user_school_id")) or {}).get("id")
    old_points = float(exam_row.get("total_points") or 100)
    try:
        points = exam_management.parse_points(request.form.get("total_points", old_points))
    except ValueError as exc:
        return _exam_save_refused(autosave, str(exc))
    old_start = exam_window.parse_dt(exam_row.get("start_at"))
    if old_start and old_start.replace(second=0, microsecond=0) == _start_dt:
        start_at = exam_row["start_at"]
        _start_dt = old_start
    start_changed = old_start != _start_dt
    points_changed = points != old_points
    old_end = exam_window.parse_dt(exam_row.get("end_at"))
    old_duration = int(exam_row.get("duration_minutes") or 0)
    duration_shortened = duration_minutes > 0 and (old_duration <= 0 or duration_minutes < old_duration)
    window_shortened = auto_submit_on_window_end and _end_dt and (
        not exam_row.get("auto_submit_on_window_end") or not old_end
        or _end_dt < old_end.replace(second=0, microsecond=0)
    )
    if (start_changed or points_changed or duration_shortened or window_shortened) and exam_management.has_sittings(supabase, exam_id):
        if duration_shortened or window_shortened:
            message = "Siswa sudah mulai mengerjakan. Waktu ujian hanya dapat diperpanjang."
        elif start_changed:
            message = exam_management.SITTING_LOCKED
        else:
            message = "Konfirmasi perubahan total poin melalui tombol Hitung Ulang Nilai."
        return _exam_save_refused(autosave, message)
    try:
        pdf_fields = _builder_pdf_fields(request.form)
    except ValueError as exc:
        return _exam_save_refused(autosave, str(exc))
    data = {
        **pdf_fields,
        "teacher_id": exam_row["teacher_id"],
        "title": title,
        "subject": subject,
        "subject_id": subject_id,
        "class_ids": class_ids,
        "start_at": start_at,
        "end_at": end_at,
        "assessment_period_id": assessment_period_id,
        "auto_submit_on_window_end": auto_submit_on_window_end,
        "is_template": is_template,
        "source_exam_id": source_exam_id,
        "max_attempts": max_attempts,
        "question_pages": request.form.get("question_pages", "{}"),
        "question_cognitive": _cognitive_levels(),
        "total_questions": total_questions,
        "duration_minutes": duration_minutes,
        "passing_score": passing_score,
        "description": description,
        "status": publication["status"],
        "is_published": publication["is_published"],
        "publish_mode": "auto" if action == "publish" else publish_mode,
        "answer_key": answer_key,
        "question_types": question_types,
        "question_weights": question_weights,
        "question_audio": question_audio,
        "question_canvas": question_canvas,
        "question_stimuli": question_stimuli,
        "anti_cheat_enabled": anti_cheat_enabled,
        "penalty_per_violation": penalty_per_violation,
        "max_violations": max_violations,
        "auto_submit_on_max": auto_submit_on_max,
        "fullscreen_required": fullscreen_required,
        "randomize_questions": randomize_questions,
        "randomize_options": randomize_options,
        "watermark_name": watermark_name,
        "block_copy_paste": block_copy_paste,
        "block_right_click": block_right_click,
        "block_screenshot": block_screenshot,
        "allow_calculator": allow_calculator,
        "lock_pending_resume": lock_pending_resume,
        "resume_code_limit": resume_code_limit,
        "grade_component_type_id": grade_component_id,
        "school_year_id": exam_row.get("school_year_id") or active_year_id,
    }
    roster_locked = False
    changed_classes = False
    if exam_row.get("is_published"):
        beginning = exam_window.parse_dt(exam_row.get("start_at"))
        changed_classes = _preserve_published_classes(
            exam_class_ids(exam_row), data, request.form, autosave=autosave)
        if changed_classes or (not autosave and request.form.get("target_present")):
            roster_locked = (beginning is None or beginning <= datetime.now(timezone.utc)
                             or exam_management.has_sittings(supabase, exam_id))
        if roster_locked and changed_classes:
            return _exam_save_refused(autosave, "Kelas peserta tidak dapat diubah setelah ujian dimulai.")
    pending_publication = (publication if request.form.get("target_present")
                           and publication["is_published"] and not exam_row.get("is_published") else None)
    if pending_publication:
        data.update(status="draft", is_published=False)
    if points_changed:
        data["total_points"] = points
    if filing_school_id:
        # A row that had no school gets one now, and it is the school this request
        # was verified in — the only repair an edit is allowed to make.
        data["school_id"] = filing_school_id
    # Before publication, keep the draft's file in sync without rotating its
    # exit password. Published papers keep the SEB panel's explicit reissue flow.
    if (exam_row.get("status") == "draft" and not exam_row.get("is_published")
            and exam_row.get("require_seb") and any(
                data[column] != exam_row.get(column)
                for column in set(seb_service.EXAM_OWNS.values())
            )):
        credential = seb_service.credentials_for(supabase, exam_id)
        key = seb_service.current_key({**exam_row, **data}, credential)
        if not key:
            return _exam_save_refused(autosave, "seb_issue_failed")
        data["seb_config_key"] = key
    if changed_classes:
        # Access checks the exam's current class list before its per-pupil rows.
        # Prepare the latter first: a failed participant save must not grant
        # a newly selected class the old class-mode default.
        targets = _sync_before_class_change(
            supabase, exam_id, data["class_ids"], request.form,
            year_id=exam_row.get("school_year_id") or active_year_id)
        if targets.get("error"):
            return _target_save_refused(exam_id, targets["error"])
    try:
        supabase.table("exams").update(data, returning="minimal").eq("id", exam_id).execute()
    except Exception:
        if changed_classes:
            return _target_save_refused(exam_id, "Perubahan kelas tidak tersimpan. Muat ulang dan coba lagi.")
        if "seb_config_key" in data:
            return _exam_save_refused(autosave, "seb_issue_failed")
        if points_changed or start_changed:
            return _exam_save_refused(autosave, "Perubahan jadwal atau total poin gagal disimpan. Muat ulang untuk memeriksa apakah siswa sudah mulai.")
        for key in ["question_weights", "question_texts", "question_stimuli", "anti_cheat_enabled", "penalty_per_violation", "max_violations", "auto_submit_on_max", "fullscreen_required", "randomize_questions", "randomize_options", "watermark_name", "block_copy_paste", "block_right_click", "block_screenshot", "allow_calculator", "lock_pending_resume", "resume_code_limit", "grade_component_type_id", "school_year_id", "subject_id", "class_ids", "start_at", "end_at", "assessment_period_id", "auto_submit_on_window_end", "is_template", "source_exam_id", "max_attempts", "publish_mode", "question_pages", "question_cognitive"]:
            data.pop(key, None)
        supabase.table("exams").update(data, returning="minimal").eq("id", exam_id).execute()

    # A background edit can save a new key before the teacher presses Save. Everything below — the weight-gap
    # flash, the PDF re-upload, the publish side effects and the redirect — belongs
    # to a *reported* save; an autosave answers JSON and writes the paper's own
    # fields, nothing else. The per-pupil roster sync waits for the explicit save
    # too: a background write every few seconds is the load it must not become.
    if autosave and (start_changed or points_changed):
        log_activity("update", "exam", exam_id,
                     old_data={"start_at": exam_row.get("start_at"), "total_points": old_points},
                     new_data={"start_at": start_at, "total_points": points},
                     user_id=g.user_id)
    if autosave and g.get("user_role") == "admin_sekolah":
        _invalidate_teacher_dashboard(exam_row["teacher_id"])
    if (autosave and (exam_row.get("status") != "draft" or exam_row.get("is_published"))
            and (any(_as_dict(exam_row.get(field)) != _as_dict(data[field])
                     for field in ("answer_key", "question_types", "question_weights") if field in data)
                 or exam_row.get("total_questions") != total_questions)):
        if _recalculate_scores(exam_id):
            return jsonify({"ok": False, "exam_id": exam_id,
                            "error": "Kunci tersimpan. Sebagian nilai belum diperbarui. Gunakan Hitung Ulang Nilai."}), 409
    if autosave:
        return jsonify({"ok": True, "exam_id": exam_id})
    if not roster_locked and not changed_classes:
        targets = _sync_exam_targets(supabase, exam_id, data["class_ids"], request.form,
                                     year_id=exam_row.get("school_year_id") or active_year_id)
        if targets.get("error"):
            return _target_save_refused(exam_id, targets["error"])
    if pending_publication and not _activate_after_participants(
            supabase, exam_id, g.get("user_school_id"), pending_publication):
        return _target_save_refused(exam_id, "Peserta tersimpan, tetapi ujian masih draf. Coba publikasikan lagi.")
    # Same warning as the create door — a save that leaves the paper outside its
    # subject's weights is not silent, whichever door wrote it.
    _flash_weight_gap(grade_weighting.paper_weight_gap(
        supabase, g.get("user_school_id"), subject_id, grade_component_id,
        active_year_id))

    if _recalculate_scores(exam_id):
        flash("Ujian tersimpan. Sebagian nilai belum diperbarui. Gunakan Hitung Ulang Nilai.", "warning")
    log_activity("update", "exam", exam_id, new_data={"title": title, "status": data.get("status"),
                           "start_at": start_at, "total_points": points,
                           "teacher_id": exam_row["teacher_id"]}, user_id=g.user_id)
    # Everything the dashboard shows about this exam just changed — its key, its
    # question types, its status — and that page is cached for 20 seconds.
    _invalidate_teacher_dashboard(exam_row["teacher_id"])
    if action == "publish" and _wants_json():
        return jsonify({"ok": True, "redirect": _exam_list_url()})
    return redirect(_exam_list_url() if action in ("publish", "save_active") else f"/teacher/exams/{exam_id}")


@teacher_bp.route("/exams/<exam_id>/total-points", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def rescale_exam_points(exam_id):
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id, columns="id,teacher_id,school_id,total_points")
    if err:
        return err
    try:
        previous = exam_management.parse_points(request.form.get("previous_total_points"))
        points = exam_management.parse_points(request.form.get("total_points"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if previous != float(exam["total_points"]):
        return jsonify(error="Total poin sudah diubah. Muat ulang halaman dan periksa kembali."), 409
    updated = supabase.rpc("apply_exam_point_scale", {
        "paper_id": exam_id, "previous_points": previous, "new_points": points,
    }).execute().data
    if not updated:
        return jsonify(error="Total poin sudah diubah. Muat ulang halaman dan periksa kembali."), 409
    # The stored grades are percentages. Every released point score is calculated
    # from that percentage using the new denominator, so all results change together.
    log_activity("update", "exam", exam_id,
                 old_data={"total_points": previous}, new_data={"total_points": points},
                 user_id=g.user_id)
    _invalidate_teacher_dashboard()
    return jsonify(ok=True, total_points=points)


@teacher_bp.route("/exams/<exam_id>/preprocess-essays", methods=["POST"])
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
@open_year_required("exam_id")
def preprocess_exam_essays(exam_id):
    """Generate embeddings + rubric for all essay questions in an exam."""
    supabase = get_supabase()
    exam = supabase.table("exams").select("question_types,question_texts,question_rubrics,total_questions").eq("id", exam_id).single().execute().data
    if not exam:
        return jsonify({"error": "Exam not found"}), 404

    qtypes = exam.get("question_types") or {}
    total_q = exam.get("total_questions", 0)
    from app.services.ai_embedding import preprocess_exam_questions
    from app.services.rubric_generator import generate_rubric

    # Build questions list
    questions = []
    question_texts = exam.get("question_texts") or {}
    for i in range(total_q):
        qi = str(i)
        if is_essay(qtypes.get(qi)):
            text = question_texts.get(qi, "")
            rubric = generate_rubric(text)
            questions.append({"number": i + 1, "type": essay_marker(qtypes.get(qi)), "text": text, "rubric": rubric})

    result = preprocess_exam_questions(exam_id, questions, supabase)
    return jsonify({"success": True, **result})


@teacher_bp.route("/preview/<exam_id>")
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
def preview_exam(exam_id):
    supabase = get_supabase()
    res = row_or_none(supabase.table("exams").select("*").eq("id", exam_id).maybe_single().execute())
    if not res:
        return redirect("/teacher/exams")
    return render_template("teacher/preview_exam.html", exam=res)


@teacher_bp.route("/exams/<exam_id>/publish-exam", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
@open_year_required("exam_id")
def publish_exam(exam_id):
    supabase = get_supabase()
    supabase.table("exams").update({
        "is_published": True,
        "status": "active",
    }).eq("id", exam_id).execute()
    log_activity("publish", "exam", exam_id, user_id=g.user_id)
    return redirect(f"/teacher/preview/{exam_id}")


@teacher_bp.route("/exams/<exam_id>/upload-pdf", methods=["GET", "POST"])
@subscription_write_required
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
@open_year_required("exam_id")
def upload_exam_pdf(exam_id):
    supabase = get_supabase()
    if request.method == "GET":
        exam = supabase.table("exams").select("*").eq("id", exam_id).single().execute().data
        return render_template("teacher/upload_pdf.html", exam=exam)

    if "pdf" not in request.files:
        exam = supabase.table("exams").select("*").eq("id", exam_id).single().execute().data
        return render_template("teacher/upload_pdf.html", exam=exam, error="Pilih file PDF")

    file = request.files["pdf"]
    try:
        result = upload_pdf(file, exam_id)
    except ValueError as e:
        exam = supabase.table("exams").select("*").eq("id", exam_id).single().execute().data
        return render_template("teacher/upload_pdf.html", exam=exam, error=str(e))
    supabase.table("exams").update({
        "pdf_url": result["pdf_path"],
        "pdf_page_urls": result["page_urls"],
    }).eq("id", exam_id).execute()
    log_activity("upload", "exam", exam_id, new_data={"pages": len(result.get("page_urls", []))}, user_id=g.user_id)
    return redirect(f"/teacher/preview/{exam_id}")


@teacher_bp.route("/exams/<exam_id>/media", methods=["POST"])
@teacher_or_admin_required
@open_year_required("exam_id")
def upload_exam_media(exam_id):
    """Store one question's audio or video, and say where it went.

    The builder's upload control posts here. The reply is JSON, and it carries two
    different things on purpose: ``file`` is the storage path that gets saved into
    the paper's ``question_audio``, and ``url`` is an *app* URL the builder can
    preview with. A Storage URL is never returned to a page — a public link to the
    bucket is exactly the arrangement this replaces (see app/services/exam_media.py).

    Refusals are JSON with a sentence, and the status carries the distinction the
    builder needs to show it: 400 for no file, 413 for a file over the ceiling, 422
    for a file nobody could play, 403/404 for a paper the caller may not touch.
    Everything is judged *before* the bytes reach Storage, so a refused upload
    leaves nothing behind.

    Deliberately not gated on the school's subscription: this writes bytes to our
    own private bucket and nothing into a school's records. The paper write that
    makes such a file visible is gated as every other write is.
    """
    supabase = get_supabase()
    exam, denied = _guard_exam(supabase, exam_id, as_json=True)
    if denied:
        return denied

    kind = (request.form.get("kind") or "audio").strip().lower()
    upload = request.files.get("file")
    if not upload or not (upload.filename or "").strip():
        return jsonify({"error": "Tidak ada berkas yang diunggah"}), 400

    size = _upload_size(upload)
    spec = exam_media.KINDS.get(kind)
    if spec and size > spec["max_bytes"]:
        limit = spec["max_bytes"] // (1000 * 1000)
        return jsonify({"error": f"Berkas terlalu besar — batas {limit} MB"}), 413

    complaint = exam_media.validate_media_upload(kind, upload.filename,
                                                 upload.mimetype or "", size)
    if complaint:
        return jsonify({"error": complaint}), 422

    try:
        index = int(request.form.get("index") or 0)
    except (TypeError, ValueError):
        index = 0

    try:
        entry = exam_media.upload_media(supabase, exam_id=exam_id, index=index, kind=kind,
                                       file_obj=upload, filename=upload.filename,
                                       content_type=upload.mimetype or "", size=size)
    except Exception as exc:
        current_app.logger.error("media upload failed for exam %s: %s", exam_id, exc)
        return jsonify({"error": "Berkas gagal disimpan — coba lagi"}), 502

    entry["url"] = exam_media.media_url(entry["file"], subject=g.user_id, exam_id=exam_id)
    log_activity("upload", "exam", exam_id, new_data={"media": entry["file"]},
                 user_id=g.user_id)
    return jsonify(entry)


def _upload_size(storage) -> int:
    """The uploaded file's own length, not the request body's.

    `request.content_length` covers the whole multipart body — boundaries, headers
    and every other field — so judging a ceiling against it refuses a file that is
    inside the limit by a few hundred bytes. The stream is seekable (a spooled temp
    file, or an in-memory buffer for a small one), so its own length is read and the
    position restored for the read that follows.
    """
    try:
        stream = storage.stream
        position = stream.tell()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(position)
        return int(size)
    except Exception:
        return int(getattr(storage, "content_length", 0) or 0)


@teacher_bp.route("/exams")
@teacher_or_admin_required
def my_exams():
    school_admin = g.get("user_role") == "admin_sekolah"
    if school_admin and not g.get("user_school_id"):
        return _deny(NO_EXAM_ACCESS, True)
    return render_template("teacher/exams.html", **exam_list_context(school_admin=school_admin))


def exam_list_context(*, school_admin):
    supabase = get_supabase()
    sid = g.get("user_school_id")
    columns = (
        "id,teacher_id,title,subject,duration_minutes,total_questions,status,is_published,"
        "is_template,start_at,anti_cheat_enabled,require_seb,class_ids,question_types,answer_key"
    )
    query = supabase.table("exams").select(columns)
    if school_admin:
        query = query.eq("school_id", sid)
    else:
        query = query.eq("teacher_id", g.user_id)
    exams = []
    page_size = 500
    while True:
        offset = len(exams)
        page = (query.order("created_at", desc=True).order("id")
                .range(offset, offset + page_size - 1).execute().data or [])
        exams.extend(page)
        if len(page) < page_size:
            break
        query = supabase.table("exams").select(columns)
        query = query.eq("school_id", sid) if school_admin else query.eq("teacher_id", g.user_id)
    offset = exam_management.school_timezone_offset(supabase, sid, g.get("tz_offset", 7))
    exams = exam_management.order_exams(exams, offset)
    teachers = ({str(t["id"]): t["name"] for t in ta_service.staff_directory(supabase, sid)}
                if school_admin else {})
    # Which cards get the "no class" badge. Computed here rather than in the
    # template because `class_ids` arrives as jsonb — a JSON *string* is truthy in
    # Jinja, so `{% if not exam.class_ids %}` would miss exactly the empty case it
    # is there to catch.
    unassigned_ids = {e["id"] for e in exams if _needs_class_assignment(e)}
    # Which cards get the "two-letter key" badge, and the way into the review panel.
    # Computed here for the same reason as the set above: the review panel has to be
    # reachable from the page a teacher is already looking at, not only from a URL
    # nobody told them about.
    ambiguous_ids = {e["id"] for e in exams if _has_ambiguous_key(e)}
    # The allowance the page prints, from the same reader the refusal is made of:
    # "0 ujian tersisa" on the page a teacher starts a paper from, rather than after a
    # save that failed. Two reads (the plan, then this year's papers), not one per row.
    quota = exam_quota(g.get("user_school_id"))
    return dict(exams=exams, unassigned_ids=unassigned_ids, ambiguous_ids=ambiguous_ids,
                exam_quota=quota, school_admin=school_admin, teacher_names=teachers)


#: The three sizes a paper is checked at, and each one's two orientations. A real
#: frame at the real width, never a scaled-down picture of one: the regressions a
#: teacher is looking for (a table that squeezes, a formula that wraps, a toolbar
#: that collides) only appear at the width they happen at. 768 is not arbitrary —
#: it is exactly Tailwind's `md` breakpoint, the width at which a layout switches
#: to its wide form, and it is the tablet's own portrait width.
PREVIEW_DEVICES = (
    {"key": "laptop", "id": "Laptop", "en": "Laptop",
     "portrait": (1366, 768), "landscape": (1366, 768), "rotatable": False},
    {"key": "tablet", "id": "Tablet", "en": "Tablet",
     "portrait": (768, 1024), "landscape": (1024, 768), "rotatable": True},
    {"key": "phone", "id": "HP", "en": "Phone",
     "portrait": (375, 812), "landscape": (812, 375), "rotatable": True},
)


@teacher_bp.route("/exams/<exam_id>/preview")
@teacher_or_admin_required
def exam_preview(exam_id):
    """The pupil's view of one paper, in the frames a pupil might hold.

    The page is only frames and switches; the paper inside them is rendered by
    `exam_preview_paper`, which is where the promise that this creates nothing is
    kept. This door reads a title and nothing else.
    """
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id,
                            columns="id,title,teacher_id,school_id,total_questions,pdf_url",
                            as_json=_wants_json(), access=ACCESS_READ)
    if err:
        return err
    return render_template(
        "teacher/exam_preview.html",
        exam=exam,
        devices=[dict(d) for d in PREVIEW_DEVICES],
        paper_url=url_for("teacher.exam_preview_paper", exam_id=exam_id),
        can_rebuild_pdf=bool(exam.get("pdf_url")) and can_manage_exam(
            g.user_id, g.get("user_role"), g.get("user_school_id"), exam),
    )


@teacher_bp.route("/exams/<exam_id>/preview/paper")
@teacher_or_admin_required
def exam_preview_paper(exam_id):
    """The real pupil page, rendered for its author — and *only* rendered.

    The teacher's preview has to be the pupil's page, not a mock-up of it, or it
    stops being evidence: same template, same question types, same media, same
    navigation. What it must never be is a **sitting**, so this door does none of
    the four things the pupil's door does on the way in:

    * it does not call `open_sitting`, so **no attempt row is created** and a
      preview can never count against `max_attempts`;
    * it does not write `exam_target_student`, so a preview cannot enrol anybody;
    * it does not issue a recovery code, and does not call `ensure_page_thumbs`;
    * it arms nothing — the template is handed `preview=True`, which is what stops
      it starting the clock, the heartbeat, the periodic sync, the tab watch and
      the anti-cheat ladder (see the gates in `student/take_exam.html`).

    The permission is the same one every other teacher door on a paper uses
    (`_guard_exam` → `can_manage_exam`): the author, or the school's own admin —
    nobody else's paper, and no other school's.

    Renders read-only. There is no write in this function, which is the property
    `test_exam_preview.py` asserts against a supabase that records every call.
    """
    from app.services.anti_cheat_service import (
        AWAY_GRACE_CHANCES, AWAY_GRACE_SECONDS,
    )

    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id, columns="*", as_json=_wants_json(),
                            access=ACCESS_READ)
    if err:
        return err
    # JSON columns arrive as text often enough that the pupil's door parses them
    # the same way — and a preview of a paper whose question types failed to parse
    # would be a preview of nothing at all.
    for field in ("question_types", "answer_key", "question_weights", "question_pages",
                  "pdf_page_urls", "question_audio", "question_stimuli"):
        value = exam.get(field)
        if isinstance(value, str):
            try:
                exam[field] = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                exam[field] = {}
    # The answer key never reaches the page, and what a pairing question *is*
    # allowed to show is decided in one place (`public_options`) — the same place
    # the pupil's door asks, so the preview cannot be the one page that leaks a key.
    qtypes = exam.get("question_types") or {}
    answer_key = exam.get("answer_key") or {}
    question_options = {}
    for i in range(exam.get("total_questions") or 0):
        public = public_options(qtypes.get(str(i)), answer_key.get(str(i)))
        if public:
            question_options[str(i)] = public
    safe_exam = {k: v for k, v in exam.items() if k != "answer_key"}
    # The pupil's own media, signed for *this* teacher and this paper. A read: it
    # signs a URL, it does not move a play count — the count is charged by
    # `/student/media-play`, which the preview never calls (`mediaClaim` returns
    # before it speaks when `window.SG_EXAM_PREVIEW` is true).
    safe_exam["question_audio"] = exam_media.with_media_urls(
        safe_exam.get("question_audio"), subject=g.user_id, exam_id=exam_id)
    return render_template(
        "student/take_exam.html",
        preview=True,
        exam=safe_exam,
        # The switches the page reads even in preview (they are interpolated as
        # bare numbers, so leaving them out would be a broken script rather than a
        # missing detail). They describe the paper's policy, which is exactly what
        # a teacher is previewing.
        anti_cheat_config=json.dumps({
            "anti_cheat_enabled": bool(exam.get("anti_cheat_enabled")),
            "away_grace_seconds": AWAY_GRACE_SECONDS,
            "away_grace_chances": AWAY_GRACE_CHANCES,
        }),
        exam_started_at=None,
        recovery_code="",
        question_options=question_options,
        # No deadline and no seconds left: the clock on a preview shows the paper's
        # duration and nothing counts it. `deadline_reason` says so, so the page can
        # label itself rather than leaving a stopped clock to be read as a fault.
        deadline=None,
        deadline_reason="preview",
        seconds_left=None,
        window_end=None,
        away_grace_seconds=AWAY_GRACE_SECONDS,
        away_grace_chances=AWAY_GRACE_CHANCES,
        student_name=(g.get("user_name") or ""),
        student_class_label="",
        student_key=g.user_id,
        media_used={},
    )


@teacher_bp.route("/exams/<exam_id>/toggle-status", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def toggle_exam_status(exam_id):
    supabase = get_supabase()
    # require_school_access let a colleague in the same school deactivate an exam —
    # mid-session, with students still working. Owner or school admin only now, and
    # the status comes back with the permission check, so it is still one query.
    exam, err = _guard_exam(supabase, exam_id, columns="id,teacher_id,school_id,status",
                            as_json=_wants_json())
    if err:
        return err
    new_status = "draft" if exam["status"] == "active" else "active"
    supabase.table("exams").update({"status": new_status}).eq("id", exam_id).execute()
    _invalidate_teacher_dashboard()
    if request.headers.get("Accept", "") == "application/json" or request.is_json:
        return jsonify({"success": True, "status": new_status})
    return redirect(request.referrer or "/teacher/exams")


@teacher_bp.route("/exams/<exam_id>/toggle-visibility", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def toggle_exam_visibility(exam_id):
    supabase = get_supabase()
    # Withdrawing an exam from students is equally consequential, so it follows the
    # same rule as status — and reuses the row the check already loaded.
    exam, err = _guard_exam(supabase, exam_id,
                            columns="id,teacher_id,school_id,is_published",
                            as_json=_wants_json())
    if err:
        return err
    new_val = not exam["is_published"]
    supabase.table("exams").update({"is_published": new_val}).eq("id", exam_id).execute()
    _invalidate_teacher_dashboard()
    if request.headers.get("Accept", "") == "application/json" or request.is_json:
        return jsonify({"success": True, "is_published": new_val})
    return redirect(request.referrer or "/teacher/exams")


@teacher_bp.route("/exams/<exam_id>/delete", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def delete_exam(exam_id):
    supabase = get_supabase()
    # This cascades: violations, access codes, analytics cache, every submission,
    # then the exam. require_school_access meant any teacher at the school could
    # erase a colleague's whole assessment. Owner or school admin only.
    _, err = _guard_exam(supabase, exam_id, as_json=_wants_json())
    if err:
        return err
    if exam_management.has_sittings(supabase, exam_id):
        return _deny(exam_management.SITTING_LOCKED, _wants_json(), _exam_list_url())
    try:
        supabase.table("exams").delete(returning="minimal").eq("id", exam_id).execute()
    except Exception as exc:
        if "exam_sitting_started" in str(exc):
            return _deny(exam_management.SITTING_LOCKED, _wants_json(), _exam_list_url())
        raise
    _invalidate_teacher_dashboard()
    log_activity("delete", "exam", exam_id, user_id=g.user_id)
    if request.headers.get("Accept", "") == "application/json" or request.is_json:
        return jsonify({"success": True})
    return redirect(_exam_list_url())


@teacher_bp.route("/exams/<exam_id>/duplicate", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def duplicate_exam(exam_id):
    supabase = get_supabase()
    # Copies the exam including its answer key, so it follows the same rule and
    # reuses the row the permission check loaded.
    src_exam, err = _guard_exam(supabase, exam_id, columns="*", as_json=_wants_json(),
                                redirect_to="/teacher/exams")
    if err:
        return err
    try:
        exam = src_exam
        import copy, uuid
        new_data = {k: v for k, v in exam.items() if k not in ("id", "created_at", "updated_at")}
        new_data["title"] = exam["title"] + " (salinan)"
        new_data["status"] = "draft"
        new_data["is_published"] = False
        new_data["is_template"] = False
        new_data["source_exam_id"] = exam_id
        # `new_data` carries the *source's* `school_id`, and that is the point: the
        # copy belongs to the school the original belongs to, which `_guard_exam`
        # has already proven is the school this request is acting in. A copy filed
        # under the caller's own school instead would be a cross-school copy — the
        # paper the teacher may not even open, duplicated into a school that never
        # set it.
        # A copy is this year's paper, not the year it was copied from.
        new_data["school_year_id"] = (ta_service.active_school_year(
            supabase, g.get("user_school_id")) or {}).get("id")
        new_exam = supabase.table("exams").insert(new_data).execute()
        new_id = new_exam.data[0]["id"]
        # The copy's uploaded media moves with it, so re-saving the duplicate does
        # not drop it on the floor.
        relocated = _relocate_question_media(supabase, exam_id, new_id,
                                             new_data.get("question_audio"))
        if relocated != new_data.get("question_audio"):
            try:
                supabase.table("exams").update({"question_audio": relocated}).eq("id", new_id).execute()
            except Exception as exc:
                current_app.logger.warning("could not repoint the duplicate's media: %s", exc)
        log_activity("duplicate", "exam", new_id, new_data={"source": exam_id, "title": new_data["title"]}, user_id=g.user_id)
        flash("Ujian berhasil digandakan. Silakan edit sesuai kebutuhan.", "success")
        return redirect(f"/teacher/exams/{new_id}")
    except Exception as e:
        flash(f"Gagal menggandakan: {failure.sentence(e)}", "error")
        return redirect("/teacher/exams")


def _marks_from_form(stored, form) -> tuple[bool, dict, list[str]]:
    """Merge the per-question marks this page posted (`points_<n>`) into the stored map.

    Real form fields rather than one JSON blob on purpose: the blob needs a script
    to assemble it, and a page that can only save with scripting on is a page half
    its users cannot save. An empty box **clears** the question's own marks — that
    is the delete half of the CRUD — while invalid or non-finite values are refused.
    """
    base = {}
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except (json.JSONDecodeError, TypeError):
            stored = {}
    if isinstance(stored, dict):
        base = {str(k): v for k, v in stored.items()}

    changed = False
    refused: list[str] = []
    for key, raw in form.items():
        if not key.startswith("points_"):
            continue
        index = key[len("points_"):]
        if not index.isdigit():
            continue
        text = (raw or "").strip().replace(",", ".")
        if not text:
            if index in base:
                base.pop(index, None)
                changed = True
            continue
        try:
            points = float(text)
        except ValueError:
            refused.append(index)
            continue
        if not math.isfinite(points):
            refused.append(index)
            continue
        if base.get(index) != points:
            base[index] = points
            changed = True
    return changed, base, refused


def _references_from_form(stored, form) -> tuple[bool, dict]:
    """Merge the essay reference answers this page posted (`refkey_<n>`).

    The reference lives in `exams.question_rubrics`, which is the column the AI
    grader already reads as `rubric` — so a key typed here is a key the model is
    given as the thing to compare an answer against, in the same request, with no
    second path to keep in step. It is *context*, not an instruction: the prompt
    builder (`ai_grading_prompt`) renders it in its own section, apart from the
    pupil's answer and from the teacher's own criteria.
    """
    base = {}
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except (json.JSONDecodeError, TypeError):
            stored = {}
    if isinstance(stored, dict):
        base = {str(k): v for k, v in stored.items()}

    changed = False
    for key, raw in form.items():
        if not key.startswith("refkey_"):
            continue
        index = key[len("refkey_"):]
        if not index.isdigit():
            continue
        text = (raw or "").strip()[:4000]
        if not text:
            if index in base:
                base.pop(index, None)
                changed = True
            continue
        if base.get(index) != text:
            base[index] = text
            changed = True
    return changed, base


def _refresh_after_key_change(exam, *, notify=True):
    exam_id = exam["id"]
    try:
        failed = _recalculate_scores(exam_id)
    except Exception:
        failed = True
        logger.exception("could not recalculate exam %s after a key edit", exam_id)
    _invalidate_teacher_dashboard(exam.get("teacher_id"))
    if not notify:
        return not failed
    if failed:
        flash("Kunci tersimpan. Sebagian nilai belum diperbarui. Gunakan Hitung Ulang Nilai.", "warning")
    else:
        flash("Kunci jawaban berhasil disimpan & nilai diperbarui!", "success")


def _answer_key_workbook_post(supabase, exam):
    from app.services import answer_key_exchange as exchange

    action = request.form.get("xlsx_action")
    source = action in ("source_preview", "source_apply")
    signer = URLSafeTimedSerializer(current_app.secret_key,
                                    salt="answer-key-source" if source else "answer-key-xlsx")
    scope = [str(g.user_id), exchange.revision(exam)]
    exam_id = exam["id"]
    editor = url_for("teacher.answer_keys", exam_id=exam_id)
    try:
        if action in ("preview", "source_preview"):
            upload = request.files.get("workbook")
            if not upload or not upload.filename:
                raise ValueError("Pilih file kunci jawaban untuk diunggah.")
            raw = upload.read(exchange.MAX_UPLOAD + 1)
            evidence, warnings = {}, []
            if source:
                from app.services import answer_key_source_import as source_import
                filename = upload.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                found = (source_import.read_workbook_source(raw, exam) if filename.lower().endswith(".xlsx")
                         else source_import.read_source(raw, filename, exam,
                                                        request.form.get("ocr_language", "ind")))
                answers, issues, evidence, warnings = found.answers, found.issues, found.evidence, found.warnings
            else:
                answers, issues = exchange.read_import(raw, exam)
                filename = ""
            _, _, proposed = exchange.changes(exam, answers)
            types = exchange.question_types_for_exam(exam)
            current = exchange.mapping(exam.get("answer_key"))
            refs = exchange.mapping(exam.get("question_rubrics"))
            absent = [i + 1 for i in range(len(types)) if str(i) not in answers]
            unresolved = [n for n in absent if (
                not str(refs.get(str(n - 1)) or "").strip() if exchange.qt.is_essay(types[n - 1])
                else exchange.qt.key_state(types[n - 1], current.get(str(n - 1))) != exchange.qt.KEY_SET
            )]
            ticket = signer.dumps([scope, answers]) if proposed and not issues else None
            if ticket and len(ticket) > 400_000:
                issues.append("Impor terlalu besar. Isi sebagian baris saja, lalu unduh paket baru setelah menyimpan.")
                ticket = None
            return render_template("teacher/answer_key_workbook_preview.html", exam=exam,
                                   proposed=proposed, issues=issues, ticket=ticket,
                                   visuals=exchange.preview_visuals(proposed) if ticket else {},
                                   source=source, filename=filename, evidence=evidence, warnings=warnings,
                                   matched=len(answers), total=len(types), absent=absent, unresolved=unresolved)
        if action not in ("apply", "source_apply"):
            raise ValueError("Tindakan impor tidak dikenal.")
        preview_scope, answers = signer.loads(request.form.get("ticket", ""), max_age=1800)
        if preview_scope != scope:
            raise ValueError("Ujian berubah sejak pratinjau. Buka ujian versi terbaru dan ulangi impor.")
        if source:
            now = datetime.now(timezone.utc)
            start = exam_window.parse_dt(exam.get("start_at"))
            end = exam_window.parse_dt(exam.get("end_at"))
            if exam.get("is_published"):
                if (start or end) and (not start or start <= now + timedelta(minutes=20)) and (not end or end >= now):
                    raise ValueError("Jadwal ujian sedang berjalan atau akan mulai. Simpan setelah sesi selesai.")
                try:
                    sitting = (supabase.table("submissions").select("id").eq("exam_id", exam_id)
                               .eq("status", "draft").gte("updated_at", (now - timedelta(minutes=5)).isoformat())
                               .limit(1).execute().data)
                except Exception as exc:
                    raise ValueError("Status sesi murid tidak dapat dipastikan. Coba lagi setelah ujian.") from exc
                if sitting:
                    raise ValueError("Masih ada sesi murid yang aktif. Simpan setelah sesi selesai.")
            selected = set(request.form.getlist("include"))
            if request.form.get("source_reviewed") != "yes" or not selected or not selected <= answers.keys():
                raise ValueError("Centang jawaban yang sudah dicocokkan dengan sumber sebelum menyimpan.")
            answers = {i: answers[i] for i in selected}
        keys, rubrics, proposed = exchange.changes(exam, answers)
        if not proposed:
            raise ValueError("Tidak ada perubahan kunci untuk disimpan.")

        updates = {}
        if keys:
            updates["answer_key"] = json.dumps({**_as_dict(exam.get("answer_key")), **keys})
        if rubrics:
            updates["question_rubrics"] = json.dumps({**_as_dict(exam.get("question_rubrics")), **rubrics})
        # The exams trigger advances updated_at on every write. Use it as the
        # compare-and-swap condition after verifying the full preview fingerprint.
        previous = exam.get("updated_at")
        updates["updated_at"] = datetime.now(timezone.utc).isoformat()
        write = supabase.table("exams").update(updates).eq("id", exam_id)
        write = write.eq("updated_at", previous) if previous else write.is_("updated_at", "null")
        if not write.execute().data:
            raise ValueError("Ujian berubah saat menyimpan. Buka ujian versi terbaru dan ulangi impor.")
        _refresh_after_key_change(exam)
    except BadData:
        flash("Pratinjau kedaluwarsa. Unggah ulang file sumber.", "error")
    except ValueError as exc:
        flash(failure.sentence(exc), "error")
    return redirect(editor)


@teacher_bp.route("/exams/<exam_id>/answer-keys", methods=["GET", "POST"])
@teacher_or_admin_required
@open_year_required("exam_id")
def answer_keys(exam_id):
    supabase = get_supabase()
    # This page IS the answer key, so it follows the same rule as the grading
    # queue, and reuses the row the check loaded.
    exam, err = _guard_exam(supabase, exam_id, columns="*", as_json=_wants_json())
    if err:
        return err
    if not exam:
        flash("Ujian tidak ditemukan", "error")
        return redirect("/teacher/exams")

    from app.services import answer_key_exchange as exchange
    from app.services import answer_key_sharing as sharing

    download = request.args.get("download", "")
    if request.method == "GET" and download == "web":
        try:
            return sharing.preview(exam)
        except ValueError as exc:
            flash(failure.sentence(exc), "error")
            return redirect(url_for("teacher.answer_keys", exam_id=exam_id))

    if request.method == "GET" and download in (
        "xlsx-package", "xlsx-template", "saved-xlsx", "saved-pdf", "saved-docx", "saved-md", "saved-qmd", "saved-zip",
    ):
        try:
            language = request.args.get("language", "id")
            if download.startswith("saved-"):
                from app.services import answer_key_report

                format_name = download.removeprefix("saved-")
                payload = answer_key_report.export(
                    exam, format_name, pdf_service.local_path_for_url(exam.get("pdf_url")))
                mimetype = answer_key_report.MIME_TYPES[format_name]
                filename = f"Soal_dan_Jawaban_{exam_id[:8]}.{format_name}"
            elif download == "xlsx-template":
                payload = exchange.export_workbook(exam, language)
                mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                filename = exchange.TEMPLATE_NAMES[language]
            else:
                payload = exchange.export_package(
                    exam, pdf_service.local_path_for_url(exam.get("pdf_url")), language)
                mimetype = "application/zip"
                filename = f"Kunci_Jawaban_{exam_id[:8]}_{language.upper()}.zip"
        except ValueError as exc:
            flash(failure.sentence(exc), "error")
            return redirect(url_for("teacher.answer_keys", exam_id=exam_id))
        except OSError:
            logger.exception("could not read exam source for answer key download %s", exam_id)
            flash("Dokumen soal tidak bisa dibaca. Coba unduh lagi.", "error")
            return redirect(url_for("teacher.answer_keys", exam_id=exam_id))
        response = send_file(payload, mimetype=mimetype, as_attachment=True, download_name=filename)
        response.cache_control.private = True
        response.cache_control.no_store = True
        return response

    if request.method == "POST" and "share_action" in request.form:
        action = request.form["share_action"]
        if action == "private":
            sharing.revoke(supabase, exam_id)
        elif action == "public":
            from app.services import answer_key_report

            try:
                answer_key_report.render_report(exam, lambda *_: None)
            except ValueError as exc:
                flash(failure.sentence(exc), "error")
            else:
                sharing.publish(supabase, exam_id)
        else:
            return "Unknown share action", 400
        return redirect(url_for("teacher.answer_keys", exam_id=exam_id))

    if request.method == "POST" and "xlsx_action" in request.form:
        return _answer_key_workbook_post(supabase, exam)

    if request.method == "POST":
        answer_key = request.form.get("answer_key", "{}")
        try:
            answer_key = json.loads(answer_key)
        except json.JSONDecodeError:
            answer_key = {}
        qtypes = _as_dict(exam.get("question_types"))
        stored = _as_dict(exam.get("answer_key"))
        # This page edits choice keys. It used to write `essay` over every other
        # question it did not understand — which is now a matching question's pairs
        # and the sequence a drag & drop or ordering question asks for — so saving a
        # letter here destroyed a key the builder had set. Merge instead, and keep
        # what the form did not have a control for.
        merged = dict(stored)
        # A question that takes one answer cannot hold two. This page's own control
        # is a radio for such a question, so a set here means a hand-made request or
        # a page loaded before the question's type changed — and writing it would
        # re-create the very ambiguity the exception exists to remove. Refuse it,
        # name the question, and point at the two honest ways out rather than
        # trimming a letter the teacher did not ask to drop.
        refused = []
        for k, v in answer_key.items():
            qtype = qtypes.get(str(k))
            # This page edits a choice key and a short answer's key. A short answer
            # belongs here because its key is one value with a tolerance — the
            # thing a teacher comes to this page to correct after a review flag
            # fired — where a matching question's pairs and a grid's rows are a
            # structure written in the builder. The split is by *shape*, not by
            # type age.
            if is_objective(qtype) and question_kind(qtype) not in (KIND_CHOICE, KIND_NUMERIC):
                continue
            if choice_mode(qtype) == CHOICE_MODE_SINGLE and len(answer_letters(v)) > 1:
                refused.append(int(k) + 1 if str(k).isdigit() else k)
                continue
            merged[str(k)] = normalise_key(qtype, v)
        answer_key = merged
        # ── Marks and the essay reference key ────────────────────────────────
        # Both live beside the choice keys on this page, because both answer the
        # same question a teacher asks here — "what is this question worth, and
        # what counts as a right answer?" — and because a second page for them is
        # a second place they can disagree.
        marks_changed, marks, bad_marks = _marks_from_form(
            exam.get("question_weights"), request.form)
        refs_changed, references = _references_from_form(
            exam.get("question_rubrics"), request.form)

        # A save that changes nothing writes nothing. The page posts only the
        # questions a teacher actually edited, so an untouched form arrives with
        # an empty payload, `merged` comes out equal to what is stored, and this
        # becomes a read. Without the guard, opening the page and clicking Save
        # would rewrite the key and re-grade every submission for no change —
        # the load that a 1 vCPU box feels most during a run of papers.
        updates = {}
        if answer_key != stored:
            updates["answer_key"] = json.dumps(answer_key)
        if marks_changed:
            updates["question_weights"] = json.dumps(marks)
        if refs_changed:
            updates["question_rubrics"] = json.dumps(references)
        autosave = request.form.get("autosave") == "1"
        if autosave and (bad_marks or refused):
            return jsonify(ok=False), 422
        if updates:
            supabase.table("exams").update(updates).eq("id", exam_id).execute()
            if autosave:
                return jsonify(ok=True, recalculated=_refresh_after_key_change(exam, notify=False))
            _refresh_after_key_change(exam)
        elif autosave:
            return jsonify(ok=True)
        else:
            flash("Tidak ada perubahan pada kunci jawaban.", "success")
        if refused:
            flash(
                "Soal " + ", ".join(str(i) for i in refused)
                + " hanya menerima satu jawaban, jadi kunci berisi beberapa huruf tidak "
                "disimpan. Pilih satu huruf saja, atau aktifkan pengecualian \"lebih dari "
                "satu jawaban benar\" lewat Tinjau Kunci Ganda bila soal itu memang punya "
                "beberapa jawaban.",
                "error",
            )
        if bad_marks:
            flash(
                "Poin maksimal soal " + ", ".join(sorted(bad_marks, key=int))
                + " tidak disimpan: masukkan angka yang valid.",
                "error",
            )
        return redirect(f"/teacher/exams/{exam_id}/answer-keys")

    # GET: build question list from question_types
    qtypes = _as_dict(exam.get("question_types"))
    akey = _as_dict(exam.get("answer_key"))
    # The page also edits what each question is worth and the reference answer an
    # essay is compared against, so both are read here — one row per question, the
    # same shape the rest of the page already uses.
    weights = exam.get("question_weights") or {}
    rubrics = exam.get("question_rubrics") or {}
    if isinstance(weights, str):
        try: weights = json.loads(weights)
        except (json.JSONDecodeError, TypeError): weights = {}
    if isinstance(rubrics, str):
        try: rubrics = json.loads(rubrics)
        except (json.JSONDecodeError, TypeError): rubrics = {}
    if not isinstance(weights, dict):
        weights = {}
    if not isinstance(rubrics, dict):
        rubrics = {}
    questions = []
    for i in sorted(qtypes.keys(), key=int):
        idx = str(i)
        qtype = qtypes[idx]
        k = akey.get(idx)
        questions.append({
            "index": int(idx),
            "type": qtype,
            # What this question is worth, or None when the app's default
            # distribution is still in charge. An explicit zero is preserved.
            "points": weights.get(idx),
            # The reference answer for a question the AI grades. Empty is the
            # normal state for an objective question.
            "reference": rubrics.get(idx, "") or "",
            "graded_by_ai": bool(is_essay(qtype)),
            # The family and the readable key are computed here so the page never
            # has to compare a type name to decide what it is looking at.
            "kind": question_kind(qtype),
            "answer_text": describe_answer(qtype, k),
            "key": k,
            "is_bonus": k == "bonus",
            "is_multi": isinstance(k, list),
            # Which control this question gets, and whether its stored key disagrees
            # with it. The mode comes from the *type*, never from the stored value —
            # a single-answer question whose key happens to hold two letters must
            # still be shown as a radio, because that is the question the paper asks.
            "mode": choice_mode(qtype),
            "drift": key_mode_drift(qtype, k),
            # What the stored key *is* for this question: readable, nothing, or
            # something this question can no longer read (a structural edit left
            # it behind). The page seeds a stale key empty and warns, rather than
            # showing it as a key or quietly deleting it.
            "key_state": key_state(qtype, k),
            "is_stale": key_state(qtype, k) == KEY_STALE,
        })

    return render_template("teacher/answer_keys.html", exam=exam, questions=questions,
                           option_letters=list(CHOICE_OPTIONS), workbook_prompts=exchange.conversion_prompts(exam),
                           share_token=sharing.token_for_exam(supabase, exam_id))


#: The two resolutions a single-answer question with a multi-letter key can be
#: taken to. Named here so the GET that prints them and the POST that accepts one
#: cannot disagree about the spelling of an action.
RESOLUTION_ALLOW_MULTI = "multi"
RESOLUTION_SINGLE = "single"


def _ambiguous_questions(exam: dict) -> list[int]:
    """The indices of this exam's single-answer questions holding more than one letter.

    Thin on purpose: the selection is `question_types.ambiguous_choice_keys`, the
    same function the dashboard card counts with, so a question cannot be flagged on
    one page and invisible on the other.
    """
    return ambiguous_choice_keys(exam.get("question_types"), exam.get("answer_key"))


def _teacher_exams_for_review(supabase):
    """The teacher's own papers (or the school's, for an admin) and nothing else.

    The same scoping the exams list uses — one place, so the review panel cannot
    become a window onto somebody else's keys.
    """
    columns = "id,title,subject,question_types,answer_key,total_questions,created_at"
    if g.get("user_role") == "admin_sekolah" and g.get("user_school_id"):
        query = supabase.table("exams").select(columns).eq("school_id", g.get("user_school_id"))
    else:
        query = supabase.table("exams").select(columns).eq("teacher_id", g.user_id)
    return query.order("created_at", desc=True).execute().data or []


@teacher_bp.route("/answer-key-review")
@teacher_or_admin_required
def answer_key_review():
    """The old-data panel: which of my papers have a two-letter key on a one-answer question.

    This state could only be produced before the exception existed — a key that told
    the grader "one of these" on a question that says "pick one" — and it is not
    repaired automatically, because the stored key cannot say whether the paper meant
    "all of these" or one of them. Only the owner can. So the panel's job is to find
    them and name them, and to leave the decision where it belongs.
    """
    supabase = get_supabase()
    rows = []
    for exam in _teacher_exams_for_review(supabase):
        indices = _ambiguous_questions(exam)
        if indices:
            rows.append({"exam": exam, "indices": indices})
    return render_template("teacher/answer_key_review.html", rows=rows, detail=None)


@teacher_bp.route("/answer-key-review/<exam_id>")
@teacher_or_admin_required
def answer_key_review_exam(exam_id):
    """One paper's ambiguous questions, each with what every resolution would cost.

    The number a teacher is deciding on is \"who moves, and by how far\", so it is
    computed *before* the save, by `exam_scoring` — the same arithmetic the save then
    writes with. A preview that computed a mark its own way would be a second opinion
    about the teacher's own paper.
    """
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id, columns="*")
    if err:
        return err
    _json_fields(exam)
    parts = exam_scoring.exam_parts(exam)
    subs = exam_scoring.load_marked(supabase, exam_id)
    questions = []
    for index in _ambiguous_questions(exam):
        key = str(index)
        stored = parts.answer_key.get(key)
        letters = sorted(answer_letters(stored))
        resolutions = []
        # Keeping every letter means the question has to *become* the exception:
        # under the single-answer rule the grader reads a list as "any of these",
        # which is not what the teacher is being asked to confirm.
        types, keys = exam_scoring.after_edit(parts, index, MCQ_MULTI, stored)
        resolutions.append({
            "kind": RESOLUTION_ALLOW_MULTI,
            "keep": stored,
            "impact": exam_scoring.key_change_impact(
                subs, parts=parts, question_types=types, answer_key=keys),
        })
        for letter in letters:
            _types, keys = exam_scoring.after_edit(parts, index, MCQ, letter)
            resolutions.append({
                "kind": RESOLUTION_SINGLE,
                "keep": letter,
                "impact": exam_scoring.key_change_impact(
                    subs, parts=parts, question_types=_types, answer_key=keys),
            })
        questions.append({"index": index, "stored": stored, "letters": letters,
                          "resolutions": resolutions})
    detail = {"exam": exam, "questions": questions, "attempts": len(subs)}
    return render_template("teacher/answer_key_review.html", rows=[], detail=detail)


@teacher_bp.route("/answer-key-review/<exam_id>/apply", methods=["POST"])
@teacher_or_admin_required
@open_year_required("exam_id")
def answer_key_review_apply(exam_id):
    """Save the corrected key and regrade the submitted papers."""
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id, columns="*")
    if err:
        return err
    _json_fields(exam)
    qtypes = dict(exam.get("question_types") or {})
    stored = dict(exam.get("answer_key") or {})
    index = str(request.form.get("index") or "")
    resolution = request.form.get("resolution") or ""
    # The question has to still be in the state this panel exists for. Between the
    # page load and this request another tab may have resolved it, and applying a
    # resolution to a question that no longer needs one would write a type or a key
    # nobody asked to change.
    if index not in qtypes or key_mode_drift(qtypes.get(index), stored.get(index)) != KEY_MODE_LOST:
        flash("Soal itu tidak lagi memiliki kunci ganda.", "error")
        return redirect(f"/teacher/answer-key-review/{exam_id}")
    letters = sorted(answer_letters(stored.get(index)))
    old_value = stored.get(index)
    old_type = qtypes.get(index)
    if resolution == RESOLUTION_ALLOW_MULTI:
        qtypes[index] = MCQ_MULTI
        kept = old_value
    elif resolution == RESOLUTION_SINGLE:
        kept = str(request.form.get("key") or "").strip().upper()
        if kept not in letters:
            flash("Pilih salah satu huruf yang ada di kunci lama.", "error")
            return redirect(f"/teacher/answer-key-review/{exam_id}")
        stored[index] = kept
    else:
        flash("Penyelesaian itu tidak dikenal.", "error")
        return redirect(f"/teacher/answer-key-review/{exam_id}")
    supabase.table("exams").update({
        "question_types": json.dumps(qtypes),
        "answer_key": json.dumps(stored),
    }).eq("id", exam_id).execute()
    log_activity("resolve_ambiguous_key", "exam", exam_id,
                 old_data={"index": index, "question_type": old_type, "answer_key": old_value},
                 new_data={"index": index, "question_type": qtypes.get(index),
                           "answer_key": stored.get(index), "resolution": resolution},
                 user_id=g.user_id)
    _invalidate_teacher_dashboard()
    failed = _recalculate_scores(exam_id)
    log_activity("recompute", "exam", exam_id,
                 new_data={"index": index, "reason": "resolve_ambiguous_key"},
                 user_id=g.user_id)
    if not notify:
        return not failed
    if failed:
        flash("Kunci tersimpan. Sebagian nilai belum diperbarui. Gunakan Hitung Ulang Nilai.", "warning")
    else:
        flash("Kunci diperbarui dan skor murid dihitung ulang.", "success")
    return redirect(f"/teacher/answer-key-review/{exam_id}")


@teacher_bp.route("/scan")
@teacher_or_admin_required
def scan_page():
    supabase = get_supabase()
    res = supabase.table("exams").select("*").eq("teacher_id", g.user_id).execute()
    students = supabase.table("profiles").select("id,full_name,phone").eq("role", "murid").execute()
    return render_template("teacher/scan.html", exams=res.data, students=students.data,
                           login_door=login_door_for("guru", request.path))


@teacher_bp.route("/retractions")
@teacher_or_admin_required
def retraction_requests():
    supabase = get_supabase()
    exam_query = supabase.table("exams").select("id")
    school_id = g.get("user_school_id")
    if g.get("user_role") == "admin_sekolah":
        if not school_id:
            return render_template("teacher/retractions.html", requests=[]), 403
        exam_query = exam_query.eq("school_id", school_id)
    else:
        exam_query = exam_query.eq("teacher_id", g.user_id)
    exam_ids = [exam["id"] for exam in exam_query.execute().data or []]
    requests = []
    for start in range(0, len(exam_ids), 100):
        exam_batch = exam_ids[start:start + 100]
        offset = 0
        while True:
            subs = (
                supabase.table("submissions")
                .select("id,answers,exams(title),profiles(full_name)")
                .in_("exam_id", exam_batch).in_("status", ["draft", "submitted"])
                .order("id").offset(offset).limit(100).execute().data or []
            )
            for sub in subs:
                pending = _pending_retraction(sub.get("answers"))
                if pending:
                    requests.append({
                        "id": sub["id"],
                        "exam_title": (sub.get("exams") or {}).get("title", "-"),
                        "student_name": (sub.get("profiles") or {}).get("full_name", "-"),
                        "requested_at": pending["_retract_request"].get("requested_at", ""),
                    })
            if len(subs) < 100:
                break
            offset += 100
    requests.sort(key=lambda item: item["requested_at"], reverse=True)
    return render_template("teacher/retractions.html", requests=requests)


def _pending_retraction(answers):
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            return None
    pending = answers.get("_retract_request") if isinstance(answers, dict) else None
    if isinstance(pending, dict) and pending.get("status") == "pending":
        return answers
    return None


def _retraction_queue_url():
    if g.get("user_role") == "admin_sekolah":
        return url_for("admin_sekolah.retraction_requests")
    return url_for("teacher.retraction_requests")


@teacher_bp.route("/retractions/<submission_id>/approve", methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def approve_retraction(submission_id):
    supabase = get_supabase()
    # Own paper only: `require_school_access` above proves the row is this
    # school's, not that it is yours. Without this a colleague's retraction could
    # be approved by anyone in the school — and an official assigned to teach is
    # held to the very same line as a guru.
    _, err = _guard_submission(supabase, submission_id, as_json=_wants_json(),
                               redirect_to=_retraction_queue_url())
    if err:
        return err
    if not _resolve_retraction(supabase, submission_id, "approved"):
        flash("Permintaan sudah ditangani atau tidak lagi dapat ditarik.", "warning")
        return redirect(_retraction_queue_url())
    log_activity("retract_approve", "submission", submission_id, user_id=g.user_id)
    flash("Retraction berhasil disetujui", "success")
    return redirect(_retraction_queue_url())


@teacher_bp.route("/retractions/<submission_id>/reject", methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def reject_retraction(submission_id):
    supabase = get_supabase()
    _, err = _guard_submission(supabase, submission_id, as_json=_wants_json(),
                               redirect_to=_retraction_queue_url())
    if err:
        return err
    if not _resolve_retraction(supabase, submission_id, "rejected"):
        flash("Permintaan sudah ditangani atau tidak lagi dapat ditarik.", "warning")
        return redirect(_retraction_queue_url())
    log_activity("retract_reject", "submission", submission_id, user_id=g.user_id)
    flash("Retraction ditolak", "success")
    return redirect(_retraction_queue_url())


def _resolve_retraction(supabase, submission_id, decision):
    sub = row_or_none(supabase.table("submissions").select("answers,status")
                      .eq("id", submission_id).maybe_single().execute())
    if not sub or sub["status"] not in ("draft", "submitted"):
        return False
    previous = json.dumps(sub["answers"])
    answers = _pending_retraction(sub["answers"])
    if not answers:
        return False
    answers["_retract_request"]["status"] = decision
    values = {"answers": answers}
    if decision == "approved":
        values["status"] = "retracted"
    updated = (
        supabase.table("submissions").update(values).eq("id", submission_id)
        .eq("status", sub["status"]).eq("answers", previous).execute().data
    )
    return bool(updated)


# The mark the roster colours green and calls a pass. One constant, because the
# printed sheet has to agree with the screen it was printed from.
PASS_MARK = 70


def _teacher_exams(supabase, user_role, school_id):
    """The exams this caller may pick from the results page."""
    query = supabase.table("exams").select("id,title,subject").eq("teacher_id", g.user_id)
    if user_role == "admin_sekolah" and school_id:
        query = supabase.table("exams").select("id,title,subject").eq("school_id", school_id)
    return query.execute().data or []


def _exam_results(supabase, exam_id, *, school_id=None):
    """Every row the results page and the printed sheet both show.

    Returns ``(subs, scan_subs, online_subs, stats)``. Two renderings of one
    exam's results must not be able to disagree, so the deduplication, the
    source split and the statistics are computed here once instead of in each
    caller.

    ``stats['late']`` counts the papers ``submitted_late`` flags. The rows are
    selected with ``*``, so the flag arrives with them and the count is free —
    and it is the *stored* flag the submit route wrote, not a recomputation, so
    a teacher who edits the exam's window after the sitting cannot change what a
    paper's result says about when it arrived.
    """
    subs = supabase.table("submissions").select("*, profiles(full_name,class_id)") \
        .eq("exam_id", exam_id).execute().data or []

    # Deduplicate: keep latest per (student_id, source)
    seen = {}
    for s in sorted(subs, key=lambda x: x.get("submitted_at", "") or "", reverse=True):
        sid = s.get("student_id", "")
        ans = s.get("answers") or {}
        if isinstance(ans, str):
            try:
                ans = json.loads(ans)
            except Exception:
                ans = {}
        # Written back, so a row is the same shape wherever it is read: the
        # printed sheet looks up the NISN on a scan submission, and a row that
        # still held its JSON as text would print a dash instead of a number.
        s["answers"] = ans
        source = "scan" if isinstance(ans, dict) and (ans.get("_nisn") or ans.get("_paper_submission")) else "online"
        key = (sid, source)
        if key not in seen:
            s["_source"] = source
            seen[key] = s
    subs = list(seen.values())
    if school_id:
        subs = result_order.arrange(supabase, subs, school_id)
    else:
        for row in subs:
            profile = row.pop("profiles", None)
            if profile:
                row["student_name"] = profile.get("full_name", "")
    scan_subs = [s for s in subs if s.get("_source") == "scan"]
    online_subs = [s for s in subs if s.get("_source") != "scan"]

    scores = [_final_score(s) for s in subs]
    passed = [v for v in scores if v >= PASS_MARK]
    stats = {
        "avg": round(sum(scores) / len(scores), 1) if scores else 0,
        "max": max(scores) if scores else 0,
        "min": min(scores) if scores else 0,
        "count": len(scores),
        "passed": len(passed),
        "pass_rate": round(100 * len(passed) / len(scores)) if scores else 0,
        "threshold": PASS_MARK,
        # Counted here, in the same pass as the other statistics, so the header
        # chip and the per-row badge cannot disagree about how many there were.
        "late": sum(1 for row in subs if row.get("submitted_late")),
    }
    # The rows themselves, in the same pass, so `scan_subs` and `online_subs` —
    # which hold these very dicts — carry the leaving summary too.
    _attach_leaving(supabase, exam_id, subs, stats)
    # Who could not get *in*: the SEB door refusals, counted into the same header the
    # late and leaving counts sit on. One query, and the tally is a headcount of
    # pupils (`seb_door_log.refusal_summary`) — the sentence a room is run by. It is
    # deliberately *not* attached to any row: a pupil turned away at the door has no
    # submission, so no row of this list belongs to them.
    #
    # This runs with no request context in the printed sheet and the exports, which is
    # why every log line in the reader goes through `get_logger` rather than
    # `current_app.logger`.
    seb_door_log.attach_refusals(supabase, exam_id, stats)
    return subs, scan_subs, online_subs, stats


def _attach_leaving(supabase, exam_id, subs, stats):
    """Put *when each paper left the screen* on the rows, and count the students.

    One query for the whole sitting, for two reasons. The round-trip is the
    obvious one, but the decisive one is agreement: the list's badge and the
    per-paper page it links to both read these rows through the same helper, so a
    teacher who clicks through finds the same story on the other side.

    ``stats['away']`` counts *students* who left, not events — the header chip sits
    beside "N peserta" and reads as a headcount, and an event count there would be
    a bigger number for the same room.
    """
    events = events_for_exam(supabase, exam_id)
    by_student: dict[str, list] = {}
    for event in events:
        by_student.setdefault(event.get("user_id"), []).append(event)
    for row in subs:
        row.update(leaving_summary(by_student.get(row.get("student_id"), [])))
    stats["away"] = sum(1 for row in subs if row.get("away_count"))


def _final_score(submission):
    """The number the app scores a submission by, wherever it is ranked."""
    value = submission.get("final_score")
    if value is None:
        value = submission.get("score")
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


@teacher_bp.route("/results")
@teacher_or_admin_required
def results():
    exam_id = request.args.get("exam_id")
    supabase = get_supabase()
    user_role = g.get("user_role")
    school_id = g.get("user_school_id")

    if not exam_id:
        query = supabase.table("exams").select("id,title").eq("teacher_id", g.user_id)
        if user_role == "admin_sekolah" and school_id:
            query = supabase.table("exams").select("id,title").eq("school_id", school_id)
        exams = query.execute().data or []
        return render_template("teacher/results.html", submissions=[], stats={}, exam_id="", exams=exams, exam={}, scan_subs=[], online_subs=[])

    # exam_id comes from the query string and the submissions used to be fetched
    # before any check, so another school's names and scores were rendered on demand.
    guarded_exam, err = _guard_exam(supabase, exam_id, as_json=_wants_json(),
                         redirect_to="/teacher/results", access=ACCESS_READ)
    if err:
        return err

    exams = _teacher_exams(supabase, user_role, school_id)
    exam = next((e for e in exams if e["id"] == exam_id), {})
    subs, scan_subs, online_subs, stats = _exam_results(supabase, exam_id, school_id=guarded_exam.get("school_id"))

    return render_template("teacher/results.html", submissions=subs, stats=stats, exam_id=exam_id, exams=exams, exam=exam, scan_subs=scan_subs, online_subs=online_subs)


@teacher_bp.route("/results/print")
@teacher_or_admin_required
def results_print():
    """One exam's results as a document to print and file.

    The results page prints as the app: a toolbar, a row of buttons and cards.
    What a school actually files is a sheet — exam identity, class statistics,
    the class roster and somewhere to sign — so this renders that instead.
    """
    from app.services.report_card_service import print_stamp, profile_name, school_for

    exam_id = request.args.get("exam_id")
    if not exam_id:
        return redirect("/teacher/results")

    supabase = get_supabase()
    # Same guard as the screen page: the sheet carries every student's name and
    # mark, so it cannot be the route that is easier to reach.
    exam, err = _guard_exam(supabase, exam_id, columns="*", as_json=False,
                            redirect_to="/teacher/results", access=ACCESS_READ)
    if err:
        return err

    from app.services.subject_lookup import annotate as annotate_subject
    annotate_subject(supabase, exam)

    subs, scan_subs, online_subs, stats = _exam_results(supabase, exam_id, school_id=exam.get("school_id"))
    roster = subs

    return render_template(
        "teacher/print_exam_report.html",
        exam=exam,
        roster=roster,
        stats=stats,
        class_names=_class_names(supabase, exam.get("class_ids")),
        school=school_for(supabase, exam.get("school_id")),
        teacher_name=profile_name(supabase, exam.get("teacher_id")),
        printed_on=print_stamp(),
        pass_mark=PASS_MARK,
    )


@teacher_bp.route("/submission/<submission_id>/late", methods=["POST"])
@teacher_or_admin_required
@open_year_required("submission_id")
def submission_late(submission_id):
    """Record — or clear — that a paper's answers arrived after its deadline.

    This is the correction the automatic mark needs, and it is why it is a
    teacher's route rather than a computed one. A scanned sheet's arrival time is
    the *scan*, not the hand-in: a pile scanned the next morning writes a late mark
    on every paper in it, which is a true statement about the scan and a false one
    about the students. No clock can tell those apart, so the person who watched
    the papers come in can.

    The control lives in the results list, beside the mark it changes, because that
    is where the wrong marks are *seen* — thirty rows at once, not one paper at a
    time through the marking screen. Writes one boolean and nothing else: the
    answers, the marks and the status are untouched, so a graded or published
    submission can be corrected without being re-graded.
    """
    supabase = get_supabase()
    as_json = _wants_json()

    try:
        sub = row_or_none(
            supabase.table("submissions").select("id,exam_id,submitted_late")
            .eq("id", submission_id).maybe_single().execute()
        )
    except Exception:
        logger.exception("Late-mark lookup failed for submission %s", submission_id)
        return _deny("Tidak bisa memverifikasi kertas itu. Coba lagi.", as_json,
                     "/teacher/results")
    if not sub:
        return _deny("Kertas itu tidak ditemukan.", as_json, "/teacher/results")

    # The exam's owner, or the admin of its school — the same rule every other
    # route that takes an id applies. A submission id says nothing about who may
    # write to it.
    exam, err = _guard_exam(supabase, sub.get("exam_id"), as_json=as_json,
                            redirect_to="/teacher/results")
    if err:
        return err

    payload = request.get_json(silent=True) or {}
    raw = payload.get("late", request.form.get("late"))
    late = str(raw).lower() in ("1", "true", "yes", "on")

    supabase.table("submissions").update({"submitted_late": late}) \
        .eq("id", sub["id"]).execute()

    if as_json:
        return jsonify({"success": True, "late": late})
    flash("Kertas " + ("ditandai terlambat." if late
                       else "tidak lagi ditandai terlambat."), "success")
    return redirect(f"/teacher/results?exam_id={sub.get('exam_id')}")


def _analysis_of(supabase, exam_id, as_json=False, redirect_to="/teacher/results"):
    """``(exam, analysis, error)`` — the paper, and what its questions actually did.

    The weights are resolved the way the *grader* resolves them: an exam saved
    before schemes existed carries none, and is marked against the 70/30 default.
    Analysing it with an empty weight map would report every question as worth
    nothing and measure a paper nobody sat.

    ``as_json`` defaults to the **page** path, which is the opposite of
    `_guard_exam`'s own default, because every caller here is a browser: the
    analysis page, the filed report, a learner's page, and the CSV/XLSX/PDF/zip
    downloads beside them. Inheriting `True` meant a teacher who followed a
    colleague's link was answered with `{"error": …}` — a JSON blob where a page
    was expected, which is how this was reported. A JSON consumer would pass
    `as_json=_wants_json()`, the way the other routes in this file already do.
    """
    exam, err = _guard_exam(supabase, exam_id, columns="*", as_json=as_json,
                            redirect_to=redirect_to, access=ACCESS_READ)
    if err:
        return None, None, err
    exam = _json_fields(exam)
    total = int(exam.get("total_questions") or 0)
    if not (exam.get("question_weights") or {}) and total > 0:
        exam["question_weights"] = default_weights(exam.get("question_types") or {},
                                                   total)
    submissions, _scan, _online, _stats = _exam_results(supabase, exam_id)
    return exam, item_analysis.analyse(exam, submissions), None


def _chart_payload(analysis, exam=None, public=False, framework=None):
    """What the three charts draw, as plain data.

    `public=True` is the payload a share link renders. It drops the per-student
    list — names and marks, the one part of this object that identifies somebody —
    even though no chart draws it today: the payload is what reaches the browser,
    and "nothing renders it" stops being true the moment somebody adds a table.

    Built here rather than in the template because the alternative — Jinja loops
    assembling arrays inside an `x-data` attribute — is untestable, and because a
    chart that quietly drops a question (a `None` difficulty, say) should be a
    decision with a name. A question with no calibration has no place on the logit
    chart and is left out of *that* chart only; it still appears in the item map,
    which is computed from the classical columns that never go missing.

    `meta` travels with it because a chart copied into a report has to say which
    exam it is and how much data is under it: a figure with no provenance is a
    figure nobody can check, and the copy board cannot reach the page's own header.
    """
    exam = exam or {}
    framework = framework or analysis_frameworks.resolve(None)
    return {
        "meta": {
            "title": str(exam.get("title") or analysis.title or ""),
            "subject": str(exam.get("subject") or ""),
            "students": analysis.summary.students,
            "items": analysis.summary.items,
            # The framework travels in `meta` because the copy board cannot reach
            # the page's own header: a figure pasted into a report has to say
            # which report it came from, or two frameworks' numbers look like a
            # contradiction in the same document.
            "framework": framework.key,
            "framework_name": dict(framework.name),
        },
        # Which framework this page is, and the four a reader may choose between.
        # Both languages travel: the toggle rewrites the labels in the browser and
        # the server has already rendered the numbers.
        "framework": framework.key,
        "frameworks": analysis_frameworks.frameworks_payload(),
        # The panels this framework shows, as keys. The template uses them to hide
        # a block, and the guard test checks every key is a marker on the page —
        # a promise about a panel that does not render is a blank page with no
        # error, which is the failure mode this list exists to prevent.
        "panels": list(framework.panels),
        "cognitive": analysis_report.cognitive_payload(analysis),
        "mastery": analysis_report.mastery_payload(analysis),
        # The band and level names, in both languages, so the page's toggle can
        # rewrite them without a round trip. Handing the page a name already in
        # one language is how an Indonesian label ends up under an English
        # heading — the toggle is client-side and the payload is not.
        "bands": analysis_frameworks.bands_payload(),
        "levels": analysis_frameworks.levels_payload(),
        "notes": list(analysis_frameworks.notes_for(analysis.notes, framework)),
        "summary": dataclasses.asdict(analysis.summary),
        # Winsteps' separation block, as the block's own function builds it: which
        # lines exist and what each one says is decided once, for the screen and for
        # the three documents alike. The page re-writes only the *labels*, because
        # they follow the language toggle and the numbers do not.
        "separation": analysis_report.separation_cells(analysis.summary),
        # The finding colours, from the one palette the PDF and the workbook also
        # read. They used to be five `rgba(...)` literals inside the component, so
        # the page and the file a school filed could disagree about what red means.
        "tones": analysis_report.chart_palette(),
        "items": [{
            "no": item.index + 1,
            "kind": item.kind,
            "pct": item.pct,
            "disc": item.discrimination,
            "flag": item.flag,
            "marks": item.marks,
            # The kisi-kisi facts, per question: which level the teacher recorded
            # (empty means unlabelled, never guessed) and whether the class has
            # mastered it by the KKM. Both are `None`-able on purpose, and the
            # page renders the empty state in words.
            "level": item.level,
            "band": item.band,
            "mastered": item.mastered,
            "full": item.full,
            "answered": item.answered,
        } for item in analysis.items],
        "logits": [{
            "no": item.index + 1,
            "kind": item.kind,
            "b": item.measure,
            "se": item.se,
            "flag": item.flag,
        } for item in analysis.items if item.measure is not None],
        "bins": [{"centre": centre, "count": count}
                 for centre, count in analysis.person_bins],
        "people": [] if public else [
            {"name": person.name, "raw": person.raw,
             "possible": person.possible, "theta": person.measure,
             "extreme": person.extreme}
            for person in analysis.people if person.measure is not None
        ],
    }


@teacher_bp.route("/analysis/<exam_id>")
@teacher_or_admin_required
def exam_analysis(exam_id):
    """What a class's answers say about the paper, not about the students.

    The results page answers "who scored what". A question that everyone got
    right measured nothing, a question the strong half did worse on is worth a
    second look, and a distractor nobody chose was never an option — none of that
    is visible in a roster, and all of it is already sitting in the answers the
    answer sheet collected.
    """
    supabase = get_supabase()
    # Which framework this report *is*. It travels in the query string rather than
    # in client state so the address a teacher copies is the report they are
    # reading — and the download links carry it too, so the file matches the page.
    framework = analysis_frameworks.resolve(request.args.get("framework"))
    exam, analysis, err = _analysis_of(supabase, exam_id, redirect_to="/teacher/results")
    if err:
        return err
    return render_template(
        "teacher/analysis.html", exam=exam, analysis=analysis,
        chart=_chart_payload(analysis, exam, framework=framework),
        framework=framework,
        share=_share_card(supabase, exam_id),
        # The index: every learner on this paper, each one click from their own
        # report. The filed report has had two doors into a learner since it was
        # written — the ranking table and the statement — but the page a teacher
        # actually opens is this one, and it had none: reaching a child meant
        # knowing to look under "Laporan Resmi" and finding them in a roster.
        # It is the same `ranking` the filed report prints, so the two lists
        # cannot order the class differently, and the id is the one the learner's
        # own route takes — a paper that could not name a profile carries no id
        # and the page prints it without a link rather than one that 404s.
        learners=exam_report.ranking(analysis.people),
        download_base=f"/teacher/analysis/{exam_id}")


@teacher_bp.route("/analysis/<exam_id>/report")
@teacher_or_admin_required
def exam_analysis_report(exam_id):
    """The filed report: one class, one paper, arranged the way a school keeps it.

    A second address rather than a second page on `/analysis/<exam_id>`, because
    the two documents answer different questions. The analysis page exists to
    decide what to do about a *question* — difficulty, discrimination, fit, the
    distractor table — and a teacher reads it with the item list in front of them.
    This one is the document a school files: a cover, an executive summary, the
    distributions with the bands named, the ranking, and a statement per learner.
    Both read the same `item_analysis` result, so no figure on the filed page is
    computed a second way.
    """
    supabase = get_supabase()
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    return render_template(
        "teacher/analysis_report.html",
        exam=exam, analysis=analysis,
        report=exam_report.report(analysis, _report_cover(supabase, exam),
                                  history=_sitting_history(supabase, exam)),
        # The card is on this page because this is the page a teacher hands over —
        # the link belongs where the document is, not only one page up.
        share=_share_card(supabase, exam_id),
        download_base=f"/teacher/analysis/{exam_id}",
        lang=analysis_scope.language(request.args.get("lang")))


@teacher_bp.route("/analysis/<exam_id>/report/student/<student_id>")
@teacher_or_admin_required
def exam_analysis_student(exam_id, student_id):
    """One learner's own page: their questions, their reasons, what to do next.

    Addressed by the learner's id rather than their name. Two learners in one
    class can share a full name, and a page that picked the first match would
    confidently describe the wrong child — which is a worse failure than a 404.
    """
    supabase = get_supabase()
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    who = exam_report.learner(analysis, _report_cover(supabase, exam), student_id)
    if not who:
        abort(404)
    return render_template(
        "teacher/analysis_student.html",
        exam=exam, analysis=analysis, learner=who, public_view=False,
        share=_share_card(supabase, exam_id, student_id),
        back_url=f"/teacher/analysis/{exam_id}/report",
        download_base=f"/teacher/analysis/{exam_id}/report/student/{student_id}",
        lang=analysis_scope.language(request.args.get("lang")))


#: The three documents a learner's report is handed out as. A whitelist rather
#: than a format string, the same rule the exam-level route follows: an extension
#: that chooses a builder must not be one a caller composes.
_LEARNER_FILES = ("csv", "xlsx", "pdf")


@teacher_bp.route("/analysis/<exam_id>/report/student/<student_id>/download.<ext>")
@teacher_or_admin_required
def exam_analysis_student_file(exam_id, student_id, ext):
    """One learner's report as a file — the copy that leaves the building.

    The page's own payload goes to `learner_report`, so the sheet a parent is
    handed and the screen it came from cannot disagree about a mark. Three files
    rather than the browser's print dialog because a print is whatever the
    *screen* happens to be: it cannot be produced at all on a phone, it carries
    the chrome, and every download of every child lands in one folder under one
    name.

    Which copy this is decided here and not in the URL: the answer key is printed
    on the teacher's copy and dropped from the shared one, and a flag a stranger
    could flip is how a key gets published.
    """
    from app.services import learner_report

    if ext not in _LEARNER_FILES:
        abort(404)
    supabase = get_supabase()
    lang = request.args.get("lang") or "id"
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    cover = _report_cover(supabase, exam)
    who = exam_report.learner(analysis, cover, student_id)
    if not who:
        abort(404)
    name = learner_report.filename(who, cover, ext)
    return _learner_file(who, cover, ext, lang, name, public=False)


def _learner_file(who, cover, ext, lang, name, public):
    """Send one of the three learner documents, whichever route asked for it.

    One function for the teacher's route and the shared one, because the two
    differ in exactly two arguments — `public`, and therefore the name — and two
    send-file ladders written twice is how the shared copy ends up with the key
    column. `public=True` redacts at the *builder*, so a wrong argument there
    changes the document, not the markup.
    """
    from app.services import learner_report

    if ext == "csv":
        payload = learner_report.learner_csv(who, cover, lang, public=public)
        return send_file(io.BytesIO(payload.encode("utf-8-sig")), mimetype="text/csv",
                         as_attachment=True, download_name=name)
    if ext == "xlsx":
        book = learner_report.learner_xlsx(who, cover, lang=lang, public=public)
        return send_file(
            io.BytesIO(book), as_attachment=True,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            download_name=name)
    pdf = learner_report.learner_pdf(who, cover, lang=lang, public=public)
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=name)


def _report_cover(supabase, exam):
    """The cover fields the exam row does not carry: school, class, teacher.

    Resolved best-effort, the same way the printed sheet resolves them: a cover
    that could not read a school name still prints its statistics, and refusing to
    render the report because a lookup failed would hide the numbers the report
    exists for. An empty line on a cover is a smaller lie than no report.
    """
    from app.services.report_card_service import profile_name, school_for

    cover = dict(exam)
    class_names = _class_names(supabase, exam.get("class_ids"))
    if not class_names and exam.get("class_id"):
        class_names = _class_names(supabase, [exam.get("class_id")])
    cover["class_name"] = ", ".join(class_names)
    try:
        cover["school_name"] = (school_for(supabase, exam.get("school_id"))
                                or {}).get("name", "")
    except Exception:
        logger.exception("school name unreadable for %s", exam.get("id"))
        cover["school_name"] = ""
    try:
        cover["teacher_name"] = profile_name(supabase, exam.get("teacher_id")) or ""
    except Exception:
        logger.exception("teacher name unreadable for %s", exam.get("id"))
        cover["teacher_name"] = ""
    return cover


def _sitting_history(supabase, exam, limit=4):
    """Earlier sittings of the same subject, oldest first, for the trend line.

    "Earlier" means the same teacher and the same subject, which is what a teacher
    means by "last time": another teacher's paper on the same syllabus is not this
    class's history, and a different subject is not a trend. When the exam carries
    no subject there is nothing to compare against, and the page says so —
    plotting this teacher's other papers against an unstated syllabus is how a
    trend line ends up comparing a physics test with a history essay.
    """
    subject = str(exam.get("subject") or "").strip()
    teacher = exam.get("teacher_id")
    if not subject or not teacher:
        return []
    try:
        rows = (supabase.table("exams").select("id,title,subject,created_at,end_at")
                .eq("teacher_id", teacher).eq("subject", subject)
                .order("created_at", desc=True).limit(limit + 1).execute().data or [])
    except Exception:
        logger.exception("cannot read the sitting history for %s", exam.get("id"))
        return []
    earlier = [row for row in rows
               if str(row.get("id")) != str(exam.get("id"))][:limit]
    if not earlier:
        return []
    marks = analysis_scope.marks_by_exam(supabase, [row["id"] for row in earlier])
    points = [{
        "label": str(row.get("title") or ""),
        "date": str(row.get("end_at") or row.get("created_at") or "")[:10],
        "mean": analysis_scope.mean_of(marks.get(str(row["id"]), [])),
    } for row in earlier]
    # Chronological, because a trend is read left to right whatever order the
    # query happened to return the rows in.
    points.sort(key=lambda point: point["date"])
    return points


def _share_card(supabase, exam_id, student_id=None):
    """The live public link for this scope, as the page's own header renders it.

    The URL is built from the request's own root rather than from `APP_URL`, so
    the address a teacher copies is the address they are reading the page on —
    a config value that has drifted is a link that arrives broken. ProxyFix is
    what makes `url_root` the public one behind nginx.

    The scope matters even here: the exam's card and a learner's card are two
    different links, and asking for one while getting the other would put the
    class URL under an individual's name.
    """
    from app.services import analysis_share

    return analysis_share.card(
        analysis_share.live(supabase, exam_id, student_id),
        base_url=request.url_root)


@teacher_bp.route("/analysis/<exam_id>/report/student/<student_id>/share",
                  methods=["POST"])
@teacher_or_admin_required
def share_student_analysis(exam_id, student_id):
    """Mint the public link for one learner's page.

    Deliberately a separate click from the class link: the two carry different
    copy to different readers, and a teacher who meant the class report should
    not hand out a child's page because the button was next to it.
    """
    from app.services import analysis_share

    supabase = get_supabase()
    _exam, err = _guard_exam(supabase, exam_id, as_json=False,
                             redirect_to="/teacher/results")
    if err:
        return err
    link = analysis_share.create(supabase, exam_id, g.get("user_id"),
                                 student_id=student_id)
    if not link:
        flash("Tautan laporan murid tidak bisa dibuat sekarang. Coba lagi.", "error")
    else:
        log_activity("share_student_analysis", "profile", student_id)
        flash("Tautan laporan murid dibuat. Isinya halaman murid ini saja — "
              "tanpa kunci jawaban dan tanpa nama murid lain.", "success")
    return redirect(f"/teacher/analysis/{exam_id}/report/student/{student_id}")


@teacher_bp.route("/analysis/<exam_id>/report/student/<student_id>/share/revoke",
                  methods=["POST"])
@teacher_or_admin_required
def revoke_student_analysis(exam_id, student_id):
    """Stop this learner's live links. Other learners' links are untouched."""
    from app.services import analysis_share

    supabase = get_supabase()
    _exam, err = _guard_exam(supabase, exam_id, as_json=False,
                             redirect_to="/teacher/results")
    if err:
        return err
    stopped = analysis_share.revoke(supabase, exam_id, student_id)
    if stopped:
        log_activity("revoke_student_analysis", "profile", student_id)
        flash("Berbagi laporan murid ini dihentikan.", "success")
    elif analysis_share.live(supabase, exam_id, student_id):
        flash("Tautan masih aktif — penghentian gagal. Coba lagi.", "error")
    else:
        flash("Tidak ada tautan aktif untuk murid ini.", "info")
    return redirect(f"/teacher/analysis/{exam_id}/report/student/{student_id}")


@teacher_bp.route("/analysis/<exam_id>/share", methods=["POST"])
@teacher_or_admin_required
def share_exam_analysis(exam_id):
    """Mint the public link for this exam's report, and show it.

    The permission is the same one that opens the report: whoever may read the
    analysis may share it. The link is redacted (no answer key, no student
    names) and revocable, which is what makes that safe to hand out.
    """
    from app.services import analysis_share

    supabase = get_supabase()
    _exam, err = _guard_exam(supabase, exam_id, as_json=False,
                             redirect_to="/teacher/results")
    if err:
        return err
    link = analysis_share.create(supabase, exam_id, g.get("user_id"))
    if not link:
        flash("Tautan publik tidak bisa dibuat sekarang. Coba lagi.", "error")
    else:
        log_activity("share_analysis", "exam", exam_id)
        flash("Tautan publik dibuat. Siapa pun yang memegangnya bisa membaca "
              "statistiknya — tanpa kunci jawaban dan tanpa nama murid.", "success")
    return redirect(f"/teacher/analysis/{exam_id}")


@teacher_bp.route("/analysis/<exam_id>/share/revoke", methods=["POST"])
@teacher_or_admin_required
def revoke_exam_analysis(exam_id):
    """Stop every live link for this exam. The next request with one is a 404."""
    from app.services import analysis_share

    supabase = get_supabase()
    _exam, err = _guard_exam(supabase, exam_id, as_json=False,
                             redirect_to="/teacher/results")
    if err:
        return err
    stopped = analysis_share.revoke(supabase, exam_id)
    if stopped:
        log_activity("revoke_analysis_share", "exam", exam_id)
        flash("Berbagi dihentikan. Tautan lama tidak bisa dibuka lagi.", "success")
    elif analysis_share.live(supabase, exam_id):
        # A live link that survived the click. Saying "tidak ada tautan aktif"
        # here is the sentence that leaves a teacher believing sharing is off
        # while the URL still opens — measured on the live connection, where a
        # dropped answer made exactly that happen.
        flash("Tautan masih aktif — penghentian gagal. Coba lagi.", "error")
    else:
        flash("Tidak ada tautan aktif untuk dihentikan.", "info")
    return redirect(f"/teacher/analysis/{exam_id}")


@teacher_bp.route("/analysis/<exam_id>/download.csv")
@teacher_or_admin_required
def exam_analysis_csv(exam_id):
    """The analysis as a spreadsheet — sortable, because the numbers are read by
    comparing questions with each other."""
    supabase = get_supabase()
    lang = request.args.get("lang") or "id"
    framework = analysis_frameworks.resolve(request.args.get("framework"))
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    payload = analysis_report.analysis_csv(analysis, exam, lang, framework=framework)
    # A BOM, so Excel opens the file as UTF-8 and a student's accented name is not
    # a row of mojibake on the teacher's machine.
    buf = io.BytesIO(payload.encode("utf-8-sig"))
    # `text/csv` and not `text/csv; charset=utf-8`: Flask appends the charset to a
    # text mimetype itself, so writing it here as well sends the parameter twice.
    return send_file(buf, mimetype="text/csv", as_attachment=True,
                     download_name=analysis_report.filename(analysis, exam, "csv"))


@teacher_bp.route("/analysis/<exam_id>/download.xlsx")
@teacher_or_admin_required
def exam_analysis_xlsx(exam_id):
    """The analysis as a workbook — numbers as numbers, and the charts in it.

    The CSV is for reading and the PDF for filing; this is the one a teacher
    *works* in, which is why it is not a CSV with a different extension: the
    figures are real numbers, the drawings are editable Excel charts sitting on
    the sheets they plot, and the colour key is filled in.
    """
    supabase = get_supabase()
    lang = request.args.get("lang") or "id"
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    book = analysis_report.analysis_xlsx(
        analysis, exam, lang=lang,
        framework=analysis_frameworks.resolve(request.args.get("framework")))
    return send_file(
        io.BytesIO(book), as_attachment=True,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        download_name=analysis_report.filename(analysis, exam, "xlsx"))


@teacher_bp.route("/analysis/<exam_id>/download.pdf")
@teacher_or_admin_required
def exam_analysis_pdf(exam_id):
    """The analysis as the document that goes in the exam file.

    `?appendix=1` files every learner's own page inside it, so a school that keeps
    one document per exam does not keep thirty-one. Off by default: the appendix
    multiplies the page count by the size of the class, and a reader who wants the
    class report wants the class report.
    """
    from app.services.report_card_service import profile_name, school_for

    supabase = get_supabase()
    lang = request.args.get("lang") or "id"
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    cover = _report_cover(supabase, exam)
    appendix = []
    if request.args.get("appendix") in ("1", "true", "yes"):
        appendix = _learner_payloads(analysis, cover)
    pdf = analysis_report.analysis_pdf(
        analysis, exam,
        school=(school_for(supabase, exam.get("school_id")) or {}).get("name", ""),
        teacher=profile_name(supabase, exam.get("teacher_id")), lang=lang,
        framework=analysis_frameworks.resolve(request.args.get("framework")),
        appendix=appendix, appendix_exam=cover)
    name = analysis_report.filename(analysis, exam, "pdf")
    if appendix:
        # Thirty children's files in one folder need telling apart from the class
        # report they came in, and a download that overwrites the report it
        # extends is a download nobody can find afterwards.
        name = name.replace(".pdf", "-lampiran.pdf")
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=name)


def _learner_payloads(analysis, cover, student_id=None):
    """One learner payload per paper that names a profile, newest order kept.

    Addressed by id, never by name, for the same reason the learner route is: two
    learners in one class can share a full name, and a document that picked the
    first match would describe the wrong child. A paper with no profile is
    *skipped* rather than guessed at — and the count the document prints is the
    count it carries, so an appendix that is short says so.
    """
    if student_id:
        who = exam_report.learner(analysis, cover, student_id)
        return [who] if who else []
    payloads = []
    for person in analysis.people:
        sid = getattr(person, "student_id", None)
        if not sid:
            continue
        who = exam_report.learner(analysis, cover, sid)
        if who:
            payloads.append(who)
    return payloads


@teacher_bp.route("/analysis/<exam_id>/learners.zip")
@teacher_or_admin_required
def exam_analysis_learners_zip(exam_id):
    """Every learner's own file in one download, instead of thirty clicks.

    The zip is the distribution half and the appendix is the filing half: this one
    hands out `laporan-<murid>-*.pdf` per child, each byte-for-byte the file that
    child's own door serves, so a teacher can send one to each family without
    opening thirty pages and splitting them by hand.

    The learner list is the service's own (`analysis_scope.learners_in_scope` is
    what the index pages use, and this reads the same `analysis.people` order), so
    the papers in the zip are the papers the pages list.
    """
    from app.services import learner_report

    supabase = get_supabase()
    lang = request.args.get("lang") or "id"
    exam, analysis, err = _analysis_of(supabase, exam_id,
                                       redirect_to="/teacher/results")
    if err:
        return err
    cover = _report_cover(supabase, exam)
    bundle = learner_report.learners_zip(_learner_payloads(analysis, cover), cover,
                                         lang=lang)
    name = analysis_report.filename(analysis, exam, "zip")
    return send_file(io.BytesIO(bundle), mimetype="application/zip",
                     as_attachment=True, download_name=name)


@teacher_bp.route("/submissions/<submission_id>/print")
@teacher_or_admin_required
def print_submission_card(submission_id):
    """The report card a teacher hands back, as a document.

    This is what the marking view's print button used to attempt: printing a
    submission from that page printed the marking interface, canvas tools and
    all. The sheet is the same one the student prints, so the copy in the file
    and the copy at home cannot disagree.

    It is not gated on release — the marking is the teacher's own record, and
    printing before the result is announced is a normal use. The sheet says so
    on its face when that is the case.
    """
    from app.services.report_card_service import load_report_card, print_stamp

    supabase = get_supabase()
    _, err = _guard_submission(supabase, submission_id, as_json=False,
                               redirect_to="/teacher/results")
    if err:
        return err

    card = load_report_card(supabase, submission_id)
    if not card:
        flash("Submission tidak ditemukan", "error")
        return redirect("/teacher/results")
    # A list of one: the document renders a *set* of cards, so that handing back a
    # whole class is one print — and so this route and the class set cannot be two
    # layouts that resemble each other.
    return render_template("print/report_card.html", cards=[card], printed_on=print_stamp(),
                           show_key=True)


@teacher_bp.route("/results/report-cards")
@teacher_or_admin_required
def results_report_cards():
    """A whole sitting's report cards, as the one document a school hands back.

    The single card already existed at `/teacher/submissions/<id>/print`, which is
    the right shape for one family and the wrong one for a class: thirty papers was
    thirty tabs, thirty prints and thirty chances to hand one pupil somebody
    else's sheet. This is the same sheet — the same template, in a loop, rather
    than a second layout that resembles it — rendered once per paper into one
    document, in hand-back order, which is by name and never by mark.

    It carries every pupil's name and mark, so it cannot be easier to reach than
    the results screen: the same guard, the same school scope. A `class_id`
    outside the exam's own classes is refused rather than answered with an empty
    set, because an empty set prints as "nobody sat this" and a fallback prints
    whichever class holds the paper into a stack about to be handed out.
    """
    from app.services import report_card_service as cards
    from app.services.report_card_service import print_stamp

    exam_id = request.args.get("exam_id")
    if not exam_id:
        return redirect("/teacher/results")

    supabase = get_supabase()
    # `class_ids` comes from the guard's own read: the class a page may ask for is
    # one of the classes the exam is assigned to, and a second lookup would be a
    # second answer to that question.
    exam, err = _guard_exam(supabase, exam_id,
                            columns="id,teacher_id,school_id,class_ids",
                            as_json=False, redirect_to="/teacher/results",
                            access=ACCESS_READ)
    if err:
        return err

    class_id, refusal = cards.select_class(exam, request.args.get("class_id"))
    if refusal:
        flash(denials.CLASS_NOT_ASSIGNED, "error")
        return redirect(f"/teacher/results?exam_id={exam_id}")

    sheets = cards.load_report_cards(supabase, exam_id, class_id=class_id)
    if not sheets:
        flash(denials.NO_PAPERS_TO_PRINT, "error")
        return redirect(f"/teacher/results?exam_id={exam_id}")
    return render_template("print/report_card.html", cards=sheets,
                           printed_on=print_stamp(), show_key=True)


def _class_names(supabase, class_ids):
    """Names for the classes an exam was assigned to, best effort.

    A sheet that cannot resolve a class name still prints; it just omits the
    line, which is better than refusing to print a list of marks.
    """
    ids = [c for c in (class_ids or []) if c]
    if isinstance(class_ids, str):
        try:
            ids = [c for c in json.loads(class_ids) if c]
        except (json.JSONDecodeError, TypeError):
            ids = []
    if not ids:
        return []
    try:
        rows = supabase.table("classes").select("id,name").in_("id", ids).execute().data or []
    except Exception:
        logger.exception("Could not resolve class names for %s", ids)
        return []
    named = {row["id"]: row.get("name", "") for row in rows}
    return [named[i] for i in ids if named.get(i)]



def _essay_exchange_scope(supabase, exam_id, class_id):
    exam, error = _guard_exam(supabase, exam_id, columns="*", as_json=_wants_json())
    if error:
        return None, [], None, [], error
    assigned = set(exam_class_ids(exam))
    if exam.get("class_id"):
        assigned.add(exam["class_id"])
    classes = []
    if assigned:
        classes = (supabase.table("classes").select("id,name")
                   .eq("school_id", exam["school_id"]).in_("id", sorted(assigned))
                   .order("name").execute().data or [])
    if class_id == "all" and classes:
        papers = {}
        for school_class in classes:
            _, _, _, batch, error = _essay_exchange_class(
                supabase, exam, classes, school_class["id"])
            if error is not None:
                return exam, classes, None, [], error
            for row in batch:
                existing = papers.setdefault(row["id"], {**row, "_exchange_classes": []})
                existing["_exchange_classes"].append(school_class["id"])
        return exam, classes, {"id": "all", "name": "All classes"}, list(papers.values()), None
    return _essay_exchange_class(supabase, exam, classes, class_id)


def _essay_exchange_class(supabase, exam, classes, class_id):
    exam_id = exam["id"]
    selected = next((row for row in classes if row["id"] == class_id), None)
    if not selected:
        return exam, classes, None, [], None
    # The roster snapshot preserves the class the pupil sat in.
    pupils = []
    for offset in range(0, 10000, 500):
        targets = (supabase.table("exam_target_student").select("student_id")
                   .eq("exam_id", exam_id).eq("class_id", class_id)
                   .eq("status", "included").order("student_id")
                   .range(offset, offset + 499).execute().data or [])
        pupils.extend(row["student_id"] for row in targets)
        if len(targets) < 500:
            break
    else:
        return exam, classes, selected, [], (jsonify(error="Daftar kelas terlalu besar."), 422)
    if not pupils:
        any_targets = (supabase.table("exam_target_student").select("student_id")
                       .eq("exam_id", exam_id).limit(1).execute().data or [])
        if not any_targets:
            for offset in range(0, 10000, 500):
                current = (supabase.table("profiles").select("id")
                           .eq("school_id", exam["school_id"]).eq("class_id", class_id)
                           .order("id").range(offset, offset + 499).execute().data or [])
                pupils.extend(row["id"] for row in current)
                if len(current) < 500:
                    break
            else:
                return exam, classes, selected, [], (jsonify(error="Daftar kelas terlalu besar."), 422)
    papers = []
    for start in range(0, len(pupils), 100):
        for offset in range(0, 10000, 500):
            batch = (supabase.table("submissions")
                     .select("id,student_id,answers,status,teacher_feedback,penalty,is_published,submitted_at,profiles(full_name)")
                     .eq("exam_id", exam_id).in_("student_id", pupils[start:start + 100])
                     .in_("status", list(exam_scoring.MARKED_STATUSES))
                     .order("id").range(offset, offset + 499).execute().data or [])
            papers.extend(batch)
            if len(batch) < 500:
                break
        else:
            return exam, classes, selected, [], (jsonify(error="Jawaban terlalu banyak."), 422)
    papers.sort(key=lambda row: ((row.get("profiles") or {}).get("full_name") or "", row["id"]))
    return exam, classes, {**selected, "pupils": pupils}, papers, None


def _essay_exchange_indexes(exam, value):
    indexes = range(int(exam.get("total_questions") or 0))
    if value in (None, ""):
        return list(indexes)
    try:
        index = int(value)
    except (ValueError, TypeError):
        return []
    return [index] if index in indexes else []


def _essay_exchange_rows(exam, papers, class_id, indexes, *, full=False, stable_scope=False):
    from app.services import essay_exchange
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    return essay_exchange.answer_rows(exam, papers, class_id, secret, indexes, full=full,
                                      stable_scope=stable_scope)


@teacher_bp.route("/exams/<exam_id>/essay-review")
@teacher_or_admin_required
def essay_review(exam_id):
    from app.services import essay_exchange, paper_answer_images
    from app.services import ai_grading_suggestion
    supabase = get_supabase()
    exam, classes, selected, papers, error = _essay_exchange_scope(
        supabase, exam_id, request.args.get("class_id"))
    if error is not None:
        return error
    indexes = _essay_exchange_indexes(exam, request.args.get("question"))
    imported = {}
    for start in range(0, len(papers), 100):
        ids = [row["id"] for row in papers[start:start + 100]]
        for offset in range(0, 10000, 500):
            batch = (supabase.table(ai_grading_suggestion.TABLE)
                     .select("id,attempt_id,question_index,skor_saran,poin_maks,alasan,anomaly,error_message,model,status")
                     .in_("attempt_id", ids).eq("provider", "xlsx").neq("status", "ignored").order("id")
                     .range(offset, offset + 499).execute().data or [])
            for row in batch:
                imported.setdefault(row["attempt_id"], {})[row["question_index"]] = {
                    **row, "editable": essay_exchange.editable_ai_fields(row),
                }
            if len(batch) < 500:
                break
    display_indexes = indexes
    context = [{"index": i, "text": ai_grading_suggestion.question_text_of(exam, i),
                "rubric": ai_grading_suggestion.rubric_of(exam, i),
                "page": essay_exchange.mapping(exam.get("question_pages")).get(str(i))}
               for i in indexes] if request.args.get("question") else []
    all_questions = _essay_exchange_indexes(exam, "")
    work = {}

    def photo_fields(feedback, selected_index):
        images = paper_answer_images.records(feedback, selected_index)
        counts = paper_answer_images.scope_counts(feedback, all_questions)
        return {
            "photo_total": sum(counts.values()),
            "photos": [dict(photo, revision=paper_answer_images.revision(photo)) for photo in images],
            "photo_scope_revision": paper_answer_images.scope_revision(images),
            "other_photo_scopes": [{"question": "" if index == paper_answer_images.PAPER_PACKET else index,
                                    "number": None if index == paper_answer_images.PAPER_PACKET else index + 1,
                                    "count": count}
                                   for index, count in counts.items() if index != selected_index],
        }

    if request.args.get("question", "") and len(indexes) == 1:
        from app.services.question_types import describe_answer, describe_attempt
        key = str(indexes[0])
        parts = exam_scoring.exam_parts(exam)
        kind = parts.question_types.get(key)
        for paper in papers:
            feedback = essay_exchange.mapping(paper.get("teacher_feedback"))
            entry = essay_exchange.mapping(paper.get("answers")).get(key)
            work[paper["id"]] = {
                "answer": (essay_answer_text(entry) if is_essay(kind)
                           else describe_attempt(kind, entry, parts.answer_key.get(key))),
                "key": (ai_grading_suggestion.rubric_of(exam, indexes[0]) if is_essay(kind)
                        else describe_answer(kind, parts.answer_key.get(key))),
                "score": essay_exchange.mapping(feedback.get("scores")).get(key),
                "comment": essay_exchange.mapping(feedback.get("comments")).get(key, ""),
                **photo_fields(feedback, indexes[0]),
                "revision": essay_exchange.grading_revision(paper.get("teacher_feedback")),
                "manual_mark": is_essay(kind) or essay_exchange.is_paper_submission(paper),
                "decision": essay_exchange.mapping(
                    essay_exchange.mapping(feedback.get("grading_decisions")).get(key)),
            }
    if not request.args.get("question"):
        for paper in papers:
            feedback = essay_exchange.mapping(paper.get("teacher_feedback"))
            work[paper["id"]] = {
                "revision": essay_exchange.grading_revision(feedback),
                **photo_fields(feedback, paper_answer_images.PAPER_PACKET),
            }
    candidates = []
    if selected and selected.get("pupils"):
        existing = {paper["student_id"] for paper in papers}
        missing = [pupil for pupil in selected["pupils"] if pupil not in existing]
        for start in range(0, len(missing), 100):
            candidates.extend(supabase.table("profiles").select("id,full_name")
                              .eq("school_id", exam["school_id"])
                              .in_("id", missing[start:start + 100]).execute().data or [])
        candidates.sort(key=lambda row: row.get("full_name") or "")
    return render_template("teacher/essay_review.html", exam=exam, classes=classes,
                           selected=selected, papers=papers, indexes=indexes, context=context, candidates=candidates,
                           photo_max_bytes=paper_answer_images.MAX_BYTES, photo_max_mb=paper_answer_images.MAX_MB,
                           question=request.args.get("question", ""),
                           essay_indexes=essay_exchange.questions(exam),
                           question_indexes=range(int(exam.get("total_questions") or 0)),
                           answer_count=len(display_indexes) * len(papers), display_indexes=display_indexes, imported=imported, prompt=essay_exchange.PROMPT, prompt_en=essay_exchange.PROMPT_EN, work=work,
                           package_batch_size=essay_exchange.PACKAGE_BATCH_SIZE,
                           school=school_row(exam["school_id"]) or {},
                           pdf_available=bool(pdf_service.local_path_for_url(exam.get("pdf_url"))),
                           ready_ids={row["id"] for row in papers if not row.get("is_published")
                                      and essay_exchange.ready_to_publish(exam, row)})


@teacher_bp.route("/exams/<exam_id>/essay-review/package")
@teacher_or_admin_required
def essay_review_package(exam_id):
    from pathlib import Path
    from app.services import essay_exchange
    from app.services.pdf_parser import pdf_to_markdown
    class_id = request.args.get("class_id")
    storage = get_supabase()
    exam, _, selected, papers, error = _essay_exchange_scope(storage, exam_id, class_id)
    if error is not None:
        return error
    if not selected:
        return jsonify(error="Pilih kelas ujian."), 400
    if request.args.get("question"):
        indexes = _essay_exchange_indexes(exam, request.args["question"])
    else:
        indexes = list(range(int(exam.get("total_questions") or 0)))
    if not indexes:
        return jsonify(error="Belum ada soal yang bisa diekspor."), 422
    batch = request.args.get("batch", "")
    bundle = batch == "bundle"
    if batch and not bundle:
        if not batch.isascii() or not batch.isdigit() or len(batch) > 6:
            return jsonify(error="Kelompok paket tidak valid."), 422
        start = (int(batch) - 1) * essay_exchange.PACKAGE_BATCH_SIZE
        if start < 0 or start >= len(papers):
            return jsonify(error="Kelompok paket tidak ditemukan. Muat ulang halaman."), 422
        papers = sorted(papers, key=lambda row: row["id"])[start:start + essay_exchange.PACKAGE_BATCH_SIZE]
    if len(papers) * len(indexes) >= essay_exchange.MAX_ROWS:
        return jsonify(error="Paket terlalu besar. Pilih satu kelas, soal, atau kelompok."), 422

    def rows_for(cohort):
        return _essay_exchange_rows(exam, cohort, class_id, indexes, full=True, stable_scope=True)
    path = pdf_service.local_path_for_url(exam.get("pdf_url"))
    markdown = ""
    try:
        if path:
            source = Path(path)
            sidecar = source.with_suffix(".md")
            if sidecar.is_file():
                markdown = sidecar.read_text(encoding="utf-8")
            else:
                markdown = pdf_to_markdown(source.read_bytes()).get("markdown") or ""
        if not markdown.strip():
            markdown = "\n\n".join(f"## Soal {i + 1}\n{essay_exchange.suggestions.question_text_of(exam, i)}"
                                     for i in indexes)
        pdf = path if request.args.get("pdf") == "1" else None
        if bundle:
            package = essay_exchange.export_bundle(
                exam, indexes, papers, markdown, pdf, rows_for=rows_for, storage=storage)
        else:
            package = essay_exchange.export_package(
                exam, indexes, rows_for(papers), markdown, pdf, full=True, storage=storage)
    except (ValueError, OSError) as exc:
        return jsonify(error=str(exc)), 422
    try:
        length = package.seek(0, io.SEEK_END)
        package.seek(0)
        if request.args.get("inline_transfer") == "1" and length > essay_exchange.MAX_INLINE_DOWNLOAD:
            package.close()
            return jsonify(error="Paket terlalu besar untuk unduhan dalam halaman."), 413
        response = send_file(package, mimetype="application/zip", as_attachment=True,
                             download_name=f"Koreksi_Ujian_{exam_id[:8]}" + ("_Paket" if bundle else f"_Bagian_{batch}" if batch else "") + ".zip", conditional=False)
        # FileWrapper closes the anonymous spool on completion or disconnect.
        # No generated archive is named or retained for a later request.
        response.content_length = length
    except BaseException:
        package.close()
        raise
    response.cache_control.private = True
    response.cache_control.no_store = True
    return response


@teacher_bp.route("/exams/<exam_id>/essay-review/import", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def essay_review_import(exam_id):
    from app.services import essay_exchange, ai_grading_suggestion
    supabase = get_supabase()
    class_id = request.form.get("class_id")
    exam, classes, selected, papers, error = _essay_exchange_scope(supabase, exam_id, class_id)
    if error is not None:
        return error
    file = request.files.get("xlsx")
    if not selected or not file:
        return jsonify(error="Pilih kelas ujian dan file XLSX."), 400
    raw = file.read(essay_exchange.MAX_UPLOAD + 1)
    question = request.form.get("question")
    indexes = (_essay_exchange_indexes(exam, question) if question
               else range(int(exam.get("total_questions") or 0)))
    if len(papers) * len(indexes) >= essay_exchange.MAX_ROWS:
        return jsonify(error="Pilih kelas atau soal yang sesuai dengan paket."), 422
    rows = _essay_exchange_rows(exam, papers, class_id, indexes, full=True, stable_scope=True)
    # All candidates remain limited to the selected, authorized exam cohort.
    # Accept earlier signed packages made under All classes or a class view.
    for scope in {class_id, "all"}:
        rows.update(_essay_exchange_rows(exam, papers, scope, indexes, full=True))
    if class_id == "all":
        for school_class in classes:
            scope = school_class["id"]
            cohort = [row for row in papers if scope in row.get("_exchange_classes", [])]
            rows.update(_essay_exchange_rows(exam, cohort, scope, indexes, full=True))
    rows.update(_essay_exchange_rows(exam, papers, class_id, essay_exchange.questions(exam)))
    try:
        accepted, issues = essay_exchange.read_import(raw, rows, g.user_id, exam=exam)
    except ValueError as exc:
        return jsonify(error=str(exc)), 422
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="essay-review-import")
    expected = [g.user_id, exam_id, class_id, essay_exchange.fingerprint(raw),
                essay_exchange.fingerprint(json.dumps(accepted, sort_keys=True).encode())]
    if not request.form.get("confirm"):
        return jsonify(valid=len(accepted), issue_count=len(issues), issues=issues[:25],
                       confirm=signer.dumps(expected))
    try:
        confirmed = signer.loads(request.form["confirm"], max_age=900)
    except BadData:
        confirmed = None
    if confirmed != expected:
        return jsonify(error="Data jawaban atau file berubah. Periksa ulang impor."), 409
    written = 0
    for start in range(0, len(accepted), 200):
        answer = supabase.table(ai_grading_suggestion.TABLE).upsert(
            accepted[start:start + 200], on_conflict="attempt_id,question_index",
            ignore_duplicates=True,
        ).execute()
        written += len(answer.data or [])
    return jsonify(saved=written, existing=len(accepted) - written)


@teacher_bp.route("/exams/<exam_id>/essay-review/paper", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def essay_review_add_paper(exam_id):
    supabase = get_supabase()
    class_id = request.form.get("class_id")
    student_id = request.form.get("student_id")
    exam, _, selected, _, error = _essay_exchange_scope(supabase, exam_id, class_id)
    if error is not None:
        return error
    if not selected or student_id not in selected.get("pupils", []):
        return jsonify(error="Pilih murid yang terdaftar di kelas ujian."), 400
    rows = (supabase.table("submissions").upsert({
        "exam_id": exam_id, "student_id": student_id, "status": "submitted",
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "answers": {"_paper_submission": True}, "score": 0, "max_score": 100,
        "is_published": False,
    }, on_conflict="exam_id,student_id", ignore_duplicates=True).execute().data or [])
    if not rows:
        flash("Murid sudah memiliki percobaan untuk ujian ini.", "warning")
    return redirect(url_for("teacher.essay_review", exam_id=exam_id, class_id=class_id,
                            question=request.form.get("question", ""), _anchor=("paper-" + rows[0]["id"]) if rows else None))


@teacher_bp.route("/exams/<exam_id>/essay-review/photos/<submission_id>/<int:page>")
@teacher_or_admin_required
def essay_review_photo_original(exam_id, submission_id, page):
    from app.services import essay_exchange, paper_answer_images

    supabase = get_supabase()
    exam, _, selected, papers, error = _essay_exchange_scope(
        supabase, exam_id, request.args.get("class_id"))
    if error is not None:
        return error
    question = request.args.get("question")
    indexes = _essay_exchange_indexes(exam, question)
    sub = next((row for row in papers if row["id"] == submission_id), None)
    if not selected or (question and len(indexes) != 1) or sub is None:
        return jsonify(error="Foto tidak ditemukan / Photo not found."), 404
    index = indexes[0] if question else paper_answer_images.PAPER_PACKET
    photos = paper_answer_images.records(essay_exchange.mapping(sub.get("teacher_feedback")), index)
    # A stale link must not open a different photo after a concurrent edit.
    if page >= len(photos) or photos[page].get("path") != request.args.get("photo_ref"):
        return jsonify(error="Foto tidak ditemukan / Photo not found."), 404
    try:
        raw, mime = paper_answer_images.original(supabase, exam_id, submission_id, index, photos[page])
    except Exception:
        current_app.logger.warning("Could not open a scoped paper answer photo")
        return jsonify(error="Foto tidak dapat dibuka / Photo could not be opened."), 404
    response = send_file(io.BytesIO(raw), mimetype=mime, conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@teacher_bp.route("/exams/<exam_id>/essay-review/photos", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def essay_review_photos(exam_id):
    from app.services import essay_exchange, paper_answer_images

    supabase = get_supabase()
    class_id = request.form.get("class_id")
    question = request.form.get("question")
    exam, _, selected, papers, error = _essay_exchange_scope(supabase, exam_id, class_id)
    if error is not None:
        return error
    indexes = _essay_exchange_indexes(exam, question)
    sub = next((row for row in papers if row["id"] == request.form.get("submission_id")), None)
    if not selected or (question and len(indexes) != 1) or sub is None:
        return jsonify(error="Jawaban tidak tersedia untuk kelas ini."), 404
    def back():
        return redirect(url_for("teacher.essay_review", exam_id=exam_id, class_id=class_id,
                                question=question, _anchor="paper-" + sub["id"]))

    def invalid(message, code=422):
        if _wants_json():
            return jsonify(error=message), code
        flash(message, "error")
        return back()

    index = indexes[0] if question else paper_answer_images.PAPER_PACKET
    prior = sub.get("teacher_feedback")
    feedback = dict(essay_exchange.mapping(prior))
    images = dict(essay_exchange.mapping(feedback.get("paper_images")))
    previous = paper_answer_images.records(feedback, index)
    files = [file for file in request.files.getlist("photos") if file.filename]
    new = []
    removed = []
    action = request.form.get("photo_action", "upload")
    if action == "clear":
        if request.form.get("photo_scope_revision") != paper_answer_images.scope_revision(previous):
            return jsonify(error="Daftar foto berubah. Muat ulang sebelum menghapus semua / Photo list changed. Reload before clearing all."), 409
        images.pop(str(index), None)
        removed = previous
    elif action in ("save_transcript", "retry_ocr", "remove", "move_up", "move_down", "replace"):
        ref = request.form.get("photo_ref")
        position = next((i for i, photo in enumerate(previous) if photo.get("path") == ref and ref), None)
        if position is None:
            return jsonify(error="Foto tidak ditemukan / Photo not found."), 404
        photo = previous[position]
        if request.form.get("photo_revision") != paper_answer_images.revision(photo):
            return jsonify(error="Transkripsi telah berubah. Muat ulang / Transcript changed. Reload and try again."), 409
        if action == "remove":
            removed = [photo]
            images[str(index)] = [*previous[:position], *previous[position + 1:]]
        elif action in ("move_up", "move_down"):
            other = position + (-1 if action == "move_up" else 1)
            if not 0 <= other < len(previous):
                return invalid("Posisi foto tidak tersedia.")
            ordered = list(previous)
            ordered[position], ordered[other] = ordered[other], ordered[position]
            images[str(index)] = ordered
        elif action == "replace":
            if len(files) != 1:
                return invalid("Pilih satu foto pengganti.")
            try:
                new = paper_answer_images.store(
                    supabase, exam, sub["id"], index, files, request.form.get("ocr_language", "subject"))
            except ValueError as exc:
                return invalid(str(exc))
            images[str(index)] = [*previous[:position], new[0], *previous[position + 1:]]
            removed = [photo]
        elif action == "save_transcript":
            transcript = request.form.get("transcript", "").strip()
            if len(transcript) > paper_answer_images.MAX_TRANSCRIPT:
                return jsonify(error="Transkripsi maksimal 12.000 karakter / Transcript exceeds 12,000 characters."), 422
            updated = dict(photo, reviewed_transcript=transcript)
            images[str(index)] = [*previous[:position], updated, *previous[position + 1:]]
        else:
            try:
                updated = paper_answer_images.retry(
                    supabase, exam, sub["id"], index, photo, request.form.get("ocr_language", "subject"))
            except ValueError as exc:
                return invalid(str(exc))
            except Exception:
                current_app.logger.warning("Could not retry OCR for a scoped paper answer photo")
                return jsonify(error="OCR gagal / OCR could not be completed."), 422
            images[str(index)] = [*previous[:position], updated, *previous[position + 1:]]
    elif action == "upload":
        if not files:
            return invalid("Pilih foto dari galeri atau ambil foto dengan kamera sebelum menekan Unggah.")
        if len(previous) + len(files) > paper_answer_images.MAX_IMAGES:
            return invalid("Maksimal 6 halaman foto. Hapus satu halaman sebelum menambah.")
        try:
            new = paper_answer_images.store(
                supabase, exam, sub["id"], index, files, request.form.get("ocr_language", "subject"))
        except ValueError as exc:
            return invalid(str(exc))
        images[str(index)] = previous + new
    else:
        return jsonify(error="Aksi tidak didukung / Unsupported action."), 422
    feedback["paper_images"] = images
    update = (supabase.table("submissions").update({"teacher_feedback": feedback})
              .eq("id", sub["id"]).eq("exam_id", exam_id).eq("status", sub["status"]))
    update = (update.is_("teacher_feedback", "null") if prior is None
              else update.eq("teacher_feedback", json.dumps(essay_exchange.mapping(prior))))
    if not update.execute().data:
        paper_answer_images.discard(supabase, new)
        return jsonify(error="Jawaban berubah di tab lain. Muat ulang sebelum mencoba lagi."), 409
    if removed:
        paper_answer_images.discard(supabase, removed)
    if action == "upload":
        drafts = sum(photo.get("ocr_status") == "draft" and bool((photo.get("transcript") or "").strip())
                     for photo in new)
        if drafts == len(new):
            flash("Foto tersimpan. Draf hasil baca siap ditinjau.", "success")
        elif drafts:
            flash(f"Foto tersimpan. Draf hasil baca tersedia untuk {drafts}/{len(new)} foto.", "success")
        else:
            flash("Foto tersimpan. Belum ada draf hasil baca; tinjau foto asli atau coba OCR ulang.", "warning")
        if _wants_json():
            response = jsonify(saved=len(new), total=len(previous) + len(new), ocr_drafts=drafts)
            response.headers["Cache-Control"] = "no-store"
            return response
    else:
        flash("Lampiran jawaban diperbarui.", "success")
    return back()


@teacher_bp.route("/exams/<exam_id>/essay-review/mark", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def essay_review_mark(exam_id):
    import math
    from app.services import essay_exchange, paper_answer_images
    supabase = get_supabase()
    class_id = request.form.get("class_id")
    question = request.form.get("question")
    exam, _, selected, papers, error = _essay_exchange_scope(supabase, exam_id, class_id)
    if error is not None:
        return error
    indexes = _essay_exchange_indexes(exam, question)
    target = request.form.get("submission_id")
    index = next((i for i, row in enumerate(papers) if row["id"] == target), None)
    autosave = request.form.get("autosave") == "1"
    patches = request.form.getlist("photo_ink")
    ink_only = autosave and bool(patches) and request.form.get("ink_only") == "1"
    packet = not question and ink_only
    if not selected or index is None or (not packet and (len(indexes) != 1 or not question)):
        return jsonify(error="Jawaban tidak tersedia untuk kelas ini."), 404
    sub = papers[index]
    photo_index = paper_answer_images.PAPER_PACKET if packet else indexes[0]
    key = str(photo_index)
    is_written = (is_essay(essay_exchange.mapping(exam.get("question_types")).get(key))
                  or essay_exchange.is_paper_submission(sub))
    clear = request.form.get("decision_action") == "clear"
    category = request.form.get("category", "")
    remedial = request.form.get("remedial", "")
    if not clear and (category not in essay_exchange.CATEGORIES | {""}
                      or remedial not in essay_exchange.REMEDIAL | {""}):
        return jsonify(error="Kategori atau keputusan remedial tidak valid."), 422
    score = None
    if is_written and not clear and not ink_only:
        try:
            score = float(request.form.get("score", ""))
        except ValueError:
            score = math.nan
        if not 0 <= score <= 100:
            return jsonify(error="Nilai final harus antara 0 dan 100 persen."), 422
    prior = sub.get("teacher_feedback")
    expected = request.form.get("revision")
    if autosave and (clear or sub.get("is_published")):
        return jsonify(error="Simpan otomatis hanya tersedia sebelum hasil diterbitkan."), 409
    if (autosave or expected) and expected != essay_exchange.grading_revision(prior):
        return jsonify(error="Koreksi berubah di tab lain. Periksa sebelum memuat ulang."), 409
    feedback = dict(essay_exchange.mapping(prior))
    scores = dict(essay_exchange.mapping(feedback.get("scores")))
    comments = dict(essay_exchange.mapping(feedback.get("comments")))
    decisions = dict(essay_exchange.mapping(feedback.get("grading_decisions")))
    old = scores.get(key)
    if clear:
        if is_written:
            scores.pop(key, None)
        comments.pop(key, None)
        decisions.pop(key, None)
    elif not ink_only:
        if is_written:
            scores[key] = score
        comments[key] = request.form.get("comment", "")[:4000]
        decisions[key] = {"category": category, "remedial": remedial,
                          "practice": request.form.get("practice", "")[:1000]}
    feedback.update(scores=scores, comments=comments, grading_decisions=decisions)
    if patches and not clear:
        images = dict(essay_exchange.mapping(feedback.get("paper_images")))
        try:
            images[key] = paper_answer_images.apply_teacher_ink(
                paper_answer_images.records(feedback, photo_index), patches)
        except ValueError as exc:
            return jsonify(error=str(exc)), 422
        feedback["paper_images"] = images
    changes = {"teacher_feedback": feedback}
    if not ink_only:
        final, objective = exam_scoring.rescore({**sub, "teacher_feedback": feedback},
                                               parts=exam_scoring.exam_parts(exam))
        published = sub.get("is_published") and not (is_written and clear)
        changes.update(score=objective, final_score=final,
                       status="published" if published else "graded", is_published=bool(published))
    update = (supabase.table("submissions").update(changes)
              .eq("id", sub["id"]).eq("exam_id", exam_id).eq("status", sub["status"]))
    update = (update.is_("teacher_feedback", "null") if prior is None
              else update.eq("teacher_feedback", json.dumps(essay_exchange.mapping(prior))))
    if not update.execute().data:
        return jsonify(error="Nilai telah berubah di tab lain. Muat ulang dan periksa kembali."), 409
    if is_written and not ink_only and old != score:
        try:
            grading_assist.record_score_change(supabase, sub["id"], indexes[0], g.user_id, old, score)
        except Exception:
            logger.exception("Could not audit exam review mark")
    if sub.get("student_id"):
        cache_delete(f"dash:{sub['student_id']}")
    if autosave:
        return jsonify(saved=True, revision=essay_exchange.grading_revision(feedback))
    next_paper = papers[min(index + 1, len(papers) - 1)]
    flash("Keputusan koreksi dihapus." if clear else "Keputusan koreksi tersimpan.", "success")
    return redirect(url_for("teacher.essay_review", exam_id=exam_id, class_id=class_id,
                            question=question, _anchor="paper-" + next_paper["id"]))


@teacher_bp.route("/exams/<exam_id>/essay-review/publish", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def essay_review_publish(exam_id):
    from app.services import essay_exchange
    supabase = get_supabase()
    class_id = request.form.get("class_id")
    exam, _, selected, papers, error = _essay_exchange_scope(supabase, exam_id, class_id)
    if error is not None:
        return error
    target = request.form.get("submission_id")
    ready = [row for row in papers if not row.get("is_published")
             and (target == "all" or target == row["id"])
             and essay_exchange.ready_to_publish(exam, row)]
    if not selected or not ready or not exam.get("total_questions"):
        flash("Belum ada nilai lengkap untuk dipublikasikan.", "warning")
        return redirect(url_for("teacher.essay_review", exam_id=exam_id, class_id=class_id))
    parts = exam_scoring.exam_parts(exam)
    published = 0
    for row in ready:
        final, objective = exam_scoring.rescore(row, parts=parts)
        prior = row.get("teacher_feedback")
        update = (supabase.table("submissions")
                  .update({"is_published": True, "status": "published",
                           "final_score": final, "score": objective})
                  .eq("id", row["id"]).eq("exam_id", exam_id)
                  .eq("status", row["status"])
                  .eq("teacher_feedback", json.dumps(essay_exchange.mapping(prior))))
        result = update.execute()
        if result.data:
            published += 1
            cache_delete(f"dash:{row['student_id']}")
    _invalidate_teacher_dashboard()
    flash(f"{published} hasil dipublikasikan.", "success")
    if published != len(ready):
        flash("Sebagian nilai berubah saat diterbitkan. Tinjau kembali hasil yang belum terbit.", "warning")
    return redirect(url_for("teacher.essay_review", exam_id=exam_id, class_id=class_id))

@teacher_bp.route("/grade-question/<exam_id>/<int:question_index>")
@teacher_or_admin_required
def grade_question(exam_id, question_index):
    """Grade a single question across all students."""
    supabase = get_supabase()
    # This page renders the answer key. Its sibling API filtered by owner; the page
    # did not, so any teacher could read any exam's key just by typing the URL.
    exam, err = _guard_exam(
        supabase, exam_id, as_json=_wants_json(),
        columns="id,teacher_id,school_id,title,total_questions,question_types,answer_key,question_weights")
    if err:
        return err
    for f in ("question_types", "answer_key"):
        v = exam.get(f)
        if isinstance(v, str):
            try: exam[f] = json.loads(v)
            except: exam[f] = {}
    total_questions = int(exam.get("total_questions") or 0)
    question_types = exam.get("question_types") or {}
    objective_questions = [is_objective(question_types.get(str(i))) for i in range(total_questions)]
    return render_template("teacher/grade_question.html", exam=exam, exam_id=exam_id,
                           objective_questions=objective_questions,
                           question_index=min(question_index, max(0, total_questions - 1)))


def _review_flags_for(supabase, submission_ids):
    """Review flags for a set of papers, in one query."""
    return (supabase.table("grading_flag").select("attempt_id,question_index")
            .in_("attempt_id", list(submission_ids)).execute().data or [])


def _annotations_for(supabase, submission_ids, question_index):
    """This question's marks on a set of papers, in one query.

    Read for the whole page rather than per card, the same way the review flags
    are: the queue is long and a mark is one small fact about one range of text.
    """
    return (supabase.table("grading_annotation").select("*")
            .in_("attempt_id", list(submission_ids))
            .eq("question_index", int(question_index)).execute().data or [])


# The two decorators belong here. They used to sit on `_review_flags_for`, the
# first helper defined after them: the URL `/teacher/api/grade-question/<id>/<q>`
# was bound to a function taking `(supabase, submission_ids)`, so Flask called it
# with `(exam_id, question_index)` — `'…'.table()` — and every marking queue
# answered 500. The page that shows a pupil's essay was the page with no data on
# it, which is exactly how "the answer never arrived" was reported.
@teacher_bp.route("/api/grade-question/<exam_id>/<int:question_index>")
@teacher_or_admin_required
def grade_question_api(exam_id, question_index):
    """API: return all students' answers for a specific question."""
    supabase = get_supabase()
    _, err = _guard_exam(supabase, exam_id)
    if err:
        return err
    subs = supabase.table("submissions").select("id,student_id,answers,score,final_score,status,submitted_at,profiles(full_name)").eq("exam_id", exam_id).execute().data or []

    # Which questions of which papers this teacher already flagged to come back
    # to. Read in one query for the whole page rather than per card, because the
    # queue is long and a flag is one small fact.
    sub_ids = [s["id"] for s in subs]
    flags_by_submission = {}
    try:
        if sub_ids:
            flag_rows = _review_flags_for(supabase, sub_ids)
            for row in flag_rows:
                flags_by_submission.setdefault(str(row["attempt_id"]), []).append(
                    int(row["question_index"]))
    except Exception:
        logger.exception("could not read the review flags for exam %s", exam_id)

    # Marks this teacher has made on this question, per paper — the same
    # once-for-the-page read as the flags, so a long queue does not cost a
    # request per learner.
    annotations_by_submission = {}
    try:
        if sub_ids:
            rows = _annotations_for(supabase, sub_ids, question_index)
            for row in rows:
                annotations_by_submission.setdefault(str(row["attempt_id"]), []).append(row)
    except Exception:
        logger.exception("could not read the annotations for exam %s", exam_id)

    students = []
    for s in subs:
        answers = s.get("answers") or {}
        if isinstance(answers, str):
            try: answers = json.loads(answers)
            except: answers = {}

        student_name = (s.get("profiles") or {}).get("full_name", s.get("student_id", "")[:12])
        qi = str(question_index)
        ans_data = answers.get(qi)

        # Extract answer text/option
        answer_val = ""
        essay_text = ""
        has_canvas = False
        feedback = {"score": None, "feedback": None}

        if isinstance(ans_data, dict):
            answer_val = ans_data.get("answer", "")
            pages = ans_data.get("pages")
            has_canvas = bool(ans_data.get("text_boxes") or ans_data.get("boxes"))
            if isinstance(pages, dict):
                has_canvas = has_canvas or any(
                    isinstance(page, dict) and (page.get("canvas") or page.get("textBoxes"))
                    for page in pages.values()
                )
            if ans_data.get("text"):
                essay_text = ans_data["text"]
            feedback["score"] = ans_data.get("ai_score")
            if feedback["score"] is None:
                feedback["score"] = ans_data.get("score")
            feedback["feedback"] = ans_data.get("feedback") or ans_data.get("ai_feedback")
        elif isinstance(ans_data, str):
            answer_val = ans_data

        # A paper written before `answers` grew its `{type, text, paragraphs}`
        # shape holds a bare string, and that string *is* the essay. The old line
        # below read `essay_text or answer_val if essay_text else ""`, which parses
        # as `(essay_text or answer_val) if essay_text else ""` — so exactly the
        # papers with no `text` key showed an empty answer beside a name that had
        # submitted one.
        if not essay_text and isinstance(answer_val, str):
            essay_text = answer_val

        anns = sorted(annotations_by_submission.get(str(s["id"]), []),
                      key=lambda r: (int(r.get("start_offset") or 0),
                                     int(r.get("end_offset") or 0)))
        students.append({
            "submission_id": s["id"],
            "flagged": flags_by_submission.get(str(s["id"]), []),
            "annotations": anns,
            "name": student_name,
            "answer": answer_val,
            "essayText": essay_text,
            "hasCanvas": has_canvas,
            "status": s.get("status", ""),
            "score": s.get("score"),
            "final_score": s.get("final_score"),
            "submitted_at": str(s.get("submitted_at", ""))[:19],
            "feedback": feedback,
        })

    return jsonify({"students": students})


@teacher_bp.route("/api/grade-question/<exam_id>/<int:question_index>/save", methods=["POST"])
@teacher_or_admin_required
@open_year_required("exam_id")
def grade_question_save(exam_id, question_index):
    """Save a grade update for a specific question on a submission."""
    data = request.get_json()
    submission_id = data.get("submission_id")
    if not submission_id:
        return jsonify({"error": "No submission_id"}), 400

    supabase = get_supabase()
    # Two holes closed here. There was no access check at all, so any teacher could
    # overwrite any submission in any school; and the submission was never tied to
    # the exam in the URL, so access to one exam was enough to rewrite another's.
    _, err = _guard_exam(supabase, exam_id)
    if err:
        return err
    sub = row_or_none(
        supabase.table("submissions").select("id,exam_id,answers")
        .eq("id", submission_id).maybe_single().execute()
    )
    if not sub:
        return jsonify({"error": "Not found"}), 404
    if str(sub.get("exam_id") or "") != str(exam_id):
        return jsonify({"error": "Submission bukan milik ujian ini"}), 400

    answers = sub.get("answers") or {}
    if isinstance(answers, str):
        try: answers = json.loads(answers)
        except: answers = {}

    qi = str(question_index)
    current = answers.get(qi, {})
    if not isinstance(current, dict):
        current = {"answer": current}

    # The mark this question carried before this save, read before it is
    # overwritten — the audit needs both ends of the move.
    old_score = current.get("ai_score")

    if "answer" in data:
        current["answer"] = data["answer"]
    if "essay_score" in data:
        current["ai_score"] = float(data["essay_score"]) if data["essay_score"] not in (None, "") else None
    if "essay_feedback" in data:
        current["feedback"] = data["essay_feedback"]

    answers[qi] = current
    supabase.table("submissions").update({"answers": answers}).eq("id", submission_id).execute()
    # A history of edits that did not happen is worse than none: this writes only
    # when the mark actually moved.
    try:
        grading_assist.record_score_change(
            supabase, submission_id, question_index, g.user_id,
            old_score, current.get("ai_score"))
    except Exception:
        logger.exception("could not record the score change for %s/%s",
                         submission_id, question_index)
    return jsonify({"success": True})


# ── Grading assist: the comment bank, the review flag, the audit ────────────
#
# Marking 200 essays is one question marked 200 times, so these routes carry the
# facts that make that tolerable. All of them are the caller's own: the bank is
# scoped to the signed-in teacher, and a flag is set only on a paper
# `_guard_submission` says is theirs to grade.

@teacher_bp.route("/api/grading-assist/bank")
@teacher_or_admin_required
def grading_assist_bank():
    """The caller's own comments, most-used first."""
    subject = request.args.get("subject") or None
    qi = request.args.get("question_index")
    rows = grading_assist.list_bank(
        get_supabase(), g.user_id, subject=subject,
        question_index=int(qi) if qi not in (None, "") else None)
    return jsonify({"comments": rows})


@teacher_bp.route("/api/grading-assist/bank", methods=["POST"])
@teacher_or_admin_required
def grading_assist_add_comment():
    """Save a new comment to the caller's bank for reuse on later papers."""
    data = request.get_json(silent=True) or {}
    try:
        row = grading_assist.add_comment(
            get_supabase(), g.user_id,
            body=data.get("body"),
            subject=data.get("subject") or None,
            question_index=data.get("question_index"),
            score_delta=data.get("score_delta"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"success": True, "comment": row})


@teacher_bp.route("/api/grading-assist/bank/apply", methods=["POST"])
@teacher_or_admin_required
def grading_assist_apply():
    """Count one use of the caller's own comment and hand back its text."""
    data = request.get_json(silent=True) or {}
    comment_id = data.get("comment_id")
    if not comment_id:
        return jsonify({"error": "comment_id wajib"}), 400
    try:
        applied = grading_assist.apply_comment(get_supabase(), g.user_id, comment_id)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 403
    return jsonify({"success": True, "comment": applied})


@teacher_bp.route("/api/grading-assist/flag", methods=["POST"])
@teacher_or_admin_required
def grading_assist_flag():
    """Set or clear the 'come back to this one' flag on one paper's question."""
    data = request.get_json(silent=True) or {}
    submission_id = data.get("submission_id")
    question_index = data.get("question_index")
    if not submission_id or question_index is None:
        return jsonify({"error": "submission_id dan question_index wajib"}), 400
    # The paper itself is the thing being touched, so it is checked first: a flag
    # may only be set on a paper the caller may grade.
    _gb, err = _guard_submission(get_supabase(), submission_id, as_json=True)
    if err:
        return err
    supabase = get_supabase()
    if data.get("clear"):
        grading_assist.clear_flag(supabase, submission_id, question_index, g.user_id)
    else:
        grading_assist.set_flag(supabase, submission_id, question_index, g.user_id,
                                reason=data.get("reason") or "")
    flags = grading_assist.flags_for(supabase, submission_id)
    return jsonify({"success": True, "flagged": sorted(flags)})


# ── Annotation: a mark on the pupil's words, never an edit of them ──────────
#
# The comment bank is the marker's own phrase reused across papers. These routes
# are the other half: a highlight, a strike-through or a comment pin over a range
# of *this child's* answer. The answer itself is never written to — the mark is a
# row beside it — so removing a mark restores exactly what the pupil typed.


def _answer_text_length(supabase, submission_id, question_index):
    """How long the answer is, so a range past its end can be refused.

    Returns `None` when the length cannot be read; the service then checks the
    shape of the range alone rather than refusing a mark the teacher can see.
    """
    try:
        row = row_or_none(supabase.table("submissions").select("answers")
                          .eq("id", submission_id).maybe_single().execute())
    except Exception:
        logger.exception("could not read the answer length for %s", submission_id)
        return None
    answers = (row or {}).get("answers") or {}
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except Exception:
            answers = {}
    entry = answers.get(str(question_index)) if isinstance(answers, dict) else None
    if isinstance(entry, dict):
        text = entry.get("text") or entry.get("answer") or ""
    elif isinstance(entry, str):
        text = entry
    else:
        text = ""
    return len(text)


@teacher_bp.route("/api/grading-assist/annotations")
@teacher_or_admin_required
def grading_annotation_list():
    """This paper's marks on one question, in reading order."""
    submission_id = request.args.get("submission_id")
    question_index = request.args.get("question_index")
    if not submission_id or question_index in (None, ""):
        return jsonify({"error": "submission_id dan question_index wajib"}), 400
    _gb, err = _guard_submission(get_supabase(), submission_id, as_json=True)
    if err:
        return err
    rows = grading_annotations.list_annotations(
        get_supabase(), submission_id, int(question_index))
    return jsonify({"annotations": rows})


@teacher_bp.route("/api/grading-assist/annotations", methods=["POST"])
@teacher_or_admin_required
def grading_annotation_add():
    """Mark a range of the pupil's answer — highlight, strike, or a comment pin."""
    data = request.get_json(silent=True) or {}
    submission_id = data.get("submission_id")
    question_index = data.get("question_index")
    if not submission_id or question_index is None:
        return jsonify({"error": "submission_id dan question_index wajib"}), 400
    supabase = get_supabase()
    _gb, err = _guard_submission(supabase, submission_id, as_json=True)
    if err:
        return err
    try:
        row = grading_annotations.add_annotation(
            supabase, submission_id, int(question_index), g.user_id,
            kind=data.get("kind"), start=data.get("start_offset"),
            end=data.get("end_offset"),
            text_length=_answer_text_length(supabase, submission_id, int(question_index)),
            note=data.get("note"), color=data.get("color"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"success": True, "annotation": row})


@teacher_bp.route("/api/grading-assist/annotations/update", methods=["POST"])
@teacher_or_admin_required
def grading_annotation_update():
    """Change a mark's note or colour. The owner may; anyone else is refused."""
    data = request.get_json(silent=True) or {}
    annotation_id = data.get("annotation_id")
    submission_id = data.get("submission_id")
    if not annotation_id or not submission_id:
        return jsonify({"error": "annotation_id dan submission_id wajib"}), 400
    _gb, err = _guard_submission(get_supabase(), submission_id, as_json=True)
    if err:
        return err
    try:
        row = grading_annotations.update_annotation(
            get_supabase(), annotation_id, g.user_id,
            note=data.get("note"), color=data.get("color"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 403
    return jsonify({"success": True, "annotation": row})


@teacher_bp.route("/api/grading-assist/annotations/delete", methods=["POST"])
@teacher_or_admin_required
def grading_annotation_delete():
    """Remove a mark, leaving the pupil's answer exactly as it was."""
    data = request.get_json(silent=True) or {}
    annotation_id = data.get("annotation_id")
    submission_id = data.get("submission_id")
    if not annotation_id or not submission_id:
        return jsonify({"error": "annotation_id dan submission_id wajib"}), 400
    _gb, err = _guard_submission(get_supabase(), submission_id, as_json=True)
    if err:
        return err
    try:
        grading_annotations.remove_annotation(
            get_supabase(), annotation_id, g.user_id)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 403
    return jsonify({"success": True})


#: Why a short answer needs a human, in words a teacher acts on. One table, because
#: the marking page and the queue badge must not describe the same flag two ways.
REVIEW_REASON_LABELS = {
    "format": "Tidak terbaca sebagai angka",
    "value": "Angka di luar toleransi",
    "spelling": "Ejaan tidak ada di daftar",
}


def _review_items(exam: dict, submission: dict) -> list[dict]:
    """The short answers on this paper that a teacher has to decide.

    Read from the paper's own `_needs_review` — the slot `manual_review_map`
    writes on submit and the scan screen has always written — so the marking page
    and the record cannot disagree about which answers were flagged. An answer the
    app accepted automatically is never here; the flag exists precisely for the
    ones it could not decide.
    """
    answers = submission.get("answers") or {}
    if not isinstance(answers, dict):
        return []
    flags = answers.get("_needs_review")
    if not flags:
        return []
    if isinstance(flags, dict):
        pairs = list(flags.items())
    elif isinstance(flags, (list, tuple, set)):
        # The scan screen stores the bare question numbers; an answer and a reason
        # are then absent, and the row says so rather than inventing them.
        pairs = [(str(i), {}) for i in flags]
    else:
        return []
    qtypes = _as_dict(exam.get("question_types"))
    keys = _as_dict(exam.get("answer_key"))
    items: list[dict] = []
    for index, meta in pairs:
        info = meta if isinstance(meta, dict) else {}
        qtype = qtypes.get(str(index))
        reason = info.get("reason") or ""
        items.append({
            "index": str(index),
            "number": (int(index) + 1) if str(index).isdigit() else str(index),
            "reason": reason,
            "reason_label": REVIEW_REASON_LABELS.get(
                reason, "Jawaban tidak cocok otomatis"),
            "answer": str(info.get("answer") or ""),
            "expected": describe_answer(qtype, keys.get(str(index))),
        })
    items.sort(key=lambda item: int(item["index"]) if item["index"].isdigit() else 0)
    return items


@teacher_bp.route("/grade/<submission_id>")
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
def grade_detail(submission_id):
    supabase = get_supabase()
    try:
        sub = row_or_none(
            supabase.table("submissions").select("*").eq("id", submission_id).maybe_single().execute()
        )
        if not sub:
            flash("Submission tidak ditemukan", "error")
            return redirect("/teacher/grading")
        exam = supabase.table("exams").select("*").eq("id", sub["exam_id"]).single().execute().data
        exam.setdefault("question_weights", {})
        if not exam.get("question_weights") and exam.get("total_questions", 0) > 0:
            exam["question_weights"] = default_weights(
                _as_dict(exam.get("question_types")), exam["total_questions"])
        student = supabase.table("profiles").select("id,full_name,phone").eq("id", sub["student_id"]).single().execute().data or {}
        # Parse JSON string fields
        for field in ("teacher_feedback", "answers"):
            val = sub.get(field)
            if isinstance(val, str):
                try:
                    sub[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    sub[field] = {} if field != "answers" else {}
            if not isinstance(sub.get(field), dict):
                sub[field] = {} if field != "answers" else {}
        # Parse exam JSON fields
        for _field in ("question_types", "answer_key", "question_weights", "question_pages", "pdf_page_urls"):
            _val = exam.get(_field)
            if isinstance(_val, str):
                try:
                    exam[_field] = json.loads(_val)
                except (json.JSONDecodeError, TypeError):
                    exam[_field] = {}
        # What this one paper did while the exam was open — the same rows the
        # results list summarises, read for one student. Read here rather than
        # rendered from the submission's own `violations` count, because that
        # number is a total: it cannot say *when* the paper left the screen, which
        # is the question a teacher opens this page to answer.
        violation_events = events_for_student(supabase, sub["exam_id"], sub["student_id"])
        # The advice the AI has already produced for this paper, read once. A
        # suggestion is *advice*: the page may show it and offer to apply it, but
        # nothing here writes a mark.
        from app.services import ai_grading_suggestion as ai_suggestions
        saved_suggestions = ai_suggestions.for_submission(supabase, submission_id)
        from app.services.essay_exchange import grading_revision
        return render_template("teacher/grade_detail.html", submission=sub, exam=exam,
                               grading_revision=grading_revision(sub.get("teacher_feedback")),
                               exam_id=sub["exam_id"], student=student,
                               violation_events=violation_events,
                               ai_suggestions=saved_suggestions,
                               # The short answers the app could not decide, read from the
                               # paper's own flag — the same list the queue badge counts,
                               # so the two screens cannot describe one paper two ways.
                               review_items=_review_items(exam, sub))
    except Exception as e:
        current_app.logger.error("grade_detail error: %s", str(e), exc_info=True)
        flash(f"Terjadi kesalahan: {failure.sentence(e)}", "error")
        return redirect("/teacher/grading")


#: A submission's own marking inputs, on top of what the guard needs. A route that
#: computes a mark asks for these through `_guard_submission` rather than reading the
#: same row a second time — the docstring there is the contract.
MARKING_SUBMISSION_COLUMNS = (
    "id,exam_id,student_id,answers,penalty,teacher_feedback,score,final_score,"
    "exams(id,teacher_id,school_id)")


def _mark_of(supabase, sub, feedback=None):
    """(final mark, objective score) for one paper — `exam_scoring`, nothing else.

    `feedback` replaces the marks the row carries without writing anything, which is
    what lets the marking page ask what a paper *would* score while a teacher types.
    ``None`` when the exam cannot be read: the caller decides whether to refuse or to
    keep what it was sent.

    The arithmetic is deliberately not repeated here, and deliberately not in the
    browser either. Both marking screens used to build a final in JavaScript out of
    the essay marks alone, so the paper's objective questions and its penalty were
    left out of the number beside the pupil's name: a paper at 60% on its essays
    showed 60 where the results page showed 84, and a class marked through the queue
    was told every question was worth nothing.
    """
    exam_id = sub.get("exam_id") or (sub.get("_exam") or {}).get("id")
    if not exam_id:
        return None
    loaded = exam_scoring.load_parts(supabase, exam_id)
    if not loaded:
        return None
    _exam, parts = loaded
    probe = dict(sub)
    if feedback is not None:
        probe["teacher_feedback"] = feedback
    return exam_scoring.rescore(probe, parts=parts)


@teacher_bp.route("/grade/<submission_id>/preview", methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
def preview_score(submission_id):
    """What this paper would score with the marks on screen — read-only.

    The marking page shows a running total while a teacher types, and it computed it
    in JavaScript: a second implementation of the rule, covering MCQ keys and weights
    only, so a matching question, a partial-credit item, the AKM scoring mode and the
    paper's penalty all paid nothing there. It answered a different question from the
    one the save writes, so the number beside the pupil's name could disagree with the
    results page with nothing on screen to say which was the mark.

    A preview is not a save: nothing is written and no audit row is added, because the
    marks arrive in the request rather than being read back.
    """
    supabase = get_supabase()
    sub, err = _guard_submission(supabase, submission_id,
                                 columns=MARKING_SUBMISSION_COLUMNS)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    feedback = data.get("teacher_feedback")
    mark = _mark_of(supabase, sub, feedback if isinstance(feedback, dict) else None)
    if not mark:
        return jsonify({"error": "Nilai kertas ini tidak dapat dihitung"}), 400
    final_score, objective = mark
    return jsonify({"final_score": final_score, "score": objective})


@teacher_bp.route("/grade/<submission_id>/override", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def override_score(submission_id):
    # The guard runs before anything is read: `require_school_access` says the row
    # is this school's, and this says it is the caller's to grade.
    supabase = get_supabase()
    sub, _gerr = _guard_submission(supabase, submission_id, as_json=_wants_json(),
                                   columns=MARKING_SUBMISSION_COLUMNS)
    if _gerr:
        return _gerr
    if request.is_json:
        data = request.get_json()
        posted = data.get("final_score")
        feedback = data.get("teacher_feedback", {})
        penalty_override = data.get("penalty")  # optional penalty override
    else:
        posted = request.form.get("final_score")
        feedback_raw = request.form.get("teacher_feedback", "{}")
        penalty_override = request.form.get("penalty")
        try:
            feedback = json.loads(feedback_raw)
        except json.JSONDecodeError:
            feedback = {}
    from app.services.essay_exchange import compare_and_save_feedback, grading_revision, preserve_teacher_metadata

    revision = data.get("revision") if request.is_json else None
    prior = sub.get("teacher_feedback")
    if revision is not None and revision != grading_revision(prior):
        return jsonify(error="Koreksi berubah. Salin perubahan Anda sebelum memuat ulang."), 409

    feedback = preserve_teacher_metadata(sub, feedback)
    # Accepted, not trusted. Both screens that post here derive the final from the
    # per-question marks alone (see `_mark_of`); it is written only when the exam
    # cannot be read, which is the one case where nothing better is available.
    posted_final = float(posted) if posted is not None and posted != '' else None
    update_data = {
        "status": "graded",
        "teacher_feedback": feedback,
    }
    # If teacher provides penalty override, update it
    if penalty_override is not None and penalty_override != '':
        update_data["penalty"] = round(float(penalty_override), 2)
    if revision is not None:
        if not compare_and_save_feedback(supabase, sub, update_data):
            return jsonify(error="Koreksi berubah. Salin perubahan Anda sebelum memuat ulang."), 409
    else:
        supabase.table("submissions").update(update_data).eq("id", submission_id).execute()
    # Each per-question mark this edit moves is recorded, with both ends. The
    # previous feedback is the guarded row's — read before the update overwrites it,
    # because after the write the old marks exist only here.
    try:
        prior_fb = sub.get("teacher_feedback") or {}
        if isinstance(prior_fb, str):
            prior_fb = json.loads(prior_fb)
        prior_scores = (prior_fb or {}).get("scores") or {}
        for qi, new_val in (feedback or {}).get("scores", {}).items():
            grading_assist.record_score_change(
                supabase, submission_id, qi, g.user_id, prior_scores.get(qi), new_val)
    except Exception:
        logger.exception("could not audit the score change for %s", submission_id)
    # Recalculate after grading
    try:
        sub_updated = supabase.table("submissions").select("exam_id").eq("id", submission_id).single().execute().data
        if sub_updated:
            _recalculate_scores(sub_updated["exam_id"])
    except Exception:
        pass
    # The mark left behind is `exam_scoring`'s, and the one returned is that same
    # number read back out of the row. Echoing the caller's figure was how the queue
    # displayed a total no results page would agree with.
    final_score_val = posted_final
    try:
        stored = row_or_none(
            supabase.table("submissions").select("final_score,score")
            .eq("id", submission_id).maybe_single().execute())
    except Exception:
        stored = None
    if stored and stored.get("final_score") is not None:
        final_score_val = stored["final_score"]
    else:
        # The recalculation did not run, or this paper was never rewritten: compute
        # the mark here and write it, so a save cannot leave a graded row carrying
        # the browser's arithmetic.
        probe = dict(sub)
        probe["teacher_feedback"] = feedback
        if "penalty" in update_data:
            probe["penalty"] = update_data["penalty"]
        mark = _mark_of(supabase, probe)
        if mark:
            final_score_val, objective = mark
            supabase.table("submissions").update(
                {"final_score": final_score_val, "score": objective}
            ).eq("id", submission_id).execute()
    if request.is_json:
        return jsonify({"success": True, "final_score": final_score_val,
                        "revision": grading_revision(feedback)})
    return redirect(request.referrer or "/teacher/results")


# --- Penalty Appeals ---
@teacher_bp.route("/penalty-appeals")
@teacher_or_admin_required
def penalty_appeals():
    """List all pending penalty appeals."""
    supabase = get_supabase()
    user_role = g.get("user_role")
    school_id = g.get("user_school_id")
    exam_ids = [e["id"] for e in supabase.table("exams").select("id").eq("teacher_id", g.user_id).execute().data or []]
    if not exam_ids and user_role == "admin_sekolah" and school_id:
        exam_ids = [e["id"] for e in supabase.table("exams").select("id").eq("school_id", school_id).execute().data or []]
    appeals = []
    if exam_ids:
        subs = supabase.table("submissions").select("id,student_id,exam_id,penalty,final_score,answers,submitted_at,exams(title),profiles(full_name)").in_("exam_id", exam_ids).execute().data or []
        for s in subs:
            answers = s.get("answers")
            if isinstance(answers, str):
                try: answers = json.loads(answers)
                except: answers = {}
            if isinstance(answers, dict):
                appeal = answers.get("_penalty_appeal")
                if isinstance(appeal, dict) and appeal.get("status") == "pending":
                    s["exam_title"] = (s.get("exams") or {}).get("title", "-")
                    s["student_name"] = (s.get("profiles") or {}).get("full_name", "-")
                    s["appeal"] = appeal
                    appeals.append(s)
    return render_template("teacher/penalty_appeals.html", appeals=appeals)


@teacher_bp.route("/api/penalty-appeal/<submission_id>", methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def api_penalty_appeal_handle(submission_id):
    """Teacher approves/rejects a penalty appeal."""
    _gsb = get_supabase()
    _gsb_sub, _gsb_err = _guard_submission(_gsb, submission_id, as_json=True)
    if _gsb_err:
        return _gsb_err
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    # No reduction fields any more: an approved appeal ignores the charges rather
    # than subtracting an amount, so there is no delta to parse. Kept out rather
    # than accepted-and-ignored, because a control the server reads and drops is a
    # promise the page makes and the write does not keep.
    response_msg = str(data.get("response", "")).strip()

    if action not in ("approve", "reject"):
        return jsonify({"error": "action harus 'approve' atau 'reject'"}), 400

    supabase = get_supabase()
    sub = supabase.table("submissions").select("id,student_id,exam_id,penalty,answers,final_score").eq("id", submission_id).single().execute().data
    if not sub:
        return jsonify({"error": "Not found"}), 404

    answers = sub.get("answers") or {}
    if isinstance(answers, str):
        try: answers = json.loads(answers)
        except: answers = {}
    if not isinstance(answers, dict) or "_penalty_appeal" not in answers:
        return jsonify({"error": "Tidak ada banding"}), 404

    appeal = answers["_penalty_appeal"]
    current_penalty = float(sub.get("penalty") or 0)
    penalty_reduction = 0

    if action == "approve":
        # Approving an appeal **is** ignoring the charges it is about, and it goes
        # through the one writer so the number and the decisions cannot disagree —
        # the appeal used to subtract a delta from the stored total, which left a
        # penalty no per-violation reader could re-derive. No delta is written here
        # any more: the violations are marked ignored, and the ladder recomputes.
        # A teacher who means to forgive only *some* charges does that with the
        # per-violation switches on this same page before approving.
        from app.services import penalty_service
        picture, _facts = penalty_service.set_all(
            supabase, submission_id, "ignored",
            reason=response_msg or "Banding penalti disetujui",
            decided_by=g.get("user_id"),
        )
        if picture is None:
            return jsonify({"error": "Gagal menghitung ulang penalti"}), 400
        penalty_reduction = round(max(0.0, current_penalty - picture["penalty"]), 2)

    appeal["status"] = "approved" if action == "approve" else "rejected"
    appeal["responded_at"] = datetime.now(timezone.utc).isoformat()
    appeal["response"] = response_msg
    appeal["penalty_reduction"] = penalty_reduction if action == "approve" else 0
    answers["_penalty_appeal"] = appeal
    supabase.table("submissions").update({"answers": json.dumps(answers)}).eq("id", submission_id).execute()

    return jsonify({"success": True, "message": "Banding " + ("disetujui" if action == "approve" else "ditolak")})


# --- Per-violation penalty decisions -----------------------------------------
#
# The banding page and the review panel both live on this one mechanism: a teacher
# marks each recorded violation `applied` or `ignored`, and the mark is re-derived
# from that list by `penalty_service` — never moved by a delta. The read door is
# wider than the write door on purpose: a head of school and their deputy oversee
# the school (`can_read_exam`) but do not touch a colleague's marks
# (`can_manage_exam`), which is the line `exam_access` draws everywhere else.


def _guard_submission_read(supabase, submission_id, redirect_to="/teacher/results"):
    """Like `_guard_submission`, but for a reader — officials included."""
    try:
        sub = row_or_none(
            supabase.table("submissions")
            .select("id,exam_id,student_id,answers,penalty,final_score,violations,"
                    "profiles(full_name),exams(id,title,teacher_id,school_id)")
            .eq("id", submission_id).maybe_single().execute()
        )
    except Exception:
        logger.exception("Read check failed for submission %s", submission_id)
        flash("Tidak dapat memverifikasi akses ke submission ini", "error")
        return None, redirect(redirect_to)
    if not sub:
        flash("Submission tidak ditemukan", "error")
        return None, redirect(redirect_to)
    exam = sub.get("exams") or {}
    if not can_read_exam(g.user_id, g.get("user_role"), g.get("user_school_id"), exam):
        logger.warning("Denied read of submission %s: user=%s", submission_id, g.user_id)
        flash(NO_SUBMISSION_ACCESS, "error")
        return None, redirect(redirect_to)
    sub["_exam"] = exam
    return sub, None


def _penalty_exam_settings(supabase, exam_id):
    """The exam row the ladder reads, in one select."""
    try:
        return (supabase.table("exams")
                .select("id, teacher_id, school_id, anti_cheat_enabled,"
                        " penalty_per_violation, max_violations,"
                        " question_types, answer_key, question_weights,"
                        " total_questions, question_scoring")
                .eq("id", exam_id).maybe_single().execute().data) or {}
    except Exception:
        logger.exception("Could not read exam %s for the penalty panel", exam_id)
        return {}


def _acting_on_behalf(sub, exam):
    """Who to name in the audit line when the caller is not the paper's owner.

    An admin of the school may correct a colleague's marks; the entry then says
    whose marks they were, because "kepala sekolah mengubah penalti" without the
    paper's owner is a record nobody can follow. `None` when the caller *is* the
    owner, so the ordinary case writes no name it does not need — and the owner's
    name is looked up only when it is actually needed, rather than embedded in every
    read.
    """
    owner_id = (exam or {}).get("teacher_id")
    if not owner_id or str(owner_id) == str(g.user_id):
        return None
    try:
        owner = row_or_none(get_supabase().table("profiles").select("full_name")
                            .eq("id", owner_id).maybe_single().execute())
    except Exception:
        owner = None
    return (owner or {}).get("full_name") or str(owner_id)


@teacher_bp.route("/submission/<submission_id>/violations")
@teacher_or_admin_required
@open_year_required("submission_id")
def submission_violations(submission_id):
    """Every recorded violation of one paper, each with its decision and impact."""
    from app.services import penalty_service
    supabase = get_supabase()
    sub, err = _guard_submission_read(supabase, submission_id,
                                      redirect_to="/teacher/penalty-appeals")
    if err:
        return err
    exam = _penalty_exam_settings(supabase, sub["exam_id"])
    # One read: `inspect` pairs each charged event with its decision *and* the
    # display fields (moment, kind label, absence length), so the panel does not
    # re-read the log to decorate rows it already has.
    picture = penalty_service.inspect(supabase, sub, exam)
    can_edit = can_manage_exam(g.user_id, g.get("user_role"), g.get("user_school_id"),
                               sub.get("_exam"))
    return render_template("teacher/submission_violations.html", submission=sub,
                           exam=exam, picture=picture, rows=picture["rows"],
                           can_edit=can_edit,
                           on_behalf_of=_acting_on_behalf(sub, exam))


@teacher_bp.route("/api/submission/<submission_id>/violations", methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def api_submission_violation_set(submission_id):
    """Set one violation's status and recompute the paper's mark."""
    from app.services import penalty_service
    supabase = get_supabase()
    sub, err = _guard_submission(supabase, submission_id, as_json=True)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    violation_id = str(data.get("violation_id") or "")
    status = data.get("status")
    reason = str(data.get("reason") or "").strip() or None
    if not violation_id:
        return jsonify({"error": "violation_id wajib diisi"}), 400
    if status not in penalty_service.STATUSES:
        return jsonify({"error": "status harus applied atau ignored"}), 400

    picture, facts = penalty_service.set_decision(
        supabase, submission_id, violation_id, status, reason, g.user_id)
    if picture is None:
        msg = "Violation tidak ditemukan" if facts.get("error") == "missing" else \
              "Gagal menghitung ulang penalti"
        return jsonify({"error": msg}), 400

    exam = _penalty_exam_settings(supabase, sub["exam_id"])
    log_activity("update", "violation", violation_id,
                 old_data={"status": facts.get("old_status")},
                 new_data={"status": status, "reason": reason,
                           "submission_id": submission_id,
                           "on_behalf_of": _acting_on_behalf(sub, exam)},
                 user_id=g.user_id)
    return jsonify({"success": True, "penalty": picture["penalty"],
                    "final": picture["final"], "raw": picture["raw"],
                    "applied": picture["applied"], "ignored": picture["ignored"]})


@teacher_bp.route("/api/submission/<submission_id>/violations/all",
                  methods=["POST"])
@teacher_or_admin_required
@require_school_access("submissions", "submission_id", ("exam_id", "exams"))
@open_year_required("submission_id")
def api_submission_violations_all(submission_id):
    """Apply or ignore every charged violation of one paper at once."""
    from app.services import penalty_service
    supabase = get_supabase()
    sub, err = _guard_submission(supabase, submission_id, as_json=True)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    reason = str(data.get("reason") or "").strip() or None
    if status not in penalty_service.STATUSES:
        return jsonify({"error": "status harus applied atau ignored"}), 400

    picture, facts = penalty_service.set_all(supabase, submission_id, status, reason,
                                             g.user_id)
    if picture is None:
        return jsonify({"error": "Gagal menghitung ulang penalti"}), 400

    exam = _penalty_exam_settings(supabase, sub["exam_id"])
    log_activity("update", "violation", submission_id,
                 old_data={"scope": "all"},
                 new_data={"status": status, "reason": reason,
                           "changed": facts.get("changed"),
                           "submission_id": submission_id,
                           "on_behalf_of": _acting_on_behalf(sub, exam)},
                 user_id=g.user_id)
    return jsonify({"success": True, "changed": facts.get("changed"),
                    "penalty": picture["penalty"], "final": picture["final"],
                    "raw": picture["raw"], "applied": picture["applied"],
                    "ignored": picture["ignored"]})


@teacher_bp.route("/publish/<exam_id>", methods=["GET", "POST"])
@subscription_write_required
@require_school_access("exams", "exam_id")
@teacher_or_admin_required
@open_year_required("exam_id")
def publish_scores(exam_id):
    supabase = get_supabase()
    # The owner, or the admin of this paper's school — the *same* rule the rest of
    # the results surface uses. `require_school_access` above only asks "is this row
    # from your school?", which let a colleague in the same school publish another
    # teacher's marks. One lookup, reused below so the check costs nothing extra.
    exam, err = _guard_exam(supabase, exam_id, columns="id,title,passing_score,teacher_id,school_id",
                            as_json=_wants_json(), redirect_to="/teacher/results?exam_id=" + exam_id)
    if err:
        return err
    if request.method == "GET":
        subs = supabase.table("submissions").select("id,student_id,final_score,status,profiles(full_name)").eq("exam_id", exam_id).execute().data or []
        subs.sort(key=lambda s: (s.get("profiles") or {}).get("full_name", ""))
        return render_template("teacher/publish_preview.html", exam=exam, submissions=subs)
    _recalculate_scores(exam_id)
    # Get student IDs to invalidate their dashboard caches
    try:
        student_subs = supabase.table("submissions").select("student_id").eq("exam_id", exam_id).execute().data or []
        for s in student_subs:
            sid = s.get("student_id")
            if sid:
                cache_delete(f"dash:{sid}")
    except Exception:
        pass
    supabase.table("submissions") \
        .update({"is_published": True, "status": "published"}) \
        .eq("exam_id", exam_id) \
        .execute()
    # Invalidate teacher dashboard cache
    _invalidate_teacher_dashboard()
    return redirect("/teacher/results?exam_id=" + exam_id)


@teacher_bp.route("/publish/<exam_id>/unpublish", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("exam_id")
def unpublish_scores(exam_id):
    supabase = get_supabase()
    # This withdraws released marks and had NO check at all, so a teacher in one
    # school could unpublish another school's results by posting an exam id.
    _, err = _guard_exam(supabase, exam_id, as_json=_wants_json(),
                         redirect_to="/teacher/results?exam_id=" + exam_id)
    if err:
        return err
    supabase.table("submissions") \
        .update({"is_published": False, "status": "graded"}) \
        .eq("exam_id", exam_id) \
        .execute()
    return redirect("/teacher/results?exam_id=" + exam_id)


@teacher_bp.route("/exams/<exam_id>/recalculate", methods=["POST"])
@teacher_or_admin_required
@open_year_required("exam_id")
def recalculate_exam_scores(exam_id):
    """Recalculate all scores for an exam (MCQ auto-grade + essay + penalty)."""
    _, err = _guard_exam(get_supabase(), exam_id, as_json=_wants_json(),
                         redirect_to="/teacher/results?exam_id=" + exam_id)
    if err:
        return err
    _recalculate_scores(exam_id)
    flash("Nilai berhasil dihitung ulang", "success")
    return redirect("/teacher/results?exam_id=" + exam_id)


@teacher_bp.route("/publish/submission/<submission_id>", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
@open_year_required("submission_id")
def publish_single(submission_id):
    # Replaced a hand-rolled check that skipped itself entirely whenever the
    # submission lookup came back empty, then re-queried the same row. One shared
    # rule now, resolved in a single query.
    supabase = get_supabase()
    sub, err = _guard_submission(supabase, submission_id, as_json=_wants_json())
    if err:
        return err
    supabase.table("submissions") \
        .update({"is_published": True, "status": "published"}) \
        .eq("id", submission_id) \
        .execute()
    if sub.get("student_id"):
        cache_delete(f"dash:{sub['student_id']}")
    return redirect("/teacher/results?exam_id=" + sub["exam_id"])


# --- Export ---
@teacher_bp.route("/export/xlsx")
@teacher_or_admin_required
def export_xlsx():
    exam_id = request.args.get("exam_id")
    supabase = get_supabase()
    # exam_id came straight from the query string with no check, and select("*")
    # includes the answer key — any teacher could download any school's results.
    exam, err = _guard_exam(supabase, exam_id, columns="*", access=ACCESS_READ)
    if err:
        return err
    subs = supabase.table("submissions").select("*, profiles(full_name,class_id)").eq("exam_id", exam_id).execute().data or []
    subs = result_order.arrange(supabase, subs, exam.get("school_id"))
    buf = export_to_xlsx(subs, exam)
    return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=f"nilai_{exam_id[:8]}.xlsx")


@teacher_bp.route("/export/pdf")
@teacher_or_admin_required
def export_pdf():
    exam_id = request.args.get("exam_id")
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id, columns="*", access=ACCESS_READ)
    if err:
        return err
    subs = supabase.table("submissions").select("*, profiles(full_name,class_id)").eq("exam_id", exam_id).execute().data or []
    subs = result_order.arrange(supabase, subs, exam.get("school_id"))
    buf = export_to_pdf(subs, exam.get("title", "Hasil"), exam)
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"nilai_{exam_id[:8]}.pdf")


@teacher_bp.route("/export/bubble-sheet/<exam_id>")
@teacher_or_admin_required
def bubble_sheet(exam_id):
    supabase = get_supabase()
    # Restricted to the columns actually used, so the answer key is never fetched
    # — and the exam must belong to the caller.
    exam, err = _guard_exam(supabase, exam_id,
                            columns="total_questions,question_types,subject",
                            access=ACCESS_READ)
    if err:
        return err
    qtypes = exam.get("question_types") or {}
    # The printed LJK is bubble paper: it can carry a choice question and nothing
    # else. A matching or drag-and-drop answer has no bubbles to fill, and a
    # true/false question would need a two-bubble column the sheet does not print,
    # so the sheet is sized by the choice questions specifically.
    bubble_count = sum(1 for i in range(exam["total_questions"])
                       if question_kind(qtypes.get(str(i))) == KIND_CHOICE)
    if bubble_count == 0:
        bubble_count = exam["total_questions"]

    buf = generate_answer_sheet(
        total_questions=bubble_count,
        subject=exam.get("subject", ""),
        school_name="",
    )
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"LJK_{exam_id[:8]}.pdf")


@teacher_bp.route("/grading")
@teacher_or_admin_required
def grading_center():
    supabase = get_supabase()
    user_role = g.get("user_role")
    school_id = g.get("user_school_id")
    exam_ids = [e["id"] for e in supabase.table("exams").select("id").eq("teacher_id", g.user_id).execute().data or []]
    # For admin_sekolah, also get exams from their school (regardless of teacher_id)
    if user_role == "admin_sekolah" and school_id:
        exam_ids = [e["id"] for e in supabase.table("exams").select("id").eq("school_id", school_id).execute().data or []]
    pending_subs = []
    graded_subs = []
    if exam_ids:
        subs = supabase.table("submissions").select("id,student_id,exam_id,score,final_score,status,submitted_at,exams(title),profiles(full_name)").in_("exam_id", exam_ids).order("submitted_at", desc=True).execute().data or []
        for s in subs:
            s["student_name"] = (s.get("profiles") or {}).get("full_name", "-") if s.get("profiles") else "-"
            s["exam_title"] = (s.get("exams") or {}).get("title", "-") if s.get("exams") else "-"
            if s["status"] == "submitted":
                pending_subs.append(s)
            elif s["status"] in ("graded", "published"):
                graded_subs.append(s)
    # Group by exam
    exam_groups = {}
    for s in pending_subs + graded_subs:
        eid = s["exam_id"]
        if eid not in exam_groups:
            exam_groups[eid] = {"id": eid, "title": s["exam_title"], "pending": [], "graded": []}
        if s["status"] == "submitted":
            exam_groups[eid]["pending"].append(s)
        else:
            exam_groups[eid]["graded"].append(s)
    # Fase 7: which papers already have advice, which are waiting and which
    # have none — read once for the whole page, because an indicator that costs a
    # query per row is an indicator that is not opened.
    try:
        from app.services import ai_grading_suggestion as ai_suggestions
        suggestion_counts = ai_suggestions.status_for(
            supabase, [s["id"] for s in pending_subs + graded_subs])
        for group in exam_groups.values():
            total = {"done": 0, "pending": 0, "failed": 0, "total": 0}
            for submission in group["pending"] + group["graded"]:
                counts = suggestion_counts.get(str(submission["id"])) or {}
                for key in total:
                    total[key] += int(counts.get(key) or 0)
            group["ai"] = total
    except Exception:
        logger.exception("could not read the AI suggestion counts for /teacher/grading")
    return render_template("teacher/grading.html", exam_groups=list(exam_groups.values()))


@teacher_bp.route("/grading/<exam_id>")
@teacher_or_admin_required
def grading_queue(exam_id):
    """Per-exam split-pane grading queue."""
    supabase = get_supabase()
    # The JSON API behind this page already filtered by owner. The page itself did
    # not, so its answer key was readable by URL from any school.
    exam, err = _guard_exam(
        supabase, exam_id, as_json=_wants_json(), redirect_to="/teacher/grading",
        columns="id,teacher_id,school_id,title,subject,question_types,"
                "question_weights,answer_key,total_questions")
    if err:
        return err
    return render_template("teacher/grading_queue.html", exam=exam)


@teacher_bp.route("/api/grading-queue/<exam_id>")
@teacher_or_admin_required
def api_grading_queue(exam_id):
    """JSON data for grading queue — list of submissions with essay preview."""
    supabase = get_supabase()
    user_role = g.get("user_role")
    school_id = g.get("user_school_id")

    # Verify access
    # Carries the whole set of per-question facts this route may have to talk about —
    # types, weights, key and marking modes together. The mode is not read here
    # today; reading a paper's questions without it is how a route added later ends
    # up grading a 2/1/0 question as 1/0 with nothing to show for it.
    exam = supabase.table("exams").select("id,teacher_id,school_id,question_types,question_weights,question_scoring,answer_key,total_questions").eq("id", exam_id).single().execute().data
    if not exam:
        return jsonify({"error": "Not found"}), 404
    if user_role != "super_admin" and exam["teacher_id"] != g.user_id:
        if user_role == "admin_sekolah" and str(exam.get("school_id", "")) == str(school_id or ""):
            pass
        else:
            return jsonify({"error": "Forbidden"}), 403

    question_types = exam.get("question_types") or {}
    essay_indices = [str(i) for i in range(int(exam.get("total_questions", 0)))
                     if is_essay(question_types.get(str(i)))]

    subs = supabase.table("submissions").select("id,student_id,answers,teacher_feedback,score,final_score,status,violations,penalty,submitted_at,profiles!inner(full_name)").eq("exam_id", exam_id).in_("status", ["submitted", "graded", "published"]).order("submitted_at", desc=False).execute().data or []

    # The points each question pays, from `exam_scoring` — the same parts the mark is
    # computed from and the results page is read from. This route used to build them
    # itself and, for a paper with no stored weights, divided the whole paper's 100
    # among the essays alone (`100 / len(essays)`), leaving every objective question
    # out of the total; and it put no `weight` on the per-question rows at all, so each
    # card in the queue said "Bobot: 0" beside the paper's own page saying "maks 15.2
    # poin". A weight that is not the one the mark is computed with is worse than no
    # weight: it is a number a teacher would act on.
    parts = exam_scoring.exam_parts(exam)

    result = []
    for s in subs:
        answers = s.get("answers") or {}
        if isinstance(answers, str):
            try: answers = json.loads(answers)
            except: answers = {}
        fb = s.get("teacher_feedback") or {}
        if isinstance(fb, str):
            try: fb = json.loads(fb)
            except: fb = {}
        fb_scores = fb.get("scores") or {}
        fb_comments = fb.get("comments") or {}
        graded_essays = sum(1 for ei in essay_indices if ei in fb_scores)
        preview = ""
        per_question = []
        for ei in essay_indices:
            ans = answers.get(ei)
            # One reader for the stored shape (`text`, then paragraphs, then text
            # typed into boxes on the paper). This block read `.text`/`.answer`
            # itself and cut the result at 100 characters, which is the whole
            # essay for most papers: the marking queue showed a preview and the
            # full answer never reached the marker.
            text = essay_answer_text(ans)
            if not preview and text:
                # The row preview in the sidebar is a summary on purpose; the
                # per-question preview below is the answer itself.
                preview = text[:150]
            # No per-question `preview` any more. The card used to read a hundred
            # characters of the answer here — a five-paragraph essay shown as its
            # first sentence, with nothing on screen saying it had been cut. Its
            # text now comes complete from the on-demand endpoint below, so the
            # truncated copy is gone rather than kept as a fallback: a fallback is
            # exactly when a teacher would be reading it and not know.
            per_question.append({
                "index": ei,
                "score": fb_scores.get(ei),
                "comment": fb_comments.get(ei, ""),
                "preview": text,
                # What this question pays, from the same parts the mark is made of:
                # a card that converted a percentage against its own guess would be
                # a second scoring rule, and the two would drift.
                "weight": parts.weights.get(ei, 0),
                # How many pages of this answer carry ink or a written note, said
                # before the canvas is fetched, because "this pupil drew something"
                # is a fact the list already holds and a teacher reads the card
                # header first. `_drawn_pages` counts the two ways a page is
                # answered and ignores a page that was only visited.
                "canvas_pages": _drawn_pages(ans),
            })
        profile = s.get("profiles") or {}
        result.append({
            "id": s["id"],
            # The learner the paper belongs to, carried so the queue can open that
            # learner's own report: this page marks one paper at a time, and "why
            # did this child land here" is the question the queue raises. `None`
            # for a row with no profile, and the link is then not rendered — a
            # door that 404s is worse than no door.
            "student_id": (str(s["student_id"]) if s.get("student_id") else None),
            "student_name": profile.get("full_name") or "-",
            "status": s["status"],
            "submitted_at": s.get("submitted_at"),
            "essay_count": len(essay_indices),
            "graded_essays": graded_essays,
            # A stored 0 is a mark, not a missing one: `or` let a paper that
            # scored nothing fall through to its objective score.
            "score": (s.get("final_score") if s.get("final_score") is not None
                      else s.get("score")),
            "score_penalty": s.get("penalty") or 0,
            "has_drawing": any(isinstance(answers.get(ei), dict) and answers[ei].get("pages") for ei in essay_indices),
            # How many short answers on this paper the app could not decide, so the
            # card can say so before a teacher opens it — the same flag the marking
            # page lists one by one. Counted from the stored map, never from a
            # recomputation: a teacher who has since fixed a key must not see the
            # old count reappear here.
            "review_count": len(answers.get("_needs_review") or {})
                            if isinstance(answers.get("_needs_review"), (dict, list, tuple, set)) else 0,
            "preview": preview,
            "questions": per_question,
            "teacher_feedback": fb,
        })

    try:
        from app.services import ai_grading_suggestion as ai_suggestions
        counts_by_submission = ai_suggestions.status_for(
            supabase, [r["id"] for r in result])
        for row in result:
            row["ai"] = counts_by_submission.get(str(row["id"])) or {
                "done": 0, "pending": 0, "failed": 0, "total": 0}
    except Exception:
        logger.exception("could not read AI suggestion counts for exam %s", exam_id)
        for row in result:
            row["ai"] = {"done": 0, "pending": 0, "failed": 0, "total": 0}

    return jsonify({
        "submissions": result,
        "total": len(result),
        "pending": sum(1 for r in result if r["status"] == "submitted"),
        "graded": sum(1 for r in result if r["status"] in ("graded", "published")),
        "essay_indices": essay_indices,
    })


@teacher_bp.route("/api/grading-queue/<exam_id>/answer/<submission_id>")
@teacher_or_admin_required
def api_grading_queue_answer(exam_id, submission_id):
    """One paper's essay answers — the typed text *and* the canvas — for the queue.

    The list endpoint above deliberately carries no images: it answers for a whole
    class at once, and a stored canvas is 50–100 KB, so sending every pupil's
    drawings with the list would put hundreds of megabytes behind one page load.
    This is the on-demand half, asked for the paper a teacher actually opened.

    It exists because the queue showed only one half of an essay answer. A paper
    whose essays are answered on the canvas (`essay_canvas`) — which is what a
    handwriting exam produces — read "Tidak ada jawaban teks" on every question
    while the drawing sat unread in `submissions.answers`, and the only way to see
    it was to leave the queue for each pupil's own detail page.

    The paper page behind each drawing travels with it: the student's canvas holds
    ink on transparency, so a drawing read without the sheet it was written on is a
    few strokes in empty space. `paper` is that page's URL, resolved from the exam's
    own `pdf_page_urls` by the same index the exam page wrote the canvas under.
    """
    supabase = get_supabase()
    # `answers` is asked for here rather than in a second read: the guard already
    # has the row open, and the drawings this endpoint exists to hand over live in
    # that column. It was missing from the select for one version of this route,
    # and the symptom was the whole feature: every question came back with no pages
    # — the panel would have shown a pupil who answered nothing, on every paper.
    sub, err = _guard_submission(
        supabase, submission_id, as_json=True,
        columns="id,exam_id,answers,exams(id,teacher_id,school_id)")
    if err:
        return err
    if str(sub.get("exam_id") or "") != str(exam_id):
        # The submission is the caller's to grade, but it is not this paper's.
        # Reading it through the wrong exam's pages would compose a pupil's answer
        # onto another paper's sheet.
        return jsonify({"error": "Submission bukan milik ujian ini"}), 404

    exam = supabase.table("exams").select(
        "id,total_questions,question_types,question_pages,pdf_page_urls"
    ).eq("id", exam_id).single().execute().data or {}

    qtypes = _as_dict(exam.get("question_types"))
    qpages = _as_dict(exam.get("question_pages"))
    paper = [str(u) for u in _as_list(exam.get("pdf_page_urls")) if u]
    answers = _as_dict(sub.get("answers"))

    questions = {}
    for i in range(int(exam.get("total_questions") or 0)):
        key = str(i)
        if not is_essay(qtypes.get(key)):
            continue
        ans = answers.get(key)
        text = ""
        pages_raw = {}
        if isinstance(ans, dict):
            text = str(ans.get("text") or ans.get("answer") or "").strip()
            pages_raw = ans.get("pages") or {}
        elif isinstance(ans, str):
            text = ans.strip()

        pages = []
        for pk, pd in (pages_raw or {}).items():
            if not isinstance(pd, dict):
                continue
            try:
                pidx = int(pk)
            except (TypeError, ValueError):
                continue
            canvas = pd.get("canvas") or ""
            boxes = [b for b in (pd.get("textBoxes") or [])
                     if isinstance(b, dict) and str(b.get("text") or "").strip()]
            # A page carrying neither ink nor a note is a page the pupil visited,
            # not a page they answered on.
            if not canvas and not boxes:
                continue
            pages.append({
                "page": pidx,
                "canvas": canvas,
                "textBoxes": boxes,
                "paper": paper[pidx] if 0 <= pidx < len(paper) else "",
            })
        pages.sort(key=lambda p: p["page"])

        questions[key] = {
            "index": i,
            "text": text,
            "pages": pages,
            # Which sheet this question was printed on, so the panel opens on the
            # page the pupil answered on rather than on page one of the paper.
            "question_page": str(qpages.get(key) or ""),
        }

    return jsonify({
        "submission_id": submission_id,
        "exam_id": exam_id,
        "paper_pages": len(paper),
        "questions": questions,
    })


# ── The statistics page, for the three roles that may read one ──────────
#
# The page answers "how are these exams doing" for whoever opened it, and the
# scope is decided by `analysis_scope`, which asks the same predicate the per-exam
# routes ask. This route's job is the middle: stamp the answer, cache it for a
# few minutes, and hand the documents the same report the page shows.

ANALYTICS_TTL = 300


# The roles that read the school's report here. A school admin does not: their
# reports live at `/admin-sekolah/analytics` and `/admin-sekolah/reports`, the
# same pages rendered with their own base path. Admitting them here as well is
# how a move becomes a preference — the school's own address is only the address
# once this one refuses. `super_admin` stays because there is no other door for
# a scope that spans every school; `tests/unit/test_admin_reports_home.py` holds
# the list.
@teacher_bp.route("/analytics")
@role_required("guru", "super_admin")
def analytics():
    """Performance over the caller's own scope: their exams, their school, or all."""
    supabase = get_supabase()
    lang = analysis_scope.language(request.args.get("lang"))
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    data = _scope_report(supabase, lang, date_from=date_from, date_to=date_to)
    return render_template("teacher/analytics.html", report=data, stats=_kpis(data),
                           dist_bins=data["bins"], exam_breakdown=data["rows"],
                           exam_labels=[row["title"][:20] for row in data["rows"]],
                           exam_avgs=[row["mean"] or 0 for row in data["rows"]],
                           exam_medians=[row["median"] or 0 for row in data["rows"]])


@teacher_bp.route("/analytics/download.csv")
@role_required("guru", "super_admin")
def analytics_csv():
    """The scope's report as a spreadsheet."""
    supabase = get_supabase()
    lang = analysis_scope.language(request.args.get("lang"))
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    data = _scope_report(supabase, lang, date_from=date_from, date_to=date_to)
    payload = analysis_scope.report_csv(data)
    buffer = io.BytesIO(payload.encode("utf-8-sig"))
    # Flask adds the charset to a text mimetype; naming it here as well duplicated
    # it, which is how this was found — the live response read
    # `text/csv; charset=utf-8; charset=utf-8`.
    return send_file(buffer, mimetype="text/csv", as_attachment=True,
                     download_name=analysis_scope.filename(data, "csv"))


@teacher_bp.route("/analytics/download.pdf")
@role_required("guru", "super_admin")
def analytics_pdf():
    """The scope's report as the document a school files."""
    supabase = get_supabase()
    lang = analysis_scope.language(request.args.get("lang"))
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    data = _scope_report(supabase, lang, date_from=date_from, date_to=date_to)
    pdf = analysis_scope.report_pdf(data)
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=analysis_scope.filename(data, "pdf"))


@teacher_bp.route("/analytics/print")
@role_required("guru", "super_admin")
def analytics_print():
    """The same report as paper.

    The same template rather than a second one: a print view built beside the
    screen view is a second copy of every number, and the two disagree the first
    time one of them is edited. `print_mode` only turns the sheet on — the page
    already hides its own chrome on paper (`@media print` in the template, which
    is how the result and marking pages print).
    """
    supabase = get_supabase()
    lang = analysis_scope.language(request.args.get("lang"))
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    data = _scope_report(supabase, lang, date_from=date_from, date_to=date_to)
    return render_template("teacher/analytics.html", report=data, stats=_kpis(data),
                           print_mode=True, dist_bins=data["bins"],
                           exam_breakdown=data["rows"],
                           exam_labels=[row["title"][:20] for row in data["rows"]],
                           exam_avgs=[row["mean"] or 0 for row in data["rows"]],
                           exam_medians=[row["median"] or 0 for row in data["rows"]])


def _kpis(data):
    """The four headline numbers the page has always shown."""
    totals = data["totals"]
    return {
        "total_exams": totals["exams"],
        "total_submissions": totals["participants"],
        "avg_score": totals["mean"] or 0,
        "pass_rate": totals["pass_rate"] or 0,
        "std_dev": totals["sd"] or 0,
    }


def _scope_report(supabase, lang, *, date_from=None, date_to=None,
                  school_filter=None, teacher_filter=None):
    """The caller's report, computed once per scope, language and range every five minutes.

    Built from a batch of queries over every exam in scope, which is the most
    expensive thing any teacher screen does; the cache key carries the role, the
    user *and* the school, because two admins of two schools must never share a
    row. The language is in the key as well, because the labels are rendered into
    the report rather than looked up at print time.  The date range is also in
    the key so that switching from "this year" to "last semester" does not hand
    back the cached totals of the other — and the two narrowing choices are in it
    for exactly the same reason: a report narrowed to one school is not the report
    for the whole scope, and serving one as the other would print the wrong totals
    beside the right rows.
    """
    key = (f"analytics:{g.get('user_role')}:{g.user_id}:"
           f"{g.get('user_school_id') or '-'}:{lang}:"
           f"{date_from or ''}:{date_to or ''}:"
           f"{school_filter or ''}:{teacher_filter or ''}")
    cached = cache_get(key)
    if cached:
        return analysis_scope.from_payload(cached)
    data = analysis_scope.report(supabase, g.get("user_role") or "", g.user_id,
                                 g.get("user_school_id"), lang=lang,
                                 date_from=date_from, date_to=date_to,
                                 school_filter=school_filter,
                                 teacher_filter=teacher_filter)
    cache_set(key, analysis_scope.as_payload(data), ttl=ANALYTICS_TTL)
    return data


@teacher_bp.route("/reports")
@role_required("guru", "super_admin")
def reports_hub():
    """Both reports a caller may file, as an index with a door per document.

    A report is *per exam* — one class, one paper — so a menu entry cannot name
    one, and that is the whole reason this page exists: the sidebar can offer
    "Analytics" and it can offer a scope, but "the report for this exam" is a
    choice only the reader can make. What the hub does is make that choice cheap,
    by listing both halves at once:

    * the **class document** (`/teacher/analysis/<exam_id>/report`) — the one a
      school files, with the cover, the distributions and a statement per learner;
    * the **learner document**
      (`/teacher/analysis/<exam_id>/report/student/<student_id>`) — one child's
      questions, with the reason each paid what it paid.

    Both lists come from the same scope the statistics page uses, in the same
    order and by the same predicate, so a child who appears here is a child the
    report routes will actually open. The exam half reads `_scope_report`, which
    is the *cached* statistics report — the numbers beside each door are the ones
    that door's page prints, because a second computation is how an index starts
    disagreeing with the document it indexes.
    """
    supabase = get_supabase()
    lang = analysis_scope.language(request.args.get("lang"))
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    # Two choices a scope wide enough to need them offers: which school, which
    # teacher. Read from the scope's *exams*, both to narrow this page and to fill
    # the dropdowns, and deliberately read without the reader's own filters — a
    # dropdown offering only what is already selected could never be used to
    # switch back. A value the caller's scope does not contain is not a filter at
    # all (`analysis_scope._narrow`), so a hand-typed id from another school shows
    # the whole scope rather than an empty page about somebody else's exams.
    school_filter = (request.args.get("school_id") or "").strip()
    teacher_filter = (request.args.get("teacher_id") or "").strip()
    choices = analysis_scope.scope_choices(
        supabase, g.get("user_role") or "", g.user_id, g.get("user_school_id"),
        date_from=date_from, date_to=date_to)
    data = _scope_report(supabase, lang, date_from=date_from, date_to=date_to,
                         school_filter=school_filter,
                         teacher_filter=teacher_filter)
    # Narrowed *before* the cap, which is the whole reason this narrowing is not a
    # box in the browser: the list is the newest 400 papers of whatever the scope
    # is, so filtering after that would show one school's papers only if they
    # happened to be among the newest 400 of the box.
    learners = analysis_scope.learners_in_scope(supabase, data["rows"])
    return render_template(
        "teacher/reports.html", report=data, learners=learners,
        # What the page's own search reads, compared there rather than here: the
        # list is already rendered, and a search that went back to the server
        # would ask the box to re-read forty exams so a reader could type a name
        # they can already see. The keys are lowercased once, in the route, so the
        # browser is not asked to fold the case of four hundred rows on each
        # keystroke. The school and the teacher are in the key because they are on
        # the row: typing a school is the same narrowing the dropdown does.
        learner_keys=[f"{row['name']} {row['exam_title']} {row['school']} "
                      f"{row['teacher']}".lower() for row in learners],
        # The cap, and whether the list hit it: a list that silently stops looks
        # like a school with that many children in it. It is the *narrowed* list
        # that is capped, so the note below it describes what was cut.
        learner_cap=analysis_scope.MAX_LEARNERS,
        learners_truncated=len(learners) >= analysis_scope.MAX_LEARNERS,
        # The dropdowns' own contents, and which of them is currently applied — as
        # the scope's values, not as the raw query string: a choice the scope does
        # not offer showed the whole scope, so the form must show "all" beside it
        # rather than pretend the parameter did something.
        scope_choices=choices,
        school_filter=school_filter if any(o["id"] == school_filter
                                           for o in choices["schools"]) else "",
        teacher_filter=teacher_filter if any(o["id"] == teacher_filter
                                             for o in choices["teachers"]) else "")


@teacher_bp.route("/reset-password", methods=["POST"])
@login_required
def teacher_reset_password():
    if g.get("user_role") not in ("guru",):
        return jsonify({"error": "Forbidden"}), 403
    supabase = get_supabase()
    pw = request.form.get("password", "").strip()
    if len(pw) < 6:
        return jsonify({"error": "Password minimal 6 karakter"}), 400
    try:
        supabase.auth.admin.update_user_by_id(g.user_id, {"password": pw})
        log_activity("reset_password", "user", g.user_id, user_id=g.user_id)
        return jsonify({"success": True, "message": "Password berhasil diubah"})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@teacher_bp.route("/profile/update", methods=["POST"])
@login_required
def teacher_update_profile():
    if g.get("user_role") not in ("guru",):
        return jsonify({"error": "Forbidden"}), 403
    supabase = get_supabase()
    data = {}
    for key in ("phone",):
        val = request.form.get(key)
        if val is not None:
            data[key] = val.strip()
    if not data:
        return jsonify({"error": "Tidak ada data yang diubah"}), 400
    try:
        supabase.table("profiles").update(data).eq("id", g.user_id).execute()
        log_activity("update", "profile", g.user_id, new_data=data, user_id=g.user_id)
        return jsonify({"success": True, "message": "Profil berhasil diperbarui"})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@teacher_bp.route("/assignments", methods=["GET", "POST"])
@teacher_or_admin_required
def assignments():
    supabase = get_supabase()
    school_id = g.get("user_school_id")
    if not school_id:
        if request.is_json or request.headers.get("HX-Request"):
            return jsonify({"error": "School not found"}), 400
        return redirect("/teacher/dashboard")

    if request.method == "POST":
        if g.get("user_role") not in ("admin_sekolah", "super_admin"):
            return jsonify({"error": "Hanya admin sekolah yang bisa menambah kelas"}), 403
        class_id = request.form.get("class_id")
        subject_id = request.form.get("subject_id")
        if not class_id or not subject_id:
            if request.is_json or request.headers.get("HX-Request"):
                return jsonify({"error": "Class and subject required"}), 400
            return redirect("/teacher/dashboard")
        try:
            # on_conflict names the constraint that a repeat should collide with.
            # Without it supabase-py targets the primary key, and this payload has
            # no `id` — so there is nothing to conflict with, and assigning a pair
            # that already exists fails on UNIQUE(teacher_id, class_id, subject_id)
            # with 23505 instead of updating the row it was meant to update.
            res = supabase.table("teacher_assignments").upsert({
                "teacher_id": g.user_id,
                "class_id": class_id,
                "subject_id": subject_id,
                "school_id": school_id,
            }, on_conflict="teacher_id,class_id,subject_id").execute()
            aid = res.data[0]["id"] if res.data else None
            # The teacher's own list and the school's subject count are cached;
            # an assignment the teacher just made must appear immediately.
            invalidate_teacher_assignments(g.user_id, school_id)
            log_activity("create", "teacher_assignment", aid, new_data={"class_id": class_id, "subject_id": subject_id}, user_id=g.user_id)
            if request.is_json or request.headers.get("HX-Request"):
                return jsonify({"success": True})
            return redirect("/teacher/dashboard")
        except Exception as e:
            if request.is_json or request.headers.get("HX-Request"):
                return jsonify({"error": str(e)}), 400
            return redirect("/teacher/dashboard")

    return jsonify(teacher_assignments_for(g.user_id, school_id))


@teacher_bp.route("/assignments/<assignment_id>", methods=["DELETE"])
@teacher_or_admin_required
def delete_assignment(assignment_id):
    if g.get("user_role") not in ("admin_sekolah", "super_admin"):
        return jsonify({"error": "Hanya admin sekolah yang bisa menghapus kelas"}), 403
    supabase = get_supabase()
    try:
        supabase.table("teacher_assignments").delete().eq("id", assignment_id).eq("teacher_id", g.user_id).execute()
        invalidate_teacher_assignments(g.user_id, g.get("user_school_id"))
        log_activity("delete", "teacher_assignment", assignment_id, user_id=g.user_id)
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@teacher_bp.route("/api/ai/wizard-status")
@teacher_or_admin_required
def ai_wizard_status():
    from app.services.ai_service import get_teacher_ai_status
    return jsonify(get_teacher_ai_status(g.user_id))


@teacher_bp.route("/api/ai/test-demo", methods=["POST"])
@teacher_or_admin_required
def ai_test_demo():
    from app.services.ai_service import _get_demo_key, _call_ai
    key = _get_demo_key()
    if not key:
        return jsonify({"error": "Demo key tidak tersedia. Hubungi admin."}), 400
    try:
        raw = _call_ai(key, 'Jawab dalam satu kata: Berapa 2+2? Format JSON: {"answer": <number>}')
        import json
        data = json.loads(raw.strip().replace("```json", "").replace("```", "").strip())
        if data.get("answer") == 4:
            return jsonify({"success": True, "message": "✅ Demo AI aktif! Koneksi berhasil."})
        return jsonify({"success": True, "message": f"✅ Demo AI aktif. Response: {raw[:80]}"})
    except Exception as e:
        return jsonify({"error": f"❌ Gagal: {str(e)[:120]}"}), 400


@teacher_bp.route("/ai-settings")
@teacher_or_admin_required
def ai_settings():
    supabase = get_supabase()
    keys = supabase.table("teacher_ai_keys").select("*").eq("teacher_id", g.user_id).order("created_at", desc=True).execute().data or []
    settings_res = supabase.table("teacher_ai_settings").select("*").eq("teacher_id", g.user_id).limit(1).execute()
    if not settings_res.data:
        default_prompts = [
            {"id": "default", "label": "Default (Semua Mapel)", "template": "Kamu adalah asisten koreksi ujian. Koreksi jawaban esai berikut berdasarkan soal dan bobot maksimal.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}) dan feedback singkat dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "ipa", "label": "IPA / Sains", "template": "Kamu adalah asisten koreksi mata pelajaran IPA (Fisika, Kimia, Biologi, Earth Science).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: keakuratan konsep sains, penggunaan istilah ilmiah yang tepat, logika ilmiah, dan kelengkapan jawaban. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "matematika", "label": "Matematika", "template": "Kamu adalah asisten koreksi mata pelajaran Matematika.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran rumus, ketepatan langkah-langkah penyelesaian, keakuratan perhitungan, dan kesimpulan akhir. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "bahasa", "label": "Bahasa (Inggris/Indonesia/Arab/Mandarin)", "template": "Kamu adalah asisten koreksi mata pelajaran Bahasa (Indonesia, Inggris, Arab, Mandarin).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: tata bahasa (grammar/tata bahasa), kosa kata (vocabulary/kosakata), struktur tulisan, kesesuaian konteks, dan kreativitas. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "ips", "label": "IPS / Sosial", "template": "Kamu adalah asisten koreksi mata pelajaran IPS (Geografi, Sosiologi, Ekonomi).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kedalaman analisis, penggunaan data/contoh konkret, argumen logis, dan keterkaitan antar konsep sosial. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "ict", "label": "ICT / Coding", "template": "Kamu adalah asisten koreksi mata pelajaran ICT, Coding, dan Computer Science.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran logika algoritma, sintaks kode, efisiensi solusi, dan dokumentasi/penjelasan. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "agama", "label": "Agama", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Agama.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman konsep keagamaan, ketepatan dalil/sumber, implementasi dalam kehidupan, dan sikap toleransi. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "penjas", "label": "PJOK / Olahraga", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Jasmani, Olahraga, dan Kesehatan.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman teori olahraga, teknik gerakan, keselamatan, dan kebugaran jasmani. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "iot", "label": "IoT / Teknologi", "template": "Kamu adalah asisten koreksi mata pelajaran Internet of Things dan Teknologi Embedded.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman sistem IoT, integrasi sensor, jaringan komunikasi, dan pemecahan masalah teknis. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "ketat", "label": "Ketat (Semua Mapel)", "template": "Kamu adalah pemeriksa ujian yang sangat ketat. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Jangan mudah memberi nilai tinggi. Feedback harus menyebutkan kekurangan secara spesifik.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
            {"id": "ringan", "label": "Ringan (Semua Mapel)", "template": "Kamu adalah guru yang baik hati dan memotivasi. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Beri nilai maksimal jika jawaban mendekati benar. Feedback yang membangun dan memotivasi.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        ]
        supabase.table("teacher_ai_settings").insert({
            "teacher_id": g.user_id, "prompts": default_prompts, "active_prompt_id": "default"
        }).execute()
        settings = {"teacher_id": g.user_id, "prompts": default_prompts, "active_prompt_id": "default"}
    else:
        settings = settings_res.data[0]
        pr = settings.get("prompts")
        if isinstance(pr, str):
            try:
                settings["prompts"] = json.loads(pr)
            except (json.JSONDecodeError, TypeError):
                settings["prompts"] = []
        elif pr is None:
            settings["prompts"] = []
        # Upgrade a row that holds no prompts at all — an old save that wrote an
        # empty list, or a row created before the catalogue existed.
        #
        # The condition used to be `len(prompts) < 3`, which was a heuristic for
        # "written by an older version" back when the only way a row could hold
        # fewer than three was that older version. Now that a teacher can delete a
        # prompt, two prompts is a state they *chose*, and this branch reinstated
        # the ten built-ins on the next page load — the delete button would appear
        # to work and then quietly undo itself. Emptiness is the property that
        # actually means "nothing was ever chosen here".
        try:
            if not settings.get("prompts"):
                default_prompts = [
                    {"id": "default", "label": "Default (Semua Mapel)", "template": "Kamu adalah asisten koreksi ujian. Koreksi jawaban esai berikut berdasarkan soal dan bobot maksimal.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}) dan feedback singkat dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "ipa", "label": "IPA / Sains", "template": "Kamu adalah asisten koreksi mata pelajaran IPA (Fisika, Kimia, Biologi, Earth Science).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: keakuratan konsep sains, penggunaan istilah ilmiah yang tepat, logika ilmiah, dan kelengkapan jawaban. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "matematika", "label": "Matematika", "template": "Kamu adalah asisten koreksi mata pelajaran Matematika.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran rumus, ketepatan langkah-langkah penyelesaian, keakuratan perhitungan, dan kesimpulan akhir. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "bahasa", "label": "Bahasa (Inggris/Indonesia/Arab/Mandarin)", "template": "Kamu adalah asisten koreksi mata pelajaran Bahasa (Indonesia, Inggris, Arab, Mandarin).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: tata bahasa (grammar/tata bahasa), kosa kata (vocabulary/kosakata), struktur tulisan, kesesuaian konteks, dan kreativitas. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "ips", "label": "IPS / Sosial", "template": "Kamu adalah asisten koreksi mata pelajaran IPS (Geografi, Sosiologi, Ekonomi).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kedalaman analisis, penggunaan data/contoh konkret, argumen logis, dan keterkaitan antar konsep sosial. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "ict", "label": "ICT / Coding", "template": "Kamu adalah asisten koreksi mata pelajaran ICT, Coding, dan Computer Science.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran logika algoritma, sintaks kode, efisiensi solusi, dan dokumentasi/penjelasan. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "agama", "label": "Agama", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Agama.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman konsep keagamaan, ketepatan dalil/sumber, implementasi dalam kehidupan, dan sikap toleransi. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "penjas", "label": "PJOK / Olahraga", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Jasmani, Olahraga, dan Kesehatan.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman teori olahraga, teknik gerakan, keselamatan, dan kebugaran jasmani. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "iot", "label": "IoT / Teknologi", "template": "Kamu adalah asisten koreksi mata pelajaran Internet of Things dan Teknologi Embedded.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman sistem IoT, integrasi sensor, jaringan komunikasi, dan pemecahan masalah teknis. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "ketat", "label": "Ketat (Semua Mapel)", "template": "Kamu adalah pemeriksa ujian yang sangat ketat. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Jangan mudah memberi nilai tinggi. Feedback harus menyebutkan kekurangan secara spesifik.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                    {"id": "ringan", "label": "Ringan (Semua Mapel)", "template": "Kamu adalah guru yang baik hati dan memotivasi. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Beri nilai maksimal jika jawaban mendekati benar. Feedback yang membangun dan memotivasi.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
                ]
                supabase.table("teacher_ai_settings").update({
                    "prompts": default_prompts, "active_prompt_id": "default"
                }).eq("teacher_id", g.user_id).execute()
                settings["prompts"] = default_prompts
                settings["active_prompt_id"] = "default"
        except Exception as e:
            current_app.logger.error(f"Auto-upgrade prompts error: {e}")
    # The prompt the grading pipeline actually reads. `settings.prompts` above is
    # the older one-row template store, kept so an existing teacher's text is not
    # lost; the per-subject table is the one that is in force.
    from app.services import ai_grading_settings
    prompt_choices = ai_grading_settings.subject_choices(supabase, g.user_id)
    saved_prompts = ai_grading_settings.list_prompts(supabase, g.user_id)
    return render_template("teacher/ai_settings.html", keys=keys, settings=settings,
                           prompt_choices=prompt_choices, saved_prompts=saved_prompts,
                           prompt_max=ai_grading_settings.limits()["max_chars"],
                           sample_prompt=ai_grading_settings.sample_prompt())


@teacher_bp.route("/ai-settings/add-key", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
def ai_add_key():
    supabase = get_supabase()
    provider = request.form.get("provider", "gemini")
    api_key = request.form.get("api_key", "").strip()
    label = request.form.get("label", "").strip()
    base_url = request.form.get("base_url", "").strip()
    model_name = request.form.get("model_name", "").strip()
    if not api_key:
        flash("API Key wajib diisi", "error")
        return redirect("/teacher/ai-settings")
    supabase.table("teacher_ai_keys").update({"is_active": False}).eq("teacher_id", g.user_id).execute()
    data = {
        "teacher_id": g.user_id, "provider": provider,
        "api_key": api_key, "label": label or provider,
        "is_active": True,
    }
    if provider == "custom":
        data["base_url"] = base_url
        data["model_name"] = model_name or "gpt-4o-mini"
    supabase.table("teacher_ai_keys").insert(data).execute()
    flash("API Key berhasil ditambahkan dan diaktifkan", "success")
    return redirect("/teacher/ai-settings")


@teacher_bp.route("/ai-settings/<key_id>/toggle", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
def ai_toggle_key(key_id):
    supabase = get_supabase()
    key = supabase.table("teacher_ai_keys").select("is_active").eq("id", key_id).eq("teacher_id", g.user_id).single().execute()
    if key.data:
        if key.data.get("is_active"):
            supabase.table("teacher_ai_keys").update({"is_active": False}).eq("id", key_id).execute()
        else:
            supabase.table("teacher_ai_keys").update({"is_active": False}).eq("teacher_id", g.user_id).execute()
            supabase.table("teacher_ai_keys").update({"is_active": True}).eq("id", key_id).execute()
    return redirect("/teacher/ai-settings")


@teacher_bp.route("/ai-settings/<key_id>/delete", methods=["POST"])
@subscription_write_required
@teacher_or_admin_required
def ai_delete_key(key_id):
    supabase = get_supabase()
    supabase.table("teacher_ai_keys").delete().eq("id", key_id).eq("teacher_id", g.user_id).execute()
    flash("API Key berhasil dihapus", "success")
    return redirect("/teacher/ai-settings")


@teacher_bp.route("/ai-settings/save-prompt", methods=["POST"])
@subscription_write_required
@require_subscription("ai_grading")
@teacher_or_admin_required
def ai_save_prompt():
    """Retired: a stored template no grading call reads is worse than none.

    This box used to write a list of whole prompt templates to
    `teacher_ai_settings`. Marking has not read that list since the rubric moved to
    one row per subject, so the only thing the box could still do was tell a
    teacher their rubric was saved while nothing used it. It now says where the
    rubric lives instead, and writes nothing.
    """
    flash("Prompt penilaian kini disimpan per mapel — tulis di kotak mapel pada "
          "halaman ini.", "info")
    return redirect("/teacher/ai-settings#prompts")


@teacher_bp.route("/ai-settings/prompt", methods=["POST"])
@teacher_or_admin_required
@require_subscription("ai_grading")
def ai_save_subject_prompt():
    """Save the caller's rubric for one subject.

    The subject is checked against what this teacher actually teaches
    (`ai_grading_settings.can_write_subject`): a prompt is personal, but a
    subject is not, and writing a rubric for a subject one does not teach is how
    a shared browser ends up grading another department's papers.
    """
    from app.services import ai_grading_settings

    subject = request.form.get("subject", "").strip()
    text = request.form.get("prompt_text", "")
    if not subject:
        flash("Mapel wajib dipilih", "error")
        return redirect("/teacher/ai-settings#prompts")
    try:
        row = ai_grading_settings.save_prompt(
            get_supabase(), teacher_id=g.user_id, subject=subject,
            prompt_text=text, label=request.form.get("label"),
            updated_by=g.user_id)
    except PermissionError as exc:
        # `failure.sentence` is the one place that decides what a reader is told;
        # our own message is carried through it rather than pasted into a toast.
        flash(failure.sentence(exc), "error")
        return redirect("/teacher/ai-settings#prompts")
    except ValueError as exc:
        flash(failure.sentence(exc), "error")
        return redirect("/teacher/ai-settings#prompts")
    log_activity("update", "ai_grading_prompt", row.get("id"),
                 new_data={"subject": row.get("subject_key"),
                           "version": row.get("version")},
                 user_id=g.user_id)
    flash(f"Prompt {row.get('subject_label') or subject} disimpan "
          f"(versi {row.get('version')})", "success")
    return redirect("/teacher/ai-settings#prompts")


@teacher_bp.route("/ai-settings/prompt/delete", methods=["POST"])
@teacher_or_admin_required
@require_subscription("ai_grading")
def ai_delete_subject_prompt():
    """Remove one subject's rubric; the default one then applies again."""
    from app.services import ai_grading_settings

    subject = request.form.get("subject", "").strip()
    removed = ai_grading_settings.delete_prompt(
        get_supabase(), teacher_id=g.user_id, subject=subject)
    flash("Prompt dihapus" if removed else "Prompt tidak ditemukan",
          "success" if removed else "error")
    return redirect("/teacher/ai-settings#prompts")


@teacher_bp.route("/api/ai/suggestion/<suggestion_id>/apply", methods=["POST"])
@teacher_or_admin_required
@require_subscription("ai_grading")
def ai_suggestion_apply(suggestion_id):
    """Record that the teacher accepted a suggestion, and hand back its value.

    The mark is *not* written here. The route records the acceptance in the
    audit with `source='ai_suggestion'` and returns the percentage the teacher's
    field should hold; the existing save path writes `teacher_feedback.scores`
    when the teacher presses Simpan. That keeps one writer for a mark, and it
    keeps the last word with the teacher — they can change the number after
    applying it, and the save then records that too.
    """
    from app.services import ai_grading_suggestion as suggestions

    supabase = get_supabase()
    row = row_or_none(
        supabase.table(suggestions.TABLE).select("*")
        .eq("id", suggestion_id).maybe_single().execute()
    )
    if not row:
        return jsonify({"error": "Saran AI tidak ditemukan"}), 404
    _gb, err = _guard_submission(supabase, row["attempt_id"], as_json=True)
    if err:
        return err
    if row.get("model") == "objective-feedback" and row.get("provider") == "xlsx":
        return jsonify({"error": "Nilai soal objektif dihitung oleh ScanGrade."}), 409
    if row.get("status") != "done" or row.get("skor_saran") is None:
        return jsonify({"error": "Saran AI belum selesai"}), 409

    percent = suggestions.percent_of(row)
    question_index = int(row["question_index"])
    sub = row_or_none(
        supabase.table("submissions").select("teacher_feedback")
        .eq("id", row["attempt_id"]).maybe_single().execute()
    )
    feedback = (sub or {}).get("teacher_feedback") or {}
    if isinstance(feedback, str):
        try:
            feedback = json.loads(feedback)
        except (json.JSONDecodeError, TypeError):
            feedback = {}
    before = (feedback.get("scores") or {}).get(str(question_index))
    try:
        grading_assist.record_score_change(
            supabase, row["attempt_id"], question_index, g.user_id,
            before, percent, source="ai_suggestion", suggestion_id=suggestion_id,
            note="skor awal dari saran AI, diterapkan oleh guru")
    except Exception:
        logger.exception("could not record the AI suggestion application for %s",
                         suggestion_id)

    supabase.table(suggestions.TABLE).update({
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "applied_by": g.user_id,
        "applied_score": percent,
    }).eq("id", suggestion_id).execute()
    return jsonify({"success": True, "percent": percent,
                    "points": row.get("skor_saran"),
                    "max_points": row.get("poin_maks")})


@teacher_bp.route("/api/ai/suggestion/<suggestion_id>/ignore", methods=["POST"])
@teacher_or_admin_required
@require_subscription("ai_grading")
def ai_suggestion_ignore(suggestion_id):
    """Dismiss a suggestion. No score moves, so nothing is audited."""
    from app.services import ai_grading_suggestion as suggestions

    supabase = get_supabase()
    row = row_or_none(
        supabase.table(suggestions.TABLE).select("id,attempt_id,status")
        .eq("id", suggestion_id).maybe_single().execute()
    )
    if not row:
        return jsonify({"error": "Saran AI tidak ditemukan"}), 404
    _gb, err = _guard_submission(supabase, row["attempt_id"], as_json=True)
    if err:
        return err
    supabase.table(suggestions.TABLE).update({"status": "ignored"}) \
        .eq("id", suggestion_id).execute()
    return jsonify({"success": True})


@teacher_bp.route("/ai-settings/reset-prompt", methods=["POST"])
@subscription_write_required
@require_subscription("ai_grading")
@teacher_or_admin_required
def ai_reset_prompt():
    default_prompts = [
        {"id": "default", "label": "Default (Semua Mapel)", "template": "Kamu adalah asisten koreksi ujian. Koreksi jawaban esai berikut berdasarkan soal dan bobot maksimal.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}) dan feedback singkat dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "ipa", "label": "IPA / Sains", "template": "Kamu adalah asisten koreksi mata pelajaran IPA (Fisika, Kimia, Biologi, Earth Science).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: keakuratan konsep sains, penggunaan istilah ilmiah yang tepat, logika ilmiah, dan kelengkapan jawaban. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "matematika", "label": "Matematika", "template": "Kamu adalah asisten koreksi mata pelajaran Matematika.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran rumus, ketepatan langkah-langkah penyelesaian, keakuratan perhitungan, dan kesimpulan akhir. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "bahasa", "label": "Bahasa (Inggris/Indonesia/Arab/Mandarin)", "template": "Kamu adalah asisten koreksi mata pelajaran Bahasa (Indonesia, Inggris, Arab, Mandarin).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: tata bahasa (grammar/tata bahasa), kosa kata (vocabulary/kosakata), struktur tulisan, kesesuaian konteks, dan kreativitas. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "ips", "label": "IPS / Sosial", "template": "Kamu adalah asisten koreksi mata pelajaran IPS (Geografi, Sosiologi, Ekonomi).\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kedalaman analisis, penggunaan data/contoh konkret, argumen logis, dan keterkaitan antar konsep sosial. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "ict", "label": "ICT / Coding", "template": "Kamu adalah asisten koreksi mata pelajaran ICT, Coding, dan Computer Science.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: kebenaran logika algoritma, sintaks kode, efisiensi solusi, dan dokumentasi/penjelasan. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "agama", "label": "Agama", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Agama.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman konsep keagamaan, ketepatan dalil/sumber, implementasi dalam kehidupan, dan sikap toleransi. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "penjas", "label": "PJOK / Olahraga", "template": "Kamu adalah asisten koreksi mata pelajaran Pendidikan Jasmani, Olahraga, dan Kesehatan.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman teori olahraga, teknik gerakan, keselamatan, dan kebugaran jasmani. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "iot", "label": "IoT / Teknologi", "template": "Kamu adalah asisten koreksi mata pelajaran Internet of Things dan Teknologi Embedded.\n\nSoal: {question}\nPedoman Penskoran: {rubric}\nBobot Maksimal: {max_score} poin\nJawaban Siswa: \"{answer}\"\n\nBerikan skor (0-{max_score}). Nilai berdasarkan: pemahaman sistem IoT, integrasi sensor, jaringan komunikasi, dan pemecahan masalah teknis. Feedback dalam bahasa Indonesia.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "ketat", "label": "Ketat (Semua Mapel)", "template": "Kamu adalah pemeriksa ujian yang sangat ketat. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Jangan mudah memberi nilai tinggi. Feedback harus menyebutkan kekurangan secara spesifik.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
        {"id": "ringan", "label": "Ringan (Semua Mapel)", "template": "Kamu adalah guru yang baik hati dan memotivasi. Koreksi jawaban esai berikut.\n\nSoal: {question}\nBobot Maksimal: {max_score} poin\nJawaban: \"{answer}\"\n\nBerikan skor (0-{max_score}). Beri nilai maksimal jika jawaban mendekati benar. Feedback yang membangun dan memotivasi.\nFormat JSON: {\"score\": <number>, \"feedback\": \"<string>\"}"},
    ]
    supabase = get_supabase()
    supabase.table("teacher_ai_settings").upsert({
        "teacher_id": g.user_id, "prompts": default_prompts, "active_prompt_id": "default"
    }).execute()
    flash("Prompt dikembalikan ke default", "success")
    return redirect("/teacher/ai-settings")


def _resolve_grade_component(supabase, school_id, raw):
    """A component id the school owns, or ``None``.

    A posted id is untrusted: another school's component would be a cross-tenant
    write, and a stale id would be a dangling reference. Anything not in this
    school's own list is dropped to ``None`` (an uncategorised paper), which is a
    valid state — the paper just falls back out of the weighted sum.
    """
    cid = (raw or "").strip()
    if not cid or not school_id:
        return None
    return cid if cid in grade_weighting.component_ids(supabase, school_id) else None


def _flash_weight_gap(gap):
    """Warn the teacher that a paper they filed misses the weighted final mark.

    A paper whose component the subject does not weight is counted in `untagged`
    by :func:`grade_weighting.compute` — it contributes nothing. Saving is the
    moment the teacher is standing in front of the decision, so the warning names
    both the component filed and a component that *would* count, not just that
    something is wrong. Silence is the whole point in the three non-gap cases
    (uncategorised, no policy, foreign component), which is why this reads
    :func:`grade_weighting.paper_weight_gap` rather than re-deriving the rule.
    """
    if not gap:
        return
    counts = ", ".join(gap.get("weighted") or []) or "-"
    flash(
        f"Ujian ini terdaftar di komponen '{gap.get('name')}' yang tidak diberi "
        f"bobot mapel ini, jadi tidak dihitung di Nilai Akhir. Komponen yang "
        f"dihitung: {counts}.",
        "warning",
    )


def _grade_components_by_subject(supabase, school_id):
    """``{subject_id: [components]}`` for a school's whole weight policy.

    Read once for the builder, so its component picker can follow whichever
    subject the teacher selects without a request per change. Every subject is
    listed: a subject the admin never touched follows the school default (058), so
    its picker offers the same categories as a customised one — this is why the
    dropdown no longer only ever shows Classwork.
    """
    if not school_id:
        return {}
    year = ta_service.active_school_year(supabase, school_id) or {}
    custom = grade_weighting.configs_for_school(supabase, school_id, year.get("id"))
    # The default this year is under (067): the year's own, else the one in force
    # when it opened, else the school floor. Read with the year, because the picker
    # is offering categories for a paper being built in *this* year.
    defaults = grade_weighting.default_config(supabase, school_id, year.get("id"))
    if not custom and not defaults:
        return {}
    comps = {str(c["id"]): c for c in grade_weighting.list_components(supabase, school_id)
             if c.get("is_active")}
    subjects = (supabase.table("subjects").select("id")
                .eq("school_id", school_id).eq("is_active", True)
                .execute().data or [])
    out = {}
    for subject in subjects:
        sid = str(subject["id"])
        weights = custom.get(sid) or defaults
        if not weights:
            continue
        out[sid] = [
            {"id": cid, "name": (comps.get(cid) or {}).get("name") or "?",
             "weight": weights[cid]}
            for cid in weights if cid in comps
        ]
    return out


def _grade_roster_context(supabase, school_id, role_name):
    """Which subjects and pupils this viewer may see, and in which classes.

    A guru is bounded by their own active assignments: the subjects come from
    ``teacher_assignments`` (the same rows the dashboard and the exam builder
    trust), and each subject carries only the classes it is taught in, so a pupil
    in a class the guru does not teach this subject to is not in the table. The
    school admin runs the building and sees the whole roster.

    Returns ``(subjects, class_map, class_ids_by_subject, whole_school)``:
    ``class_ids_by_subject`` is ``{subject_id: set(class_id)}`` for a guru and
    ``None`` for an admin, whose answer is every class.
    """
    classes = school_classes(school_id)
    class_map = {str(c["id"]): c for c in classes}
    if role_name == "admin_sekolah" or not school_id:
        return school_subjects(school_id), class_map, None, True
    year_name = (ta_service.active_school_year(supabase, school_id) or {}).get("name")
    pairs = ta_service.current_pairs(supabase, school_id, g.user_id, year_name)
    subject_ids = sorted({s for _c, s in pairs})
    if not subject_ids:
        return [], class_map, {}, False
    rows = (supabase.table("subjects").select("*")
            .eq("school_id", school_id).in_("id", subject_ids)
            .order("name").execute().data or [])
    by_subject: dict[str, set] = {}
    for class_id, subject_id in pairs:
        by_subject.setdefault(subject_id, set()).add(class_id)
    return rows, class_map, by_subject, False


def _grade_table(supabase, school_id, role_name, requested):
    """One context for the grade table, shared by the page and both exports.

    The final mark is not a plain mean. It is the school's own policy, computed by
    :func:`grade_weighting.subject_finals` — the same read the XLSX and PDF use, so
    the number on screen and the number in a spreadsheet cannot disagree. A school
    that configured no weights gets the simple mean back, marked ``"simple"``.

    Scoping, stated so no caller can widen it: a guru's subjects and classes come
    from their active assignments; a requested subject the viewer does not teach
    falls back to their default rather than leaking another subject's roster.
    """
    year = ta_service.active_school_year(supabase, school_id) if school_id else None
    year_id = (year or {}).get("id")
    subjects, class_map, classes_by_subject, whole_school = _grade_roster_context(
        supabase, school_id, role_name)
    subjects = sorted(subjects, key=lambda s: (s.get("name") or "").lower())

    allowed_subjects = {str(s["id"]): s for s in subjects}
    subject_id = requested if requested in allowed_subjects else (
        str(subjects[0]["id"]) if subjects else "")
    subject = allowed_subjects.get(subject_id)

    if whole_school:
        query = supabase.table("profiles").select(ta_service.STUDENT_COLUMNS)\
            .eq("role", "murid")
        if school_id:
            query = query.eq("school_id", school_id)
        students = query.execute().data or []
    elif subject_id:
        students = ta_service.students_in_classes(
            supabase, school_id, classes_by_subject.get(subject_id, set()))
    else:
        students = []

    marks = {}
    if subject_id and students:
        marks = grade_weighting.subject_finals(
            supabase, school_id, subject_id, year_id, [s["id"] for s in students])

    kkm = subject and kkm_service.effective(
        supabase, school_id, subject_id, year_id=year_id) or kkm_service.DEFAULT_KKM

    weights = grade_weighting.effective_config(supabase, school_id, subject_id, year_id) \
        if subject_id else {}
    comp_names = {str(c["id"]): (c.get("name") or "?")
                  for c in grade_weighting.list_components(supabase, school_id)} \
        if weights else {}

    rows = []
    for st in students:
        cid = str(st.get("class_id") or "")
        cls = class_map.get(cid)
        mark = marks.get(str(st["id"])) or grade_weighting.compute([], {})
        detail = [dict(d, name=comp_names.get(str(d.get("component_id")), "?"))
                  for d in (mark.get("detail") or [])]
        rows.append({
            "id": st["id"],
            "full_name": st.get("full_name") or "",
            "nisn": st.get("nisn") or "",
            "nis": st.get("nis") or "",
            "class_id": cid,
            "class_name": (cls or {}).get("name") or "",
            "grade_level": (cls or {}).get("grade_level"),
            "final": mark.get("final"),
            "mode": mark.get("mode"),
            "detail": detail,
            "untagged": mark.get("untagged") or 0,
        })
    rows.sort(key=lambda r: (r["class_name"], r["full_name"].lower()))

    components = [{"name": comp_names.get(cid, "?"), "weight": weights[cid]}
                  for cid in weights if cid in comp_names]
    return {
        "rows": rows, "subjects": subjects, "subject": subject,
        "subject_id": subject_id, "components": components, "kkm": kkm,
        "year": year, "year_name": (year or {}).get("name") or "",
        "class_count": len({r["class_id"] for r in rows if r["class_id"]}),
    }


@teacher_bp.route("/students")
@teacher_or_admin_required
def students():
    """The teacher's grade table: class, name, NISN and the weighted final mark."""
    supabase = get_supabase()
    school_id = g.get("user_school_id")
    ctx = _grade_table(supabase, school_id, g.get("user_role"),
                       (request.args.get("subject_id") or "").strip())
    return render_template(
        "teacher/students.html", students=ctx["rows"], subjects=ctx["subjects"],
        subject=ctx["subject"], subject_id=ctx["subject_id"],
        components=ctx["components"], kkm=ctx["kkm"], year_name=ctx["year_name"],
        is_admin=(g.get("user_role") == "admin_sekolah"),
        class_count=ctx["class_count"],
    )


@teacher_bp.route("/students/export.xlsx")
@teacher_or_admin_required
def students_export_xlsx():
    """The roster as a spreadsheet, with one column per weighted component."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    supabase = get_supabase()
    school_id = g.get("user_school_id")
    ctx = _grade_table(supabase, school_id, g.get("user_role"),
                       (request.args.get("subject_id") or "").strip())
    weighted = bool(ctx["components"])
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Nilai"
    head = ["Kelas", "Nama", "NISN"]
    if weighted:
        head += [c["name"] for c in ctx["components"]]
    head += ["Nilai Akhir" if weighted else "Rata-rata"]
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4F46E5")
        cell.alignment = Alignment(horizontal="center")
    by_id = {c["name"]: c for c in ctx["components"]}
    for r in ctx["rows"]:
        line = [r["class_name"], r["full_name"], r["nisn"] or r["nis"]]
        if weighted:
            detail = {d["name"]: d for d in r["detail"]}
            line += [(detail.get(c["name"]) or {}).get("average") for c in ctx["components"]]
        line.append(r["final"])
        ws.append(line)
    ws.freeze_panes = "A2"
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    safe = (ctx["subject"].get("name") if ctx["subject"] else "mapel").replace(" ", "_")
    return send_file(buf, as_attachment=True,
                     download_name=f"nilai_{safe}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@teacher_bp.route("/students/export.pdf")
@teacher_or_admin_required
def students_export_pdf():
    """The roster as a printable report, with the weights named in the footer."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import (SimpleDocTemplate, Table, TableStyle, Paragraph,
                                    Spacer)
    from reportlab.lib.styles import getSampleStyleSheet
    supabase = get_supabase()
    school_id = g.get("user_school_id")
    ctx = _grade_table(supabase, school_id, g.get("user_role"),
                       (request.args.get("subject_id") or "").strip())
    weighted = bool(ctx["components"])
    subject_name = (ctx["subject"] or {}).get("name") or ""
    head = ["Kelas", "Nama", "NISN"]
    if weighted:
        head += [c["name"] for c in ctx["components"]]
    head += ["Nilai Akhir" if weighted else "Rata-rata"]
    data = [head]
    for r in ctx["rows"]:
        line = [r["class_name"], r["full_name"], r["nisn"] or r["nis"]]
        if weighted:
            detail = {d["name"]: d for d in r["detail"]}
            line += ["" if (detail.get(c["name"]) or {}).get("average") is None
                     else str((detail.get(c["name"]) or {}).get("average"))
                     for c in ctx["components"]]
        line.append("" if r["final"] is None else str(r["final"]))
        data.append(line)
    buf = io.BytesIO()
    pagesize = landscape(A4) if len(head) > 5 else A4
    doc = SimpleDocTemplate(buf, pagesize=pagesize, topMargin=14 * mm,
                            bottomMargin=12 * mm, leftMargin=12 * mm, rightMargin=12 * mm)
    styles = getSampleStyleSheet()
    title = f"Nilai {subject_name}" + (f" — {ctx['year_name']}" if ctx["year_name"] else "")
    story = [Paragraph(title, styles["Title"]), Spacer(1, 6)]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F46E5")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("ALIGN", (3, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(table)
    if weighted:
        weights = ", ".join(f"{c['name']} {c['weight']}%" for c in ctx["components"])
        story.append(Spacer(1, 8))
        story.append(Paragraph(f"Bobot: {weights} · KKM {ctx['kkm']}", styles["Normal"]))
    else:
        story.append(Spacer(1, 8))
        story.append(Paragraph("Sekolah belum mengatur bobot — rata-rata sederhana.",
                               styles["Normal"]))
    doc.build(story)
    buf.seek(0)
    safe = (subject_name or "mapel").replace(" ", "_")
    return send_file(buf, as_attachment=True, download_name=f"nilai_{safe}.pdf",
                     mimetype="application/pdf")


@teacher_bp.route("/classes")
@teacher_or_admin_required
def teacher_classes():
    supabase = get_supabase()
    sid = g.get("user_school_id")
    assignments = []
    school_info = {}
    active_year = None
    if sid:
        # The filtered, cached reader the dashboard already uses — so "My Classes &
        # Subjects" shows exactly what the dashboard shows: soft-closed rows
        # (`status='inactive'`) and other years' pairs are gone, not re-shown.
        assignments = teacher_assignments_for(g.user_id, sid)
        try:
            sch = supabase.table("schools").select("name, npsn").eq("id", sid).single().execute()
            if sch.data: school_info = sch.data
        except: pass
        try:
            years = supabase.table("school_years").select("*").eq("school_id", sid).eq("is_active", True).limit(1).execute()
            if years.data: active_year = years.data[0]
        except: pass
    return render_template("teacher/classes.html", assignments=assignments,
                           school_info=school_info, active_year=active_year)


@teacher_bp.route("/tools/exam/<exam_id>/check-pdf", methods=["GET"])
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
def exam_check_pdf(exam_id):
    """Diagnostic endpoint: returns exam's PDF fields and file status."""
    supabase = get_supabase()
    exam = supabase.table("exams").select("id,pdf_url,pdf_page_urls,title,status,answer_key").eq("id", exam_id).single().execute().data
    if not exam:
        return jsonify({"error": "not found"}), 404
    page_urls = exam.get("pdf_page_urls") or []
    pdf_url = exam.get("pdf_url") or ""
    exam_dir = os.path.join(current_app.root_path, "static", "uploads", "exams", exam_id)
    files_on_disk = []
    if os.path.isdir(exam_dir):
        files_on_disk = os.listdir(exam_dir)
    return jsonify({
        "exam_id": exam_id,
        "title": exam.get("title"),
        "status": exam.get("status"),
        "pdf_url": pdf_url,
        "pdf_page_urls_count": len(page_urls),
        "pdf_page_urls": page_urls[:3],
        "has_valid_pages": len(page_urls) > 0,
        "files_in_exam_dir": files_on_disk,
        "exam_dir": exam_dir,
        "root_path": current_app.root_path,
    })


@teacher_bp.route("/tools/exam/<exam_id>/reprocess-pdf", methods=["POST"])
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
@open_year_required("exam_id")
def exam_reprocess_pdf(exam_id):
    """Rebuild page images from this exam's saved source."""
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id,
                            columns="id,teacher_id,school_id,pdf_url")
    if err:
        return err
    local_pdf = pdf_service.local_path_for_url(exam.get("pdf_url"))
    if not local_pdf:
        return jsonify({"error": "PDF sumber untuk ujian ini tidak ditemukan."}), 404
    try:
        with open(local_pdf, "rb") as file:
            result = pdf_service.upload_pdf(FileStorage(file, filename="exam.pdf"), exam_id)
        changed = supabase.table("exams").update({
            "pdf_url": result["pdf_path"], "pdf_page_urls": result["page_urls"],
        }).eq("id", exam_id).eq("pdf_url", exam["pdf_url"]).execute()
        if not changed.data:
            return jsonify({"error": "PDF ujian sudah berubah. Muat ulang pratinjau."}), 409
    except Exception:
        current_app.logger.exception("Could not rebuild exam PDF %s", exam_id)
        return jsonify({"error": "Pratinjau PDF gagal dibuat. Coba lagi."}), 503
    return jsonify({"success": True, "source": "local_pdf", "pages": result["total_pages"]})


@teacher_bp.route("/exams/<exam_id>/sessions")
@teacher_or_admin_required
def exam_sessions(exam_id):
    """One exam, one session page: the room, each sitting, and what was seen.

    The single surface that replaced the live room *and* the pattern page. Two
    pages describing one sitting was two chances to disagree, and the copy they
    disagreed in was the part that judged. Read-only by construction: a page that
    describes a sitting must not be able to change one.
    """
    exam, err = _guard_exam(
        get_supabase(), exam_id, as_json=_wants_json(), redirect_to="/teacher/exams",
        columns="id,teacher_id,school_id,title,subject,total_questions,"
                "duration_minutes,start_at,status,class_ids", access=ACCESS_READ)
    if err:
        return err
    return render_template("teacher/session_review.html", exam=exam, exam_id=exam_id)


@teacher_bp.route("/exams/<exam_id>/proctoring")
@teacher_or_admin_required
def exam_proctoring(exam_id):
    """The live room moved into the session page. A bookmark is a promise."""
    _, err = _guard_exam(get_supabase(), exam_id, as_json=_wants_json(),
                         redirect_to="/teacher/exams",
                         columns="id,teacher_id,school_id", access=ACCESS_READ)
    if err:
        return err
    return redirect(url_for("teacher.exam_sessions", exam_id=exam_id), code=301)


@teacher_bp.route("/api/exams/<exam_id>/sessions-data")
@teacher_or_admin_required
def exam_sessions_data(exam_id):
    """Everything the session page shows, in one read.

    One endpoint instead of two because the two it replaced returned overlapping
    halves of one exam — the same submissions, parsed twice, with the pattern half
    shipping the answer key into the process for a page that only ever saw counts.
    """
    supabase = get_supabase()
    exam, err = _guard_exam(
        supabase, exam_id,
        columns="id,teacher_id,school_id,title,class_ids,total_questions",
        access=ACCESS_READ)
    if err:
        return err
    out = session_review.review_for_exam(supabase, exam)
    # The transitions themselves, so a pupil's "my connection dropped three times" can
    # be read off the record rather than taken on the strength of the summary count.
    # Scoped to this one exam, which `_guard_exam` has already proven is the caller's.
    out["timelines"] = attempt_timeline.for_exam(
        supabase, exam.get("school_id") or "", exam_ids=[exam_id])
    return jsonify(out)


@teacher_bp.route("/exams/<exam_id>/generate-remedial", methods=["POST"])
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
@open_year_required("exam_id")
def generate_remedial(exam_id):
    """Analyze exam results and generate remedial questions via AI."""
    supabase = get_supabase()
    exam = supabase.table("exams").select("*").eq("id", exam_id).single().execute().data
    if not exam:
        return jsonify({"error": "Exam not found"}), 404

    # Get submissions with answers
    subs = supabase.table("submissions").select("id,student_id,answers,final_score").eq("exam_id", exam_id).execute().data or []

    # Analyze MCQ scores per question
    qtypes = exam.get("question_types") or {}
    if isinstance(qtypes, str):
        try: qtypes = json.loads(qtypes)
        except: qtypes = {}
    answer_key = exam.get("answer_key") or {}
    if isinstance(answer_key, str):
        try: answer_key = json.loads(answer_key)
        except: answer_key = {}
    question_texts = exam.get("question_texts") or {}
    if isinstance(question_texts, str):
        try: question_texts = json.loads(question_texts)
        except: question_texts = {}
    total_q = exam.get("total_questions", 0)

    # Count correct/wrong per MCQ question
    q_correct = {}
    q_total = {}
    for sub in subs:
        answers = sub.get("answers") or {}
        if isinstance(answers, str):
            try: answers = json.loads(answers)
            except: answers = {}
        for qi in range(total_q):
            qi_str = str(qi)
            if is_objective(qtypes.get(qi_str)):
                q_total[qi_str] = q_total.get(qi_str, 0) + 1
                if qi_str in answer_key and qi_str in answers and \
                        grade_answer(qtypes.get(qi_str), answer_key[qi_str], answers[qi_str]):
                    q_correct[qi_str] = q_correct.get(qi_str, 0) + 1

    # Find top 3 most-failed objective questions
    fail_rate = []
    for qi in range(total_q):
        qi_str = str(qi)
        if q_total.get(qi_str, 0) > 0:
            correct = q_correct.get(qi_str, 0)
            total = q_total[qi_str]
            rate = (total - correct) / total
            fail_rate.append((qi, rate, q_total[qi_str]))

    fail_rate.sort(key=lambda x: x[1], reverse=True)
    worst_q = fail_rate[:3]

    # Build prompt for AI
    prompt_parts = ["Buat 5 soal remedial tipe MCQ berdasarkan analisis berikut:\n"]
    prompt_parts.append(f"Ujian: {exam.get('title', '')}\n")
    prompt_parts.append(f"Mata Pelajaran: {exam.get('subject', '')}\n\n")

    if worst_q:
        prompt_parts.append("Soal dengan tingkat kesalahan tertinggi:\n")
        for qi, rate, total in worst_q:
            q_text = question_texts.get(str(qi), f"Soal {qi+1}")
            q_key = answer_key.get(str(qi), "-")
            prompt_parts.append(f"Soal {qi+1} (salah {total - q_correct.get(str(qi), 0)}/{total} siswa): {q_text} (kunci: {q_key})")

    prompt_parts.append("""
    \nBuat 5 soal pilihan ganda dengan 5 opsi (A-E) yang mirip dengan soal-soal di atas.
    Setiap soal harus memiliki: nomor, pertanyaan, 5 opsi (A-E), dan kunci jawaban.

    Format output JSON:
    {"questions": [{"number": 1, "question": "teks soal", "options": {"A": "...", "B": "...", "C": "...", "D": "...", "E": "..."}, "answer": "A"}]}
    """)

    prompt = "\n".join(prompt_parts)

    # Call AI
    from app.services.ai_service import _get_active_key, _call_ai
    key = _get_active_key(g.user_id)
    if not key:
        return jsonify({"error": "Belum ada API key AI. Atur di Pengaturan AI."}), 400

    try:
        raw = _call_ai(key, prompt)
        import re
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|```$", "", cleaned, flags=re.DOTALL).strip()
        data = json.loads(cleaned)
        questions = data.get("questions", [])
    except Exception as e:
        return jsonify({"error": f"AI gagal generate: {str(e)[:150]}"}), 500

    if not questions:
        return jsonify({"error": "AI tidak menghasilkan soal"}), 500

    # Create a new exam draft with remedial questions
    title = f"Remedial - {exam.get('title', 'Ujian')}"
    new_qtypes = {}
    new_answer_key = {}
    new_qtexts = {}
    for q in questions:
        qi = q["number"] - 1
        new_qtypes[str(qi)] = "mcq"
        new_answer_key[str(qi)] = q.get("answer", "A")
        opts = q.get("options", {})
        txt = q["question"]
        for k, v in opts.items():
            txt += f"\n{k}. {v}"
        new_qtexts[str(qi)] = txt

    total_new = len(questions)
    new_exam = {
        "teacher_id": g.user_id,
        # The remedial set of a paper belongs to the paper's own school — the school
        # `require_school_access` just checked this caller against — and not to the
        # caller's profile. Written as `g.get("user_school_id")` it followed whichever
        # school the request had resolved, which for a teacher working at a second
        # NPSN is not the school the source paper (and its results) live in.
        "school_id": exam.get("school_id") or g.get("user_school_id"),
        "title": title,
        "subject": exam.get("subject", ""),
        "class_ids": exam.get("class_ids", []),
        "total_questions": total_new,
        "duration_minutes": min(exam.get("duration_minutes", 60) // 2, 30),
        "description": f"Soal remedial otomatis dari ujian {exam.get('title', '')}",
        "status": "draft",
        "is_published": False,
        "publish_mode": "manual",
        "question_types": new_qtypes,
        "answer_key": new_answer_key,
        "question_texts": new_qtexts,
    }

    try:
        res = supabase.table("exams").insert(new_exam).execute()
        new_id = res.data[0]["id"]
        return jsonify({"success": True, "redirect": f"/teacher/exams/{new_id}"})
    except Exception:
        # Fallback: try without newer fields
        for key in ["question_texts", "publish_mode"]:
            new_exam.pop(key, None)
        res = supabase.table("exams").insert(new_exam).execute()
        new_id = res.data[0]["id"]
        return jsonify({"success": True, "redirect": f"/teacher/exams/{new_id}"})


@teacher_bp.route("/exams/<exam_id>/cheat-analysis")
@teacher_or_admin_required
def cheat_analysis(exam_id):
    """The pattern page was the same sitting seen twice. It also left a link."""
    _, err = _guard_exam(get_supabase(), exam_id, as_json=_wants_json(),
                         redirect_to="/teacher/exams", access=ACCESS_READ)
    if err:
        return err
    return redirect(url_for("teacher.exam_sessions", exam_id=exam_id), code=301)


@teacher_bp.route("/exams/<exam_id>/accreditation-report")
@teacher_or_admin_required
@require_school_access("exams", "exam_id")
def accreditation_report(exam_id):
    """Generate school accreditation report as PDF."""
    supabase = get_supabase()
    exam, err = _guard_exam(supabase, exam_id,
                            columns="id,title,subject,teacher_id,school_id,total_questions,passing_score",
                            access=ACCESS_READ)
    if err:
        return err
    subs = supabase.table("submissions").select("id,score,final_score,status,student_id,profiles(full_name,class_id)").eq("exam_id", exam_id).in_("status", ["graded", "published"]).execute().data or []

    from app.services.export_service import _wrap_text
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    import io

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=20, bottomMargin=20)
    styles = getSampleStyleSheet()
    story = []

    # Title
    story.append(Paragraph(f"Laporan Hasil Ujian", styles["Title"]))
    story.append(Paragraph(f"{exam.get('title', '')} - {exam.get('subject', '')}", styles["Heading2"]))
    story.append(Spacer(1, 12))

    # Stats
    scores = [_final_score(s) for s in subs]
    avg = sum(scores) / len(scores) if scores else 0
    passed = sum(1 for s in scores if s >= (exam.get("passing_score", 70)))
    story.append(Paragraph(f"Jumlah Siswa: {len(subs)}", styles["Normal"]))
    story.append(Paragraph(f"Rata-rata: {avg:.1f}", styles["Normal"]))
    story.append(Paragraph(f"KKM: {exam.get('passing_score', 70)}", styles["Normal"]))
    story.append(Paragraph(f"Lulus: {passed}/{len(subs)} ({passed*100//len(subs) if subs else 0}%)", styles["Normal"]))
    story.append(Spacer(1, 20))

    # Score distribution table
    bins = {"0-39": 0, "40-59": 0, "60-79": 0, "80-100": 0}
    for s in scores:
        if s < 40: bins["0-39"] += 1
        elif s < 60: bins["40-59"] += 1
        elif s < 80: bins["60-79"] += 1
        else: bins["80-100"] += 1

    dist_data = [["Rentang Nilai", "Jumlah Siswa"]]
    for k, v in bins.items():
        dist_data.append([k, str(v)])
    dist_data.append(["Total", str(len(subs))])

    t = Table(dist_data, colWidths=[150, 100])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#3b82f6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
    ]))
    story.append(t)
    story.append(Spacer(1, 20))

    subs = result_order.arrange(supabase, subs, exam.get("school_id"))

    # Student list
    story.append(Paragraph("Daftar Nilai Siswa:", styles["Heading3"]))
    student_data = [["No", "Kelas", "Nama", "Nilai", "Status"]]
    for i, s in enumerate(subs, 1):
        name = s["student_name"] or s["student_id"][:12]
        score = _final_score(s)
        passed_txt = "Lulus" if score >= (exam.get("passing_score", 70)) else "Remedial"
        student_data.append([str(i), s["class_name"] or "-", name, f"{score:.0f}", passed_txt])

    t2 = Table(student_data, colWidths=[30, 65, 200, 60, 80], repeatRows=1)
    t2.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#3b82f6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ALIGN", (3, 0), (4, -1), "CENTER"),
    ]))
    story.append(t2)
    story.append(Spacer(1, 12))

    story.append(Paragraph(f"Dicetak: {datetime.now(timezone.utc).strftime('%d %B %Y')}", styles["Normal"]))

    doc.build(story)
    buf.seek(0)
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"Laporan_{exam.get('title', 'Ujian')[:30]}.pdf")

@teacher_bp.route("/comms")
@login_required
def teacher_comms():
    return render_template("shared/comms.html")


# ─── SUBJECTS ─────────────────────────────────────────
#
# A subject is a *school-wide* row, not a teacher's own. Writing one changes
# what every teacher at the school can assign, and deleting one cascades into
# `teacher_assignments` and strips the subject off every exam that used it.
# That makes subject writes the admin's job — the same rule `assignments()`
# already enforces for classes ("Hanya admin sekolah yang bisa menambah kelas").
#
# These three routes used to be guarded by `@login_required` alone, which asks
# only "is somebody signed in?". Any member of the school — a murid included —
# could list, create and delete subjects, and the delete filtered on nothing but
# the id, so it reached across schools. They now carry a role guard; the writes
# add the school check and the admin restriction, and a delete that would break
# something has to be confirmed against the list of what breaks.


def _subject_write_denied():
    """Refuse a non-admin write, in the shape the caller can read."""
    message = "Hanya admin sekolah yang bisa mengubah mata pelajaran"
    if request.is_json or request.headers.get("HX-Request"):
        return jsonify({"error": message}), 403
    flash(message, "error")
    return redirect("/teacher/subjects")


@teacher_bp.route("/subjects")
@teacher_or_admin_required
def teacher_subjects():
    """List the school's subjects, with what each one is carrying."""
    sid = g.get("user_school_id")
    supabase = get_supabase()
    sort = request.args.get("sort", "asc")
    q = request.args.get("q", "")
    data = []
    if sid:
        data = supabase.table("subjects").select("*").eq("school_id", sid).order("name", desc=(sort == "desc")).execute().data or []
        if q:
            data = [s for s in data if q.lower() in s.get("name", "").lower()]
        # What each subject is carrying, so the delete dialog can name it. Two
        # batched reads rather than one per card.
        subject_ids = [s["id"] for s in data]
        assign_counts = {}
        exam_counts = {}
        if subject_ids:
            for r in (supabase.table("teacher_assignments").select("subject_id")
                      .in_("subject_id", subject_ids).execute().data or []):
                assign_counts[r["subject_id"]] = assign_counts.get(r["subject_id"], 0) + 1
            for r in (supabase.table("exams").select("subject_id")
                      .in_("subject_id", subject_ids).execute().data or []):
                key = r.get("subject_id")
                if key:
                    exam_counts[key] = exam_counts.get(key, 0) + 1
        for s in data:
            s["assignment_count"] = assign_counts.get(s["id"], 0)
            s["exam_count"] = exam_counts.get(s["id"], 0)
    return render_template("teacher/subjects.html", subjects=data, sort=sort, q=q)


@teacher_bp.route("/subjects/new", methods=["POST"])
@teacher_or_admin_required
def teacher_subject_create():
    """Create a new subject in the teacher's school. Admin only."""
    if g.get("user_role") not in ("admin_sekolah", "super_admin"):
        return _subject_write_denied()
    sid = g.get("user_school_id")
    supabase = get_supabase()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Nama mapel wajib diisi", "error")
        return redirect("/teacher/subjects")
    if not sid:
        flash(denials.OUT_OF_SCOPE, "error")
        return redirect("/teacher/subjects")
    dup = supabase.table("subjects").select("id").eq("school_id", sid).eq("name", name).limit(1).execute()
    if dup.data:
        flash(f"Mapel '{name}' sudah ada", "error")
        return redirect("/teacher/subjects")
    try:
        supabase.table("subjects").insert(
            {"school_id": sid, "name": name, "is_active": True, "created_by": g.user_id}
        ).execute()
        log_activity("create", "subject", name, new_data={"name": name}, user_id=g.user_id)
        flash("Mapel berhasil ditambahkan", "success")
    except Exception as e:
        flash(f"Gagal: {failure.sentence(e)}", "error")
    return redirect("/teacher/subjects")


@teacher_bp.route("/subjects/<subject_id>/delete", methods=["POST"])
@teacher_or_admin_required
@require_school_access("subjects", "subject_id")
def teacher_subject_delete(subject_id):
    """Delete a school subject. Admin only, and never blindly.

    `require_school_access` proves the subject is this school's — without it the
    id in the URL reached any school's row. The admin check is the same one
    `assignments()` applies to classes. The confirmation is enforced *here*, not
    only in the dialog: a subject another teacher or exam still references is not
    deleted on a bare POST, whatever the client sent.
    """
    if g.get("user_role") not in ("admin_sekolah", "super_admin"):
        return _subject_write_denied()
    supabase = get_supabase()
    usage = subject_usage(supabase, subject_id)
    if request.form.get("confirm") != "1" and usage_confirmation_needed(usage):
        flash(usage_message(usage), "warning")
        return redirect("/teacher/subjects")
    try:
        supabase.table("teacher_assignments").delete().eq("subject_id", subject_id).execute()
        supabase.table("subjects").delete().eq("id", subject_id).execute()
        log_activity("delete", "subject", str(subject_id), user_id=g.user_id)
        # The school's subject list and every teacher's assignment list are
        # cached; a subject the admin just removed must stop appearing.
        invalidate_school(g.get("user_school_id"))
        flash("Mapel berhasil dihapus", "success")
    except Exception as e:
        flash(f"Gagal menghapus: {failure.sentence(e)}", "error")
    return redirect("/teacher/subjects")


@teacher_bp.route("/settings")
@login_required
def teacher_settings():
    """Teacher settings page (password, data export, deletion request)."""
    return render_template("teacher/settings.html")


# ── the teacher's own invigilation duty ──────────────────────────────────────
#
# What a teacher may do here is read the sittings that carry their name and decide
# the retake requests for those exams — nothing else. The schedule is the vice
# principal's to build, and the *set* of exams a teacher may decide is read from the
# same `invigilated_exam_ids` the page is built from, so the page cannot offer a
# decision the route would then refuse.

def _teacher_school() -> str | None:
    return g.get("user_school_id")


def _teacher_code_exam_ids(supabase, school_id: str, teacher_id: str) -> set[str]:
    """The exams whose pupils' recovery codes this teacher may read.

    Two authorities, unioned because both are the teacher holding the pupil's paper:

    * the exams they **invigilate** — the same set `invigilation.invigilated_exam_ids`
      already resolves for the retake decision, so the page and the decision cannot
      disagree about which exams are theirs;
    * the exams they **own** — the subject teacher who assigned the test.

    A colleague's exam is in neither set, so a teacher who holds this route still
    cannot read a code for a paper that is not theirs.
    """
    owned = {str(r["id"]) for r in (supabase.table("exams").select("id")
             .eq("school_id", school_id).eq("teacher_id", teacher_id)
             .execute().data or []) if r.get("id")}
    return invigilation.invigilated_exam_ids(supabase, school_id, teacher_id) | owned


@teacher_bp.route("/invigilation")
@teacher_required
def invigilation_duties():
    """The teacher's invigilation tasks and the retake requests they may decide."""
    school_id = _teacher_school()
    if not school_id:
        return redirect(login_door_for(g.get("user_role"), request.path))
    supabase = get_supabase()
    board = invigilation.teacher_board(supabase, school_id, g.user_id)
    # The matrix cells that name this teacher — the *rooms* they stand in, which
    # the schedule service does not know about. Read here so the one duty page a
    # teacher opens shows both kinds of duty; the two are rendered as separate
    # lists because one is a sitting of a class and the other is a slot in a room.
    matrix_duties = invigilation_matrix.duties_for_teacher(supabase, school_id,
                                                           g.user_id)
    today_wib = datetime.now(attempt_timeline.WIB).date().isoformat()
    matrix_duties.sort(key=lambda duty: str(duty.get("exam_date") or "") < today_wib)
    # The pupil's recovery code, for the sittings this teacher holds — so an
    # invigilator asked to let a locked pupil back in has the number to compare
    # against rather than reading it off the pupil's screen. Read-only.
    held = _teacher_code_exam_ids(supabase, school_id, g.user_id)
    codes = exam_codes.codes_for_exams(supabase, school_id, held)
    # The same held set the codes use — invigilated or owned — so the invigilator who
    # holds the sitting can read a pupil's transitions, not just their code.
    timelines = attempt_timeline.for_exam(supabase, school_id, held)
    return render_template("teacher/invigilation.html",
                           tasks=board["tasks"],
                           matrix_duties=matrix_duties,
                           today_wib=today_wib,
                           requests=board["pending_requests"],
                           codes=codes,
                           timelines=timelines)


@teacher_bp.route("/exams/<exam_id>/locked/<student_id>/unlock", methods=["POST"])
@teacher_required
def unlock_locked_sitting(exam_id: str, student_id: str):
    """Let a locked pupil back into a paper this teacher holds — with no code asked.

    The pupil-side door is `/student/exams/<id>/resume`, and it is the one a pupil
    uses while the code still has allowance. This is the other half of the same
    policy, for the two cases the code cannot cover: a school that set the
    allowance to 0 (the exam form documents that as "hand the pupil to the teacher"),
    and a pupil whose allowance is spent or whose device is dead.

    **The authority is the exam set, not the role.** `_teacher_code_exam_ids` is the
    invigilated-or-owned set the recovery codes and the timeline already use, so a
    teacher who holds this route still cannot reopen a colleague's paper — the same
    rule the retake decision follows. Everything after that check is
    `sitting_unlock.unlock_sitting`, the one implementation the officials' doors
    share: the paper must be locked, the deadline must not have passed, and nothing
    may move the clock. A paper whose clock has ended is *finalised* instead, because
    unlocking one would only hold the pupil out of an exam that is over.

    Recorded in the activity log with the actor's id, because a manual reopen is a
    human decision about a mark and has to be answerable later.
    """
    school_id = _teacher_school()
    if not school_id:
        return redirect(login_door_for(g.get("user_role"), request.path))
    supabase = get_supabase()
    held = _teacher_code_exam_ids(supabase, school_id, g.user_id)
    if str(exam_id) not in held:
        flash("exam_not_yours", "error")
        return redirect("/teacher/invigilation")

    from app.services import sitting_unlock
    out = sitting_unlock.unlock_sitting(
        supabase, school_id, exam_id, student_id, g.user_id)
    if out.get("action") == "finalize":
        flash("submission_finalized", "info")
    elif out.get("ok"):
        flash("unlock_ok", "success")
    else:
        flash(out.get("reason") or "write_failed", "error")
    return redirect("/teacher/invigilation")


@teacher_bp.route("/retake-requests/<request_id>/decide", methods=["POST"])
@teacher_required
def retake_request_decide(request_id: str):
    """Approve or reject a retake request for an exam this teacher invigilates.

    The authority is the exam set, not the role: a teacher who does not invigilate
    that exam is refused by the service even though they hold this route. The race
    with the vice principal deciding the same request is closed there too.
    """
    school_id = _teacher_school()
    if not school_id:
        return redirect(login_door_for(g.get("user_role"), request.path))
    supabase = get_supabase()
    out = invigilation.decide_retake(
        supabase, school_id, request_id,
        decision=request.form.get("decision", ""),
        actor_id=g.get("user_id"),
        note=request.form.get("note", ""),
        within_exam_ids=invigilation.invigilated_exam_ids(supabase, school_id,
                                                          g.user_id),
    )
    if out.get("ok"):
        flash("retake_decided", "success")
    else:
        flash(out.get("reason") or "write_failed", "error")
    return redirect("/teacher/invigilation")
