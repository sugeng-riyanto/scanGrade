from flask import g

from app.services import school_navigation


def test_visibility_is_separate_by_role_and_surface():
    settings = {"guru": {"scanmeet_plans": {"sidebar": False, "dashboard": True}}}
    assert not school_navigation.visible(settings, "guru", None, "scanmeet_plans", "sidebar")
    assert school_navigation.visible(settings, "guru", None, "scanmeet_plans", "dashboard")
    assert school_navigation.visible(settings, "murid", "a", "scanmeet_plans", "sidebar")


def test_subjects_respect_role_and_class_selection():
    settings = {"subject_classes": ["class-a"]}
    visible = school_navigation.visible
    assert visible(settings, "murid", "class-a", "subjects", "dashboard")
    assert not visible(settings, "murid", "class-b", "subjects", "dashboard")
    assert not visible(settings, "murid", None, "subjects", "sidebar")
    assert not visible(settings, "murid", "class-a", "scan_omr", "dashboard")
    assert not visible(settings, "guru", "class-a", "subjects", "sidebar")
    assert visible(settings, "admin_sekolah", None, "subjects", "dashboard")
    assert not visible({"subject_classes": []}, "murid", "class-a", "subjects", "sidebar")


def test_active_school_is_the_cache_scope(app_session, monkeypatch):
    settings = {
        "school-a": {"guru": {"ai_grading": {"sidebar": False}}},
        "school-b": {},
    }
    reads = []
    monkeypatch.setattr(school_navigation, "policy", lambda client, school_id: settings[school_id])

    def read(key, seconds, factory):
        reads.append(key)
        return factory()

    monkeypatch.setattr(school_navigation, "ttl", read)
    for school, expected in [("school-a", False), ("school-b", True)]:
        with app_session.test_request_context():
            g.user_role = "guru"
            g.user_school_id = school
            g.user_home_school_id = "school-a"
            assert school_navigation.for_request("ai_grading", "sidebar") is expected
            assert school_navigation.for_request("ai_grading", "dashboard")
    assert reads == ["school-navigation:school-a", "school-navigation:school-b"]


def _render_scanmeet_nav(app, role, area, template, settings=None, **context):
    from flask import render_template

    with app.test_request_context(f"/{area}/dashboard"):
        g.user_role, g.user_id = role, "synthetic-user"
        g.user_school_id, g.user_class_id = "", "synthetic-class"
        g.user_email, g.user_name, g.tz_offset, g.show = "test@example.test", "Test", 7, {}
        g._school_navigation = settings or {}
        return render_template(template, **context)


def test_scanmeet_workspace_in_all_four_dashboards(app):
    from tests.unit.test_duration_rule import _render_dashboard
    from tests.unit.test_mail_ledger import TestTheOperatorSeesIt
    from tests.unit.test_school_switcher import _dashboard_context

    admin = _render_scanmeet_nav(app, "admin_sekolah", "admin-sekolah",
                                 "admin_sekolah/dashboard.html", school={"name": "Test"})
    super_admin = _render_scanmeet_nav(app, "super_admin", "super-admin",
                                      "super_admin/dashboard.html", pending_requests=0,
                                      analytics=TestTheOperatorSeesIt.EMPTY_TRAFFIC, requests=[],
                                      schools=[], recent_logs=[], school_names={},
                                      health={}, cache_sweep={}, worst_page={})
    teacher = _render_scanmeet_nav(app, "guru", "teacher", "teacher/dashboard.html",
                                   **_dashboard_context())
    student = _render_dashboard(app, [])
    for html in (teacher, student, admin, super_admin):
        for surface in ("sidebar", "topbar", "dashboard"):
            assert f'href="/scanmeet" data-scanmeet-entry="{surface}"' in html
        assert 'href="/scanmeet" class="nav-item' not in html  # no old mislabeled plans link


def test_scanmeet_workspace_preserves_separate_school_menu_prefs(app):
    from tests.unit.test_school_switcher import _dashboard_context

    html = _render_scanmeet_nav(app, "guru", "teacher", "teacher/dashboard.html",
                               {"guru": {"scanmeet_plans": {"sidebar": False, "dashboard": True}}},
                               **_dashboard_context())
    assert 'data-scanmeet-entry="sidebar"' not in html
    assert 'data-scanmeet-entry="topbar"' in html
    assert 'data-scanmeet-entry="dashboard"' in html
