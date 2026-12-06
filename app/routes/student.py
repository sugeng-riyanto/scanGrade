import io
import json
import os
from datetime import datetime, timezone
from flask import Blueprint, render_template, request, redirect, g, jsonify, current_app, make_response, flash, session, url_for, abort
from app.utils.auth import login_required, get_supabase, login_door_for
from app.utils.cache import cache_get, cache_set
from app.utils.helpers import read_with_retry, row_or_none
from app.utils.exam_access import (
    class_assignment_allows, exam_sitting_allowed, result_released,
)
from app.utils import exam_window
from app.utils.exam_recovery import issue_code, redeem_code
from app.services.audit_service import log_activity
from app.services.pdf_service import ensure_page_thumbs
from app.services.question_types import (
    default_weights, earned_points, is_objective, manual_review_map,
    normalize_answer_map, objective_result, public_options, validate_answer_map,
)
from app.services.submission_service import finish_sitting, open_sitting
from app.services import exam_management, exam_media
from app.services import exam_targets
# Safe Exam Browser: the door a gated paper opens through (`verify`), and the
# header name the client proves itself with — imported, not spelled, so the door
# and the client contract cannot drift.
from app.services import seb_config_key
from app.services import seb_service
from app.services import grade_weighting
from app.services import invigilation
from app.services import enrollment
from app.services import academic_year
from app.services import teacher_assignments as ta_service
from app.utils.rate_limiter import limiter
from app.utils.req_cache import (active_whiteboards_for, class_row, memo,
                                 school_features, subjects_for_class,
                                 teachers_for_class, ttl)
from app.decorators.year_lock import open_year_required

student_bp = Blueprint("student", __name__)

# Read once, use everywhere: the dashboard needs both the available list and the
# result cards, and it used to fetch the same submissions row set three times.
SUBMISSION_COLUMNS = ("id, exam_id, student_id, score, max_score, violations, penalty, "
                      "final_score, status, is_published, submitted_at, graded_at, "
                      "exams(id, title, subject, passing_score, question_types, "
                      "total_questions, school_year_id)")


def _year_scoped(exam_year, running_year_id):
    """Does a paper count toward the running school year's picture?

    Unknown on either side counts as yes: a school with no active year is not
    scoped at all, and a paper whose year column is empty (written before 046, or
    not yet tagged) must not vanish from the pupil's own dashboard. Only a paper
    *proven* to belong to another year is excluded.
    """
    if not running_year_id or not exam_year:
        return True
    return str(exam_year) == str(running_year_id)


def _class_for_running_year(supabase, profile_class_id, running_year_id):
    """The class this pupil sits in **for the running year**, or ``None``.

    ``profiles.class_id`` is a single mutable pointer that promotion overwrites,
    so it can name last year's class. ``student_enrollment`` records the
    membership per year (046), so it is read first. When there is no row for the
    running year the profile pointer stands in — unless that class provably
    belongs to another year, in which case the honest answer is "unknown" rather
    than a stale class.
    """
    if not running_year_id:
        return profile_class_id
    try:
        enrolled = enrollment.current_class_id(supabase, g.user_id, running_year_id)
    except Exception:
        enrolled = None
    if enrolled:
        return enrolled
    if not profile_class_id:
        return None
    try:
        class_year = academic_year.year_of_class(supabase, profile_class_id)
    except Exception:
        class_year = None
    if class_year and str(class_year) != str(running_year_id):
        return None
    return profile_class_id


def _student_submissions(supabase, student_id):
    """Every submission this student has, in one round-trip.

    Retracted rows are included on purpose: the page derives both the
    "already answered, so hide it from the list" set and the result cards from
    this one read, and `status` is on the row.
    """
    try:
        return (supabase.table("submissions").select(SUBMISSION_COLUMNS)
                .eq("student_id", student_id)
                .order("submitted_at", desc=True).execute().data) or []
    except Exception as e:
        current_app.logger.error(f"Submissions query error: {e}")
        return []


def _chart_points(rows):
    """The one shape the visual summary is drawn from: `{title, subject, score, at}`.

    Both student pages hand this same list to the same factory, so a distribution on
    the dashboard cannot disagree with the distribution on the results page. A row
    whose mark has not been released is skipped rather than plotted at zero — both
    routes blank those fields before they get here, and a bar at zero is a mark nobody
    awarded. `subject` stays None when the paper has none: the page labels it with its
    own `t()` pair, because a default chosen in Python is copy the language toggle
    cannot reach.
    """
    points = []
    for s in rows:
        score = s.get("final_score")
        if score is None:
            score = s.get("score")
        if score is None:
            continue
        try:
            value = float(score)
        except (TypeError, ValueError):
            continue
        exam = s.get("exam") or s.get("exams") or {}
        points.append({
            "title": (exam.get("title") or "-")[:20],
            "subject": exam.get("subject"),
            "score": value,
            "at": s.get("submitted_at") or "",
        })
    return points


def _offerable(exam, student_class_id, draft_exam_ids, now=None, included_exam_ids=None,
               *, include_inactive=False):
    """Does this exam match the pupil's assignments and the requested windows?

    The Exams page includes scheduled and closed cards for planning.
    The dashboard uses the default to show papers the pupil can open.

    Three different questions, and collapsing them is how a paper either vanished
    from the list or stayed on it for ever — the two answers are not the same:

    * **before the window opens** — not offered; there is nothing to do with it yet.
    * **after the window closes** — not offered, *unless* the student already began
      (`draft_exam_ids`). The window governs *beginning*: whoever is already inside
      keeps the sitting they hold, and its deadline, which is exactly what
      `auto_submit_on_window_end` is about.
    * **unassigned** — the class rule, from `class_assignment_allows`, so an exam
      assigned to X-A is not offered to X-B.
    """
    if not include_inactive:
        state = exam_window.window_state(exam, now)
        if state == exam_window.BEFORE:
            return False
        if state == exam_window.CLOSED and exam.get("id") not in draft_exam_ids:
            return False
    if not class_assignment_allows(exam, student_class_id):
        return False
    # A per-pupil paper is offered only to the pupils on its list. `None` means the
    # caller did not load the list (a route that never offers target papers), so
    # the class rule stands alone rather than every row vanishing.
    if exam.get("target_mode") == "students" and included_exam_ids is not None:
        return exam.get("id") in included_exam_ids
    return True


def _rate_limit(n, *, key_func=None):
    return limiter.limit(n, key_func=key_func) if limiter else (lambda f: f)


def _sitting_rate_key():
    # These views run inside login_required. Limit each authenticated student
    # independently because an entire school can share one public IP.
    return f"student:{g.user_id}"


def _published_exam_cards(supabase, school_id):
    """Reuse school-wide card metadata briefly during simultaneous exam entry."""
    def load():
        query = supabase.table("exams").select(
            "id,title,subject,start_at,end_at,auto_submit_on_window_end,class_ids,"
            "target_mode,question_types,total_questions,duration_minutes,school_year_id"
        ).eq("is_published", True).eq("status", "active")
        if school_id:
            query = query.eq("school_id", school_id)
        return read_with_retry(query.order("created_at", desc=True).execute).data or []

    rows = ttl(f"student:published-exam-cards:{school_id}", 5, load) if school_id else load()
    # Rendering attaches per-student state. The in-process cache shares objects.
    return [dict(row) for row in rows]


