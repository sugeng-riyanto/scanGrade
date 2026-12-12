"""Scanned work is graded only for authoritative pupils of the paper's school."""
from inspect import unwrap
from types import SimpleNamespace

import pytest
from flask import g

from app.routes import api

ALICE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
BOB = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
STAFF = "cccccccc-cccc-cccc-cccc-cccccccccccc"


class SchoolDb:
    def __init__(self, *, roster_error=False):
        self.roster_error = roster_error
        self.rows = {
            "exams": [{"id": "paper", "school_id": "a", "teacher_id": "owner",
                       "answer_key": {"1": "A"}, "total_questions": 1}],
            "profiles": [{"id": ALICE, "role": "murid", "school_id": "a"},
                         {"id": BOB, "role": "murid", "school_id": "b"},
                         {"id": STAFF, "role": "guru", "school_id": "a"}],
            "submissions": [],
        }

    def table(self, name):
        return Table(self, name)


class Table:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.filters = []
        self.one = False

    def select(self, _columns):
        return self

    def eq(self, column, value):
        self.filters.append((column, (value,)))
        return self

    def in_(self, column, values):
        self.filters.append((column, values))
        return self

    def maybe_single(self):
        self.one = True
        return self

    single = maybe_single

    def insert(self, record):
        self.db.rows[self.name].append(record)
        return self

    def execute(self):
        if self.name == "profiles" and self.db.roster_error:
            raise RuntimeError("synthetic roster read unavailable")
        rows = [r for r in self.db.rows[self.name]
                if all(r.get(column) in values for column, values in self.filters)]
        return SimpleNamespace(data=(rows or [None])[0] if self.one else rows)


def call(app, monkeypatch, db, *, account, school, view, **payload):
    monkeypatch.setattr(api, "get_supabase", lambda: db)
    with app.test_request_context(method="POST", json={"exam_id": "paper", **payload}):
        g.user_id, g.user_role, g.user_school_id = "owner", account, school
        return app.make_response(unwrap(view)())


@pytest.mark.parametrize("account", ["guru", "admin_sekolah"])
def test_single_sheet_saves_authorized_pupil_only(app, monkeypatch, account):
    db = SchoolDb()
    for pupil, expect in [(BOB, 403), (STAFF, 403), ("missing", 403), (ALICE.upper(), 200)]:
        response = call(app, monkeypatch, db, account=account, school="a",
                        view=api.scan_save, student_id=pupil, answers={"1": "A"})
        assert response.status_code == expect
    assert [row["student_id"] for row in db.rows["submissions"]] == [ALICE]


@pytest.mark.parametrize("account", ["guru", "admin_sekolah", "super_admin"])
def test_bulk_keeps_valid_rows_and_refuses_out_of_scope_pupils(app, monkeypatch, account):
    db = SchoolDb()
    result = call(app, monkeypatch, db, account=account, school="a",
                  view=api.scan_bulk_save, submissions=[
                      {"student_id": pupil, "answers": {"1": "A"}}
                      for pupil in (ALICE, BOB, STAFF, "missing", ["bad-type"])])
    assert result.status_code == 200
    assert result.json["saved"] == 1 and result.json["failed"] == 4
    assert [row["student_id"] for row in db.rows["submissions"]] == [ALICE]


@pytest.mark.parametrize("view,payload", [
    (api.scan_save, {"student_id": ALICE, "answers": {"1": "A"}}),
    (api.scan_bulk_save, {"submissions": [{"student_id": ALICE, "answers": {"1": "A"}}]}),
])
def test_roster_unavailable_keeps_existing_data_untouched(app, monkeypatch, view, payload):
    db = SchoolDb(roster_error=True)
    result = call(app, monkeypatch, db, account="guru", school="a", view=view, **payload)
    assert result.status_code == 503
    assert db.rows["submissions"] == []


def test_scan_page_renders_only_own_school_pupils_without_phone(app, monkeypatch):
    from app.routes import teacher

    db = SchoolDb()
    db.rows["profiles"][0].update(full_name="Eligible Synthetic Pupil", phone="081234599901")
    db.rows["profiles"][1]["full_name"] = "Other School Synthetic Pupil"
    monkeypatch.setattr(teacher, "get_supabase", lambda: db)
    with app.test_request_context("/teacher/scan"):
        g.user_id, g.user_role, g.user_school_id = "owner", "guru", "a"
        g.user_name, g.tz_offset = "Teacher Fixture", 7
        html = unwrap(teacher.scan_page)()
    assert ALICE in html and "Eligible Synthetic Pupil" in html
    assert BOB not in html and "Other School Synthetic Pupil" not in html
    assert STAFF not in html and "081234599901" not in html


def test_scan_page_without_school_does_not_show_any_pupil(app, monkeypatch):
    from app.routes import teacher

    db = SchoolDb(roster_error=True)
    monkeypatch.setattr(teacher, "get_supabase", lambda: db)
    with app.test_request_context("/teacher/scan"):
        g.user_id, g.user_role, g.user_school_id = "owner", "guru", None
        g.user_name, g.tz_offset = "Teacher Fixture", 7
        html = unwrap(teacher.scan_page)()
    assert all(identifier not in html for identifier in (ALICE, BOB, STAFF))


def test_scan_choices_follow_the_school_switch_without_changing_ownership(app, monkeypatch):
    from app.routes import teacher

    db = SchoolDb()
    db.rows["exams"][0]["title"] = "Exam Synthetic A"
    db.rows["exams"].extend([
        {"id": "paper-b", "title": "Exam Synthetic B", "school_id": "b", "teacher_id": "owner"},
        {"id": "paper-other", "title": "Exam Another Owner", "school_id": "b", "teacher_id": "other"},
        {"id": "paper-legacy", "title": "Exam Unscoped Legacy", "school_id": None, "teacher_id": "owner"},
    ])
    monkeypatch.setattr(teacher, "get_supabase", lambda: db)
    for current, allowed, excluded in (("a", "Exam Synthetic A", "Exam Synthetic B"),
                                       ("b", "Exam Synthetic B", "Exam Synthetic A")):
        with app.test_request_context("/teacher/scan"):
            g.user_id, g.user_role, g.user_school_id = "owner", "guru", current
            g.user_name, g.tz_offset = "Teacher Fixture", 7
            html = unwrap(teacher.scan_page)()
        assert allowed in html and excluded not in html
        assert "Exam Unscoped Legacy" in html and "Exam Another Owner" not in html
