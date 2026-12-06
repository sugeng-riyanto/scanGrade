"""Integrity rules for what a student may see and do around an exam.

These live in one place on purpose. The same two questions — "may this student
sit this exam?" and "has this result been released?" — are asked by the student
page routes, the auto-save/sync APIs, and the PDF export. When each caller
answered them for itself the answers drifted:

* ``/student/exams`` required the exam to be published, but opening an exam only
  checked ``status == 'active'``, so an unpublished exam's URL still worked.
* every check swallowed its own exception, so a failed lookup was indistinguish-
  able from a passed one — a check that fails open is worse than no check,
  because it looks like one.
* ``/results/<id>`` rendered the answer key with no release check at all, and a
  draft submission exists from the moment an exam is opened, so the key was
  readable mid-exam.
"""
import json
import logging

from app.utils.helpers import row_or_none

logger = logging.getLogger(__name__)


def result_released(submission) -> bool:
    """Has the teacher released this result to the student?

    A draft submission is created the moment an exam is opened, so "the student
    can load a result page" must never be the same question as "this result has
    been marked and returned". Until release the answer key and per-question
    correctness stay on the server.
    """
    return bool(submission.get("is_published")) or submission.get("status") == "published"


#: The roles that may hold a paper of their own. A head of school and their
#: deputy teach a subject sometimes, so they are owners of the papers they build —
#: and of **nothing else**. Being named here is what grants a principal a paper
#: without granting them a colleague's, which is the boundary the school chose.
OWN_PAPER_ROLES = ("guru", "principal", "vice_principal")


#: Which question a guard is asking, and the two are not interchangeable. A route that
#: *changes* a paper needs the paper's own school to be the school the session is acting
#: in; a route that only *reports* on it is answered for the paper's author wherever that
#: author is, because reading what you wrote is not touching a school's data. Named
#: rather than defaulted per call site, so a new route has to say which one it is.
ACCESS_MANAGE = "manage"
ACCESS_READ = "read"


def can_manage_exam(user_id, user_role, user_school_id, exam) -> bool:
    """May this staff member act on this exam at all?

    The exam's owner, or the admin of the exam's school. This is the rule the
    grading-queue API already applied by hand and the one the teacher UI assumes:
    ``/teacher/exams`` only ever offers a teacher their own exams, so no
    legitimate flow crosses it.

    It exists because ``require_school_access`` answers a different question —
    "is this row from your school?" — and several teacher routes used it (or
    nothing) where the question was really "is this yours, or are you the admin
    here?". Same-school teachers could therefore unpublish, recalculate, export
    and overwrite each other's marks, and a missing guard allowed it across
    schools entirely.

    A head of school or their deputy is an owner only, never "the admin of the
    school" here: the school may assign them a subject to teach, and teaching is
    their own papers. Their oversight of the rest is a *read* (`can_read_exam`),
    so an assigned official cannot unpublish or overwrite a colleague's marks —
    which is exactly the line between teaching and supervising.

    Fails closed: an unknown role, or an admin with no school on file, is refused.
    """
    if not exam:
        return False
    if user_role == "super_admin":
        return True
    if user_role == "admin_sekolah":
        return bool(user_school_id) and str(exam.get("school_id") or "") == str(user_school_id)
    if user_role in OWN_PAPER_ROLES:
        # Owner, and the *user* must have a school on file: the owner branch used
        # to test the teacher id alone, which an id from a school-less session
        # could match on the empty string. The paper's own school is checked only
        # when it has one — `exams.school_id` is nullable since 007 (it is set to
        # NULL when a school is deleted), and a legacy paper with no school is
        # still its owner's to manage, not a stranger's and not nobody's either.
        if not (bool(user_id) and bool(user_school_id)):
            return False
        if not owns_paper(user_id, exam):
            return False
        exam_school = exam.get("school_id")
        return (not exam_school) or str(exam_school) == str(user_school_id)
    return False


def owns_paper(user_id, exam) -> bool:
    """Is this caller the paper's author?

    The one fact about a paper a session cannot move: ``teacher_id`` is the paper's own
    record of who wrote it. Two questions lean on it — whether a write belongs to this
    school, and whether a refusal is one that has a way forward.
    """
    return bool(user_id) and str((exam or {}).get("teacher_id") or "") == str(user_id)


#: The answers `managed_exam` can give. Named rather than bare strings so a caller
#: cannot quietly treat one as the other ("could not verify" is not "denied").
EXAM_OK = "ok"
EXAM_MISSING = "missing"
EXAM_DENIED = "denied"
#: The caller owns the paper and the session is standing in another of their schools. Its
#: own answer, because it has a way forward — the refusal names both schools — and
#: because collapsing it into `EXAM_DENIED` is how a teacher is sent to their admin for a
#: paper that is already theirs.
EXAM_DENIED_ELSEWHERE = "denied_elsewhere"
EXAM_UNVERIFIABLE = "unverifiable"