@student_bp.route("/dashboard")
@login_required
def dashboard():
    supabase = get_supabase()
    if g.get("user_role") != "murid":
        return redirect("/teacher/dashboard")

    # Try cache first (30s TTL). The key carries a version because the *shape* of
    # what is cached is part of this key's contract: `mastery_level` used to be a
    # plain string and is an (id, en) pair now, and a stale entry would render as
    # its first character (`t('S','a')`) for the remainder of its TTL. v3 because
    # `chart_points` replaced `score_trend`: an entry from v2 would reach the shared
    # visual summary with no points and draw the "nothing released yet" sentence.
    # v4: the whole page is now scoped to the running school year — the subject
    # list reads the pupil's class *for that year* and every score is filtered to
    # papers of that year — so an entry from v3 would answer a different question.
    # v5: each subject's mark is now the *weighted* final the teacher's table
    # reports (`grade_weighting.compute`), not a plain average. An entry from v4
    # carries no `subject_finals`, so the new lookup would render every subject's
    # mark as absent for the whole TTL — the key has to move with the shape.
    cache_key = f"dash:v5:{g.user_id}"
    cached = cache_get(cache_key)
    if cached:
        g.navigation_class_id = (cached.get("student_class") or {}).get("id")
        return render_template("student/dashboard.html", **cached)

    available_exams = []
    # The session already carries both of these columns, so the page does not ask
    # for the profile again — it used to, three separate times on this page.
    profile_class_id = g.get("user_class_id")
    student_school_id = g.get("user_school_id")
    # The one year this page is about. Everything below — the subject list and
    # every score — is read against it, so a pupil is never shown last year's
    # offering or a mark from a paper that belonged to a different year.
    running_year = (ta_service.active_school_year(supabase, student_school_id)
                    if student_school_id else None)
    running_year_id = (running_year or {}).get("id")
    # The class the pupil is in *for the running year* — the enrollment row for
    # that year, falling back to the profile pointer when it does not contradict
    # the year. `profiles.class_id` alone can name last year's class, which is how
    # a pupil read another year's subjects as their own.
    student_class_id = _class_for_running_year(
        supabase, profile_class_id, running_year_id)
    g.navigation_class_id = student_class_id

    # One submissions read for the whole page. This was three — one for the
    # available list, one for retracted, one for the result cards — over the same
    # rows, at ~100-165 ms each, when the row already carries `status`.
    subs = _student_submissions(supabase, g.user_id)
    submitted_ids = {s["exam_id"] for s in subs
                     if s.get("status") in ("submitted", "graded", "published")}
    submitted_ids -= {s["exam_id"] for s in subs if s.get("status") == "retracted"}
    # A sitting that is still open. The window may close while a student is inside
    # it, and the exam has to stay reachable so they can finish what they began.
    draft_ids = {s["exam_id"] for s in subs if s.get("status") == "draft"}

    try:
        all_exams = _published_exam_cards(supabase, student_school_id)
        # The per-pupil lists, in one query for the whole page.
        _target_ids = [e["id"] for e in all_exams if e.get("target_mode") == "students"]
        _included = exam_targets.included_exam_ids(supabase, g.user_id, _target_ids) \
            if _target_ids else set()
        for e in all_exams:
            # Only papers of the running year are on offer: a paper left published
            # from a previous year is not this year's exam.
            if not _year_scoped(e.get("school_year_id"), running_year_id):
                continue
            if _offerable(e, student_class_id, draft_ids, included_exam_ids=_included):
                # The card says which window state it is in and which clock ends it,
                # from the same rules the door uses — never from its own reading.
                e["sg_window_state"] = exam_window.window_state(e)
                e["sg_in_progress"] = e["id"] in draft_ids
                available_exams.append(e)
    except Exception as e:
        current_app.logger.error(f"Dashboard query error: {e}")
    available_exams = [e for e in available_exams if e["id"] not in submitted_ids]
    completed_exams = []
    all_scores = []
    for s in subs:
        # Only show submitted/graded/published in dashboard (hide drafts, and
        # retracted rows, which now arrive in this same read)
        if s.get("status") in ("draft", "retracted"):
            continue
        # A mark from a paper of another year is not part of this year's picture.
        if not _year_scoped((s.get("exams") or {}).get("school_year_id"), running_year_id):
            continue
        if s.get("exams"):
            s["exam"] = s.pop("exams")
        s.setdefault("is_hidden", False)
        # A mark is not official until the teacher releases it. Blanking it here
        # keeps the row (so the student still sees the exam is being marked) while
        # every metric below — average, mastery level, subject averages, trend and
        # weak areas — reads the same fields, so they all skip it automatically.
        if not result_released(s):
            s["score"] = None
            s["final_score"] = None
            s["penalty"] = None
        completed_exams.append(s)
        sc = s.get("final_score") if s.get("final_score") is not None else s.get("score")
        if sc is not None:
            all_scores.append(float(sc))
    avg_score = round(sum(all_scores) / len(all_scores), 1) if all_scores else "-"
    user_name = g.user_name or g.user_email or ""

    # ── Learning Progress Metrics ──
    # Subject-level score breakdown
    subject_scores = {}
    for s in completed_exams:
        exam = s.get("exam") or {}
        subject = exam.get("subject") or "Umum"
        sc = s.get("final_score") if s.get("final_score") is not None else s.get("score")
        if sc is not None:
            if subject not in subject_scores:
                subject_scores[subject] = []
            subject_scores[subject].append(float(sc))
    subject_averages = {k: round(sum(v) / len(v), 1) for k, v in subject_scores.items()}

    # ── Score trend was here ────────────────────────────────────────────────
    # A hand-rolled bar list of the last five marks, rendered server-side and printing
    # every one of them while the average above it sat behind the page's switch. The
    # dashboard draws the same information — over every released mark, not five — from
    # `_chart_points` and the shared visual summary, and the switch now governs all of
    # it.

    # Weak areas: an exam this student came in *under the standard it was judged
    # by*, which is the paper's own KKM when it sets one and 70 when it does not.
    # A fixed 70 called a 72 a weak spot at a school whose standard is 75, and
    # called a 68 fine at one whose standard is 65. `subject` rides on the embed
    # above — it was not selected before, so every card read "Umum" whatever the
    # paper was (a column left out of a select reads as absent, never as an error).
    weak_areas = []
    for s in completed_exams:
        sc = s.get("final_score") if s.get("final_score") is not None else s.get("score")
        exam = s.get("exam") or {}
        if sc is None:
            continue
        standard = exam.get("passing_score")
        try:
            standard = float(standard) if standard is not None else 70.0
        except (TypeError, ValueError):
            standard = 70.0
        if float(sc) < standard:
            weak_areas.append({
                "title": exam.get("title", "-")[:30],
                "subject": exam.get("subject") or "Umum",
                "score": float(sc),
                "standard": standard,
            })

    # Mastery level (based on avg score). The bands are this page's own vocabulary on
    # a 0-100 scale — not the school's KKM, which is what the pass line on a result
    # uses — and they travel as an (id, en) pair because they are copy: built here as
    # Indonesian they rendered Indonesian in English mode, which is the one string on
    # the card the language toggle could not reach.
    if all_scores:
        avg = sum(all_scores) / len(all_scores)
        if avg >= 90: mastery_level = ("Sangat Baik", "Excellent")
        elif avg >= 80: mastery_level = ("Baik", "Good")
        elif avg >= 70: mastery_level = ("Cukup", "Fair")
        elif avg >= 60: mastery_level = ("Perlu Perbaikan", "Needs improvement")
        else: mastery_level = ("Sangat Perlu Bimbingan", "Needs close support")
    else:
        mastery_level = ("Belum Ada Data", "No data yet")

    # Class and subject count come out of the shared cache: the class row is the
    # same for every student in the class, and the count is the same for the whole
    # school, so neither is worth a query per page view. (The count was asked
    # *twice* here with an identical filter, and the second answer overwrote the
    # first.)
    student_class = None
    class_subjects = []
    if student_class_id:
        student_class = class_row(student_class_id) or None
    if student_school_id:
        # The subjects the pupil's *own class* offers, not the school's whole
        # list and not the teacher × class × subject assignment rows: the card is
        # labelled "Mapel", and it is scoped to the pupil's school (NPSN) and the
        # class the admin put them in — which already carries the school year, so
        # a pupil in a past year's class reads against that class's offering. A
        # school with 23 subjects and 306 assignment rows was being told it had
        # 306; a class that offers 10 of them should read 10.
        #
        # The list is kept, not just its length: a pupil whose class has some
        # subjects switched off cannot tell *which* from a number, and the list is
        # what they were actually asking for. The count is `len()` of this same
        # read, so the number and the names can never describe different classes.
        class_subjects = subjects_for_class(student_school_id, student_class_id)
    subject_count = len(class_subjects)
    # The per-subject averages now live *on* the subject list, so a mark whose
    # subject is not on that list would otherwise vanish from the page: the admin
    # can switch a subject off for a class after papers were already sat. They keep
    # a second, smaller list instead of being drawn twice — the same rule the page
    # follows everywhere (one fact, one picture).
    offered_names = {str(s.get("name") or "") for s in class_subjects}
    unlisted_averages = {name: avg for name, avg in subject_averages.items()
                         if str(name) not in offered_names}
    # Who teaches each of those subjects to *this class* — the admin's own
    # `teacher_assignments` pairs, read once per class (shared by every pupil in
    # it) and filtered by the one active-pair rule. A subject with no name in the
    # map reads as "no teacher named yet" rather than a blank.
    class_teachers = teachers_for_class(student_school_id, student_class_id)

    # The mark beside each subject is the school's own policy, computed by the same
    # `grade_weighting.compute` the teacher's table and both exports use — so the
    # pupil's card and the teacher's report cannot print two different numbers for
    # one pupil in one subject. The batch read asks the transpose of the teacher's
    # (one pupil, every subject) and counts released papers only, which is this
    # page's own rule: a mark is not official to the pupil until it is released.
    subject_finals = {}
    if student_school_id and class_subjects:
        try:
            subject_finals = grade_weighting.finals_for_student(
                supabase, student_school_id,
                [s.get("id") for s in class_subjects], running_year_id, g.user_id)
        except Exception as e:                                       # noqa: BLE001
            current_app.logger.error(f"Dashboard weighted finals error: {e}")

    # Active whiteboards for student's class (only if the school has it enabled).
    # The feature flag rides on the cached school row; the board list is cached
    # per class for 30 s, so a class of 30 students costs one query.
    active_whiteboards = []
    if student_class_id and student_school_id:
        try:
            if school_features(student_school_id).get("whiteboard_enabled", True):
                active_whiteboards = active_whiteboards_for(student_class_id, student_school_id)
        except Exception:
            pass

    template_data = {
        "available_exams": available_exams,
        "completed_exams": completed_exams[:5],
        "avg_score": avg_score,
        "user_name": user_name,
        "student_class": student_class,
        "subject_count": subject_count,
        "class_subjects": class_subjects,
        "class_teachers": class_teachers,
        "active_whiteboards": active_whiteboards,
        "subject_averages": subject_averages,
        "subject_finals": subject_finals,
        "unlisted_averages": unlisted_averages,
        "chart_points": _chart_points(completed_exams),
        "weak_areas": weak_areas,
        "mastery_level": mastery_level,
        "year_name": (running_year or {}).get("name") or "",
    }
    # Cache for 30 seconds (skip large/non-serializable fields)
    try:
        cache_set(cache_key, template_data, ttl=30)
    except Exception:
        pass
    return render_template("student/dashboard.html", **template_data)


@student_bp.route("/reset-password", methods=["POST"])
@login_required
def student_reset_password():
    if g.get("user_role") not in ("murid",):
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


@student_bp.route("/profile/update", methods=["POST"])
@login_required
def student_update_profile():
    if g.get("user_role") not in ("murid",):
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


@student_bp.route("/subjects")
@login_required
def class_subjects_page():
    from app.services.school_navigation import for_request

    if g.user_role != "murid" or not g.get("user_school_id"):
        abort(404)
    supabase = get_supabase()
    year = ta_service.active_school_year(supabase, g.user_school_id) or {}
    g.navigation_class_id = _class_for_running_year(supabase, g.get("user_class_id"), year.get("id"))
    if not for_request("subjects", "sidebar"):
        abort(404)
    subjects = subjects_for_class(g.user_school_id, g.navigation_class_id)
    return render_template("student/class_subjects.html", subjects=subjects)


@student_bp.route("/exams")
@login_required
def exam_list():
    supabase = get_supabase()
    if g.get("user_role") != "murid":
        return redirect("/teacher/dashboard")

    # Class and school come from the session: this page is opened repeatedly
    # during an exam, and it used to spend a profile round-trip on two columns
    # the token check had already read.
    student_class_id = g.get("user_class_id")
    student_school_id = g.get("user_school_id")

    # One read of the student's own submissions, before the exam list is filtered,
    # because *both* answers come out of it and they pull in opposite directions:
    # a finished exam is hidden, while a sitting still in progress has to stay on
    # the list even after the window closes, so the student can finish what they
    # began. Deriving them from one read is also what keeps this at one round-trip.
    # (`status` is on the row, so there is nothing a second query would add.)
    subs = []
    try:
        subs = supabase.table("submissions").select("exam_id, status").eq("student_id", g.user_id).in_("status", ["draft", "submitted", "graded", "published", "retracted"]).execute().data or []
    except Exception as e:
        current_app.logger.error(f"Submission query error: {e}")
    submitted_ids = {s["exam_id"] for s in subs
                     if s.get("status") in ("submitted", "graded", "published")}
    submitted_ids -= {s["exam_id"] for s in subs if s.get("status") == "retracted"}
    draft_ids = {s["exam_id"] for s in subs if s.get("status") == "draft"}

    now = datetime.now(timezone.utc)
    exams = []
    try:
        all_exams = _published_exam_cards(supabase, student_school_id)
        _target_ids = [e["id"] for e in all_exams if e.get("target_mode") == "students"]
        _included = exam_targets.included_exam_ids(supabase, g.user_id, _target_ids) \
            if _target_ids else set()
        # Filter by class_id if student has one, AND check the window
        for e in all_exams:
            # `question_types` is jsonb, and a jsonb value written with
            # `json.dumps` arrives as a JSON *string*. The card asks it whether the
            # exam has an essay question; on a string that question is a 500, and
            # the student loses the whole exam list rather than one badge. The exam
            # page already normalises its own copy of this column — the list was
            # the one place that did not.
            if isinstance(e.get("question_types"), str):
                try:
                    e["question_types"] = json.loads(e["question_types"])
                except (json.JSONDecodeError, TypeError):
                    e["question_types"] = {}
            # Assignment still decides visibility. The window decides the card action.
            if _offerable(e, student_class_id, draft_ids, included_exam_ids=_included,
                          include_inactive=True):
                e["sg_window_state"] = exam_window.window_state(e, now)
                e["sg_in_progress"] = e["id"] in draft_ids
                exams.append(e)
    except Exception as e:
        current_app.logger.error(f"Exam list query error: {e}")

    # `submitted_ids` and `draft_ids` were read above, with the window filter —
    # only submitted/graded/published hide an exam (a draft still shows), and a
    # retracted one comes back into the list.
    exams = [e for e in exams if e["id"] not in submitted_ids]
    offset = exam_management.school_timezone_offset(supabase, student_school_id, g.get("tz_offset", 7))
    exams = exam_management.order_exams(exams, offset, now)
    resp = make_response(render_template("student/exam_list.html", exams=exams))
    resp.headers["Cache-Control"] = "private, max-age=30, stale-while-revalidate=60"
    return resp


