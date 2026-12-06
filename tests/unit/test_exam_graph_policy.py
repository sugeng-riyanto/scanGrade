import pytest
from werkzeug.datastructures import MultiDict

from app.services import exam_graph_policy as policy

EXTENDED_OFF = dict.fromkeys(policy.EXTENDED_MODELS, False)


@pytest.mark.parametrize(("linear", "quadratic"), [(False, False), (True, False), (False, True), (True, True)])
def test_guided_fits_are_independent_under_the_existing_calculator_switch(linear, quadratic):
    exam = {"graph_fit_linear": linear, "graph_fit_quadratic": quadratic}
    assert policy.effective(exam) == {"linear": False, "quadratic": False, **EXTENDED_OFF}
    assert policy.effective({**exam, "allow_calculator": True}) == {"linear": linear, "quadratic": quadratic, **EXTENDED_OFF}


def test_legacy_or_malformed_rows_fail_closed():
    assert policy.effective({"allow_calculator": True, "graph_fit_linear": "false",
                             "graph_fit_quadratic": 1}) == {"linear": False, "quadratic": False, **EXTENDED_OFF}
    assert policy.effective({"allow_calculator": True}) == {"linear": False, "quadratic": False, **EXTENDED_OFF}


def test_opt_in_form_can_clear_one_or_both_and_old_form_does_not_reset():
    previously = {"graph_fit_linear": True, "graph_fit_quadratic": True}
    assert policy.changed_fields(MultiDict(), previously) == {}
    assert policy.changed_fields(MultiDict([("graph_fit_quadratic", "true")]), previously) == {}
    form = MultiDict([("graph_fit_present", "1"), ("graph_fit_linear", "true")])
    assert policy.changed_fields(form, previously) == {"graph_fit_quadratic": False}
    assert policy.changed_fields(form) == {"graph_fit_linear": True}
    clear = MultiDict([("graph_fit_present", "1")])
    assert policy.changed_fields(clear, previously) == {"graph_fit_linear": False, "graph_fit_quadratic": False}
    assert policy.changed_fields(clear) == {}


def test_builder_auto_save_keeps_each_policy_and_refuses_changes_after_first_sitting(app, monkeypatch):
    from flask import g
    from app.routes import teacher
    from tests.unit.test_exam_calendar import _raw, _sb

    sb = _sb()
    monkeypatch.setattr(teacher, "get_supabase", lambda: sb)
    monkeypatch.setattr(teacher, "_invalidate_teacher_dashboard", lambda *a: None)
    monkeypatch.setattr(teacher.exam_management, "has_sittings", lambda *a: False)

    def request(path, view, extra):
        fields = {"action": "autosave", "title": "Fitting fixture", "subject": "Fisika",
                  "start_at": "2026-09-03T09:00", "end_at": "2026-09-04T09:00",
                  "total_questions": "5", "allow_calculator": "true", **extra}
        with app.test_request_context(path, method="POST", data=fields):
            g.user_id, g.user_role, g.user_school_id, g.tz_offset, g.show = "t-1", "admin_sekolah", "s1", 7, {}
            return app.make_response(view())

    base = "/teacher/exams/new"
    first = request(base, _raw(teacher.exam_form), {"graph_fit_present": "1", "graph_fit_linear": "true"})
    exam_id = first.get_json()["exam_id"]
    row = sb.rows["exams"][0]
    assert policy.effective(row) == {"linear": True, "quadratic": False, **EXTENDED_OFF}
    second = request(base, _raw(teacher.exam_form), {
        "draft_id": exam_id, "graph_fit_present": "1", "graph_fit_quadratic": "true",
        "graph_fit_extended_present": "1", "graph_fit_cubic": "true",
    })
    assert second.get_json()["exam_id"] == exam_id
    assert len(sb.rows["exams"]) == 1
    assert policy.effective(row) == {"linear": False, "quadratic": True, **EXTENDED_OFF, "cubic": True}

    # A missing migration or read outage on an existing draft must be a JSON
    # refusal, not an autosave redirect or a second draft insert.
    def unavailable_draft(*args, with_fit=False):
        assert with_fit is True
        raise RuntimeError("synthetic database read failure")

    with monkeypatch.context() as failed_db:
        failed_db.setattr(teacher, "_owned_draft", unavailable_draft)
        failed = request(base, _raw(teacher.exam_form), {
            "draft_id": exam_id, "graph_fit_present": "1", "graph_fit_extended_present": "1",
            "graph_fit_exponential": "true",
        })
        assert failed.status_code == 400
        assert failed.get_json() == {"ok": False, "error": policy.SAVE_FAILED}
        assert len(sb.rows["exams"]) == 1

    monkeypatch.setattr(teacher, "_guard_exam", lambda *a, **k: (dict(row), None))
    monkeypatch.setattr(teacher.exam_management, "has_sittings", lambda *a: True)
    response = request(f"/teacher/exams/{exam_id}", lambda: _raw(teacher.exam_detail)(exam_id), {
        "graph_fit_present": "1", "graph_fit_quadratic": "true", "graph_fit_extended_present": "1",
        "graph_fit_exponential": "true",
    })
    assert response.status_code == 400
    assert policy.LOCKED in str(response.get_json())
    assert policy.effective(row) == {"linear": False, "quadratic": True, **EXTENDED_OFF, "cubic": True}


def test_form_displays_saved_toggles_independently(app):
    import re
    from tests.unit.test_exam_builder_controls import _exam, _render_form

    html = _render_form(app, _exam(allow_calculator=True, graph_fit_quadratic=True))
    def input_markup(name):
        return re.search(r'<input[^>]+name="' + name + r'"[^>]*>', html).group(0)
    assert "checked" not in input_markup("graph_fit_linear")
    assert "checked" in input_markup("graph_fit_quadratic")
    assert 'value="1"' in input_markup("graph_fit_present")
    for model in policy.EXTENDED_MODELS:
        assert "checked" not in input_markup(policy.FIELDS[model])
    assert 'value="1"' in input_markup("graph_fit_extended_present")


@pytest.mark.parametrize("model", policy.EXTENDED_MODELS)
def test_each_extended_opt_in_independent_and_stale_builder_never_erases_it(model):
    field = policy.FIELDS[model]
    stored = {field: True, "allow_calculator": True}
    assert [key for key, val in policy.effective(stored).items() if val] == [model]
    assert not any(policy.effective({field: True}).values())
    old_form = MultiDict([("graph_fit_present", "1")])
    assert policy.changed_fields(old_form, stored) == {}
    extended_form = MultiDict([("graph_fit_present", "1"), ("graph_fit_extended_present", "1")])
    assert policy.changed_fields(extended_form, stored) == {field: False}
    extended_form.add(field, "true")
    assert policy.changed_fields(extended_form) == {field: True}