#: The fields the rule itself reads. A caller's ``columns`` is *added to* these, never
#: used instead: ``can_manage_exam`` reads ``teacher_id`` and ``school_id``, and a route
#: that asked for a narrower list handed it a row where both were absent. That is not
#: "no such paper" — it is a permanent refusal for every role but ``super_admin``, with
#: nothing in any log to say why. It was ``/teacher/export/bubble-sheet/<exam_id>``: the
#: printed LJK needs four other columns and nothing about ownership, so the one route for
#: printing an answer sheet denied every teacher who pressed it. This module's own
#: docstring already named the failure — "a route cannot check a column the rule never
#: saw" — and this is the collection that makes it unrepresentable.
RULE_COLUMNS = ("id", "teacher_id", "school_id")


def _select_with_rule_columns(columns) -> str:
    """The caller's columns ∪ the rule's own, as one PostgREST select list.

    ``*`` stays ``*`` (it already carries everything), a duplicate is not repeated, and
    the caller's columns keep their order so a route that reads positionally still can.
    """
    text = "" if columns is None else str(columns).strip()
    if text == "*":
        return "*"
    wanted = [column.strip() for column in text.split(",") if column.strip()]
    for column in RULE_COLUMNS:
        if column not in wanted:
            wanted.append(column)
    return ",".join(wanted)


def managed_exam(supabase, exam_id, user_id, user_role, user_school_id,
                 columns="id,teacher_id,school_id", access=ACCESS_MANAGE):
    """``(exam, EXAM_OK)`` when this caller may act on the exam, else ``(None, why)``.

    The lookup and the decision in one place, so a route cannot check a column the
    rule never saw — or, the failure this replaces, check nothing at all. `columns` is
    what the *route* needs; the fields the rule reads are added to it by
    `_select_with_rule_columns`, because a caller that named only its own columns used
    to hand the rule a row it could not judge (see `RULE_COLUMNS`). The guard still
    pays for the lookup rather than a second query.

    A failed lookup is `EXAM_UNVERIFIABLE`, not a pass: a check that fails open is
    worse than none, because it looks like one. The five answers are distinct so the
    caller can say which happened instead of collapsing "no such paper" and "not
    yours" into one refusal.

    ``access`` is which question is being asked. `ACCESS_MANAGE` is the default, and the
    one a route that *writes* must use; `ACCESS_READ` is for a report or a print, which
    the paper's own author is answered for from any of their schools (see
    `can_read_own_paper`). The row comes back whenever it was read,
    `EXAM_DENIED_ELSEWHERE` included — the refusal that names two schools needs the
    paper's own — and the *verdict* is the answer: every caller refuses on anything but
    `EXAM_OK`.
    """
    try:
        exam = row_or_none(
            supabase.table("exams").select(_select_with_rule_columns(columns))
            .eq("id", exam_id).maybe_single().execute()
        )
    except Exception:
        logger.exception("Access check failed for exam %s", exam_id)
        return None, EXAM_UNVERIFIABLE
    if not exam:
        return None, EXAM_MISSING
    allowed = (can_read_own_paper(user_id, user_role, user_school_id, exam)
               if access == ACCESS_READ
               else can_manage_exam(user_id, user_role, user_school_id, exam))
    if not allowed:
        if owns_paper(user_id, exam) and exam.get("school_id"):
            logger.info("Refused an exam in another school: exam=%s user=%s access=%s",
                        exam_id, user_id, access)
            return exam, EXAM_DENIED_ELSEWHERE
        logger.warning("Denied exam access: exam=%s user=%s role=%s",
                       exam_id, user_id, user_role)
        return None, EXAM_DENIED
    return exam, EXAM_OK


#: The two school officials, whose *oversight* of the school is read-only. Named
#: rather than inferred so a fourth role cannot inherit the school's data by being
#: added to some list elsewhere. They may still own papers they built themselves —
#: that is `can_manage_exam`'s owner branch, not this list.
OFFICIAL_READ_ROLES = ("principal", "vice_principal")


def can_read_exam(user_id, user_role, user_school_id, exam) -> bool:
    """May this caller *read* this exam's report?

    Everything `can_manage_exam` allows, plus the two school officials — who see
    the whole school and change none of it *except the papers they built* (see
    `can_manage_exam`). The split is the point: an oversight role must not become
    able to unpublish, recalculate or overwrite a colleague's paper because a
    shared predicate was widened for the convenience of a report page.

    Read-only is enforced by the blueprint (the official routes are GETs behind
    `school_official_required`), which is why this predicate is safe to hand to
    them and why `analysis_scope` — a reader — asks this one and never the other.

    Fails closed on a row with no `school_id`, and on an official with none on
    file: both would otherwise match each other.
    """
    if can_manage_exam(user_id, user_role, user_school_id, exam):
        return True
    if user_role in OFFICIAL_READ_ROLES:
        return bool(user_school_id) and str((exam or {}).get("school_id") or "") == str(user_school_id)
    return False