@student_bp.route("/exams/<exam_id>")
@login_required
def take_exam(exam_id):
    supabase = get_supabase()
    try:
        res = supabase.table("exams").select("*").eq("id", exam_id).single().execute()
        exam = res.data
    except Exception as e:
        current_app.logger.error(f"Take exam query error: {e}")
        flash("Ujian tidak ditemukan", "error")
        return redirect("/student/exams")
    if not exam:
        flash("Ujian tidak ditemukan", "error")
        return redirect("/student/exams")

    current_app.logger.info("Student exam %s: pdf_page_urls=%s, pdf_url=%s",
                            exam_id, exam.get("pdf_page_urls"), exam.get("pdf_url"))
    # ── The window ───────────────────────────────────────────────────────────
    # The window governs *beginning*, and only that. So it refuses a student who has
    # not begun — before it opens, and after it closes — and admits one who already
    # has: the sitting they hold, and the deadline counted from its `started_at`, is
    # what the second clock decides. This replaced a start-only check that read the
    # two timestamps as strings and swallowed its own errors, so an exam whose end
    # had passed was still open to anyone with the URL.
    state = exam_window.window_state(exam)
    if state != exam_window.OPEN:
        sitting_row = None
        try:
            sitting_row = row_or_none(
                supabase.table("submissions").select("id,status,started_at")
                .eq("exam_id", exam_id).eq("student_id", g.user_id)
                .maybe_single().execute()
            )
        except Exception:
            sitting_row = None
        began = exam_window.parse_dt((sitting_row or {}).get("started_at"))
        end = exam_window.parse_dt(exam.get("end_at"))
        if state == exam_window.BEFORE:
            flash("Ujian ini belum tersedia. Silakan cek kembali jadwal.", "error")
            return redirect("/student/exams")
        if not (began and end and began <= end):
            flash("Jendela ujian ini sudah berakhir, jadi ujian tidak bisa dimulai lagi.", "error")
            return redirect("/student/exams")

    # Published + active + the student's own school and class. This used to
    # require only ``status == 'active'``, so an exam whose scores were not
    # published yet could still be opened by navigating straight to its URL.
    allowed, reason = exam_sitting_allowed(supabase, exam, exam_id, g.user_id)
    if not allowed:
        flash(reason, "error")
        return redirect("/student/exams")

    # Check if student already reached max attempts (exclude draft + retracted)
    max_attempts = exam.get("max_attempts", 1)
    try:
        existing = supabase.table("submissions").select("id,automatic_reason:answers->>_auto_submit_reason", count="exact").eq("exam_id", exam_id).eq("student_id", g.user_id).in_("status", ["submitted", "graded", "published"]).execute()
        if any(row.get("automatic_reason") in ("max_violations", "resume_limit") for row in existing.data or []):
            return redirect("/student/results?retraction=required")
        attempt_count = existing.count or 0
        if attempt_count >= max_attempts:
            flash(f"Anda sudah mencapai batas maksimal {max_attempts}x mengerjakan ujian ini", "error")
            return redirect("/student/exams")
    except Exception:
        pass
    # ── Safe Exam Browser ────────────────────────────────────────────────────
    # A gated paper opens only in a client running *this* exam's config. SEB sends
    # `X-SafeExamBrowser-ConfigKeyHash` = SHA256(absolute URL + Config Key), and the
    # server recomputes both halves from the stored key — so the check is here, at
    # the door, rather than in JavaScript on the page: a refusal a page decides is a
    # refusal a page can be told to skip.
    #
    # The URL hashed is `seb_service.start_url`, the *same* function that built the
    # `startURL` in the downloaded file, and not `request.url` — the latter carries
    # whatever query string a pupil arrived with, and a hash over that string would
    # refuse every honest client whose link was forwarded with a parameter on it.
    #
    # A plain browser is redirected rather than shown a blank 403: the most likely
    # reader is a pupil who holds the file and opened the link in the wrong thing,
    # and the message tells them what to open instead and where the guide is.
    if seb_service.gated(exam):
        proven = seb_service.verify(
            exam, seb_service.start_url(exam_id),
            request.headers.get(seb_config_key.CONFIG_KEY_HEADER))
        # A client that arrived without a match is **not refused site unseen**, and
        # that is the whole point of this fallback: SEB for macOS/iOS runs on
        # WKWebView, which cannot attach the Config Key to any request, so refusing
        # on a missing header would make every iPad and every modern macOS client
        # unable to sit *any* gated paper. It is sent to the handshake page, which
        # asks the client's own JavaScript API; the claim that comes back is stored
        # in the signed session and this same check finds it on the next load.
        #
        # The claim cannot widen access: it is only ever honoured for the exam it
        # names, only for a few minutes, and only for a pupil this page already
        # admitted — `exam_sitting_allowed` above has run by here.
        if not proven and not seb_service.claim_valid(
                session.get(seb_service.JS_CLAIM_SESSION_KEY), exam_id):
            current_app.logger.info(
                "SEB refused: exam %s without a matching Config Key or claim", exam_id)
            return redirect(url_for("seb.js_claim", exam_id=exam_id))

    # Ensure anti-cheat defaults (handle missing columns or NULL values)
    ac_defaults = {
        "anti_cheat_enabled": True,
        "penalty_per_violation": 5,
        "max_violations": 5,
        "auto_submit_on_max": True,
        "block_copy_paste": True,
        "block_right_click": True,
        "block_screenshot": True,
        "watermark_name": True,
        "allow_calculator": False,
    }
    for k, v in ac_defaults.items():
        if k not in exam or exam[k] is None:
            exam[k] = v
    # Parse JSON fields that may come as strings from Supabase
    for _field in ("question_types", "answer_key", "question_weights", "question_pages", "pdf_page_urls", "question_stimuli"):
        _val = exam.get(_field)
        if isinstance(_val, str):
            try:
                exam[_field] = json.loads(_val)
            except (json.JSONDecodeError, TypeError):
                exam[_field] = {}
    # Strip answer_key from exam before passing to template (students must not see correct answers)
    safe_exam = {k: v for k, v in exam.items() if k != "answer_key"}
    # What a matching, drag-and-drop or ordering question needs in order to be
    # *answerable*: the two columns, or the items to arrange. The pairing itself
    # stays behind, and it is `public_options()` that decides what "the pairing
    # itself" means — one place, so no route can send a key by accident. An MCQ and
    # a true/false question need nothing extra, so they are absent from the map
    # rather than empty in it.
    _qt = exam.get("question_types") or {}
    _ak = exam.get("answer_key") or {}
    question_options = {}
    for _i in range(exam.get("total_questions") or 0):
        _public = public_options(_qt.get(str(_i)), _ak.get(str(_i)))
        if _public:
            question_options[str(_i)] = _public
    # The page rail renders every page at once, so it is given thumbnails rather
    # than the full pages. Idempotent and cheap when they already exist; it only
    # does work for an exam uploaded before thumbnails were generated.
    ensure_page_thumbs(exam_id, exam.get("pdf_page_urls"))
    # Persist the exam start time so the timer survives a refresh. This is the
    # row the sitting lives in — one per (student, exam) for *every* status, so a
    # re-sit after an approved retraction is reopened here instead of colliding on
    # the unique constraint. One call where there were three reads and a blind
    # INSERT (see app/services/submission_service.py for what that cost a student).
    exam_started_at = None
    sitting_id = None
    recovery_answers = None
    try:
        if request.args.get("restore") == "1":
            sitting, _opened = open_sitting(supabase, exam_id, g.user_id, include_answers=True)
            if sitting.get("status") == "draft":
                recovery_answers = sitting.get("answers")
        else:
            sitting, _opened = open_sitting(supabase, exam_id, g.user_id)
        exam_started_at = sitting.get("started_at") or None
        sitting_id = sitting.get("id") or None
    except Exception:
        current_app.logger.exception(
            "Could not open a sitting for exam %s user %s", exam_id, g.user_id
        )
    # How many times each question's media has already been played, read from the
    # sitting's own event log (`app/services/media_plays.py`). The page draws its
    # players from this, so a refresh, a second tab or another device cannot hand
    # the allowance back — the count is the server's, never the page's.
    from app.services import media_plays
    media_used = media_plays.used_by_question(supabase, sitting_id)
    # One reading of the two clocks for this sitting: the instant it ends, which
    # clock decided that, and how long is left as the server sees it. The page
    # renders its countdown from this and the sync API recomputes it from the same
    # functions, so the number on screen and the number the server enforces are the
    # same number rather than two hopeful ones.
    clocks = exam_window.page_facts(exam, exam_started_at)
    anti_cheat_config = json.dumps({k: exam.get(k, v) for k, v in ac_defaults.items()})
    # The second chance the page offers before an absence costs a point: the two
    # numbers live in the service (see AWAY_GRACE_SECONDS), so the countdown on
    # the exam screen, the terms the student agrees to and the guide that
    # documents them cannot drift apart.
    from app.services.anti_cheat_service import (
        AWAY_GRACE_CHANCES, AWAY_GRACE_SECONDS,
    )
    # The way back in when the phone dies or the WiFi does. Issued with the
    # session and shown in the exam topbar; never a precondition for opening.
    recovery_code = issue_code(supabase, g.user_id, exam_id)
    # ── Who is sitting this paper ─────────────────────────────────────────────
    # The strip above the paper prints the student's own name and class, because
    # the chrome that normally carries them is hidden for the sitting (and is
    # covered by the terms modal and the fullscreen blocker besides).
    #
    # The name comes from the session — `_fetch_session` already read the account
    # for this request — so the common path costs *nothing*: an unconditional
    # second read of the same row would land on `/student/exams/<id>`, which is one
    # of the pages `loadtest_concurrent.py` drives, and a round-trip added to the
    # heaviest measured page is a capacity change rather than a detail. Only a
    # blank name pays, and it pays once per request through the memo.
    student_name = (g.get("user_name") or "").strip()
    if not student_name:
        def _profile_name():
            try:
                row = row_or_none(
                    supabase.table("profiles").select("full_name")
                    .eq("id", g.user_id).maybe_single().execute()
                )
                return ((row or {}).get("full_name") or "").strip()
            except Exception:
                return ""

        student_name = memo(f"student-name:{g.user_id}", _profile_name) or g.user_email or ""
    # The class rides on the shared class row (one query per class per TTL, not per
    # student). `grade_level` repeats the number `name` already carries in every
    # class this database holds ("7A" with grade "7"), so it is only shown when it
    # says something the name does not.
    student_class_label = ""
    try:
        _class = class_row(g.get("user_class_id")) or {}
        _name = (_class.get("name") or "").strip()
        _grade = (_class.get("grade_level") or "").strip()
        if _name:
            student_class_label = _name if (not _grade or _grade in _name) else f"{_name} \u00b7 {_grade}"
    except Exception:
        student_class_label = ""
    # A question whose media was uploaded to our own bucket is handed a URL that
    # dies with this sitting: signed over (this file, *this* pupil, this paper, an
    # expiry), so the link in the page is worth nothing in a classmate's browser and
    # worthless again in fifteen minutes. A pasted Drive or YouTube link is passed
    # through exactly as it was stored — papers built before this change keep
    # playing. See app/services/exam_media.py for why the page never sees a Storage
    # URL at all.
    safe_exam["question_audio"] = exam_media.with_media_urls(
        safe_exam.get("question_audio"), subject=g.user_id, exam_id=exam_id)
    resp = make_response(render_template("student/take_exam.html", exam=safe_exam, anti_cheat_config=anti_cheat_config, exam_started_at=exam_started_at, recovery_code=recovery_code, question_options=question_options, deadline=clocks["deadline_iso"], deadline_reason=clocks["reason"], seconds_left=clocks["seconds_left"], window_end=clocks["window_end_iso"], away_grace_seconds=AWAY_GRACE_SECONDS, away_grace_chances=AWAY_GRACE_CHANCES, student_name=student_name, student_class_label=student_class_label, student_key=g.user_id, media_used=media_used, recovery_answers=recovery_answers))
    resp.headers["Cache-Control"] = "private, max-age=30, stale-while-revalidate=60"
    return resp


