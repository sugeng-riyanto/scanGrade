"""School-level participation does not change a track or an existing exam."""
import inspect

from flask import g
import pytest

from app.routes import admin_sekolah, teacher


@pytest.fixture
def admin_roster(app, monkeypatch):
    states = set()
    db = object()
    monkeypatch.setattr(admin_sekolah, "get_supabase", lambda: db)
    monkeypatch.setattr(admin_sekolah.ta_service, "active_school_year", lambda *_: {"id": "yr"})
    monkeypatch.setattr(admin_sekolah.sl_service, "mapped_class_ids", lambda *_: {"c1"})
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
    assert run("GET", school="other").json["students"][0]["included"] is True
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