def can_read_own_paper(user_id, user_role, user_school_id, exam) -> bool:
    """May this caller read this paper's report from *any* of their schools?

    Everything :func:`can_read_exam` allows, plus the paper's own author wherever the
    session is acting. The gap this closes was measured in production: a teacher with
    memberships in two schools switched to one of them and could no longer print the LJK,
    open the results or read the analysis of a paper **they had written** in the other,
    while ``/teacher/exams`` went on offering all of it — that list is scoped by
    ``teacher_id`` alone. The offer and the rule disagreed, and the teacher whose paper it
    was is the one who saw the disagreement.

    Reading your own paper is not a school's data being touched. Writing it still is, and
    that stays with :func:`can_manage_exam`: the rows that follow the paper — its
    weighting, its pupils, its marks — keep belonging to the school that owns them. A
    paper with no school on file is answered by ``can_manage_exam`` alone; this predicate
    adds a reader, never an authority over a row whose school nobody recorded.
    """
    if can_read_exam(user_id, user_role, user_school_id, exam):
        return True
    if not (bool(user_id) and bool(user_school_id)):
        return False
    return owns_paper(user_id, exam)


def exam_class_ids(exam) -> list[str]:
    """The classes an exam is assigned to, however Supabase handed them over.

    `class_ids` is jsonb, and a value written with `json.dumps` arrives as a JSON
    *string*, so every reader used to carry its own `json.loads` — and the readers
    that forgot one silently saw "no classes" instead of the classes on file.
    """
    raw = (exam or {}).get("class_ids") if isinstance(exam, dict) else exam
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            raw = []
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(c) for c in raw if c]


def class_assignment_allows(exam, student_class_id) -> bool:
    """May a pupil whose class is `student_class_id` see this exam?

    Assignment is a POSITIVE fact: an exam is visible to the classes the teacher
    ticked in the builder, and to nobody else. It used to be read the other way
    round — no classes ticked meant "the whole school" — so one unassigned exam
    sat in the list of every class in the school while the access guard refused it
    one click later, which is the dead end a pupil reported as "Ujian ini tidak
    ditugaskan untuk kelas Anda".

    A pupil with no class on file matches nothing (not a wildcard), which is the
    same answer `exam_sitting_allowed` gives, so the list and the door agree.
    """
    return bool(student_class_id) and str(student_class_id) in exam_class_ids(exam)


def exam_sitting_allowed(supabase, exam, exam_id, student_id):
    """Return ``(allowed, reason)`` — may this student open/sync this exam?

    Requires a pupil profile, a published active exam, and a matching
    school and class. Fails CLOSED: if the profile lookup itself fails, the
    student is refused rather than waved through, because these checks are the
    only thing standing between one school's exam and another's students.

    When the paper carries a per-student target list (`exams.target_mode` is
    'students'), the class rule is only the outer door: the pupil must also be on
    the included list. That check reads the target row itself, every request, so a
    pupil excluded mid-sitting is refused on their *next* call rather than at some
    later sync — the same server-is-the-truth rule the rest of the sitting uses.
    A paper with no target list ('class', every exam written before 048) is
    unchanged.
    """
    if not exam.get("is_published") or exam.get("status") != "active":
        return False, "Ujian ini belum tersedia."

    try:
        prof = row_or_none(
            supabase.table("profiles").select("role, school_id, class_id")
            .eq("id", student_id).maybe_single().execute()
        ) or {}
    except Exception:
        logger.exception("Exam access check failed for exam %s", exam_id)
        return False, "Gagal memverifikasi akses ujian. Silakan coba lagi."

    if prof.get("role") != "murid":
        return False, "Akses ini khusus murid."

    student_school_id = prof.get("school_id")
    student_class_id = prof.get("class_id")

    exam_school_id = exam.get("school_id")
    if exam_school_id and str(student_school_id or "") != str(exam_school_id):
        return False, "Ujian ini tidak tersedia untuk sekolah Anda."

    # One predicate, shared with the lists that offer the exam: an exam assigned
    # to classes matches the pupil's class, an exam assigned to none matches
    # nobody, and a pupil with no class on file is refused rather than treated as
    # a wildcard. A list that computes this for itself can disagree with this
    # door, and then the pupil is offered a page that refuses them.
    if not class_assignment_allows(exam, student_class_id):
        return False, "Ujian ini tidak ditugaskan untuk kelas Anda."

    # The per-pupil door, only for a paper that has a target list. Imported here
    # rather than at module top so the two modules stay independent (this one is
    # imported by the anti-cheat path, which must not drag the target service in).
    if (exam or {}).get("target_mode") == "students":
        from app.services import exam_targets
        if not exam_targets.student_is_included(supabase, exam_id, student_id):
            return False, "Anda tidak termasuk peserta ujian ini."

    return True, ""