@student_bp.route("/attempt-status/<exam_id>", methods=["GET"])
@login_required
@_rate_limit("60 per minute", key_func=_sitting_rate_key)
def attempt_status(exam_id):
    """The server's own answer about this sitting — the one source of truth.

    The page calls this on load and after every reload or visibility regain, takes
    `server_now` and `seconds_left` from it, and never trusts the device clock. It
    is **idempotent**: it writes nothing, creates no attempt, and returns the same
    state for the same condition however many times it is called — which is what
    makes it safe as the resume door as well as the status door.

    ``?answers=1`` includes the pupil's own saved answers, for a device whose local
    draft is gone; the ordinary load does not pay for them.
    """
    from app.services import attempt_status as status_service
    supabase = get_supabase()
    want_answers = request.args.get("answers") in ("1", "true", "yes")
    try:
        return jsonify(status_service.get_attempt_status(
            supabase, exam_id, g.user_id, include_answers=want_answers))
    except Exception:  # noqa: BLE001 — a status read must never 500 at a pupil
        current_app.logger.exception(
            "attempt-status failed for exam %s user %s", exam_id, g.user_id)
        return jsonify({"ok": False, "status": "missing",
                        "message_key": "attempt_missing"})


@student_bp.route("/heartbeat/<exam_id>", methods=["POST"])
@login_required
@_rate_limit("30 per minute", key_func=_sitting_rate_key)
def attempt_heartbeat(exam_id):
    """Record one liveness ping while the paper is open. Never locks anything.

    One lightweight write to `submissions`, and the same status payload the page
    would otherwise have to fetch separately — so the ping doubles as the clock
    re-sync. A gap longer than `attempt_status.GAP_SECONDS` is written as an audit
    event, not as a penalty; only fullscreen/tab-switch can lock a sitting.
    """
    from app.services import attempt_status as status_service
    supabase = get_supabase()
    try:
        return jsonify(status_service.heartbeat(supabase, exam_id, g.user_id))
    except Exception:  # noqa: BLE001 — a failed ping is not a verdict
        current_app.logger.exception(
            "heartbeat failed for exam %s user %s", exam_id, g.user_id)
        return jsonify({"ok": False, "status": "missing",
                        "message_key": "attempt_missing"})


@student_bp.route("/media-play", methods=["POST"])
@login_required
@_rate_limit("60 per minute")
def media_play():
    """Charge one play of one question's media, on the server, against the sitting.

    The pupil's page draws a player for each question's audio, YouTube embed or
    uploaded video, and this is the door it calls before each fresh play. Three
    rules are why it is short:

    * **The pupil is the session's.** The sitting row is read by ``eq("student_id",
      g.user_id)``, so a crafted body cannot charge a play to somebody else.
    * **The allowance is the paper's, never the request's.** The limit is read from
      the question's own media record (`media_plays.limit_for`); nothing here looks at
      a number off the wire, so a pupil cannot raise their own limit.
    * **Only an ongoing sitting may play.** A finished, expired or locked paper
      charges nothing, and answers with the status vocabulary the page already reads.
    """
    from app.services import media_plays, attempt_status as status_service
    supabase = get_supabase()
    body = request.get_json(silent=True) or {}
    exam_id = str(body.get("exam_id") or request.form.get("exam_id") or "").strip()
    try:
        index = int(body.get("question_index"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "allowed": False, "reason": "bad_question"}), 400
    if not exam_id:
        return jsonify({"ok": False, "allowed": False, "reason": "no_exam"}), 400

    row = status_service.sitting_row(supabase, exam_id, g.user_id)
    status = status_service.get_attempt_status(supabase, exam_id, g.user_id, row=row)
    if row is None or status.get("status") not in status_service.ONGOING:
        return jsonify({"ok": False, "allowed": False, "reason": "not_ongoing",
                        "status": status.get("status"),
                        "message_key": status.get("message_key")})

    # The question's own media record decides the allowance. Read here rather than
    # through the status payload because the status never carries the questions.
    limit = media_plays.DEFAULT_LIMIT
    try:
        exam_row = row_or_none(
            supabase.table("exams").select("question_audio")
            .eq("id", exam_id).maybe_single().execute()
        ) or {}
        raw = exam_row.get("question_audio")
        if isinstance(raw, str):
            raw = json.loads(raw)
        media = (raw or {}).get(str(index)) or {}
        limit = media_plays.limit_for(media)
    except Exception:  # noqa: BLE001 — an unreadable record falls back to the default
        current_app.logger.warning("could not read media limit for exam %s", exam_id)

    out = media_plays.record_play(supabase, row.get("id"), index, limit)
    out["ok"] = True
    return jsonify(out)


@student_bp.route("/media-pause", methods=["POST"])
@login_required
@_rate_limit("60 per minute")
def media_pause():
    """Write one pause of one question's media into the sitting's own timeline.

    The play door charges; this one only *describes*. A pause is a client observation,
    so it is recorded exactly as reported and never turned into a lock or a verdict —
    the timeline's rule that a description is not a judgment. It charges nothing, so a
    pupil cannot spend their own allowance by fiddling with the player, and it names no
    number off the wire: only the question index and the session's own sitting.
    """
    from app.services import media_plays, attempt_status as status_service
    supabase = get_supabase()
    body = request.get_json(silent=True) or {}
    exam_id = str(body.get("exam_id") or request.form.get("exam_id") or "").strip()
    try:
        index = int(body.get("question_index"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "reason": "bad_question"}), 400
    if not exam_id:
        return jsonify({"ok": False, "reason": "no_exam"}), 400

    row = status_service.sitting_row(supabase, exam_id, g.user_id)
    status = status_service.get_attempt_status(supabase, exam_id, g.user_id, row=row)
    if row is None or status.get("status") not in status_service.ONGOING:
        return jsonify({"ok": False, "reason": "not_ongoing",
                        "status": status.get("status")})

    recorded = media_plays.record_pause(supabase, row.get("id"), index)
    return jsonify({"ok": True, "recorded": bool(recorded)})


@student_bp.route("/exams/<exam_id>/resume", methods=["POST"])
@login_required
@_rate_limit("20 per minute")
def resume_locked_exam(exam_id):
    """The pupil's own door back into a sitting the server locked.

    The lock is written by the violation ladder (see `app/services/resume_code.py`),
    and the only way back used to be a code that led nowhere: `unlock` existed and
    had no caller. This is that caller, and three rules are why it is short.

    * **The pupil is the session's, never the request's.** The row is read by
      ``eq("student_id", g.user_id)`` and nothing here looks at a pupil id off the
      wire, so a crafted body cannot reopen somebody else's paper.
    * **The gate owns the decision.** This route asks `resume_code.unlock` — code,
      allowance, status and deadline in the order that module documents — rather
      than re-testing any of them.
    * **A paper the clock already ended is closed, not left locked.** When the gate
      answers FINALIZE (a correct code typed after the deadline), the paper is
      finalised on what was saved, so the pupil is not left staring at a lock screen
      for an exam that is over. This is the only place besides the sweep that closes
      one, and it goes through the same writer.

    It writes no clock column: `unlock` and `finalize_expired` own that, and a resume
    that bought time would reward leaving the paper's fullscreen. The reply carries a
    `message_key`, not a sentence — the words live in the browser.
    """
    from app.services import attempt_status as status_service
    from app.services import resume_code as rc
    supabase = get_supabase()
    body = request.get_json(silent=True) or {}
    code = str(body.get("code") or request.form.get("code") or "").strip()
    exam = status_service.exam_row(supabase, exam_id)
    row = status_service.sitting_row(supabase, exam_id, g.user_id)
    if row is None:
        return jsonify({"ok": False, "action": rc.NONE, "reason": rc.NOT_LOCKED,
                        "message_key": rc.reason_key(rc.NOT_LOCKED)})

    out = rc.unlock(supabase, row, exam, student_id=g.user_id, code=code)
    if out.get("reason") == rc.LIMIT_REACHED:
        from app.services import deadline_service

        scoring = row_or_none(
            supabase.table("exams").select(deadline_service.EXAM_COLUMNS)
            .eq("id", exam_id).maybe_single().execute()
        )
        if scoring and deadline_service.finalize_for_retraction(supabase, row, {**scoring, **exam}, "resume_limit"):
            return jsonify({"ok": False, "redirect": "/student/results?retraction=required"})

    if out.get("action") == rc.FINALIZE:
        try:
            from app.services import deadline_service
            deadline_service.finalize_expired(supabase, row, exam)
        except Exception:  # noqa: BLE001 — the refusal is the answer; closing is best-effort
            current_app.logger.exception(
                "Could not finalise the locked sitting for exam %s user %s",
                exam_id, g.user_id)

    status = status_service.get_attempt_status(
        supabase, exam_id, g.user_id, exam=exam, row=row)
    payload = {
        "ok": bool(out.get("ok")),
        "action": out.get("action"),
        "reason": out.get("reason") or "",
        "message_key": rc.reason_key(out.get("reason")),
        "status": status.get("status"),
        "deadline": status.get("deadline"),
        "server_now": status.get("server_now"),
        "seconds_left": status.get("seconds_left"),
        "resume_used": status.get("resume_used"),
        "resume_limit": status.get("resume_limit"),
    }
    return jsonify(payload)


