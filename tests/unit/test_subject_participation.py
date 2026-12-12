"""School-level participation does not change a track or an existing exam."""
import inspect

from flask import g
import pytest

from app.routes import admin_sekolah, teacher
from tests.unit.test_exam_targets import _Sb


@pytest.fixture
def admin_roster(app, monkeypatch):
    states = set()
    db = _Sb({
        "classes": [
            {"id": "c1", "school_id": "a"},
            {"id": "c2", "school_id": "other"},
        ],
        "class_subjects": [
            {"school_id": "a", "subject_id": "closed-subject", "class_id": "c1",
             "is_active": False},
        ],
    })
    monkeypatch.setattr(admin_sekolah, "get_supabase", lambda: db)
    monkeypatch.setattr(admin_sekolah.ta_service, "active_school_year", lambda *_: {"id": "yr"})
    monkeypatch.setattr(admin_sekolah.sl_service, "roster_with_levels", lambda *_, **__: [
        {"student_id": "p1", "full_name": "Pupil A", "level": "advanced"},
        {"student_id": "p2", "full_name": "Pupil B", "level": "basic"},
    ])
    monkeypatch.setattr(admin_sekolah.academic_year, "write_refusal", lambda *_: None)
    participation = admin_sekolah.subject_participation

    def read(db, school, year, subject, classes):
        return {(c, p) for s, y, m, c, p in states if (s, y, m) == (school, year, subject) and c in classes}

    def write(db, school, year, subject, cls, pupil, included, by):
        key = (school, year, subject, cls, pupil)
        assert by == "admin1"
        if included:
            states.discard(key)
        else:
            states.add(key)
        return included

    monkeypatch.setattr(participation, "excluded_pairs", read)
    monkeypatch.setattr(participation, "set_participation", write)

    def run(method, payload=None, *, school="a", subject="ag1", cls="c1"):
        with app.test_request_context(method=method, json=payload):
            g.user_school_id, g.user_id = school, "admin1"
            return app.make_response(inspect.unwrap(admin_sekolah.admin_subject_class_roster)(subject, cls))

    return run, states


def test_admin_can_uncheck_and_recheck_without_changing_tracks(admin_roster):
    run, excluded = admin_roster
    assert run("POST", {"student_id": "p1", "included": False}).json["included"] is False
    rows = run("GET").json["students"]
    assert [(p["included"], p["level"]) for p in rows] == [(False, "advanced"), (True, "basic")]
    assert run("GET", subject="ag2").json["students"][0]["included"] is True
    assert run("GET", school="other").status_code == 403
    assert run("POST", {"student_id": "p1", "included": True}).json["included"] is True
    assert run("GET").json["students"][0]["included"] is True
    assert not excluded


def test_wrong_class_and_non_boolean_changes_are_rejected(admin_roster):
    run, excluded = admin_roster
    assert run("POST", {"student_id": "other", "included": False}).status_code == 403
    assert run("POST", {"student_id": "p1", "included": False}, cls="else").status_code == 403
    assert run("POST", {"student_id": "p1", "included": "false"}).status_code == 400
    assert not excluded


def test_exam_roster_save_failure_is_not_an_acknowledgement(app, monkeypatch):
    def fail(*_, **__):
        raise OSError("not saved")

    monkeypatch.setattr(teacher.exam_targets, "sync_from_form", fail)
    with app.test_request_context():
        g.user_id, g.user_school_id = "teacher", "a"
        result = teacher._sync_exam_targets(object(), "e", ["c1"],
                                            {"target_present": "1", "target_loaded": "1"})
    assert result["error"] and not result.get("written")


def test_exam_roster_is_available_to_owner_and_same_school_admin(app, monkeypatch):
    from types import SimpleNamespace
    from app.utils import auth
    from tests.unit.test_exam_targets import _Q, _Sb

    class Query(_Q):
        singular = False

        def maybe_single(self):
            self.singular = True
            return self

        def execute(self):
            rows = super().execute().data
            return SimpleNamespace(data=(rows[0] if rows else None) if self.singular else rows)

    class DB(_Sb):
        def table(self, name):
            return Query(self, name)

    db = DB({
        "exams": [{"id": "e", "teacher_id": "owner", "school_id": "a",
                   "school_year_id": "yr", "target_mode": "students"}],
        "classes": [{"id": "c1", "school_id": "a", "name": "8A"}],
        "profiles": [{"id": "p1", "class_id": "c1", "school_id": "a", "role": "murid", "full_name": "Pupil A"},
                     {"id": "p2", "class_id": "c1", "school_id": "a", "role": "murid", "full_name": "Pupil B"}],
        "exam_target_student": [{"exam_id": "e", "student_id": "p1", "status": "included"}],
    })
    monkeypatch.setattr(teacher, "get_supabase", lambda: db)
    monkeypatch.setattr(teacher.ta_service, "active_school_year", lambda *_: {"id": "yr", "name": "2026"})
    monkeypatch.setattr(teacher.assignments_service, "unassigned_class_ids", lambda *_, **__: [])
    monkeypatch.setattr(admin_sekolah.subject_participation, "excluded_pairs",
                        lambda *_: {("c1", "p1")})
    ctx = SimpleNamespace(uid="owner", role="guru", school="a")
    monkeypatch.setattr(auth, "_session_for", lambda _: {
        "user_id": ctx.uid, "role": ctx.role, "school_id": ctx.school,
        "email": "qa@example.test", "name": "QA", "status": "active",
    })
    client = app.test_client()
    client.set_cookie("access_token", "test-token")

    def run(exam=""):
        return client.get("/teacher/api/exam-roster?class_id=c1&subject_id=s" + exam,
                          headers={"Accept": "application/json"})

    def state(result):
        assert result.status_code == 200
        return {p["student_id"]: p["included"] for p in result.json["classes"][0]["students"]}

    assert state(run()) == {"p1": False, "p2": True}  # New exam uses subject defaults.
    assert state(run("&exam_id=e")) == {"p1": True, "p2": False}  # Existing exam is unchanged.
    ctx.uid, ctx.role = "nobody", "guru"
    assert run("&exam_id=e").status_code == 403
    ctx.uid, ctx.role = "admin", "admin_sekolah"
    assert state(run("&exam_id=e")) == {"p1": True, "p2": False}
    ctx.school = "b"
    assert run("&exam_id=e").status_code == 403


