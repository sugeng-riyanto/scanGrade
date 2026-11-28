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