@student_bp.route("/recover")
@login_required
def recover_exam_page():
    """The way back into an exam session that is still open.

    Lists the student's own sessions as links (no code needed when the server
    already knows who they are) and offers the code form as the fallback for when
    the exam list is stale, empty, or the exam is no longer on it.
    """
    supabase = get_supabase()
    open_sessions = []
    try:
        drafts = supabase.table("submissions").select(
            "id,exam_id,started_at,exams(id,title,subject,is_published,status,school_id,class_ids,target_mode)"
        ).eq("student_id", g.user_id).eq("status", "draft").order("started_at", desc=True).execute().data or []
        for d in drafts:
            exam = d.get("exams") or {}
            if not exam:
                continue
            # Only offer what the student may actually open — the page must not
            # promise a session the rules would refuse.
            allowed, _reason = exam_sitting_allowed(supabase, exam, d.get("exam_id"), g.user_id)
            if allowed:
                open_sessions.append({
                    "exam_id": d.get("exam_id"),
                    "title": exam.get("title") or "Ujian",
                    "subject": exam.get("subject") or "",
                    "started_at": d.get("started_at"),
                })
    except Exception:
        current_app.logger.exception("Could not list open exam sessions for %s", g.user_id)

    return render_template("student/recover.html", open_sessions=open_sessions)


@student_bp.route("/api/recover-exam", methods=["POST"])
@login_required
@_rate_limit("20 per minute")
def api_recover_exam():
    """Trade a recovery code for the exam it belongs to.

    The code is scoped to the caller and the exam still has to pass the normal
    sitting rules, so this cannot be used to reach anyone else's session or an
    exam the student is not entitled to.
    """
    supabase = get_supabase()
    code = ((request.get_json(silent=True) or {}).get("code") or "").strip()
    if len(code) != 6 or not code.isdigit():
        return jsonify({"error": "Masukkan 6 angka kode recovery."}), 400

    exam_id = redeem_code(supabase, g.user_id, code)
    if not exam_id:
        return jsonify({"error": "Kode tidak ditemukan untuk akun ini. Periksa kembali 6 angkanya."}), 404

    try:
        exam = row_or_none(
            supabase.table("exams").select("*").eq("id", exam_id).maybe_single().execute()
        )
    except Exception:
        current_app.logger.exception("Recovery: exam lookup failed for %s", exam_id)
        return jsonify({"error": "Gagal memuat ujian. Coba lagi."}), 500
    if not exam:
        return jsonify({"error": "Ujian untuk kode ini sudah tidak tersedia."}), 404

    allowed, reason = exam_sitting_allowed(supabase, exam, exam_id, g.user_id)
    if not allowed:
        return jsonify({"error": reason}), 403

    latest = None
    try:
        latest = row_or_none(
            supabase.table("submissions").select("id,status")
            .eq("exam_id", exam_id).eq("student_id", g.user_id)
            .order("created_at", desc=True).limit(1).maybe_single().execute()
        )
    except Exception:
        current_app.logger.exception("Recovery: submission lookup failed for %s", exam_id)
    if latest and latest.get("status") in ("submitted", "graded", "published"):
        return jsonify({
            "error": "Ujian ini sudah Anda kumpulkan.",
            "redirect": "/student/results",
        }), 409

    log_activity("update", "submission", exam_id, new_data={"recovered": True},
                 user_id=g.user_id)
    return jsonify({"redirect": f"/student/exams/{exam_id}"})


@student_bp.route("/exams/<exam_id>/submit", methods=["POST"])
@login_required
@open_year_required("exam_id")
def submit_exam(exam_id):
    # Check subscription
    from app.utils.auth import check_subscription_write
    allowed, msg = check_subscription_write()
    if not allowed:
        return jsonify({"error": msg}), 403

    supabase = get_supabase()

    # ── Query 1: GET exam (only needed columns) ──
    exam = supabase.table("exams").select(
        "id,is_published,status,class_ids,target_mode,max_attempts,publish_mode,"
        "total_questions,answer_key,question_types,question_weights,question_pages,"
        # `anti_cheat_enabled` belongs in this select. The ladder below is asked for
        # a penalty with `exam` as its settings, and a column left out of a select
        # arrives *absent* rather than as an error — and `anti_cheat_service.enabled`
        # reads an absent column as monitored, so a paper the school had switched off
        # was charged on submit through the one writer that never read the switch.
        "question_scoring,anti_cheat_enabled,"
        "start_at,end_at,auto_submit_on_window_end,duration_minutes,"
        # Two more columns on a read this route already makes, so the observation
        # below costs no round trip.
        "require_seb,seb_config_key"
    ).eq("id", exam_id).single().execute().data
    if not exam:
        return jsonify({"error": "Exam not found"}), 404
    # ── The Config Key, on the request that *saves* the paper ────────────────
    # Recorded, never refused, and the reason is the iPad: SEB for macOS/iOS runs
    # on WKWebView, which cannot attach the header to any request, so a submit that
    # ended a sitting over a missing header would throw away a completed paper for
    # every pupil on that platform — with their answers already in the row. The
    # refusal is the page door's (`take_exam`), which hands such a client to the
    # JavaScript handshake instead.
    #
    # It sits before the first decision on this request on purpose: what the header
    # showed must not be a fact about a submit that was going to be allowed anyway.
    # The URL is the client's own (`request.url`), because a client hashes the
    # address it is fetching — measured against a real SEB 3.10.2 client, see
    # `docs/features/SEB_PHASE11.md`.
    seb_service.observe_save_key(
        exam, exam_id, request.url,
        request.headers.get(seb_config_key.CONFIG_KEY_HEADER), "submit")
    if not exam.get("is_published") or exam.get("status") != "active":
        return jsonify({"error": "Exam is not available for submission"}), 403

    # ── Query 2: the student's own school and class ──
    # Replaces a class-only check that skipped itself when the student had no
    # class_id and swallowed its own errors — and that never checked the SCHOOL at
    # all, so a student could submit to another school's exam by posting its id and
    # pollute that school's results. One lookup, so the round-trip cost is the same.
    allowed, reason = exam_sitting_allowed(supabase, exam, exam_id, g.user_id)
    if not allowed:
        return jsonify({"error": reason}), 403

    # ── Query 3: GET existing submissions (single query for both checks) ──
    max_attempts = exam.get("max_attempts", 1)
    all_subs = supabase.table("submissions").select(
        "id,status,started_at,exam_id,student_id,exams(school_id)").eq(
        "exam_id", exam_id).eq("student_id", g.user_id).execute().data or []

    # Check attempts (exclude draft + retracted)
    active_statuses = ["submitted", "graded", "published"]
    attempt_count = sum(1 for s in all_subs if s.get("status") in active_statuses)
    if attempt_count >= max_attempts:
        return jsonify({"error": f"Anda sudah mencapai batas maksimal {max_attempts}x mengerjakan ujian ini"}), 409

    # Check for double submit
    already_active = [s for s in all_subs if s.get("status") in active_statuses]
    if already_active:
        current_app.logger.warning("Double submit blocked for exam %s user %s", exam_id, g.user_id)
        if request.is_json:
            return jsonify({"success": True, "note": "already_submitted"})
        return redirect("/student/results")



    answers = {}
    if request.is_json:
        data = request.get_json()
        answers = data.get("answers_json", data.get("answers", {}))
        if isinstance(answers, str):
            try:
                answers = json.loads(answers)
            except json.JSONDecodeError:
                pass
    else:
        answers_json = request.form.get("answers_json", "{}")
        try:
            answers = json.loads(answers_json)
        except json.JSONDecodeError:
            pass

    # Parse JSON fields that may be strings from Supabase
    for _fld in ("answer_key", "question_types", "question_weights", "question_pages"):
        _v = exam.get(_fld)
        if isinstance(_v, str):
            try:
                exam[_fld] = json.loads(_v)
            except (json.JSONDecodeError, TypeError):
                exam[_fld] = {}

    question_types = exam.get("question_types") or {}
    # ── The shape a choice answer is allowed to hold ────────────────────────
    # Applied *before* anything is graded or stored, so the mark and the answer it
    # was made from agree. The multi-answer exception holds the set, a single-answer
    # question holds one letter, and a page loaded before the teacher flipped the
    # toggle is read into the right shape rather than refused: a pupil must not lose
    # a sitting over a control they cannot reach from their side.
    answers = normalize_answer_map(question_types, answers)
    total_q = exam["total_questions"]
    # ── The answer's shape is the question's, and the server decides ────────
    # A matrix answer that names a row or column this question does not have is
    # dropped; a checkbox index past the end of a grid is dropped. Sanitised, not
    # refused, so a stray key from a client cannot cost a pupil their sitting.
    answers, _dropped = validate_answer_map(
        question_types, exam.get("answer_key") or {}, answers)
    from app.services.exam_graph_answers import sanitize_graph_answers
    answers = sanitize_graph_answers(answers, question_types)
    if _dropped:
        current_app.logger.info(
            "submit dropped %d out-of-shape answer(s) for exam %s user %s: %s",
            len(_dropped), exam_id, g.user_id, _dropped[:5])
    # ── A short answer the app cannot read is not a wrong answer ────────────
    # It is one a human has to look at: a tolerance typed as zero, a synonym the
    # teacher did not list, `/`, a unit left on the end. The automatic mark is
    # zero for now, and the flag is what the marking queue shows until a teacher's
    # own mark clears it. Recorded on the paper, in the same `_needs_review` slot
    # the scan screen has always used, so one reader serves both.
    _review = manual_review_map(question_types, exam.get("answer_key") or {},
                                answers, total_q)
    if _review:
        answers["_needs_review"] = _review
    question_weights = exam.get("question_weights") or {}
    if not question_weights and total_q > 0:
        question_weights = default_weights(question_types, total_q)
    # The weighted objective marks. The *final* score is built from these, and the
    # essay marks a teacher enters are added on top of them. One rule for every
    # objective type, so a true/false or a matching question is marked here exactly
    # as it is marked by the sync route and the scan task.
    earned, _graded = earned_points(
        question_types, exam.get("answer_key"), answers, question_weights, total_q,
        exam.get("question_scoring"))
    # The stored objective score is one rule for the whole app now
    # (`question_types.objective_result`), and it is a percentage **of the paper's
    # objective questions**. This route used to store the weighted marks here — a
    # different number on a different scale from the one the teacher's "recalculate
    # scores" wrote to the same column, so a pupil's own "MCQ:" figure moved the
    # moment a teacher recalculated.
    score = objective_result(
        question_types, exam.get("answer_key"), answers, total_q,
        exam.get("question_scoring")).score

    # A student can switch networks mid-exam. Compare the browser signal only.
    flags = []
    if isinstance(answers, dict):
        device_info = answers.get("_device_info", {})
        if device_info:
            current_ua = request.headers.get("User-Agent", "")
            expected_ua = device_info.get("user_agent", "")
            if current_ua and expected_ua and current_ua != expected_ua:
                flags.append({
                    "type": "device_mismatch",
                    "detail": "User-Agent berubah",
                    "timestamp": int(time.time()),
                })

    # Speed analysis: detect suspiciously fast answering
    timestamps = answers.pop("_timestamps", {}) if isinstance(answers, dict) else {}
    if timestamps:
        mcq_times = []
        for i in range(exam["total_questions"]):
            if is_objective(question_types.get(str(i))) and str(i) in timestamps:
                mcq_times.append(timestamps[str(i)])
        if len(mcq_times) >= 5:
            mcq_times.sort()
            time_span_s = (mcq_times[-1] - mcq_times[0]) / 1000
            seconds_per_q = time_span_s / len(mcq_times)
            if seconds_per_q < 1.5:
                flags.append({
                    "type": "suspicious_speed",
                    "detail": f"{len(mcq_times)} MCQ dalam {time_span_s:.1f}s ({seconds_per_q:.2f}s/soal)",
                    "timestamp": int(time.time()),
                })

    # ── Query 4: GET violation count ──
    from app.services.anti_cheat_service import (
        calculate_graduated_penalty, count_penalized_violations,
    )
    violation_count = count_penalized_violations(supabase, g.user_id, exam_id)
    penalty_info = calculate_graduated_penalty(violation_count, exam)
    penalty = penalty_info["penalty"]

    # `earned`, not `score`: the stored objective score is a percentage of the
    # paper, while the final mark is the weighted total the essay marks are added
    # to. Keeping the arithmetic here means this route's `final_score` is the value
    # it has always written.
    final_score = max(0.0, round(earned - penalty, 2))
    if flags:
        existing_answers = answers.get("_flags") or []
        if isinstance(existing_answers, list):
            existing_answers.extend(flags)
        else:
            existing_answers = flags
        answers["_flags"] = existing_answers

    # Did these answers beat the sitting's deadline? Recorded, not refused: a phone
    # that loses its network in the last minute must not lose the answers. But "this
    # paper was timed" and "this paper arrived twenty minutes after the deadline" are
    # different facts about a result, and only one of them was observable before.
    completed_at = datetime.now(timezone.utc)
    sitting_started = next((s.get("started_at") for s in all_subs
                            if s.get("status") == "draft"), None)
    submitted_late = exam_window.is_late(exam, sitting_started, completed_at)

    submission = {
        "exam_id": exam_id,
        "student_id": g.user_id,
        "answers": {k: v for k, v in answers.items() if v is not None},
        "score": score,
        "max_score": 100.0,
        "violations": violation_count,
        "penalty": round(penalty, 2),
        "final_score": final_score,
        "status": "submitted",
        "is_published": exam.get("publish_mode") == "auto",
        "submitted_late": submitted_late,
        # Stamped here rather than left to the column default: the attempt summary
        # measures the sitting from `started_at` to this instant, and a value the
        # write does not carry is one the measurement never sees.
        "submitted_at": completed_at.isoformat(),
    }
    try:
        # ── Query 5: write into the row this (student, exam) already owns ──
        # Not "update the draft, else INSERT": the unique constraint counts every
        # status, so a row that is neither decides nothing and the INSERT collides.
        # `all_subs` is the read from Query 3 — no extra round trip.
        outcome = finish_sitting(supabase, exam_id, g.user_id, submission, all_subs)
        if outcome == "already_submitted":
            current_app.logger.info(
                "Concurrent submit for exam %s user %s — one recorded", exam_id, g.user_id
            )
            if request.is_json:
                return jsonify({"success": True, "note": "already_submitted"})
            return redirect("/student/results")
        log_activity("submit", "submission", None, new_data={"exam_id": exam_id, "score": score}, user_id=g.user_id)
    except Exception:
        # The student sees a sentence, not the database's own words: a raw
        # constraint name in an alert is unreadable and tells them nothing they
        # can act on. The detail goes to the log, where it can be acted on.
        current_app.logger.exception(
            "Submit failed for exam %s user %s", exam_id, g.user_id
        )
        return jsonify({"error": "Gagal menyimpan jawaban. Coba lagi."}), 500
    if request.is_json:
        return jsonify({"success": True})
    return redirect("/student/results")