def test_subject_participation_never_updates_a_closed_year(admin_roster, monkeypatch):
    run, excluded = admin_roster
    monkeypatch.setattr(admin_sekolah.academic_year, "write_refusal", lambda *_: "closed")
    assert run("POST", {"student_id": "p1", "included": False}).status_code == 409
    assert not excluded


def test_default_offering_does_not_need_a_mapping_row(admin_roster):
    run, excluded = admin_roster
    assert run("GET").status_code == 200
    result = run("POST", {"student_id": "p1", "included": False})
    assert result.status_code == 200 and result.json["included"] is False
    assert excluded == {("a", "yr", "ag1", "c1", "p1")}


def test_closed_or_other_school_class_cannot_change_subject_participation(admin_roster):
    run, excluded = admin_roster
    assert run("GET", subject="closed-subject").status_code == 403
    assert run("POST", {"student_id": "p1", "included": False}, subject="closed-subject").status_code == 403
    assert run("POST", {"student_id": "p1", "included": False}, cls="c2").status_code == 403
    assert not excluded


def test_offering_read_failure_is_not_treated_as_default_permission(admin_roster, monkeypatch):
    run, excluded = admin_roster
    db = admin_sekolah.get_supabase()
    table = db.table

    def unavailable(name):
        if name == "class_subjects":
            raise OSError("mapping unavailable")
        return table(name)

    monkeypatch.setattr(db, "table", unavailable)
    assert run("POST", {"student_id": "p1", "included": False}).status_code == 503
    assert not excluded


def test_participation_checkbox_disables_only_while_save_is_pending():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    markup = (root / "app/templates/admin_sekolah/subjects.html").read_text(encoding="utf-8")
    # The shipped Alpine evaluates the absent key into an empty attribute
    # value. For a boolean HTML attribute, merely being present disables it.
    assert (":disabled=\"participationPending[cid + ':' + st.student_id] === true\"") in markup


def test_published_classes_are_held_for_explicit_participant_save():
    from werkzeug.datastructures import MultiDict

    form = MultiDict({"class_ids": "c2", "target_present": "1"})
    data = {"class_ids": ["c2"]}
    assert not teacher._preserve_published_classes(["c1"], data, form, autosave=True)
    assert data["class_ids"] == ["c1"]
    assert not teacher._preserve_published_classes(
        ["c1"], {"class_ids": []}, MultiDict(), autosave=False)
    data = {"class_ids": ["c2"]}
    assert teacher._preserve_published_classes(["c1"], data, form, autosave=False)
    assert data["class_ids"] == ["c2"]


def test_new_published_class_waits_for_a_loaded_and_acknowledged_selection(monkeypatch):
    from werkzeug.datastructures import MultiDict

    seen = []

    def participant_save(db, exam_id, classes, form, *, year_id):
        seen.append((exam_id, classes, form.get("action"), form.getlist("target_students"), year_id))
        return {"error": "Roster changed"}

    monkeypatch.setattr(teacher, "_sync_exam_targets", participant_save)
    form = MultiDict([("target_present", "1"), ("action", "save_active"),
                      ("target_students", "p1"), ("target_students", "p2")])
    assert teacher._sync_before_class_change(None, "e", ["c2"], form, year_id="yr")["error"]
    assert not seen
    form["target_loaded"] = "1"
    form["target_roster_students"] = "p1,p2,p3"
    assert teacher._sync_before_class_change(None, "e", ["c2"], form, year_id="yr") == {
        "error": "Roster changed",
    }
    assert seen == [("e", ["c2"], "publish", ["p1", "p2"], "yr")]
    assert form["action"] == "save_active"
    monkeypatch.setattr(teacher, "_sync_exam_targets", lambda *_, **__: {"skipped": True})
    assert teacher._sync_before_class_change(None, "e", ["c2"], form, year_id="yr")["error"]


def test_published_class_scope_is_written_after_participant_confirmation():
    import inspect

    source = inspect.getsource(teacher.exam_detail)
    assert source.index("_preserve_published_classes(") < source.index("_sync_before_class_change(")
    sync = source.index("_sync_before_class_change(")
    update = source.index('supabase.table("exams").update(data, returning="minimal")', sync)
    assert sync < source.index("return _target_save_refused(exam_id, targets[\"error\"])", sync) < update
