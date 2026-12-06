from app.services import exam_graph_policy, student_tool_policy as tools
from app.services.essay_ink import sanitize_essay_ink_answers
from app.services.exam_graph_answers import sanitize_graph_answers


def test_legacy_and_independent_permissions():
    assert tools.effective({"allow_calculator": True}) == {
        "allow_graphing": True, "allow_stem_annotation": True, "allow_original_ink": False,
    }
    exam = {"allow_calculator": False, "allow_graphing": True,
            "allow_stem_annotation": False, "allow_original_ink": True, "graph_fit_linear": True}
    assert tools.effective(exam) == {
        "allow_graphing": True, "allow_stem_annotation": False, "allow_original_ink": True,
    }
    assert exam_graph_policy.effective(exam)["linear"]
    assert not exam_graph_policy.effective(dict(exam, allow_graphing=False, allow_calculator=True))["linear"]


def test_modern_form_clears_only_its_own_settings_and_new_defaults_are_off():
    assert tools.changed_fields({"allow_graphing": "true"}, {"allow_graphing": False}) == {}
    assert tools.changed_fields({tools.FORM_MARKER: "1"}) == dict.fromkeys(tools.FIELDS, False)
    assert tools.changed_fields({tools.FORM_MARKER: "1", "allow_original_ink": "true"}, {}) == {
        "allow_graphing": False, "allow_stem_annotation": False, "allow_original_ink": True,
    }
    assert tools.changed_fields({tools.FORM_MARKER: "1", "allow_graphing": "true",
                                 "allow_stem_annotation": "true"},
                                {"allow_calculator": True}) == {"allow_graphing": True}


def test_disabled_insertions_do_not_drop_text_or_ordinary_canvas():
    marker = "[[SGINK_" + "a" * 32 + "]]"
    answer = {"0": {"text": "简体" + marker, "paragraphs": [{"html": "简体" + marker}],
                    "ink_inserts": {"a" * 32: "ignored"},
                    "pages": {"0": {"canvas": "ordinary", "graph_objects": [], "graph_ink": "ignored"}}}}
    sanitize_graph_answers(answer, {"0": "essay"}, enabled=False)
    sanitize_essay_ink_answers(answer, {"0": "essay"}, enabled=False)
    assert answer == {"0": {"text": "简体", "paragraphs": [{"html": "简体"}],
                            "pages": {"0": {"canvas": "ordinary"}}}}


def test_teacher_autosave_keeps_independent_flags_and_published_settings(app, monkeypatch):
    from flask import g
    from app.routes import teacher
    from tests.unit.test_exam_calendar import _raw, _sb

    sb = _sb()
    monkeypatch.setattr(teacher, "get_supabase", lambda: sb)
    monkeypatch.setattr(teacher, "_invalidate_teacher_dashboard", lambda *a: None)
    monkeypatch.setattr(teacher.exam_management, "has_sittings", lambda *a: False)

    def post(path, view, **extra):
        values = {"action": "autosave", "title": "Alat uji", "subject": "Fisika",
                  "start_at": "2026-09-03T09:00", "end_at": "2026-09-04T09:00",
                  "total_questions": "5", tools.FORM_MARKER: "1", **extra}
        with app.test_request_context(path, method="POST", data=values):
            g.user_id, g.user_role, g.user_school_id, g.tz_offset, g.show = "t-1", "admin_sekolah", "s1", 7, {}
            return app.make_response(view())

    first = post("/teacher/exams/new", _raw(teacher.exam_form),
                 allow_graphing="true", allow_original_ink="true")
    eid = first.get_json()["exam_id"]
    row = sb.rows["exams"][0]
    assert row["allow_calculator"] is False
    assert tools.effective(row) == {"allow_graphing": True, "allow_stem_annotation": False, "allow_original_ink": True}
    second = post("/teacher/exams/new", _raw(teacher.exam_form), draft_id=eid,
                  allow_calculator="true", allow_stem_annotation="true")
    assert second.get_json()["exam_id"] == eid and len(sb.rows["exams"]) == 1
    assert row["allow_calculator"] is True
    assert tools.effective(row) == {"allow_graphing": False, "allow_stem_annotation": True, "allow_original_ink": False}

    row.update(status="published", is_published=True)
    monkeypatch.setattr(teacher, "_guard_exam", lambda *a, **k: (dict(row), None))
    result = post(f"/teacher/exams/{eid}", lambda: _raw(teacher.exam_detail)(eid),
                  allow_graphing="true", allow_original_ink="true")
    assert result.status_code == 200
    assert row["allow_calculator"] is True
    assert tools.effective(row) == {"allow_graphing": False, "allow_stem_annotation": True, "allow_original_ink": False}