def _retake_candidates(supabase, submissions: list[dict]) -> list[dict]:
    """What this pupil may ask to sit again, and what they already asked for.

    Derived from the rows the page has **already read** — a paper that was handed in
    is a paper that could be sat again — plus one read of the pupil's own requests.
    No extra exam read, and no candidate the pupil did not sit: the request would be
    refused by the service anyway, and offering it would be a button that always
    fails.

    A request that is still ``pending`` or already ``approved`` is carried on the
    candidate rather than hidden, so the page can say "menunggu keputusan pengawas"
    instead of drawing the ask button a second time.
    """
    school_id = g.get("user_school_id")
    if not school_id:
        return []
    mine = invigilation.retake_requests(supabase, school_id, student_id=g.user_id)
    latest: dict[str, dict] = {}
    for row in mine:
        latest[str(row["exam_id"])] = row

    out, seen = [], set()
    for s in submissions:
        exam = s.get("exam") or {}
        exam_id = str(exam.get("id") or "")
        if not exam_id or exam_id in seen:
            continue
        if s.get("status") not in ("submitted", "graded", "published"):
            continue
        seen.add(exam_id)
        out.append({"exam_id": exam_id, "title": exam.get("title") or "",
                    "subject": exam.get("subject") or "",
                    "request": latest.get(exam_id)})
    return out


@student_bp.route("/retake-requests", methods=["POST"])
@login_required
@open_year_required("exam_id")
def request_retake():
    """Ask to sit a paper again. The invigilator of that class decides.

    A form POST that redirects rather than a JSON endpoint: the reader is on the
    results page, the meaning of the action is "send this request", and a fetch that
    answered with a payload would leave them reading it instead of their results.
    """
    if g.get("user_role") != "murid":
        return redirect("/teacher/dashboard")
    school_id = g.get("user_school_id")
    if not school_id:
        # Their own door, with their own hint. Writing `/auth/login` here would send a
        # pupil to the page opened on the admin group — no longer a refusal, since the
        # aliases forward, but still the page telling them the wrong thing about
        # themselves. `login_door_for` is the one mapping that owns that question.
        return redirect(login_door_for(g.get("user_role"), request.path))
    out = invigilation.request_retake(
        get_supabase(), school_id,
        exam_id=request.form.get("exam_id", ""),
        student_id=g.user_id,
        reason=request.form.get("reason", ""),
    )
    flash("retake_requested" if out.get("ok") else (out.get("reason") or "write_failed"),
          "success" if out.get("ok") else "error")
    return redirect("/student/results")


@student_bp.route("/results")
@login_required
def results():
    supabase = get_supabase()
    submissions = []
    try:
        res = supabase.table("submissions") \
            .select("id, status, is_published, score, final_score, penalty, submitted_at, exams(id, title, subject, passing_score)") \
            .eq("student_id", g.user_id) \
            .order("submitted_at", desc=True) \
            .execute()
        submissions = res.data or []
    except Exception as e:
        current_app.logger.error(f"Results query error: {e}")
        submissions = []
    for s in submissions:
        if s.get("exams"):
            s["exam"] = s.pop("exams")
        ans = s.get("answers")
        if isinstance(ans, str):
            try:
                s["answers"] = json.loads(ans)
            except (json.JSONDecodeError, TypeError):
                s["answers"] = {}
        if not isinstance(s.get("answers"), dict):
            s["answers"] = {}
    # An unreleased result must not ship its marks to the browser. This list renders
    # every row's score and penalty, and the template hides them with `x-show` —
    # which still leaves the value in the DOM. So blank them server-side instead of
    # trusting a display toggle. The status label ('Nilai belum dibagikan' / 'Marks
    # not released') is the same question, and it is answered from the same rule: a
    # graded paper the teacher has published reads and shows its mark; one still
    # being held tells the student why there is no number beside it.
    for s in submissions:
        if not result_released(s):
            s["score"] = None
            s["final_score"] = None
            s["penalty"] = None
    # Hanya tampilkan 1 submission terbaru per exam (draft boleh standalone)
    seen = {}
    for s in submissions:
        eid = s.get("exam", {}).get("id")
        if not eid:
            continue
        if eid in seen:
            existing = seen[eid]
            # Draft diganti sama non-draft (final)
            if existing["status"] == "draft" and s["status"] != "draft":
                seen[eid] = s
            # Non-draft tidak diganti draft
            elif existing["status"] != "draft" and s["status"] == "draft":
                continue
        else:
            seen[eid] = s
    seen_no_key = [s for s in submissions if not s.get("exam", {}).get("id")]
    submissions = seen_no_key + list(seen.values())
    # Group by subject for total scores
    subjects = {}
    for s in submissions:
        # `or`, not a `.get` default: a NULL subject is a key that is *present* with
        # a None value, so the default never applied, the grouping key became None,
        # and the sort below compared it with a real subject's name — a TypeError
        # that took the student's whole results page down with a 500. One exam the
        # builder saved without a subject is all it takes, and the dashboard's own
        # subject average has read this the safe way (`or "Umum"`) all along.
        subj = (s.get("exam") or {}).get("subject") or "Lainnya"
        sc = s.get("final_score") if s.get("final_score") is not None else s.get("score")
        if subj not in subjects:
            subjects[subj] = {"scores": [], "count": 0}
        if sc is not None:
            subjects[subj]["scores"].append(float(sc))
        subjects[subj]["count"] += 1
    subject_totals = []
    for subj, data in subjects.items():
        scores = data["scores"]
        avg = round(sum(scores) / len(scores), 1) if scores else 0
        subject_totals.append({
            "name": subj,
            "avg": avg,
            "count": data["count"],
            "exam_count": len(scores),
        })
    subject_totals.sort(key=lambda x: x["name"])
    return render_template("student/results.html", submissions=submissions,
                           subject_totals=subject_totals,
                           chart_points=_chart_points(submissions),
                           retake_candidates=_retake_candidates(supabase, submissions))


