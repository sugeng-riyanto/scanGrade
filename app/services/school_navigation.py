"""Presentation settings for the active school and authenticated role."""
from flask import current_app, g

from app.utils.req_cache import ttl, invalidate

FEATURES = {
    "scan_omr": ("Scan OMR", "/teacher/scan", "fa-camera", ("guru",)),
    "ai_grading": ("AI Grading", "/teacher/ai-settings", "fa-robot", ("guru",)),
    "answer_sheets": ("Answer Sheets", "/tools/generate-answer-sheet", "fa-print", ("admin_sekolah", "guru")),
    # Keep the stored visibility key for existing school settings.
    "scanmeet_plans": ("ScanMeet", "/scanmeet", "fa-video", ("admin_sekolah", "guru", "murid")),
    "subjects": ("Subjects", "/admin-sekolah/subjects", "fa-book", ("admin_sekolah", "murid")),
}
ROLES = {"admin_sekolah": "Admin sekolah", "guru": "Guru", "murid": "Murid"}


def policy(supabase, school_id):
    rows = (supabase.table("school_navigation_visibility").select("settings")
            .eq("school_id", school_id).execute().data) or []
    return (rows[0].get("settings") or {}) if rows else {}


def invalidate_school(school_id):
    invalidate(f"school-navigation:{school_id}")


def visible(settings, role, class_id, feature, surface):
    if role not in FEATURES[feature][3]:
        return False
    if feature == "subjects" and role == "murid":
        if not class_id:
            return False
        selected = settings.get("subject_classes")
        if selected is not None and str(class_id) not in selected:
            return False
    return settings.get(role, {}).get(feature, {}).get(surface, True)


def for_request(feature, surface):
    role = g.get("user_role")
    school_id = g.get("user_school_id")
    if role not in ROLES:
        return True
    if "_school_navigation" not in g:
        from app.utils.supabase_client import get_supabase
        settings = {}
        if school_id:
            try:
                settings = ttl(f"school-navigation:{school_id}", 15,
                               lambda: policy(get_supabase(), school_id))
            except Exception:
                # Deploys during the migration window retain default visibility.
                current_app.logger.debug("School navigation unavailable", exc_info=True)
        g._school_navigation = settings
    settings = g._school_navigation
    if (feature == "subjects" and role == "murid" and school_id
            and "subject_classes" in settings and "navigation_class_id" not in g):
        from app.routes.student import _class_for_running_year
        from app.services.teacher_assignments import active_school_year
        from app.utils.supabase_client import get_supabase

        profile_class = g.get("user_class_id")

        def active_class():
            supabase = get_supabase()
            year = active_school_year(supabase, school_id) or {}
            return {"id": _class_for_running_year(supabase, profile_class, year.get("id"))}

        key = f"school-navigation-class:{school_id}:{g.user_id}:{profile_class}"
        g.navigation_class_id = ttl(key, 15, active_class)["id"]
    class_id = g.get("navigation_class_id", g.get("user_class_id"))
    return visible(settings, role, class_id, feature, surface)