@student_bp.route("/results/<submission_id>")
@login_required
def result_detail(submission_id):
    supabase = get_supabase()
    try:
        res = supabase.table("submissions") \
            .select("id, exam_id, student_id, answers, score, max_score, violations, penalty, final_score, status, is_published, started_at, submitted_at, graded_at, teacher_feedback, exams(id, school_id, title, subject, subject_id, answer_key, question_types, question_scoring, total_questions, pdf_page_urls, anti_cheat_enabled, penalty_per_violation, total_points)") \
            .eq("id", submission_id) \
            .eq("student_id", g.user_id) \
            .single() \
            .execute()
        submission = res.data
    except Exception:
        return redirect("/student/results")
    if not submission:
        return redirect("/student/results")
    if submission.get("exams"):
        submission["exam"] = submission.pop("exams")
    submission.setdefault("is_hidden", False)
    # The subject is behind `subject_id`, not the legacy text column: resolve
    # it once here so the sheet never prints the Python word for "no value".
    from app.services.subject_lookup import annotate as annotate_subject
    annotate_subject(supabase, submission.get("exam") or {})
    # Parse JSON strings
    for field in ("teacher_feedback", "answers"):
        val = submission.get(field)
        if isinstance(val, str):
            try:
                submission[field] = json.loads(val)
            except (json.JSONDecodeError, TypeError):
                submission[field] = {} if field != "answers" else {}
        if not isinstance(submission.get(field), dict):
            submission[field] = {} if field != "answers" else {}
    # Parse exam JSON fields. `question_scoring` is here because the review reads it:
    # the per-statement breakdown has to explain the rule the paper was marked with,
    # and a mode left as a JSON string would be read as "no mode" — the default.
    for _field in ("question_types", "answer_key", "question_weights", "question_scoring",
                   "question_pages", "pdf_page_urls"):
        _val = submission.get("exam", {}).get(_field)
        if isinstance(_val, str):
            try:
                submission["exam"][_field] = json.loads(_val)
            except (json.JSONDecodeError, TypeError):
                submission["exam"][_field] = {}

    # An unreleased result must not carry the answer key to the browser at all.
    # Hiding it in the template would still put it in the HTML source, and the
    # student can open this page mid-exam — the draft submission created when the
    # exam is opened is listed in /student/results and links straight here.
    released = result_released(submission)
    if not released:
        submission.get("exam", {}).pop("answer_key", None)
    submission["released"] = released

    # The pupil's own reading of the penalty — how many violations were *recorded*
    # and how many were *applied* — never the per-event log, which is the teacher's
    # and the invigilator's. The wording is deliberately neutral and descriptive, the
    # same tone the anti-cheat dashboard uses: a summary of a decision about a paper,
    # not an accusation. Counts only, so the base the ladder prices with does not
    # enter into it.
    penalty_summary = None
    if released and (submission.get("violations") or 0):
        from app.services import penalty_service
        _events = penalty_service.events(supabase, submission["exam_id"],
                                         submission["student_id"], submission)
        _part = penalty_service.breakdown_for(submission.get("exam") or {}, _events)
        penalty_summary = {"recorded": _part["recorded"], "applied": _part["applied"],
                           "ignored": _part["ignored"]}

    student_name = g.user_name or g.user_email or ""
    answer_photos = []
    if released and current_app.config.get("STUDENT_PAPER_PHOTOS_PREVIEW") is True:
        from app.services.student_paper_photos import available_photos, preview_enabled

        if preview_enabled(g.get("user_school_id")):
            answer_photos = available_photos(
                submission, viewer_id=g.user_id, viewer_role=g.get("user_role"),
                viewer_school_id=g.get("user_school_id"),
            )
    response = make_response(render_template(
        "student/result_detail.html", submission=submission, student_name=student_name,
        released=released, penalty_summary=penalty_summary, answer_photos=answer_photos,
    ))
    if answer_photos:
        response.headers["Cache-Control"] = "private, no-store"
    return response


@student_bp.route("/results/<submission_id>/photos/<asset_id>")
@login_required
def result_paper_photo(submission_id, asset_id):
    """Resolve the opaque selector against this student's current result."""
    from flask import send_file
    from app.services import paper_answer_images
    from app.services.student_paper_photos import find_photo, preview_enabled, pupil_image

    if g.get("user_role") != "murid" or not preview_enabled(g.get("user_school_id")):
        abort(404)
    supabase = get_supabase()
    try:
        submission = row_or_none(supabase.table("submissions")
            .select("id,exam_id,student_id,status,is_published,teacher_feedback,exams(id,school_id,total_questions)")
            .eq("id", submission_id).eq("student_id", g.user_id).maybe_single().execute())
        photo = None
        if submission and str(submission.get("id")) == submission_id:
            photo = find_photo(
                submission, asset_id, viewer_id=g.user_id, viewer_role=g.user_role,
                viewer_school_id=g.user_school_id,
            )
    except Exception:
        current_app.logger.warning("Could not authorize a result photo")
        photo = None
    if not photo:
        abort(404)
    index, path = photo
    try:
        raw, _ = paper_answer_images.original(
            supabase, submission["exam_id"], submission["id"], index, {"path": path})
        stream = pupil_image(raw)
    except (ValueError, OSError):
        abort(404)
    except Exception:
        current_app.logger.warning("Could not open an authorized result photo")
        abort(404)
    response = send_file(stream, mimetype="image/jpeg", download_name="lembar-jawaban.jpg",
                         conditional=False, max_age=0, etag=False)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@student_bp.route("/results/<submission_id>/print")
@login_required
def print_result_card(submission_id):
    """The report card as a document to print, not a picture of the app.

    The screen page can be printed too, but it prints the interface around the
    result: toolbars, navigation and controls the paper has no use for. This
    renders the same result as a plain document.

    It follows the release rule for the same reason the screen and the PDF do —
    the sheet carries the answer key and the per-question marks.
    """
    from app.services.report_card_service import load_report_card, print_stamp

    card = load_report_card(get_supabase(), submission_id, student_id=g.user_id)
    if not card:
        flash("Hasil tidak ditemukan.", "error")
        return redirect("/student/results")
    if not card["released"]:
        flash("Hasil ujian belum dirilis oleh guru.", "error")
        return redirect("/student/results")
    # A list of one: the document renders a *set* of cards so that handing back a
    # whole class is one print, and this is the same document with a single sheet.
    return render_template("print/report_card.html", cards=[card], printed_on=print_stamp(),
                           show_key=True)


@student_bp.route("/results/<submission_id>/download-pdf")
@login_required
def download_result_pdf(submission_id):
    import base64
    import re
    import os
    from xhtml2pdf import pisa
    from PIL import Image, ImageDraw, ImageFont

    supabase = get_supabase()
    try:
        res = supabase.table("submissions") \
            .select("id, exam_id, student_id, answers, score, max_score, violations, penalty, final_score, status, is_published, started_at, submitted_at, graded_at, teacher_feedback, exams(id, title, subject, subject_id, answer_key, question_types, question_scoring, total_questions, pdf_page_urls, total_points)") \
            .eq("id", submission_id) \
            .eq("student_id", g.user_id) \
            .single() \
            .execute()
        submission = res.data
    except Exception:
        return redirect("/student/results")
    if not submission:
        return redirect("/student/results")
    if submission.get("exams"):
        submission["exam"] = submission.pop("exams")
    submission.setdefault("is_hidden", False)
    # The subject is behind `subject_id`, not the legacy text column: resolve
    # it once here so the sheet never prints the Python word for "no value".
    from app.services.subject_lookup import annotate as annotate_subject
    annotate_subject(supabase, submission.get("exam") or {})

    # The PDF prints the answer key and per-question marks, so it follows the
    # same release rule as the on-screen view.
    if not result_released(submission):
        flash("Hasil ujian belum dirilis oleh guru.", "error")
        return redirect("/student/results")

    student_name = g.user_name or g.user_email or ""

    # Fetch teacher & school info
    teacher_name = ""
    school_info = {"name": "", "address": "", "logo_url": ""}
    try:
        exam_id = submission.get("exam_id", "")
        ex = supabase.table("exams").select("teacher_id").eq("id", exam_id).single().execute().data
        if ex:
            t = supabase.table("profiles").select("full_name").eq("id", ex["teacher_id"]).single().execute().data
            if t: teacher_name = t.get("full_name", "")
        prof = supabase.table("profiles").select("school_id").eq("id", g.user_id).single().execute().data
        if prof and prof.get("school_id"):
            sch = supabase.table("schools").select("name, address, logo_url").eq("id", prof["school_id"]).single().execute().data
            if sch: school_info = sch
    except:
        pass

    exam = submission.get("exam") or {}
    fb = submission.get("teacher_feedback") or {}
    fb_overlay = fb.get("overlay_pages", {})
    fb_scores = fb.get("scores", {})
    fb_comments = fb.get("comments", {})
    answer_key = exam.get("answer_key", {})
    question_types = exam.get("question_types", {})
    question_weights = exam.get("question_weights", {})
    total_q = exam.get("total_questions", 0)
    pdf_page_urls = exam.get("pdf_page_urls") or []
    answers = submission.get("answers") or {}
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            answers = {}

    def data_url_to_pil(data_url):
        try:
            if not data_url or "," not in data_url:
                return None
            _, b64 = data_url.split(",", 1)
            return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")
        except Exception:
            return None

    def local_path_to_pil(path):
        try:
            if not path:
                return None
            if path.startswith("/static/"):
                full = os.path.join(current_app.static_folder, path.replace("/static/", "", 1))
            else:
                full = path
            if not os.path.exists(full):
                return None
            return Image.open(full).convert("RGBA")
        except Exception:
            return None

    def remove_black_pixels(img):
        if img.mode != "RGBA":
            img = img.convert("RGBA")
        data = img.load()
        w, h = img.size
        for y in range(h):
            for x in range(w):
                r, g, b, a = data[x, y]
                if r < 20 and g < 20 and b < 20:
                    data[x, y] = (r, g, b, 0)
                elif r < 60 and g < 60 and b < 60:
                    alpha = int((r + g + b) / 3 * 255 / 60)
                    data[x, y] = (r, g, b, min(a, alpha))
        return img

    def draw_text_boxes(img, text_boxes, border_color, bg_color):
        if not text_boxes:
            return img
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        w, h = img.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        for box in text_boxes:
            text = box.get("text", "").strip()
            if not text:
                continue
            x_pct = box.get("x_pct", 0)
            y_pct = box.get("y_pct", 0)
            bx = int(x_pct * w)
            by = int(y_pct * h)
            try:
                bbox = draw.textbbox((bx + 4, by + 4), text, font=font)
                tw = bbox[2] - bbox[0] + 10
                th = bbox[3] - bbox[1] + 8
            except Exception:
                tw, th = max(80, len(text) * 8), 22
            draw.rectangle([bx, by, bx + tw, by + th], fill=bg_color, outline=border_color, width=2)
            draw.text((bx + 5, by + 4), text, fill=(30, 41, 59, 255), font=font)
        return Image.alpha_composite(img, overlay)

    def pil_to_data_url(img, fmt="PNG"):
        buf2 = io.BytesIO()
        rgb = Image.new("RGB", img.size, (255, 255, 255))
        rgb.paste(img, mask=img.split()[3] if img.mode == "RGBA" else None)
        rgb.save(buf2, format=fmt, quality=85)
        b64 = base64.b64encode(buf2.getvalue()).decode("ascii")
        return f"data:image/{fmt.lower()};base64,{b64}"

    merged_pages = {}
    for i in range(total_q):
        qtype = (question_types or {}).get(str(i), "mcq")
        student_ans = answers.get(str(i), "")
        student_ans_data = student_ans if isinstance(student_ans, dict) else {}
        teacher_ov = fb_overlay.get(str(i), {})

        s_pages = student_ans_data.get("pages", {}) if (student_ans_data and student_ans_data.get("pages")) else {}
        page_imgs = {}

        for p_idx_str, p_data in s_pages.items():
            p_idx = int(p_idx_str)
            # The key *is* the page index: the exam page writes `canvasData[i][p]`
            # with `p = this.page - 1`. This used to subtract one whenever the map
            # happened to lack a '0' key, which moved any drawing whose first page
            # was not page 1 onto the page before it — so a student who drew on
            # page 3 got the overlay composed onto page 2 in their own report. The
            # guess is gone because it was measurably wrong: across every stored
            # submission no key was at or beyond the exam's page count, which a
            # page number would have to reach for a drawing on the last page.
            pdf_idx = p_idx
            pdf_url = pdf_page_urls[pdf_idx] if (0 <= pdf_idx < len(pdf_page_urls)) else ""

            bg = local_path_to_pil(pdf_url)
            if bg is None and p_data.get("canvas"):
                bg = data_url_to_pil(p_data.get("canvas", ""))
            if bg is None:
                continue

            canvas_raw = p_data.get("canvas", "")
            is_png = canvas_raw.startswith("data:image/png")
            has_canvas = canvas_raw and len(canvas_raw) > (800 if is_png else 3000)
            student_tbs = p_data.get("textBoxes") or []

            if has_canvas and pdf_url:
                overlay = data_url_to_pil(canvas_raw)
                if overlay:
                    is_jpeg = canvas_raw.startswith("data:image/jpeg") or canvas_raw.startswith("data:image/jpg")
                    if is_jpeg:
                        overlay = remove_black_pixels(overlay)
                    overlay = overlay.resize(bg.size, Image.LANCZOS)
                    bg = Image.alpha_composite(bg, overlay)

            if student_tbs:
                bg = draw_text_boxes(bg, student_tbs, (249, 115, 22, 255), (255, 255, 255, 235))

            page_imgs[pdf_idx] = bg

        for ov_p_str, ov_data in teacher_ov.items():
            ov_p_idx = int(ov_p_str)
            if ov_p_idx in page_imgs:
                bg = page_imgs[ov_p_idx]
            else:
                pdf_url = pdf_page_urls[ov_p_idx] if (0 <= ov_p_idx < len(pdf_page_urls)) else ""
                bg = local_path_to_pil(pdf_url)
                if bg is None:
                    continue

            ov_canvas = ov_data.get("canvas", "")
            is_ov_png = ov_canvas.startswith("data:image/png")
            has_ov_canvas = ov_canvas and len(ov_canvas) > (800 if is_ov_png else 1000)
            ov_tbs = ov_data.get("textBoxes") or []

            if has_ov_canvas:
                ov = data_url_to_pil(ov_canvas)
                if ov:
                    is_jpeg = ov_canvas.startswith("data:image/jpeg") or ov_canvas.startswith("data:image/jpg")
                    if is_jpeg:
                        ov = remove_black_pixels(ov)
                    ov = ov.resize(bg.size, Image.LANCZOS)
                    bg = Image.alpha_composite(bg, ov)

            if ov_tbs:
                bg = draw_text_boxes(bg, ov_tbs, (5, 150, 105, 255), (236, 253, 245, 235))

            page_imgs[ov_p_idx] = bg

        sorted_imgs = [page_imgs[k] for k in sorted(page_imgs.keys())]
        if sorted_imgs:
            merged_pages[f"{i}"] = [pil_to_data_url(img) for img in sorted_imgs]

    html_string = render_template(
        "student/result_detail_pdf.html",
        submission=submission,
        student_name=student_name,
        teacher_name=teacher_name,
        school_info=school_info,
        merged_pages=merged_pages,
    )
    buf = io.BytesIO()
    pisa_status = pisa.CreatePDF(html_string, dest=buf)
    if pisa_status.err:
        current_app.logger.error("PDF generation error: %s", pisa_status.err)
    buf.seek(0)
    safe_title = re.sub(r'[^\w\s-]', '', exam.get('title', 'ujian')).replace(' ', '_')
    safe_name = re.sub(r'[^\w\s-]', '', student_name).replace(' ', '_')
    filename = f"hasil_{safe_title}_{safe_name}.pdf"
    resp = make_response(buf.read())
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return resp


@student_bp.route("/submissions/<submission_id>/retract", methods=["POST"])
@login_required
@open_year_required("submission_id")
def retract_submission(submission_id):
    supabase = get_supabase()
    # Scoped to the caller, so another student's submission simply does not match.
    # ``maybe_single()`` rather than ``single()``: single() RAISES when nothing
    # matches, which made the 404 below unreachable and answered 500 instead.
    try:
        sub = row_or_none(
            supabase.table("submissions").select("answers,status")
            .eq("id", submission_id).eq("student_id", g.user_id)
            .maybe_single().execute()
        )
    except Exception:
        sub = None
    if not sub:
        if request.is_json:
            return jsonify({"error": "Not found"}), 404
        return redirect("/student/results")
    # A retraction voids the attempt and lets the exam be retaken, so it may only
    # be requested while the attempt is still open — never after the result has
    # been marked or released, which would let a student undo a finished score.
    if sub.get("status") not in ("draft", "submitted"):
        if request.is_json:
            return jsonify({"error": "Hasil sudah dinilai atau dirilis, tidak bisa ditarik."}), 409
        flash("Hasil sudah dinilai atau dirilis, sehingga tidak bisa ditarik. "
              "Silakan ajukan banding penalti bila perlu.", "error")
        return redirect("/student/results")
    answers = sub.get("answers")
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            answers = {}
    if not isinstance(answers, dict):
        answers = {}
    answers["_retract_request"] = {"status": "pending", "requested_at": datetime.now(timezone.utc).isoformat()}
    supabase.table("submissions").update({"answers": json.dumps(answers)}).eq("id", submission_id).execute()
    log_activity("retract_request", "submission", submission_id, user_id=g.user_id)
    if request.is_json:
        return jsonify({"success": True})
    return redirect("/student/results")


@student_bp.route("/submissions/<submission_id>/toggle-visibility", methods=["POST"])
@login_required
@open_year_required("submission_id")
def toggle_submission_visibility(submission_id):
    return jsonify({"error": "Fitur belum tersedia (migrasi DB belum dijalankan)"}), 501


@student_bp.route("/submissions/<submission_id>/delete", methods=["POST"])
@login_required
@open_year_required("submission_id")
def delete_submission(submission_id):
    if g.get("user_role") == "murid":
        return jsonify({"error": "Siswa tidak bisa menghapus submission"}), 403
    supabase = get_supabase()
    sub = supabase.table("submissions").select("id, status, student_id").eq("id", submission_id).single().execute().data
    if not sub:
        return jsonify({"error": "Not found"}), 404
    if g.get("user_role") not in ("super_admin", "admin_sekolah") and sub.get("student_id") != g.user_id:
        return jsonify({"error": "Unauthorized"}), 403
    if sub.get("status") not in ("submitted", "draft"):
        return jsonify({"error": "Cannot delete this submission"}), 403
    supabase.table("submissions").delete().eq("id", submission_id).execute()
    return jsonify({"success": True})


@student_bp.route("/comms")
@login_required
def student_comms():
    return render_template("shared/comms.html")


@student_bp.route("/settings", methods=["GET"])
@login_required
def student_settings():
    """Student settings page (password, data export, deletion request, PDP settings)."""
    supabase = get_supabase()
    profile = {}
    try:
        # Fetch PDP consent status
        profile_data = supabase.table("profiles").select(
            "id, full_name, phone, role, pdp_agreed"
        ).eq("id", g.user_id).single().execute().data
        if profile_data:
            profile = profile_data
    except Exception as e:
        current_app.logger.error(f"Error fetching student profile for settings: {e}")
        profile = {}

    return render_template("student/settings.html", profile=profile)


@student_bp.route("/settings/pdp-update", methods=["POST"])
@login_required
def student_update_pdp_settings():
    if g.get("user_role") != "murid":
        return jsonify({"error": "Forbidden"}), 403

    supabase = get_supabase()
    data = request.get_json() or {}
    pdp_agreed = data.get("pdp_agreed", False)

    try:
        supabase.table("profiles").update({"pdp_agreed": pdp_agreed}).eq("id", g.user_id).execute()
        log_activity("update", "pdp_settings", g.user_id, new_data={"pdp_agreed": pdp_agreed}, user_id=g.user_id)
        return jsonify({"status": "success", "message": "Persetujuan PDP berhasil diperbarui."}), 200
    except Exception as e:
        current_app.logger.error(f"Error updating student PDP settings: {e}")
        return jsonify({"status": "error", "message": f"Gagal memperbarui pengaturan PDP: {str(e)}"}), 500

