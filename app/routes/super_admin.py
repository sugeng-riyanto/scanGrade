from app.utils.csrf import csrf_required
"""Super Admin — full access to all schools, teachers, exams, submissions."""
import json
import os
import re
import secrets
from datetime import datetime, timezone, timedelta
from flask import (Blueprint, render_template, g, request, jsonify, redirect, flash,
                   current_app, send_file, make_response, abort)
from app.utils.auth import (login_required, get_supabase, list_all_auth_users,
                            role_required)
from app.utils.helpers import read_with_retry, row_or_none
from app.utils.csrf import csrf_required
from app.services.audit_service import log_activity, fetch_audit_logs
# Aliased on purpose: the view below is itself named `trial_settings`, and a bare
# module name would be shadowed by the function the moment it is defined — the
# body would then look up a function and fail on the first attribute access.
from app.services import trial_settings as trial_cfg
from app.services.demo_settings import (
    GROUPS as DEMO_GROUPS,
    TUTORIAL_MASTER as DEMO_TUTORIAL_MASTER,
    effective_flags as demo_effective_flags,
    order_from_form,
    order_key,
)
from app.services.deploy_status_service import (
    PERF_DOWNLOADS as DEPLOY_PERF_FILES,
    perf_download as deploy_status_perf_download,
    report as deploy_status_report,
    request_rebaseline as deploy_status_request_rebaseline,
    request_release as deploy_status_request_release,
)
from app.services.deploy_alert_service import (
    send_test as deploy_alert_send_test,
    summary as deploy_alert_summary,
)
# The platform's own traffic reading, and the weekly cache sweep's last run. Both
# are added to this dashboard rather than given pages of their own — see the comment
# in `dashboard()` — and both are read from services that already exist rather than
# beside them (the rollup tables are the only new storage; the error half is Sentry,
# which was already wired, and the round-trip half is the perf gate's own record).
from app.services import cache_maintenance_service as cache_sweep
from app.services import traffic_rollup_service as rollup
from app.services.question_types import objective_result
from app.services.demo_schools import demo_school_npsns
from app.services.school_reset import (
    EXAM_TABLES,
    clear_schools,
    school_ids_for_npsns,
)
from app.services import school_integrity
from app.services import school_admin
from app.services import subscription_plans as plan_cfg
from app.utils.req_cache import invalidate, invalidate_school, ttl
from app.utils import failure, lock_health, auth_health

super_bp = Blueprint("super_admin", __name__, url_prefix="/super-admin")


def _sa_required(f):
    """Super admin only — can access ALL data across all schools.

    Delegates to the app's shared role door rather than hand-rolling one. The
    hand-rolled version redirected **every** refusal to ``/auth/login``, which is a
    dead end for the reader it actually catches: someone who is signed in and simply
    not a super admin is sent to a login page they are already past. Measured on the
    running box, five other roles answered ``302 -> /auth/login`` on all twenty pages
    while every other role's door answers ``->dashboard``.

    ``role_required`` also answers a JSON caller with a 403 body instead of an HTML
    redirect — which matters here because the pages' own buttons do
    ``.then(r => r.json())`` and a redirect makes that throw, so a refused button
    looked like a dead one.
    """
    return role_required("super_admin")(f)


def _safe_count(supabase, table, column="id", **filters):
    """Execute count query with safe error handling."""
    try:
        q = supabase.table(table).select(column, count="exact")
        for k, v in filters.items():
            if v is not None:
                q = q.eq(k, v)
        return q.execute().count or 0
    except Exception:
        return 0


def _safe_select(supabase, table, columns="*", limit=20, order_col="created_at", desc=True, **filters):
    """Execute select query with safe error handling."""
    try:
        q = supabase.table(table).select(columns)
        for k, v in filters.items():
            if v is not None:
                q = q.eq(k, v)
        if desc:
            q = q.order(order_col, desc=True)
        else:
            q = q.order(order_col)
        if limit:
            q = q.limit(limit)
        return q.execute().data or []
    except Exception:
        return []


def sentry_issues_url() -> str | None:
    """The Sentry issues page for the project this box reports to, or None.

    A **link**, because the error half of this dashboard is deliberately not a
    second error tracker: Sentry already receives every unhandled exception and
    every `ScanGradeException` (`app/handlers/error_handlers.py`), with the user,
    the school and the request context attached by `sentry_sdk` — the app never
    needs Sentry's API key to answer "how many", it counts those itself in the
    rollup, and the link is what answers "what".

    Two sources, in this order, because guessing is the failure mode:

    * `SENTRY_ISSUES_URL`, set by whoever armed the box — a self-hosted Sentry or a
      region endpoint this derivation would get wrong;
    * derived from the DSN, which carries the project id as its last path segment
      and the organisation id inside its hostname (`o123.ingest.sentry.io`).

    Nothing is returned when neither is available, and the page then says so rather
    than showing a link that 404s. That is the same rule the rest of this file's
    readings follow: a missing answer is stated, not invented.
    """
    explicit = (current_app.config.get("SENTRY_ISSUES_URL") or "").strip()
    if explicit:
        return explicit
    dsn = (current_app.config.get("SENTRY_DSN") or "").strip()
    match = re.match(r"https?://[^@]+@(o\d+)\.(?:ingest\.)?sentry\.io/(\d+)", dsn)
    if not match:
        return None
    return (f"https://sentry.io/organizations/{match.group(1)}"
            f"/issues/?project={match.group(2)}")


def platform_health() -> dict:
    """On `/health`'s inputs, read in-process.

    Not an HTTP call to the app's own `/health`: that would be a request the box
    makes to itself to learn something it already has, and it would need the port
    and the scheme. The same functions the endpoint uses are called here instead —
    `get_redis_status()` and `served_commit()` — so the two can never disagree about
    what "health" means, because there is one implementation and two readers.

    Every field may be absent. The page shows what is known and says nothing about
    the rest, which is the rule this repository follows everywhere a reading can
    fail (see `process_sampler`, `deploy_status_service`).
    """
    health = {}
    try:
        from app.utils.rate_limiter import get_redis_status
        health["redis"] = get_redis_status()
    except Exception:
        health["redis"] = None
    try:
        from app import served_commit
        health["commit"] = served_commit()
    except Exception:
        health["commit"] = None
    health["workers"] = os.environ.get("GUNICORN_WORKERS", "1")
    try:
        from app import _lru_cache
        health["page_cache"] = len(_lru_cache)
    except Exception:
        health["page_cache"] = None
    return health


@super_bp.route("/dashboard")
@_sa_required
def dashboard():
    supabase = get_supabase()
    # Read here as well as on the email-settings page, because the operator who has to
    # act on a broken mailbox is not necessarily the one who opens its settings page:
    # a school that cannot receive reset codes has to be visible on the page they do
    # open, before a locked-out user is the one who reports it.
    from app.services import mail_ledger

    total_schools = _safe_count(supabase, "schools")
    total_users = _safe_count(supabase, "profiles")
    total_teachers = _safe_count(supabase, "profiles", role="guru")
    total_students = _safe_count(supabase, "profiles", role="murid")
    total_exams = _safe_count(supabase, "exams")
    total_subs = _safe_count(supabase, "submissions")
    pending_requests = _safe_count(supabase, "school_registration_requests", status="pending")

    schools = _safe_select(supabase, "schools", "id, name, status, created_at", limit=10)

    recent_logs = []
    try:
        recent_logs = supabase.table("audit_logs").select("*, profiles!inner(full_name)").order("created_at", desc=True).limit(20).execute().data or []
    except Exception:
        pass

    requests = _safe_select(supabase, "school_registration_requests", limit=20)

    # The cross-school sweep, on the page an operator already opens. Three times in
    # one week a school reported a number that "looked mixed with another NPSN", and
    # every time it was found by a human reading a page days later — so the check
    # belongs where the reader already is, exactly as the mail ledger does. Cached,
    # because it reads five whole tables and the answer changes only when a row does.
    integrity = ttl("school_integrity:report", 60,
                    lambda: school_integrity.cross_school_findings(supabase))
    # What repairing each finding *would* do, so the card can show where a row moves
    # before anybody presses anything — and which rows it will refuse, so a refusal is
    # a sentence on the page rather than a surprise. It reads nothing when there are no
    # findings, which is the ordinary case, so it is not cached.
    repair_plans = {}
    # The quarantined rows, read back from the audit trail. The findings list cannot
    # show them — a quarantined row is detached, so it drops out of the sweep — and the
    # reason the operator typed lives only here, so this is also what lets them undo it.
    quarantines = []
    try:
        from app.services import cross_school_repair

        repair_plans = {p["row_id"]: p
                        for p in cross_school_repair.preview(
                            supabase, integrity.get("findings") or [])
                        if p.get("row_id")}
        quarantines = cross_school_repair.recent_quarantines(supabase)
    except Exception:
        repair_plans = {}
        quarantines = []

    # The period-reconcile button lands back here with its outcome in the query
    # string, so the operator sees the counts they just produced rather than a
    # bare page. The outcome is a key and two numbers; the sentences are in the
    # template, where the language toggle can reach them.
    # ── the platform's own traffic and error reading ─────────────────────────
    # Added to this page rather than given one of its own, because this is the page
    # an operator already opens and "is it being used, and is it getting slower"
    # belongs beside "how many schools are there".
    #
    # **Two queries, cached for two minutes.** Every panel below is computed in
    # Python from those two reads (see `traffic_rollup_service.build_report`), which
    # is the whole reason the rollup tables exist: a page whose job is to report the
    # load must not be part of it. The cache is the shared `ttl`, so two operators
    # opening the page in the same minute cost one read between them.
    analytics_days = request.args.get("days", 30, type=int) or 30
    try:
        analytics = ttl(f"traffic_report:{analytics_days}", 120,
                        lambda: rollup.build_report(supabase, days=analytics_days))
    except Exception as exc:  # a statistics failure must not blank the page
        current_app.logger.warning("traffic report unavailable: %s", exc)
        analytics = {"series": [], "groups": [], "schools": [], "hourly": [],
                     "status": {}, "device": {}, "totals": {}, "heat": [],
                     "quiet_window": {}, "days": analytics_days, "recent": {},
                     "previous": {}}
    analytics["rising"] = rollup.rising_groups(analytics)
    analytics["last_flush"] = rollup.last_flush()
    # Names for the per-school rows. The rollup stores an id because that is what
    # the hook has; a page a human reads shows the school. One read, and only when
    # there are per-school rows at all — an empty window costs nothing.
    school_names = {}
    try:
        ids = [row["school_id"] for row in analytics.get("schools") or []
               if row.get("school_id")]
        if ids:
            rows = supabase.table("schools").select("id, name").in_("id", ids).execute().data or []
            school_names = {str(row["id"]): (row.get("name") or "") for row in rows}
    except Exception:
        school_names = {}
    # The error half reuses Sentry rather than building a second error tracker: the
    # rollup says *how many* and *which route group*, and the link answers *what*.
    analytics["sentry_url"] = sentry_issues_url()

    return render_template("super_admin/dashboard.html",
        analytics=analytics,
        school_names=school_names,
        health=platform_health(),
        cache_sweep=cache_sweep.last_sweep(),
        worst_page=ttl("deploy_status:report", 30, deploy_status_report).get("perf", {}),
        integrity=integrity,
        total_schools=total_schools, total_users=total_users,
        total_teachers=total_teachers, total_students=total_students,
        total_exams=total_exams, total_subs=total_subs,
        pending_requests=pending_requests,
        schools=schools, recent_logs=recent_logs, requests=requests,
        mail=mail_ledger.snapshot(),
        repair_plans=repair_plans,
        reconciled=request.args.get("reconciled"),
        reconciled_retagged=request.args.get("retagged"),
        reconciled_schools=request.args.get("schools"),
        repaired=request.args.get("repaired"),
        repair_skipped=request.args.get("skipped"),
        repair_failed=request.args.get("failed"),
        quarantined=request.args.get("quarantined"),
        quarantine_note=request.args.get("quarantine_note"),
        quarantines=quarantines,
        restored=request.args.get("restored"),
        restore_note=request.args.get("restore_note"),
    )


@super_bp.route("/schools")
@_sa_required
def schools():
    """The school directory: each school beside the admin account that runs it.

    The list is built by `school_admin.list_schools` rather than a bare `schools`
    select, because the row an operator needs to act on is the *pair* — the school
    and the address and jabatan of whoever administers it — and the counts are
    filled here so the query stays one read for the pairs plus three cheap counts.
    """
    supabase = get_supabase()
    q = request.args.get("q", "")
    data = school_admin.list_schools(supabase, q)
    for s in data:
        s["teacher_count"] = _safe_count(supabase, "profiles", role="guru", school_id=s["id"])
        s["student_count"] = _safe_count(supabase, "profiles", role="murid", school_id=s["id"])
        s["exam_count"] = _safe_count(supabase, "exams", school_id=s["id"])
    return render_template(
        "super_admin/schools.html", schools=data, q=q,
        generated_password=request.args.get("generated_password"),
        school_admin=school_admin,
    )


# ── the directory's write side: a school and its admin as one act ───────────
#
# Every route is super-admin only and reads no school id from a form: the school
# id a write acts on is the one in *its own path*, and the service re-reads the
# row before touching anything. The account is made by the shared primitive
# (`app/services/account_creation.py`), so the retry, the rollback and the
# one-time-password rule are the same ones every other creator obeys.

def _school_flash(out: dict) -> bool:
    """Flash the refusal if there is one; return whether the write succeeded.

    Mirrors `_invigilation_refused`: the *service* owns the vocabulary, and this is
    the one place the route turns a key into a message.
    """
    if not out.get("ok"):
        flash(out.get("reason") or "write_failed", "error")
        return False
    return True


@super_bp.route("/schools/create", methods=["POST"])
@_sa_required
def school_create():
    """Create a school and the admin account that runs it, together.

    The issued password is shown **once**: it is flashed and also carried on the
    redirect as its own single-use parameter, never logged, never stored.
    """
    password = secrets.token_urlsafe(9)
    out = school_admin.create_school(
        get_supabase(),
        name=request.form.get("name", ""),
        npsn=request.form.get("npsn", ""),
        admin_name=request.form.get("admin_name", ""),
        admin_email=request.form.get("admin_email", ""),
        position=request.form.get("position", ""),
        password=password,
        actor_id=g.get("user_id"),
    )
    if not _school_flash(out):
        return redirect("/super-admin/schools")
    log_activity("create", "school", out["school"]["id"],
                 new_data={"name": request.form.get("name"),
                           "npsn": request.form.get("npsn")},
                 user_id=g.get("user_id"))
    invalidate_school(out["school"]["id"])
    flash("created", "success")
    return redirect(f"/super-admin/schools?generated_password={password}")


@super_bp.route("/schools/<school_id>/navigation", methods=["GET", "POST"])
@_sa_required
def school_navigation_settings(school_id):
    from app.services import school_navigation
    supabase = get_supabase()
    school = row_or_none(supabase.table("schools").select("id,name,npsn")
                         .eq("id", school_id).maybe_single().execute())
    if not school:
        abort(404)
    classes = (supabase.table("classes").select("id,name")
               .eq("school_id", school_id).order("name").execute().data) or []
    if request.method == "POST":
        settings = {}
        for feature, (_, _, _, roles) in school_navigation.FEATURES.items():
            for role in roles:
                settings.setdefault(role, {})[feature] = {
                    surface: request.form.get(f"{role}.{feature}.{surface}") == "1"
                    for surface in ("sidebar", "dashboard")
                }
        if request.form.get("class_scope") == "selected":
            allowed = {str(row["id"]) for row in classes}
            selected = set(request.form.getlist("subject_classes"))
            if not selected <= allowed:
                abort(400)
            settings["subject_classes"] = sorted(selected)
        supabase.table("school_navigation_visibility").upsert({"school_id": school_id, "settings": settings}).execute()
        school_navigation.invalidate_school(school_id)
        log_activity("update", "school_navigation", school_id, new_data=settings)
        flash("Tampilan menu sekolah berhasil disimpan.", "success")
        return redirect(request.path)
    return render_template("super_admin/school_navigation.html", school=school,
                           classes=classes, settings=school_navigation.policy(supabase, school_id),
                           features=school_navigation.FEATURES, roles=school_navigation.ROLES)


@super_bp.route("/schools/<school_id>/edit", methods=["POST"])
@_sa_required
def school_edit(school_id):
    """Rename a school and/or change its NPSN. It cannot touch a user here."""
    out = school_admin.update_school(
        get_supabase(), school_id,
        name=request.form.get("name", ""),
        npsn=request.form.get("npsn", ""),
    )
    if not _school_flash(out):
        return redirect("/super-admin/schools")
    log_activity("update", "school", school_id,
                 new_data={"name": request.form.get("name"),
                           "npsn": request.form.get("npsn")},
                 user_id=g.get("user_id"))
    invalidate_school(school_id)
    flash("updated", "success")
    return redirect("/super-admin/schools")


@super_bp.route("/schools/<school_id>/status", methods=["POST"])
@_sa_required
def school_status(school_id):
    """Deactivate or reactivate a school — never delete one.

    A delete would cascade `classes.school_id` and null `profiles.school_id`, so
    the school's classes would go and its people would be detached. A status keeps
    every row and is one press to undo.
    """
    active = request.form.get("active", "") in ("1", "true", "on", "yes")
    out = school_admin.set_active(get_supabase(), school_id, active)
    if not _school_flash(out):
        return redirect("/super-admin/schools")
    log_activity("update", "school", school_id,
                 new_data={"status": out["status"]}, user_id=g.get("user_id"))
    invalidate_school(school_id)
    flash("updated", "success")
    return redirect("/super-admin/schools")


@super_bp.route("/schools/<school_id>/admin", methods=["POST"])
@_sa_required
def school_admin_edit(school_id):
    """Edit the school's admin: its address (Auth first), its name and its jabatan."""
    out = school_admin.update_admin(
        get_supabase(), school_id,
        email=request.form.get("admin_email"),
        full_name=request.form.get("admin_name"),
        position=request.form.get("position"),
    )
    if not _school_flash(out):
        return redirect("/super-admin/schools")
    log_activity("update", "profile", out["admin_id"],
                 new_data={"school_id": school_id}, user_id=g.get("user_id"))
    invalidate(out["admin_id"])
    flash("updated", "success")
    return redirect("/super-admin/schools")


@super_bp.route("/api/user/<user_id>/position", methods=["POST"])
@_sa_required
def api_user_position(user_id):
    """Set one account's jabatan from the user list."""
    data = request.get_json(silent=True) or {}
    if "position" not in data:
        data = {"position": request.form.get("position", "")}
    out = school_admin.set_position(get_supabase(), user_id, data.get("position", ""))
    if not out.get("ok"):
        return jsonify({"error": out.get("reason")}), 400
    log_activity("update", "profile", user_id,
                 new_data={"position": out["position"]}, user_id=g.get("user_id"))
    invalidate(user_id)
    return jsonify({"success": True, "position": out["position"]})


@super_bp.route("/api/school/<school_id>/toggle-whiteboard", methods=["POST"])
@_sa_required
def toggle_school_whiteboard(school_id):
    supabase = get_supabase()
    try:
        try:
            current = supabase.table("schools").select("features").eq("id", school_id).single().execute().data or {}
        except Exception:
            current = {}
        feat = current.get("features") or {}
        if isinstance(feat, str):
            import json
            try: feat = json.loads(feat)
            except: feat = {}
        elif not isinstance(feat, dict):
            feat = {}
        new_val = not feat.get("whiteboard_enabled", True)
        feat["whiteboard_enabled"] = new_val
        try:
            supabase.table("schools").update({"features": feat}).eq("id", school_id).execute()
        except Exception:
            supabase.table("schools").update({"features": json.dumps(feat)}).eq("id", school_id).execute()
        # Cached for every page in the school: a toggle that only appeared after
        # the TTL expired would look like the button did nothing.
        invalidate_school(school_id)
        return jsonify({"success": True, "enabled": new_val})
    except Exception as e:
        return jsonify({"error": failure.sentence(e)}), 500


@super_bp.route("/api/school/<school_id>/suspend", methods=["POST"])
@_sa_required
def api_suspend_school(school_id):
    supabase = get_supabase()
    supabase.table("schools").update({"status": "suspended"}).eq("id", school_id).execute()
    supabase.table("profiles").update({"status": "suspended"}).eq("school_id", school_id).execute()
    invalidate_school(school_id)
    return jsonify({"success": True})


@super_bp.route("/api/school/<school_id>/extend-trial", methods=["POST"])
@_sa_required
def api_extend_trial(school_id):
    """Give a school another seven days, and say whether it worked.

    This answered `{"success": true, "expires": …}` while the UPDATE was being
    refused — `schools.trial_expires_at` was not a column — so the school stayed
    suspended and the operator was told it had been reactivated. The write is
    confirmed by reading the row back now, and a refused write is reported.
    """
    supabase = get_supabase()
    from datetime import datetime, timedelta, timezone
    new_expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    try:
        supabase.table("schools").update(
            {"trial_expires_at": new_expiry, "status": "active"}
        ).eq("id", school_id).execute()
        row = supabase.table("schools").select("id,status,trial_expires_at").eq(
            "id", school_id).single().execute().data or {}
    except Exception as exc:
        current_app.logger.error("extend-trial failed for %s: %s", school_id, exc)
        return jsonify({
            "success": False,
            "error": ("The school could not be reactivated. `schools.trial_expires_at` "
                      "is missing — apply migration 026."),
        }), 500
    if not row.get("trial_expires_at"):
        return jsonify({"success": False, "error": "The write was not stored."}), 500
    invalidate_school(school_id)
    return jsonify({"success": True, "expires": row["trial_expires_at"],
                    "status": row.get("status")})


@super_bp.route("/api/school/<school_id>/reset-admin-pw", methods=["POST"])
@_sa_required
def api_reset_admin_pw(school_id):
    supabase = get_supabase()
    admin = supabase.table("profiles").select("id, full_name").eq("school_id", school_id).eq("role", "admin_sekolah").limit(1).execute().data
    if not admin:
        return jsonify({"error": "Admin not found"}), 404
    new_pw = secrets.token_hex(8)
    supabase.auth.admin.update_user_by_id(admin[0]["id"], {"password": new_pw})
    # Send email via the one resolver, so the panel's credential reaches this path,
    # with the body every other user-facing mail wears (`app/services/email_bodies.py`):
    # bilingual, escaped, and with a plain-text half beside the HTML one.
    from app.services import email_bodies, smtp_settings
    admin_email = None
    email_sent = False
    try:
        admin_email = supabase.auth.admin.get_user_by_id(admin[0]["id"]).user.email
        if admin_email:
            mail = email_bodies.password_reset_by_admin(
                name=admin[0].get("full_name") or "Admin Sekolah", new_password=new_pw)
            email_sent, _err = smtp_settings.send(
                admin_email, mail["subject"], mail["html"], html=True,
                text=mail["text"], important=True)
    except Exception:  # noqa: BLE001 — email is best-effort; the password is returned either way
        pass
    return jsonify({"success": True, "password": new_pw, "email_sent": email_sent})


@super_bp.route("/users")
@_sa_required
def users():
    supabase = get_supabase()
    role = request.args.get("role", "")
    q = request.args.get("q", "")
    data = []
    try:
        query = supabase.table("profiles").select("*, schools!left(name)").order("created_at", desc=True)
        if role in ("super_admin", "admin_sekolah", "guru", "murid"):
            query = query.eq("role", role)
        data = query.execute().data or []
        if q:
            data = [u for u in data if q.lower() in (u.get("full_name", "") + ((u.get("schools") or {}) or {}).get("name", "")).lower()]
    except Exception:
        data = []
    return render_template("super_admin/users.html", users=data, role=role, q=q)


@super_bp.route("/exams")
@_sa_required
def exams():
    supabase = get_supabase()
    data = []
    try:
        data = supabase.table("exams").select("*, profiles!inner(full_name)").order("created_at", desc=True).limit(50).execute().data or []
    except Exception:
        pass
    for e in data:
        e["submission_count"] = _safe_count(supabase, "submissions", exam_id=e["id"])
        e["teacher_name"] = (e.pop("profiles", None) or {}).get("full_name", "-")
    return render_template("super_admin/exams.html", exams=data)


@super_bp.route("/logs")
@_sa_required
def logs():
    supabase = get_supabase()
    days = request.args.get("days", 7, type=int)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    data = []
    try:
        data = supabase.table("audit_logs").select("*, profiles!left(full_name)").gte("created_at", since.isoformat()).order("created_at", desc=True).limit(100).execute().data or []
    except Exception:
        pass
    # Filter out None items
    data = [d for d in data if d is not None]
    return render_template("super_admin/logs.html", logs=data, days=days)


@super_bp.route("/deploy-status")
@_sa_required
def deploy_status():
    """Whether the runner that will deploy the next release is the checkout's own.

    Read-only, and reachable without a shell — which is the whole point: the one
    state that matters here (an installed *copy*, or a *stale* one) leaves the site
    serving happily while the deploy logic that runs is not the deploy logic in the
    repository. There is nothing to notice from the outside except a version that
    stops changing, which is not a symptom anyone reads.

    The report is cached for half a minute because it is a dozen `git` calls on a
    1 vCPU box that is also serving students, and nothing here changes faster than
    the two-minute deploy timer. The measurement's own timestamp travels with it,
    so a cached reading is never passed off as a live one.

    The shared lock store is the one part read *freshly* on every load, for the same
    reason the alert channel is: it is the answer to "is this box sharing state right
    now", a cached "yes" from thirty seconds before a Redis restart is exactly the
    wrong answer, and the read is one ping plus a counter. `lock_health.state()`
    carries its own timestamp, so a reading is never passed off as live.
    """
    status = ttl("deploy_status:report", 30, deploy_status_report)
    # Where the staleness alert goes, when the last one left, and why not more.
    # Deliberately *not* cached behind the report's TTL: this is the answer an
    # operator checks after arming the channel, and it does not measure the box —
    # it reads one small file and a setting.
    alerts = deploy_alert_summary()
    return render_template("super_admin/deploy_status.html", status=status,
                           alerts=alerts, locks=lock_health.state(),
                           authretries=auth_health.state(),
                           testalert=request.args.get("testalert"),
                           released=request.args.get("released"),
                           rebaselined=request.args.get("rebaselined"))


@super_bp.route("/deploy-status/perf/<which>")
@_sa_required
def deploy_status_perf_file(which):
    """The performance gate's own evidence and baseline, as a download.

    Why HTTP: a box a gate has quarantined has no symptom on any page — the previous
    release serves and the site is healthy — and the numbers the refusal was made from
    live in two files on the box. The status page renders the gate's *last* judgement
    and a bounded tail of its history; past that window the only way to the numbers was
    a shell, which is the trip this page exists to make unnecessary. So the files
    themselves travel: the history (the gate's verdicts and the reasons behind them) and
    the baseline (what it compared against).

    Read-only, and one of exactly two names: the service's own table is the list, so a
    URL cannot be pointed at another file by whoever holds it. A file that is missing or
    unreadable answers with a reason *key* rather than an empty download, because an
    operator acting on an empty history is the failure this avoids — "the gate judged
    nothing" and "this page cannot read the file" have different remedies.
    """
    if which not in DEPLOY_PERF_FILES:
        abort(404)
    got = deploy_status_perf_download(which)
    if got["key"] != "present":
        return make_response(jsonify({"error": got["key"], "path": got["path"],
                                      "reason": got["reason"]}), 404)
    response = make_response(got["data"])
    response.headers["Content-Type"] = got["content_type"]
    response.headers["Content-Disposition"] = f'attachment; filename="{got["name"]}"'
    # A diagnostic, never a cached one: the answer "what did the gate measure" is the
    # wrong answer if it comes from before the refusal that made somebody open it.
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Perf-File-Bytes"] = str(got["size"])
    if got["truncated"]:
        response.headers["X-Perf-Truncated"] = "true"
    return response


@super_bp.route("/deploy-status/release", methods=["POST"])
@_sa_required
def deploy_status_release():
    """Retry the commit a gate is holding, without opening a console.

    The quarantine is the one deploy failure with no symptom — the previous release
    serves, no page changes, and the record lives in a file on the box. Reading it
    is half of being able to act on it; the other half is this button, which asks
    the runner for the same one-shot release `touch /etc/scangrade-deploy.release`
    buys. It is one attempt either way: a second refusal quarantines the commit
    again, so this can never become a standing override for a commit that is
    genuinely bad.

    The answer travels back as a key rather than a sentence, because copy belongs
    in the template where the language toggle and the i18n sweep can reach it. The
    cached report is dropped first so the page the operator lands on shows the
    request it just made instead of the reading from before it.

    A row in the refusal history submits the commit it names. It is passed through
    rather than ignored so the request is checked against what the runner could
    actually do: the runner deploys the branch head, so a commit the branch has
    moved past cannot be retried, and the answer says so instead of quietly
    releasing whatever is held.
    """
    requested = (request.form.get("sha") or "").strip() or None
    result = deploy_status_request_release(expect_sha=requested)
    invalidate("deploy_status:report")
    if result.get("written"):
        log_activity("update", "deploy_quarantine",
                     result.get("held") or "unknown",
                     new_data={"request": "release", "gate": result.get("gate")},
                     user_id=g.user_id)
    return redirect(f"/super-admin/deploy-status?released={result['key']}")


@super_bp.route("/deploy-status/rebaseline", methods=["POST"])
@_sa_required
def deploy_status_rebaseline():
    """Re-measure the box, so a release held by the box's own drift can pass.

    Distinct from the release button beside it: retrying a slow release against the
    same baseline refuses it again whenever the *box* — not the code — is what got
    slow, which is a deadlock whose only exit used to be a shell. This writes the
    request the runner turns into `perf_gate.py --rebaseline`: the next attempt
    rewrites the baseline from the box as it is now and compares strictly after.

    Written only while a commit is held, because the runner consumes the request on
    its next tick whatever it finds — a file left behind would be spent on a tick
    with nothing to measure. The answer is a key; the copy lives in the template.
    """
    result = deploy_status_request_rebaseline()
    invalidate("deploy_status:report")
    if result.get("written"):
        log_activity("update", "deploy_quarantine",
                     result.get("held") or "unknown",
                     new_data={"request": "rebaseline", "gate": result.get("gate")},
                     user_id=g.user_id)
    return redirect(f"/super-admin/deploy-status?rebaselined={result['key']}")


@super_bp.route("/deploy-status/test-alert", methods=["POST"])
@_sa_required
def deploy_status_test_alert():
    """Send one test message, so "the alert is armed" is proven rather than assumed.

    A mail path that has never once been exercised is a mail path discovered at the
    moment the box is broken, and this is exactly the channel that is supposed to
    speak then. It is safe to press: nothing is recorded against the alert state, so
    a test cannot silence or delay a real alert for the same staleness.

    The answer travels back as an outcome key rather than a sentence, because copy
    belongs in the template where the language toggle and the i18n sweep reach it.
    """
    result = deploy_alert_send_test()
    if result.get("sent"):
        log_activity("create", "deploy_alert", "test",
                     new_data={"to": (result.get("recipients") or {}).get("emails")},
                     user_id=g.user_id)
    return redirect(f"/super-admin/deploy-status?testalert={result['outcome']}")


@super_bp.route("/reconcile-periods", methods=["POST"])
@_sa_required
def reconcile_periods():
    """Re-derive every exam's assessment-period tag, now rather than on the tick.

    The tag is derived from the paper's window and the school's calendar, and the
    doors keep it current for everything the app writes. A tag written *around* a
    door — by SQL, by a repair script — is invisible to both, and this is the way
    to correct it without waiting for the daily sweep: the operator who has just
    fixed something by hand wants the correction to be their next click, not their
    next morning.

    It runs the same per-school rule the calendar doors run (`retag_all_schools`),
    scoped by each school inside the sweep, so pressing it can never re-home one
    school's papers as a side effect of another's. The answer is an outcome key
    plus the counts; the copy lives in the template where the language toggle and
    the i18n sweep can reach it.
    """
    from app.services.assessment_periods import retag_all_schools

    result = retag_all_schools(get_supabase())
    log_activity("update", "assessment_periods", "reconcile",
                 new_data={"retagged": result.get("retagged"),
                           "schools": result.get("schools"),
                           "failed": len(result.get("failed") or [])},
                 user_id=g.user_id)
    state = "ok" if result.get("ok") else "partial"
    return redirect(
        f"/super-admin/dashboard?reconciled={state}"
        f"&retagged={int(result.get('retagged') or 0)}"
        f"&schools={int(result.get('schools') or 0)}")


@super_bp.route("/integrity/repair", methods=["POST"])
@_sa_required
def integrity_repair():
    """Re-point a cross-school row at the school its people belong to.

    The sweep finds these rows and then told the operator to fix them in SQL, from a
    page that cannot — so the finding was found and left. This is the door: it repairs
    one row (the form names the kind and the id) or every actionable one
    (`scope=all`).

    **The school each row moves to is re-derived from the row itself, never from the
    form** — the request carries only *which* row, so a forged id cannot re-home data
    into a school of the attacker's choosing. An ambiguous row (a class and a subject
    from different schools) is refused, not guessed. The counts ride back on the query
    string; the sentences live in the template where the language toggle reaches them.
    """
    from app.services import cross_school_repair as repair

    supabase = get_supabase()
    if request.form.get("scope") == "all":
        report = school_integrity.cross_school_findings(supabase)
        outcomes = [repair.apply(supabase, f.get("kind"), repair.finding_row_id(f),
                                 g.user_id)
                    for f in (report.get("findings") or [])]
    else:
        outcomes = [repair.apply(supabase, request.form.get("kind", ""),
                                 request.form.get("row_id", ""), g.user_id)]

    hard = (repair.WRITE_FAILED, repair.READ_FAILED, repair.ROW_CHANGED)
    repaired = sum(1 for o in outcomes if o.get("ok"))
    failed = sum(1 for o in outcomes if not o.get("ok") and o.get("reason") in hard)
    skipped = sum(1 for o in outcomes
                  if not o.get("ok") and o.get("reason") not in hard)
    log_activity("update", "school_integrity", "repair",
                 new_data={"repaired": repaired, "skipped": skipped,
                           "failed": failed,
                           "scope": request.form.get("scope") or "one"},
                 user_id=g.user_id)
    return redirect(f"/super-admin/dashboard?repaired={repaired}"
                    f"&skipped={skipped}&failed={failed}")


@super_bp.route("/integrity/quarantine", methods=["POST"])
@_sa_required
def integrity_quarantine():
    """Detach a cross-school row the repair door can never re-point.

    A row whose class and subject belong to different schools (`two_schools`) has no
    single school to move to, and a row whose pointer cannot be read has none either
    — so the repair door refuses them and, until now, the operator had to reach for
    SQL for exactly the rows most likely to be mis-wired. This is their door. It does
    not guess a school; it removes the link the way the app removes one, and it
    **requires a reason**, which is stored in the audit record.

    The request names only *which* row; the column and value are the service's per
    kind, so a forged form cannot write an arbitrary table or column.
    """
    from app.services import cross_school_repair as repair

    supabase = get_supabase()
    outcome = repair.quarantine(supabase, request.form.get("kind", ""),
                                request.form.get("row_id", ""),
                                request.form.get("reason", ""), g.user_id)
    ok = bool(outcome.get("ok"))
    reason = request.form.get("reason", "")
    log_activity("update", "school_integrity", "quarantine",
                 new_data={"ok": ok, "kind": request.form.get("kind") or "",
                           "row_id": request.form.get("row_id") or "",
                           "quarantine_reason": reason,
                           "refused": None if ok else outcome.get("reason")},
                 user_id=g.user_id)
    # A success carries its own sentence; a refusal carries the reason's key. Using
    # `reason_key(OK)` would label a quarantine "ready to repair", which is the
    # wrong verb for a row nobody can move.
    note = "repair_quarantined" if ok else repair.reason_key(outcome.get("reason") or "")
    return redirect(f"/super-admin/dashboard?quarantined={1 if ok else 0}"
                    f"&quarantine_note={note}")


@super_bp.route("/integrity/restore", methods=["POST"])
@_sa_required
def integrity_restore():
    """Turn a quarantined cross-school row back on — the inverse of the second door.

    Quarantine detached the rows the repair door could never re-point and recorded why.
    Until now there was no way back: turning a link on again meant SQL, and the reason
    the operator typed was written down and never read again. This is that way back.

    **The request names only *which* row.** The column and the value come from the
    quarantine record in the audit trail, so a forged form cannot turn on a link, a
    class, or a column of its choosing — the door only replays a detach that really
    happened, and refuses a row with no such record. A row already back on is reported
    as `already_restored`, never clobbered.
    """
    from app.services import cross_school_repair as repair

    supabase = get_supabase()
    outcome = repair.restore(supabase, request.form.get("kind", ""),
                             request.form.get("row_id", ""), g.user_id)
    ok = bool(outcome.get("ok"))
    log_activity("update", "school_integrity", "restore",
                 new_data={"ok": ok, "kind": request.form.get("kind") or "",
                           "row_id": request.form.get("row_id") or "",
                           "refused": None if ok else outcome.get("reason")},
                 user_id=g.user_id)
    note = "repair_restored" if ok else repair.reason_key(outcome.get("reason") or "")
    return redirect(f"/super-admin/dashboard?restored={1 if ok else 0}"
                    f"&restore_note={note}")


@super_bp.route("/reset-demo-passwords", methods=["POST"])
@_sa_required
def reset_demo_passwords():
    """Reset all demo users to their default passwords."""
    supabase = get_supabase()
    # Import demo config from manage.py
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))
    try:
        from manage import DEMO_USERS, DEMO_SCHOOLS
    except ImportError:
        # Fallback: define inline
        DEMO_USERS = {"super_admin": {"email": "superadmin@scan-grade.app", "password": "superadmin123"}}
        DEMO_SCHOOLS = [
            {"admin": {"email": "admin_smp@scan-grade.app", "password": "demo123"}, "teachers": [
                {"email": "guru_mtk_smp@scan-grade.app", "password": "demo123"},
                {"email": "guru_ipa_smp@scan-grade.app", "password": "demo123"},
            ], "students": [
                {"email": "siswa1_smp@scan-grade.app", "password": "demo123"},
                {"email": "siswa2_smp@scan-grade.app", "password": "demo123"},
            ]},
            {"admin": {"email": "admin_sma@scan-grade.app", "password": "demo123"}, "teachers": [
                {"email": "guru_mtk_sma@scan-grade.app", "password": "demo123"},
                {"email": "guru_fisika_sma@scan-grade.app", "password": "demo123"},
            ], "students": [
                {"email": "siswa1_sma@scan-grade.app", "password": "demo123"},
                {"email": "siswa2_sma@scan-grade.app", "password": "demo123"},
            ]},
        ]

    results = []
    all_users = [DEMO_USERS["super_admin"]]
    for s in DEMO_SCHOOLS:
        all_users.append(s["admin"])
        # The school officials are seeded like every other account, so the repair
        # button has to know they exist — leaving them out is how a principal's
        # demo login keeps failing while the page offers it.
        all_users.extend(s.get("officials", []))
        all_users.extend(s.get("teachers", []))
        all_users.extend(s.get("students", []))

    # One paged walk for the whole run. `list_users()` answers with a **page** — 50
    # by default — and the demo accounts are nowhere near the front of 800+, so the
    # old loop-per-account found nothing, updated nothing, and still answered
    # `{"total": 0, "ok": 0}`: a repair button that reports success by doing
    # nothing is worse than one that fails. `list_all_auth_users` walks every page.
    try:
        by_email = {u.email: u.id for u in list_all_auth_users() if u.email}
    except Exception as e:
        return jsonify({"error": f"could not list auth users: {failure.sentence(e)}",
                        "results": [], "total": 0, "ok": 0}), 502

    for user in all_users:
        email = user["email"]
        password = user["password"]
        uid = by_email.get(email)
        if not uid:
            results.append({"email": email, "error": "no such auth user"})
            continue
        try:
            supabase.auth.admin.update_user_by_id(uid, {"password": password})
        except Exception as e:
            results.append({"email": email, "error": failure.sentence(e)})
            continue
        # A demo account is not a first sign-in. `must_change_password` takes a
        # trainee to a password form instead of the dashboard, and the trainee who
        # follows it changes the shared credential for the next person — so a
        # repair that only rewrites the password leaves the demo broken in a way
        # the next trainee discovers. Clear the flag (and make sure the account is
        # not parked as pending) as part of the same repair. Best-effort: the
        # password above is already set, so a failure here is a warning, not a
        # lost repair.
        try:
            supabase.table("profiles").update(
                {"must_change_password": False, "status": "active"}
            ).eq("id", uid).execute()
            results.append({"email": email, "password": password, "success": True})
        except Exception as e:
            results.append({"email": email, "password": password,
                            "warning": f"password set; flag not cleared: {failure.sentence(e)}"})

    return jsonify({"results": results, "total": len(results), "ok": sum(1 for r in results if r.get("success"))})


@super_bp.route("/reset-demo-data", methods=["POST"])
@_sa_required
def reset_demo_data():
    """Clear the DEMO schools' data, leaving every other school untouched.

    This used to run ``.delete().neq("id", <nil uuid>)`` over ten tables, which
    is a tautology — no row carries the nil id, so it matched every row in every
    school, and the server's service key bypasses RLS. A button named "reset demo
    data" therefore emptied the real schools too, while its own dialog promised
    "data demo" and that accounts would survive.

    The scope now comes from the seed's NPSN list, the same source
    ``reset_demo_passwords`` already trusts to find the demo accounts. If those
    schools are not in this database, the answer is to clear NOTHING — never to
    fall back to everything.
    """
    supabase = get_supabase()
    npsns = demo_school_npsns()
    school_ids = school_ids_for_npsns(supabase, npsns)
    if not school_ids:
        return jsonify({
            "success": False,
            "message": ("Sekolah demo (NPSN " + ", ".join(npsns) + ") tidak ditemukan "
                        "di database ini, jadi tidak ada yang dihapus."),
            "errors": [],
        }), 404

    report = clear_schools(supabase, school_ids)
    for sid in school_ids:
        invalidate_school(sid)
    log_activity("reset_demo_data", "school", ",".join(school_ids),
                 new_data={"npsns": npsns, "cleared": report["cleared"],
                           "errors": report["errors"][:3]}, user_id=g.user_id)
    return jsonify({
        "success": True,
        "message": (f"{report['cleared']} tabel dibersihkan untuk "
                    f"{len(school_ids)} sekolah demo (NPSN {', '.join(npsns)}). "
                    f"Sekolah lain tidak tersentuh."),
        "errors": report["errors"][:3],
    })


def _demo_settings_row(supabase):
    """Current ``school_settings.demo_settings`` blob, or ``{}`` when unset."""
    try:
        row = row_or_none(
            supabase.table("school_settings")
            .select("demo_settings")
            .eq("id", 1)
            .maybe_single()
            .execute()
        )
        return (row or {}).get("demo_settings") or {}
    except Exception:
        return {}


def _demo_flag_from_form(value):
    """A checkbox's answer, from the strings a form actually carries."""
    return str(value).strip().lower() in ("true", "1", "on", "yes")


def _demo_flags_from_form(form):
    """The flags a save carries, read from the service's own item lists.

    This was a hand-written dict of nine names, and the two oversight roles were
    added to the *page* without being added to it. A flag the page posts and the
    route does not read is dropped from the blob on save — and a role key missing
    from a non-empty blob reads as **off** — so the operator ticked
    `demo_principal`, the page answered "Tersimpan", the tick reverted on the next
    load, and ``/demo`` never drew the card. The same defect was one new item away
    from happening again, so the items are read from `GROUPS` rather than listed:
    whatever the service can show, the form can switch.

    Only the fields the form carries are written, so a save is an instruction about
    the toggles it posts and never about the ones it does not mention. The page
    posts the whole set, which is why this is invisible to a real save and only
    protective for a partial one — a script, a test, or a page that draws a subset.
    """
    keys = [key for _group, (_order, items, _field) in DEMO_GROUPS.items()
            for key in items]
    keys += [DEMO_TUTORIAL_MASTER, "demo_enabled"]
    return {key: _demo_flag_from_form(form[key])
            for key in keys if form.get(key) is not None}


@super_bp.route("/demo-settings/data")
@_sa_required
def demo_settings_data():
    return jsonify(_demo_settings_row(get_supabase()))


@super_bp.route("/demo-settings", methods=["GET", "POST"])
@_sa_required
def demo_settings():
    supabase = get_supabase()

    if request.method == "POST":
        # The whole demo surface is driven by this one blob, so treat a failed
        # write as a failure instead of reporting success for a no-op.
        settings = _demo_flags_from_form(request.form)
        # The order the operator arranged the rows into. Stored beside the flags
        # in the same blob, so the two cannot be saved separately and end up
        # describing different lists; the field is sanitised on the way in
        # because it is built from the DOM by the page.
        for group in DEMO_GROUPS:
            settings[order_key(group)] = order_from_form(request.form, group)
        try:
            existing = supabase.table("school_settings").select("id").eq("id", 1).execute()
            if existing.data:
                supabase.table("school_settings").update({"demo_settings": settings}).eq("id", 1).execute()
            else:
                supabase.table("school_settings").insert({"id": 1, "demo_settings": settings}).execute()
        except Exception as e:
            current_app.logger.error(f"demo_settings save failed: {str(e)[:120]}")
            return jsonify({"success": False, "error": failure.sentence(e)}), 500

        log_activity("update", "demo_settings", "1", new_data=settings, user_id=g.user_id)
        return jsonify({"success": True, "settings": settings})

    # `flags` is the blob *as the pages read it*: the settings page paints its
    # checkboxes from this, so what is ticked is what a visitor actually sees,
    # instead of blank boxes next to a landing page showing every button.
    blob = _demo_settings_row(supabase)
    return render_template(
        "super_admin/demo_settings.html",
        settings=blob,
        flags=demo_effective_flags(blob),
    )


# ─── Midtrans Settings ────────────────────────────────────────────────

@super_bp.route("/midtrans", methods=["GET", "POST"])
@_sa_required
def midtrans_settings():
    supabase = get_supabase()
    if request.method == "POST":
        data = {
            "merchant_id": request.form.get("merchant_id", "").strip(),
            "client_key": request.form.get("client_key", "").strip(),
            "server_key": request.form.get("server_key", "").strip(),
            "is_production": request.form.get("is_production", "false") == "true",
            "updated_by": g.user_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            existing = supabase.table("midtrans_settings").select("id").limit(1).execute()
            if existing.data:
                supabase.table("midtrans_settings").update(data).eq("id", existing.data[0]["id"]).execute()
            else:
                supabase.table("midtrans_settings").insert(data).execute()
            log_activity("update", "midtrans_settings", "1", new_data={"merchant_id": data["merchant_id"][:6] + "***"}, user_id=g.user_id)
            flash("Pengaturan Midtrans berhasil disimpan", "success")
        except Exception as e:
            err = str(e)
            current_app.logger.error(f"Midtrans save error: {err}")
            if "relation" in err and "does not exist" in err:
                flash("Tabel midtrans_settings belum ada. Jalankan SQL migration (supabase/_COMPLETE_SETUP.sql) di Supabase SQL Editor.", "error")
            else:
                flash(f"Gagal menyimpan: {failure.sentence(e)}", "error")
        return redirect("/super-admin/midtrans")

    settings = {}
    try:
        res = supabase.table("midtrans_settings").select("*").limit(1).execute()
        if res.data:
            settings = res.data[0]
            # Mask keys for display
            if settings.get("server_key"):
                settings["server_key_display"] = settings["server_key"][:8] + "***" + settings["server_key"][-4:]
            if settings.get("client_key"):
                settings["client_key_display"] = settings["client_key"][:8] + "***" + settings["client_key"][-4:]
    except Exception:
        pass
    return render_template("super_admin/midtrans_settings.html", settings=settings)


# ─── Subscription Plans ───────────────────────────────────────────────

@super_bp.route("/plans")
@_sa_required
def subscription_plans():
    supabase = get_supabase()
    plans = []
    try:
        plans = supabase.table("subscription_plans").select("*").order("sort_order").execute().data or []
    except Exception:
        pass
    # What each plan would take with it, so the trash icon can say so *before* it is
    # pressed instead of answering with a foreign-key violation — and so an operator
    # whose plan is held sees the way out (deactivate) rather than a dead end. Two
    # queries for the whole page, not two per plan.
    usage = plan_cfg.plan_usage_map(supabase, [p.get("id") for p in plans])
    return render_template("super_admin/subscription_plans.html", plans=plans,
                           usage=usage, plan_held=plan_cfg.used_total)


@super_bp.route("/plans/new", methods=["GET", "POST"])
@_sa_required
def plan_new():
    supabase = get_supabase()
    if request.method == "POST":
        data = {
            "name": request.form.get("name", "").strip(),
            "duration_label": request.form.get("duration_label", "").strip(),
            "duration_days": int(request.form.get("duration_days", 0)),
            "price": float(request.form.get("price", 0)),
            "is_active": request.form.get("is_active", "true") == "true",
            "sort_order": int(request.form.get("sort_order", 0)),
        }
        try:
            supabase.table("subscription_plans").insert(data).execute()
            log_activity("create", "subscription_plan", data["name"], new_data=data, user_id=g.user_id)
            flash("Plan berhasil ditambahkan", "success")
        except Exception as e:
            flash(plan_cfg.plan_failure_sentence(e), "error")
        return redirect("/super-admin/plans")
    return render_template("super_admin/subscription_plan_form.html", plan=None)


@super_bp.route("/plans/<int:plan_id>/edit", methods=["GET", "POST"])
@_sa_required
def plan_edit(plan_id):
    supabase = get_supabase()
    if request.method == "POST":
        data = {
            "name": request.form.get("name", "").strip(),
            "duration_label": request.form.get("duration_label", "").strip(),
            "duration_days": int(request.form.get("duration_days", 0)),
            "price": float(request.form.get("price", 0)),
            "is_active": request.form.get("is_active", "true") == "true",
            "sort_order": int(request.form.get("sort_order", 0)),
        }
        try:
            supabase.table("subscription_plans").update(data).eq("id", plan_id).execute()
            log_activity("update", "subscription_plan", str(plan_id), new_data=data, user_id=g.user_id)
            flash("Plan berhasil diperbarui", "success")
        except Exception as e:
            flash(plan_cfg.plan_failure_sentence(e), "error")
        return redirect("/super-admin/plans")

    plan = None
    try:
        res = supabase.table("subscription_plans").select("*").eq("id", plan_id).single().execute()
        plan = res.data
    except Exception:
        pass
    if not plan:
        flash("Plan tidak ditemukan", "error")
        return redirect("/super-admin/plans")
    return render_template("super_admin/subscription_plan_form.html", plan=plan)


@super_bp.route("/plans/<int:plan_id>/delete", methods=["POST"])
@_sa_required
def plan_delete(plan_id):
    """Delete a plan, or say what deleting it would detach — and offer to deactivate.

    ``subscription_plans`` is named by two tables (see ``app/services/
    subscription_plans.py``), so the database refuses a plain delete. This route used
    to hand the operator that refusal verbatim:
    ``Gagal: {'code': '23503', 'details': 'Key (id)=(7) is still referenced...'}`` —
    measured on the running box, where plan 7 is held by two pending payment
    transactions. A number is actionable; a foreign-key code is not.

    Three answers, in the order an operator wants them: **deactivate** (stop offering
    it, ledger untouched), **refuse with the counts** (the default for a held plan),
    and **delete after confirming** (which detaches the references first). A plan
    nothing holds is still deleted in one press, with no ceremony.
    """
    supabase = get_supabase()
    action = (request.form.get("action") or "").strip().lower()

    if action == "deactivate":
        try:
            supabase.table("subscription_plans").update({"is_active": False}) \
                .eq("id", plan_id).execute()
            log_activity("update", "subscription_plan", str(plan_id),
                         new_data={"is_active": False}, user_id=g.user_id)
            flash("Paket dinonaktifkan — riwayat langganan dan pembayarannya tidak "
                  "tersentuh", "success")
        except Exception as e:
            flash(f"Gagal menonaktifkan: {failure.sentence(e)}", "error")
        return redirect("/super-admin/plans")

    usage = plan_cfg.plan_usage(supabase, plan_id)
    detached = plan_cfg.used_total(usage)
    if plan_cfg.usage_confirmation_needed(usage) and request.form.get("confirm") != "1":
        flash(plan_cfg.usage_message(usage), "warning")
        return redirect("/super-admin/plans")

    try:
        if detached:
            # The FK has no ON DELETE, so the pointers have to go first. The rows
            # stay — a plan that no longer exists is not a reason to erase which
            # plan a payment was for beyond the pointer itself.
            for table, _key in plan_cfg.PLAN_HOLDERS:
                supabase.table(table).update({"plan_id": None}) \
                    .eq("plan_id", plan_id).execute()
        supabase.table("subscription_plans").delete().eq("id", plan_id).execute()
        log_activity("delete", "subscription_plan", str(plan_id),
                     new_data={"detached_rows": detached}, user_id=g.user_id)
        if detached:
            flash(f"Paket dihapus; {detached} baris dilepas dari paket ini dan tetap "
                  f"ada", "success")
        else:
            flash("Plan berhasil dihapus", "success")
    except Exception as e:
            # A reference this list does not know about — a constraint added on the
            # box, or a table no file in this repository declares — still reaches the
            # operator as a sentence naming that table, never as the payload.
            flash(plan_cfg.plan_failure_sentence(e), "error")
    return redirect("/super-admin/plans")


# ─── Trial Settings ───────────────────────────────────────────────────
#
# One row, so the page is a real settings page only if it can say three things
# the old form could not: what the value currently *is*, whether it is something
# an operator set or the built-in default (the old page rendered the default as
# if it were saved), and how to stop configuring it at all. All three live in the
# service; this route is the RBAC-guarded door onto it.
#
#   GET                read    — value, its source, who set it, and the history
#   POST action=save   create/update — validated, then stored
#   POST action=reset  delete — removes the override, the default applies again

@super_bp.route("/trial-settings", methods=["GET", "POST"])
@_sa_required
def trial_settings():
    supabase = get_supabase()
    if request.method == "POST":
        action = (request.form.get("action") or "save").strip().lower()
        if action == "reset":
            if trial_settings_reset(supabase, g.user_id):
                flash(f"Pengaturan trial dihapus. Sekolah baru kembali mendapat "
                      f"{trial_cfg.DEFAULT_TRIAL_DAYS} hari bawaan.", "success")
            else:
                flash("Gagal menghapus pengaturan trial", "error")
            return redirect("/super-admin/trial-settings")

        try:
            days = trial_cfg.parse_days(request.form.get("trial_days"))
        except ValueError as e:
            # The bounds are named in the refusal, because "gagal" on its own
            # leaves an operator guessing what the field accepts.
            flash(f"Gagal: {failure.sentence(e)}. Masukkan angka antara "
                  f"{trial_cfg.MIN_TRIAL_DAYS} dan {trial_cfg.MAX_TRIAL_DAYS} hari.", "error")
            return redirect("/super-admin/trial-settings")
        try:
            trial_cfg.save(days, g.user_id, supabase=supabase)
            log_activity("update", "trial_settings", "1",
                         new_data={"trial_days": days}, user_id=g.user_id)
            flash(f"Masa trial diubah ke {days} hari", "success")
        except Exception as e:
            flash(f"Gagal: {failure.sentence(e)}", "error")
        return redirect("/super-admin/trial-settings")

    return render_template(
        "super_admin/trial_settings.html",
        trial=trial_cfg.describe(supabase),
        history=_trial_settings_history(),
        trial_min=trial_cfg.MIN_TRIAL_DAYS,
        trial_max=trial_cfg.MAX_TRIAL_DAYS,
        trial_default=trial_cfg.DEFAULT_TRIAL_DAYS,
    )


def _trial_settings_history(limit: int = 8) -> list:
    """The last few changes to this setting, newest first.

    The audit log already holds them (the write above is what puts them there),
    and reading it back is the difference between a settings page and a settings
    form: "who shortened every new school's trial to 3 days" is answerable from
    this page instead of from the database. A missing log is an empty list, never
    an error — the setting itself must not depend on the log being readable.
    """
    try:
        return fetch_audit_logs(entity_type="trial_settings", limit=limit) or []
    except Exception:
        return []


def trial_settings_reset(supabase, user_id) -> bool:
    """Delete the override and record it. Kept as a named step so the audit entry
    and the deletion cannot drift apart — an unlogged delete is the change nobody
    can find later."""
    removed = trial_cfg.reset(supabase=supabase)
    if removed:
        try:
            log_activity("delete", "trial_settings", "1",
                         old_data={"action": "reset_to_default"}, user_id=user_id)
        except Exception:
            pass
    return removed


# ─── Payment Fee Settings ───────────────────────────────────────────────

@super_bp.route("/payment-fee-settings", methods=["GET", "POST"])
@_sa_required
def payment_fee_settings():
    supabase = get_supabase()
    if request.method == "POST":
        cfg = {
            "fee_flat": int(request.form.get("fee_flat", 0)),
            "fee_percent": float(request.form.get("fee_percent", 0)),
            "fee_note": request.form.get("fee_note", "").strip(),
        }
        try:
            existing = supabase.table("school_settings").select("id").eq("id", 1).execute()
            if existing.data:
                supabase.table("school_settings").update({"payment_fee_config": cfg}).eq("id", 1).execute()
            else:
                supabase.table("school_settings").insert({"id": 1, "payment_fee_config": cfg}).execute()
            log_activity("update", "payment_fee_settings", "1", new_data=cfg, user_id=g.user_id)
            flash("Pengaturan biaya admin berhasil disimpan", "success")
        except Exception as e:
            flash(f"Gagal: {failure.sentence(e)}", "error")
        return redirect("/super-admin/payment-fee-settings")

    fee_config = {"fee_flat": 4000, "fee_percent": 0, "fee_note": "Biaya admin Rp 4.000 (transfer bank)"}
    try:
        res = supabase.table("school_settings").select("payment_fee_config").eq("id", 1).single().execute()
        if res.data and res.data.get("payment_fee_config"):
            fee_config = res.data["payment_fee_config"]
    except Exception:
        pass
    return render_template("super_admin/payment_fee_settings.html", fee_config=fee_config)


# ─── Pricing Settings ───────────────────────────────────────────────────

@super_bp.route("/pricing-settings", methods=["GET", "POST"])
@_sa_required
def pricing_settings():
    supabase = get_supabase()
    if request.method == "POST":
        model = request.form.get("pricing_model", "flat")
        tiers_raw = request.form.get("tiers", "[]")
        try:
            tiers = json.loads(tiers_raw)
        except (json.JSONDecodeError, TypeError):
            tiers = []
        config = {"model": model, "tiers": tiers}
        try:
            existing = supabase.table("school_settings").select("id").eq("id", 1).execute()
            if existing.data:
                supabase.table("school_settings").update({"pricing_config": config}).eq("id", 1).execute()
            else:
                supabase.table("school_settings").insert({"id": 1, "pricing_config": config}).execute()
            log_activity("update", "pricing_settings", "1", new_data=config, user_id=g.user_id)
            flash("Pengaturan pricing berhasil disimpan", "success")
        except Exception as e:
            flash(f"Gagal: {failure.sentence(e)}", "error")
        return redirect("/super-admin/pricing-settings")

    config = {"model": "flat", "tiers": []}
    try:
        res = supabase.table("school_settings").select("pricing_config").eq("id", 1).single().execute()
        if res.data and res.data.get("pricing_config"):
            config = res.data["pricing_config"]
    except Exception:
        pass
    # Get total schools count for reference
    schools_total = _safe_count(supabase, "schools")
    return render_template("super_admin/pricing_settings.html", config=config, schools_total=schools_total)


# ─── Activation Code Management ─────────────────────────────────────────

@super_bp.route("/activation-codes")
@_sa_required
def activation_codes():
    supabase = get_supabase()
    q = request.args.get("q", "")
    schools = []
    try:
        data = supabase.table("schools").select("id, name, npsn, status").order("name").execute().data or []
        for s in data:
            # Get latest subscription
            sub = supabase.table("school_subscriptions") \
                .select("status, activation_code, subscription_start, subscription_end, subscription_plans!left(name)") \
                .eq("school_id", s["id"]) \
                .order("created_at", desc=True) \
                .limit(1) \
                .execute()
            s["subscription"] = sub.data[0] if sub.data else {}
            # Get latest payment transaction
            tx = supabase.table("payment_transactions") \
                .select("order_id, gross_amount, status, activation_code, created_at") \
                .eq("school_id", s["id"]) \
                .order("created_at", desc=True) \
                .limit(1) \
                .execute()
            s["last_transaction"] = tx.data[0] if tx.data else {}
        if q:
            data = [s for s in data if q.lower() in (s.get("name", "") + s.get("npsn", "")).lower()]
        schools = data
    except Exception as e:
        current_app.logger.error(f"Activation codes error: {e}")
    return render_template("super_admin/activation_codes.html", schools=schools, q=q)


@super_bp.route("/activation-codes/<school_id>/regenerate", methods=["POST"])
@_sa_required
def regenerate_activation_code(school_id):
    supabase = get_supabase()
    try:
        from app.services.midtrans_service import generate_activation_code
        code = generate_activation_code()
        supabase.table("school_subscriptions").update({
            "activation_code": code,
        }).eq("school_id", school_id).eq("status", "active").execute()
        log_activity("regenerate_activation_code", "school", school_id, new_data={"code": code}, user_id=g.user_id)
        flash(f"Kode aktivasi baru: {code}", "success")
    except Exception as e:
        flash(f"Gagal: {failure.sentence(e)}", "error")
    return redirect("/super-admin/activation-codes")


@super_bp.route("/activation-codes/<school_id>/send-code", methods=["POST"])
@_sa_required
def send_activation_code(school_id):
    """Trigger activation for a school that paid but hasn't activated yet."""
    supabase = get_supabase()
    try:
        # Find latest successful payment without activation
        tx = supabase.table("payment_transactions") \
            .select("*") \
            .eq("school_id", school_id) \
            .eq("status", "success") \
            .is_("activation_code", "null") \
            .order("created_at", desc=True) \
            .limit(1) \
            .execute()
        if tx.data:
            tx_data = tx.data[0]
            from app.services.midtrans_service import _activate_subscription
            _activate_subscription(school_id, tx_data["plan_id"], tx_data["order_id"], supabase)
            # Refresh to get the code
            sub = supabase.table("school_subscriptions") \
                .select("activation_code") \
                .eq("school_id", school_id) \
                .order("created_at", desc=True) \
                .limit(1) \
                .execute()
            code = sub.data[0]["activation_code"] if sub.data else "-"
            flash(f"Langganan diaktifkan! Kode: {code}", "success")
        else:
            # No pending activation - just generate code
            from app.services.midtrans_service import generate_activation_code
            code = generate_activation_code()
            flash(f"Kode aktivasi (cadangan): {code}", "info")
    except Exception as e:
        flash(f"Gagal: {failure.sentence(e)}", "error")
    return redirect("/super-admin/activation-codes")


@super_bp.route("/activation-codes/generate", methods=["POST"])
@_sa_required
def generate_code_by_npsn():
    supabase = get_supabase()
    npsn = request.form.get("npsn", "").strip()
    if not npsn:
        flash("Masukkan NPSN", "error")
        return redirect("/super-admin/activation-codes")

    try:
        school = supabase.table("schools").select("id, name, npsn").eq("npsn", npsn).single().execute()
        school = school.data
    except Exception:
        flash(f"Sekolah dengan NPSN {npsn} tidak ditemukan", "error")
        return redirect("/super-admin/activation-codes")

    school_id = school["id"]

    from app.services.midtrans_service import generate_activation_code
    code = generate_activation_code()

    npsn_short = npsn if npsn else "0000"
    supabase.table("payment_transactions").insert({
        "school_id": school_id,
        "plan_id": _latest_plan_for_school(supabase, school_id),
        "order_id": f"CSH-{npsn_short}-{datetime.now(timezone.utc).strftime('%y%m%d%H%M%S')}-{secrets.randbelow(9000)+1000}",
        "gross_amount": 0,
        "status": "cash",
        "activation_code": code,
        "payment_type": "cash",
    }).execute()

    flash(f"✅ Generate untuk {school['name']} (NPSN: {npsn}): {code}", "success")
    return redirect("/super-admin/activation-codes")


def _latest_plan_for_school(supabase, school_id):
    """The plan the school last chose, so a manual activation records it.

    A school that picked a plan online but paid in cash is the common case here:
    the pending Midtrans transaction carries the plan. Returning ``None`` (the
    school never chose one) is honest, and the caller then grants a paid tier from
    that fact rather than the free trial's.
    """
    try:
        res = supabase.table("payment_transactions") \
            .select("plan_id, created_at") \
            .eq("school_id", school_id) \
            .order("created_at", desc=True) \
            .limit(10) \
            .execute()
    except Exception:
        return None
    for row in (res.data or []):
        if row.get("plan_id") is not None:
            return row["plan_id"]
    return None


@super_bp.route("/activation-codes/<school_id>/activate-cash", methods=["POST"])
@_sa_required
def activate_cash(school_id):
    supabase = get_supabase()
    try:
        from app.services.midtrans_service import generate_activation_code
        from app.services.subscription_service import (subscription_end,
                                                       tier_for_duration_days,
                                                       tier_for_manual_activation)
        code = generate_activation_code()

        school = supabase.table("schools").select("name, npsn").eq("id", school_id).single().execute()
        school_name = school.data.get("name", "") if school.data else ""
        npsn = school.data.get("npsn", "") if school.data else ""

        # What the school actually bought: the plan on its latest transaction,
        # falling back to the lowest *paid* tier when it never chose one. The row
        # used to carry neither, so an active cash subscription resolved as trial.
        plan_id = _latest_plan_for_school(supabase, school_id)
        plan_days = None
        if plan_id is not None:
            try:
                pr = supabase.table("subscription_plans").select("duration_days").eq("id", plan_id).limit(1).execute()
                if pr.data:
                    plan_days = pr.data[0].get("duration_days")
            except Exception:
                plan_days = None
        tier = tier_for_duration_days(plan_days) if plan_id is not None else tier_for_manual_activation()

        supabase.table("payment_transactions").insert({
            "school_id": school_id,
            "plan_id": plan_id,
            "order_id": f"CSH-{npsn}-{datetime.now(timezone.utc).strftime('%y%m%d%H%M%S')}-{secrets.randbelow(9000)+1000}",
            "gross_amount": 0,
            "status": "cash",
            "activation_code": code,
            "payment_type": "cash",
        }).execute()

        now = datetime.now(timezone.utc)
        trial_days = trial_cfg.get_trial_days(supabase)

        # The plan's length, or the documented year when no plan recorded one.
        # This used to stay NULL for a cash activation with no readable plan, so
        # the subscription never expired; the online path had always defaulted to
        # a year, and the two disagreed.
        sub_end = subscription_end(now, plan_days)

        supabase.table("school_subscriptions").insert({
            "school_id": school_id,
            "plan_id": plan_id,
            "tier": tier,
            "status": "active",
            "trial_days": trial_days,
            "trial_start": now.isoformat(),
            "trial_end": trial_cfg.days_until(now, trial_days).isoformat(),
            "subscription_start": now.isoformat(),
            "subscription_end": sub_end.isoformat() if sub_end else None,
            "activation_code": code,
        }).execute()

        log_activity("activate_cash", "school", school_id, new_data={"code": code}, user_id=g.user_id)
        flash(f"✅ Cash aktif! Kode: {code}", "success")
    except Exception as e:
        flash(f"Gagal cash aktivasi: {failure.sentence(e)}", "error")
    return redirect("/super-admin/activation-codes")


# ─── NPSN Data Reset (Super Admin) ──────────────────────────────────────

@super_bp.route("/reset-school-data", methods=["GET", "POST"])
@_sa_required
def reset_school_data():
    supabase = get_supabase()
    school = None
    if request.method == "POST":
        npsn = request.form.get("npsn", "").strip()
        confirm = request.form.get("confirm", "") == "YA"
        if not npsn:
            flash("Masukkan NPSN", "error")
            return redirect("/super-admin/reset-school-data")
        if not confirm:
            flash("Ketik 'YA' untuk konfirmasi", "error")
            return redirect("/super-admin/reset-school-data")

        try:
            sch = supabase.table("schools").select("id, name, npsn").eq("npsn", npsn).single().execute()
            school = sch.data
        except Exception:
            flash(f"Sekolah dengan NPSN {npsn} tidak ditemukan", "error")
            return redirect("/super-admin/reset-school-data")

        school_id = school["id"]
        deleted = {"submissions": 0, "exams": 0, "students": 0, "teachers": 0, "transactions": 0, "subscriptions": 0}

        try:
            # 1. Delete submissions for all exams in this school
            exam_ids = supabase.table("exams").select("id").eq("school_id", school_id).execute().data or []
            eids = [e["id"] for e in exam_ids]
            if eids:
                for eid in eids:
                    res = supabase.table("submissions").delete().eq("exam_id", eid).execute()
                    deleted["submissions"] += len(res.data or [])
                # 2. Delete exams
                for eid in eids:
                    for tbl in ["violation_logs", "exam_access_codes", "analytics_cache"]:
                        supabase.table(tbl).delete().eq("exam_id", eid).execute()
                    supabase.table("exams").delete().eq("id", eid).execute()
                    deleted["exams"] += 1

            # 3. Delete teacher_assignments
            supabase.table("teacher_assignments").delete().eq("school_id", school_id).execute()
            invalidate_school(school_id)

            # 4. Get and delete teacher profiles
            teachers = supabase.table("profiles").select("id").eq("school_id", school_id).eq("role", "guru").execute().data or []
            for t in teachers:
                try:
                    supabase.auth.admin.delete_user(t["id"])
                except:
                    pass
                supabase.table("teachers").delete().eq("id", t["id"]).execute()
                supabase.table("profiles").delete().eq("id", t["id"]).execute()
                deleted["teachers"] += 1

            # 5. Get and delete student profiles
            students = supabase.table("profiles").select("id").eq("school_id", school_id).eq("role", "murid").execute().data or []
            for st in students:
                try:
                    supabase.auth.admin.delete_user(st["id"])
                except:
                    pass
                supabase.table("students").delete().eq("id", st["id"]).execute()
                supabase.table("profiles").delete().eq("id", st["id"]).execute()
                deleted["students"] += 1

            # 6. Delete admin sekolah profile
            admins = supabase.table("profiles").select("id").eq("school_id", school_id).eq("role", "admin_sekolah").execute().data or []
            for a in admins:
                try:
                    supabase.auth.admin.delete_user(a["id"])
                except:
                    pass
                supabase.table("profiles").delete().eq("id", a["id"]).execute()

            # 7. Delete payment transactions and subscriptions
            res = supabase.table("payment_transactions").delete().eq("school_id", school_id).execute()
            deleted["transactions"] = len(res.data or [])
            res = supabase.table("school_subscriptions").delete().eq("school_id", school_id).execute()
            deleted["subscriptions"] = len(res.data or [])

            # 8. Delete classes, subjects, school_years
            supabase.table("classes").delete().eq("school_id", school_id).execute()
            supabase.table("subjects").delete().eq("school_id", school_id).execute()
            supabase.table("school_years").delete().eq("school_id", school_id).execute()

            # 9. Delete school
            supabase.table("schools").delete().eq("id", school_id).execute()

            log_activity("reset_school_data", "school", school_id, new_data={"npsn": npsn, "deleted": deleted}, user_id=g.user_id)
            flash(f"✅ Data sekolah {school['name']} (NPSN: {npsn}) berhasil di-reset. {deleted}", "success")
            return redirect("/super-admin/reset-school-data")

        except Exception as e:
            current_app.logger.error(f"Reset school data error: {e}")
            flash(f"Gagal: {failure.sentence(e)}", "error")
            return redirect("/super-admin/reset-school-data")

    return render_template("super_admin/reset_school_data.html", school=school)


@super_bp.route("/whatsapp-settings", methods=["GET", "POST"])
@_sa_required
def whatsapp_settings():
    supabase = get_supabase()
    if request.method == "POST":
        number = request.form.get("whatsapp_number", "").strip()
        try:
            existing = supabase.table("school_settings").select("id").eq("id", 1).execute()
            if existing.data:
                supabase.table("school_settings").update({"whatsapp_number": number}).eq("id", 1).execute()
            else:
                supabase.table("school_settings").insert({"id": 1, "whatsapp_number": number}).execute()
            log_activity("update", "whatsapp_settings", "1", new_data={"number": number}, user_id=g.user_id)
            flash("Nomor WhatsApp berhasil disimpan", "success")
        except Exception as e:
            flash(f"Gagal: {failure.sentence(e)}", "error")
        return redirect("/super-admin/whatsapp-settings")

    number = ""
    try:
        res = supabase.table("school_settings").select("whatsapp_number").eq("id", 1).single().execute()
        if res.data:
            number = res.data.get("whatsapp_number", "")
    except Exception:
        pass
    return render_template("super_admin/whatsapp_settings.html", number=number)


# ─── FILE MANAGEMENT ────────────────────────────────

@super_bp.route("/file-management", methods=["GET", "POST"])
@_sa_required
def file_management():
    supabase = get_supabase()
    local_base = os.path.join(current_app.root_path, "static", "uploads", "exams")

    # ── Collect storage stats ──
    local_exams = []
    local_total = 0
    if os.path.isdir(local_base):
        for eid in os.listdir(local_base):
            edir = os.path.join(local_base, eid)
            if not os.path.isdir(edir):
                continue
            size = sum(f.stat().st_size for f in os.scandir(edir) if f.is_file())
            count = len([f for f in os.scandir(edir) if f.is_file()])
            local_total += size
            local_exams.append({"exam_id": eid, "files": count, "size": size, "size_mb": round(size / 1048576, 2)})
    local_exams.sort(key=lambda x: x["exam_id"])

    # Supabase storage stats
    sb_total = 0
    try:
        top = supabase.storage.from_("exam-pdfs").list()
        for item in top or []:
            name = item.get("name", "")
            if not name or name == "." or name == "..":
                continue
            sb_total += 1
            try:
                sub = supabase.storage.from_("exam-pdfs").list(name)
                sb_total += len([s for s in sub or [] if s.get("name") and s["name"] not in (".","..")])
            except Exception:
                pass
    except Exception:
        pass

    # Real DB size — estimate from row counts
    db_size_mb = 0.5
    db_limit = 500
    try:
        total_bytes = 0
        for tbl in ["profiles", "exams", "submissions", "schools", "classes", "teachers", "students", "audit_logs", "violation_logs"]:
            res = supabase.table(tbl).select("id", count="exact").execute()
            cnt = res.count or 0
            # Estimate ~2KB per row average
            total_bytes += cnt * 2048
        db_size_mb = round(total_bytes / 1048576, 1)
        if db_size_mb < 0.5:
            db_size_mb = 0.5
    except Exception:
        db_size_mb = 0.5
    db_pct = round(db_size_mb / db_limit * 100, 1) if db_limit > 0 else 0

    # Schools list for download
    schools = []
    try:
        schools = supabase.table("schools").select("id, name, npsn").order("name").execute().data or []
    except Exception:
        pass

    # ── Actions ──
    if request.method == "POST":
        action = request.form.get("action", "")

        # Migrate local PDFs to Supabase
        if action == "migrate":
            migrated = 0
            for eid in os.listdir(local_base):
                edir = os.path.join(local_base, eid)
                if not os.path.isdir(edir):
                    continue
                for fname in os.listdir(edir):
                    fpath = os.path.join(edir, fname)
                    if not os.path.isfile(fpath):
                        continue
                    with open(fpath, "rb") as fh:
                        data = fh.read()
                    spath = f"{eid}/{fname}"
                    try:
                        supabase.storage.from_("exam-pdfs").upload(spath, data, {"content-type": "image/png", "upsert": "true"})
                        migrated += 1
                    except Exception:
                        pass
            # Update exam records to point to Supabase
            try:
                supabase_url = current_app.config.get("SUPABASE_URL", "").rstrip("/")
                if "/rest/v1" in supabase_url:
                    supabase_url = supabase_url.split("/rest/v1")[0]
                for e in local_exams:
                    eid = e["exam_id"]
                    new_urls = []
                    for i in range(1, e["files"] + 1):
                        new_urls.append(f"{supabase_url}/storage/v1/object/public/exam-pdfs/{eid}/page_{i:03d}.png")
                    supabase.table("exams").update({"pdf_page_urls": new_urls}).eq("id", eid).execute()
            except Exception:
                pass
            flash(f"✅ {migrated} file berhasil dipindahkan ke Supabase Storage", "success")
            return redirect("/super-admin/file-management")

        # Delete local files for an exam
        elif action == "delete_local":
            exam_id = request.form.get("exam_id", "")
            edir = os.path.join(local_base, exam_id)
            if os.path.isdir(edir):
                import shutil
                shutil.rmtree(edir)
                flash(f"✅ File lokal exam {exam_id[:8]}... dihapus", "success")
            return redirect("/super-admin/file-management")

        # Clear ALL local exam files
        elif action == "clear_local":
            import shutil
            count = 0
            if os.path.isdir(local_base):
                for eid in os.listdir(local_base):
                    edir = os.path.join(local_base, eid)
                    if os.path.isdir(edir):
                        shutil.rmtree(edir)
                        count += 1
            flash(f"✅ {count} folder exam dihapus dari VPS", "success")
            return redirect("/super-admin/file-management")

        # Clear Supabase Storage bucket
        elif action == "clear_storage":
            try:
                from app.services.pdf_service import _ensure_bucket
                _ensure_bucket(supabase)
                deleted = 0
                # List all items recursively using Supabase prefix search
                prefixes = [""]
                while prefixes:
                    pfx = prefixes.pop(0)
                    items = supabase.storage.from_("exam-pdfs").list(pfx)
                    for item in items or []:
                        name = item.get("name", "")
                        if not name:
                            continue
                        full = f"{pfx}/{name}" if pfx else name
                        # Check if it's a directory (has children)
                        try:
                            children = supabase.storage.from_("exam-pdfs").list(full)
                            if children and len(children) > 0:
                                prefixes.append(full)
                                continue
                        except Exception:
                            pass
                        # It's a file — remove it
                        try:
                            supabase.storage.from_("exam-pdfs").remove([full])
                            deleted += 1
                        except Exception:
                            pass
                    # Remove empty directories
                    if pfx:
                        try:
                            supabase.storage.from_("exam-pdfs").remove([pfx])
                        except Exception:
                            pass
                flash(f"✅ {deleted} file dihapus dari Supabase Storage", "success")
            except Exception as e:
                flash(f"Error: {failure.sentence(e)}", "error")
            return redirect("/super-admin/file-management")

        # Reset one school's exam history — chosen by NPSN, like reset-school-data.
        elif action == "reset_exam_data":
            npsn = request.form.get("npsn", "").strip()
            if not npsn:
                flash("Pilih sekolah (NPSN) yang riwayat ujiannya akan dihapus.", "error")
                return redirect("/super-admin/file-management")
            school_ids = school_ids_for_npsns(supabase, [npsn])
            if not school_ids:
                flash(f"Sekolah dengan NPSN {npsn} tidak ditemukan. Tidak ada yang dihapus.", "error")
                return redirect("/super-admin/file-management")
            # Assessment tables only, and never `audit_logs`: that is the
            # platform's own record of who did what, it carries no school_id to
            # scope it by, and the log entry for this very deletion belongs in it.
            report = clear_schools(
                supabase, school_ids,
                school_tables=("exams",), exam_tables=EXAM_TABLES)
            if report["errors"]:
                flash(f"⚠️ Sebagian berhasil. Gagal: {', '.join(report['errors'][:3])}", "warning")
            else:
                flash(f"✅ Riwayat ujian NPSN {npsn} dihapus "
                      f"({report['cleared']} tabel). Sekolah lain tidak tersentuh.", "success")
            log_activity("reset_exam_data", "school", school_ids[0],
                         new_data={"npsn": npsn, "cleared": report["cleared"]},
                         user_id=g.user_id)
            invalidate_school(school_ids[0])
            return redirect("/super-admin/file-management")

        # ── Per-School Actions ──
        elif action == "delete_school_local":
            school_id = request.form.get("school_id", "")
            if os.path.isdir(local_base):
                try:
                    exam_ids = [e["id"] for e in supabase.table("exams").select("id").eq("school_id", school_id).execute().data or []]
                except Exception:
                    exam_ids = []
                deleted = 0
                for eid in exam_ids:
                    edir = os.path.join(local_base, eid)
                    if os.path.isdir(edir):
                        import shutil
                        shutil.rmtree(edir)
                        deleted += 1
                flash(f"✅ {deleted} folder exam dihapus dari VPS untuk sekolah ini", "success")
            return redirect("/super-admin/file-management")

        elif action == "delete_school_exam_data":
            school_id = request.form.get("school_id", "")
            # Same scoped primitive as the NPSN form above: clear every table that
            # hangs off the school's exams, not just two of them — a submission
            # and a violation log were being removed while the access codes and
            # analytics rows that named the same exam were left behind.
            report = clear_schools(
                supabase, [school_id],
                school_tables=("exams",), exam_tables=EXAM_TABLES)
            if report["errors"]:
                flash(f"⚠️ Sebagian berhasil. Gagal: {', '.join(report['errors'][:3])}", "warning")
            else:
                flash("✅ Riwayat ujian sekolah ini dihapus (data master aman)", "success")
            invalidate_school(school_id)
            return redirect("/super-admin/file-management")

    return render_template("super_admin/file_management.html",
                           local_exams=local_exams, local_total=local_total,
                           local_total_mb=round(local_total / 1048576, 2),
                           sb_count=sb_total, schools=schools,
                           db_size_mb=db_size_mb, db_limit=db_limit, db_pct=db_pct)


@super_bp.route("/file-management/download/<school_id>")
@_sa_required
def download_school_zip(school_id):
    """Download ZIP berisi data sekolah + file terkait (JSON, XLSX, TXT)."""
    supabase = get_supabase()
    import io, zipfile

    school = supabase.table("schools").select("*").eq("id", school_id).single().execute().data
    if not school:
        flash("Sekolah tidak ditemukan", "error")
        return redirect("/super-admin/file-management")

    npsn = school.get("npsn", school_id)
    prefix = f"sekolah/{npsn}"

    def _add_json(name, data):
        zf.writestr(f"{prefix}/{name}.json", json.dumps(data, indent=2, default=str, ensure_ascii=False))

    def _add_xlsx(name, data, columns):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = name[:31]
        if data and columns:
            ws.append(list(columns.keys()))
            for row in data:
                ws.append([str(row.get(k, "")) for k in columns.keys()])
        buf_xl = io.BytesIO()
        wb.save(buf_xl)
        zf.writestr(f"{prefix}/{name}.xlsx", buf_xl.getvalue())

    def _add_txt(name, lines):
        zf.writestr(f"{prefix}/{name}.txt", "\n".join(lines))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # 1. School
        _add_json("info", school)
        _add_txt("info", [f"=== Profil Sekolah ===",
                          f"Nama: {school.get('name','')}", f"NPSN: {school.get('npsn','')}",
                          f"Status: {school.get('status','')}"])

        # 2. Teachers
        teachers_raw = supabase.table("teachers").select("*, profiles!inner(full_name, phone)").eq("school_id", school_id).execute().data or []
        teachers_json = []
        teachers_flat = []
        for t in teachers_raw:
            p = t.get("profiles") or {}
            item = {"employee_id": t.get("employee_id",""), "name": p.get("full_name",""),
                    "phone": p.get("phone",""), "subject_id": t.get("subject_id","")}
            teachers_json.append({**t, "name": p.get("full_name",""), "phone": p.get("phone","")})
            teachers_flat.append(item)
        _add_json("guru", teachers_json)
        _add_xlsx("guru", teachers_flat, {"employee_id": "NIP", "name": "Nama", "phone": "No HP"})
        _add_txt("guru", [f"=== Data Guru ({len(teachers_flat)} orang) ==="] +
                 [f"{i+1}. {t['name']} ({t['employee_id']})" for i, t in enumerate(teachers_flat)])

        # 3. Students
        students_raw = supabase.table("students").select("*, profiles!inner(full_name, phone)").eq("school_id", school_id).execute().data or []
        students_json = []
        students_flat = []
        for s in students_raw:
            p = s.get("profiles") or {}
            item = {"nisn": s.get("nisn",""), "name": p.get("full_name",""),
                    "class_id": s.get("class_id",""), "phone": p.get("phone","")}
            students_json.append({**s, "name": p.get("full_name",""), "phone": p.get("phone","")})
            students_flat.append(item)
        _add_json("murid", students_json)
        _add_xlsx("murid", students_flat, {"nisn": "NISN", "name": "Nama", "class_id": "Kelas ID", "phone": "No HP"})
        _add_txt("murid", [f"=== Data Murid ({len(students_flat)} orang) ==="] +
                 [f"{i+1}. {s['name']} ({s.get('nisn','')})" for i, s in enumerate(students_flat)])

        # 4. Classes
        classes = supabase.table("classes").select("*").eq("school_id", school_id).execute().data or []
        _add_json("kelas", classes)
        _add_xlsx("kelas", classes, {"name": "Nama Kelas", "grade_level": "Tingkat"})
        _add_txt("kelas", [f"=== Data Kelas ({len(classes)} kelas) ==="] +
                 [f"{c.get('name','')} - {c.get('grade_level','')}" for c in classes])

        # 5. Exams
        exams = supabase.table("exams").select("*").eq("school_id", school_id).execute().data or []
        _add_json("ujian", exams)
        _add_xlsx("ujian", exams, {"title": "Judul", "subject": "Mapel", "total_questions": "Soal", "status": "Status"})
        _add_txt("ujian", [f"=== Data Ujian ({len(exams)} ujian) ==="] +
                 [f"{e.get('title','')} - {e.get('subject','')} ({e.get('total_questions',0)} soal)" for e in exams])

        # 6. Submissions
        exam_ids = [e["id"] for e in exams]
        submissions = []
        for eid in exam_ids:
            subs = supabase.table("submissions").select("*").eq("exam_id", eid).execute().data or []
            for s in subs:
                s["_exam_id"] = eid
                submissions.append(s)
        _add_json("submission", submissions)
        _add_xlsx("submission", submissions, {"student_id": "Murid ID", "score": "Skor", "final_score": "Nilai Akhir", "status": "Status"})
        _add_txt("submission", [f"=== Data Submission ({len(submissions)} submission) ==="] +
                 [f"- Murid {s.get('student_id','')}: skor {s.get('score','-')}, final {s.get('final_score','-')} ({s.get('status','')})" for s in submissions])

    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"scangrade_{npsn}.zip")


# ── OMR Test Suite ──

@super_bp.route("/omr-test")
@_sa_required
def omr_test_page():
    """Super Admin OMR test dashboard.

    The exam list is rendered here rather than fetched. The page used to fill its
    batch dropdown from `/api/exams/list`, an endpoint no blueprint defines: the
    404 was swallowed by a `.catch()`, so the select held nothing but "no grading"
    for ever. A batch run then graded nothing and the "average score" card could
    never leave "-", with no error anywhere to explain either.
    """
    supabase = get_supabase()
    try:
        # Retried, because this read fails transiently (`Server disconnected`,
        # measured 4 of 10 identical calls) and the failure used to be invisible.
        exams = read_with_retry(lambda: supabase.table("exams")
                                .select("id,title,total_questions")
                                .order("created_at", desc=True)
                                .limit(200)
                                .execute()).data or []
    except Exception:
        # A test bench that cannot list exams still tests scans; the scan paths
        # below need no exam at all. `None` rather than `[]` so the page can say
        # the list could not be read instead of implying there is nothing to list.
        exams = None
    return render_template("super_admin/omr_test.html", exams=exams)


@super_bp.route("/api/omr-test/batch", methods=["POST"])
@_sa_required
def omr_test_batch():
    """Upload multiple LJK images for batch testing."""
    files = request.files.getlist("images")
    exam_id = request.form.get("exam_id", "")
    total_questions = int(request.form.get("total_questions", 50))

    if not files:
        return jsonify({"error": "Tidak ada file"}), 400

    results = []
    for f in files:
        raw = f.read()
        from app.services.omr_service import process_scan
        try:
            result = process_scan(raw, total_questions=total_questions, preprocess=True)

            # Grade if exam_id
            score = None
            correct = None
            unkeyed = None
            if exam_id and "error" not in result:
                from app.utils.auth import get_supabase
                # `question_types` rides along with the key, and the shared grader
                # says what is right: comparing letters here is what made a
                # true/false or matching question unscorable on a scanned sheet.
                # `total_questions` rides along too, because it is the denominator:
                # this bench divided by the number of answers the *key* had, so a
                # half-keyed exam scored 100 while the pupil's own result page — and
                # the scanner that feeds it — scored the same sheet out of the paper.
                exam = get_supabase().table("exams").select("answer_key,question_types,question_scoring,total_questions").eq("id", exam_id).single().execute().data
                if exam and exam.get("answer_key"):
                    key = exam["answer_key"]
                    if isinstance(key, str):
                        key = json.loads(key)
                    qtypes = exam.get("question_types") or {}
                    if isinstance(qtypes, str):
                        qtypes = json.loads(qtypes)
                    scoring = exam.get("question_scoring") or {}
                    if isinstance(scoring, str):
                        scoring = json.loads(scoring)
                    detected = result.get("answers", {})
                    paper = int(exam.get("total_questions") or 0) or total_questions
                    objective = objective_result(qtypes, key, detected, paper, scoring)
                    correct = objective.correct
                    score = objective.score
                    unkeyed = len(objective.unkeyed)

            results.append({
                "filename": f.filename,
                "nisn": result.get("nisn", "?"),
                "nisn_conf": result.get("nisn_confidence", 0),
                "detected": result.get("detected", 0),
                "total": total_questions,
                "avg_conf": result.get("avg_confidence", 0),
                "needs_review": len(result.get("needs_review", [])),
                "score": score,
                # How many objective questions the key does not answer, so a sheet
                # that looks perfect does not read as a scanner fault when the paper
                # is only partly marked.
                "unkeyed": unkeyed,
                "correct": correct,
                "error": result.get("error"),
            })
        except Exception as e:
            results.append({"filename": f.filename, "error": str(e)[:200]})

    # Aggregate stats
    total = len(results)
    errors = sum(1 for r in results if r.get("error"))
    ok = [r for r in results if not r.get("error")]
    avg_conf = round(sum(r.get("avg_conf", 0) for r in ok) / max(len(ok), 1), 3)
    total_review = sum(r.get("needs_review", 0) for r in ok)
    nisn_ok = sum(1 for r in ok if r.get("nisn", "?").count("?") == 0)
    scores = [r.get("score", 0) or 0 for r in ok if r.get("score") is not None]

    return jsonify({
        "total": total, "errors": errors,
        "avg_confidence": avg_conf,
        "needs_review_total": total_review,
        "nisn_accuracy": round(nisn_ok / max(len(ok), 1) * 100, 1),
        "avg_score": round(sum(scores) / max(len(scores), 1), 1) if scores else None,
        "results": results,
    })


@super_bp.route("/api/omr-test/single", methods=["POST"])
@_sa_required
def omr_test_single():
    """Test a single LJK image and return debug visualization."""
    file = request.files.get("image")
    total_questions = int(request.form.get("total_questions", 50))

    if not file:
        return jsonify({"error": "No file"}), 400

    raw = file.read()
    from app.services.omr_service import process_scan, load_image, find_registration_marks, draw_debug_image

    result = process_scan(raw, total_questions=total_questions, preprocess=True)

    # Debug image
    img = load_image(raw)
    if img is not None:
        corners = find_registration_marks(img)
        debug = draw_debug_image(img, corners, result.get("answers"))
        import base64
        result["debug_image"] = base64.b64encode(debug).decode()

    return jsonify(result)


@super_bp.route("/api/omr-test/calibrate", methods=["POST"])
@_sa_required
def omr_test_calibrate():
    """Upload reference LJK with known answers to calibrate geometry."""
    file = request.files.get("image")
    ground_truth = request.form.get("ground_truth", "{}")
    total_questions = int(request.form.get("total_questions", 50))

    if not file:
        return jsonify({"error": "No file"}), 400

    if isinstance(ground_truth, str):
        ground_truth = json.loads(ground_truth)

    raw = file.read()
    from app.services.omr_service import process_scan

    # Test with current geometry
    result = process_scan(raw, total_questions=total_questions, preprocess=True)
    if "error" in result:
        # Returned rather than treated as an empty read. A calibration tool exists
        # to explain why a sheet did not scan, and "0 of 50 matched" explains
        # nothing — it is the same answer a blank sheet gives.
        return jsonify(result), 422
    answers = result.get("answers", {})

    matched = 0
    mismatches = []
    for q, expected in ground_truth.items():
        detected = answers.get(q)
        if detected == expected:
            matched += 1
        else:
            mismatches.append({"question": q, "expected": expected, "detected": detected})

    total_gt = len(ground_truth)
    return jsonify({
        "matched": matched,
        "total": total_gt,
        "accuracy": round(matched / max(total_gt, 1) * 100, 1),
        "mismatches": mismatches[:20],
        "nisn": result.get("nisn"),
        "detected": result.get("detected"),
        "avg_confidence": result.get("avg_confidence"),
    })


# ─── Feature Flags ───

@super_bp.route("/feature-flags")
@_sa_required
def feature_flags():
    supabase = get_supabase()
    flags = []
    try:
        flags = supabase.table("feature_flags").select("*").order("name").execute().data or []
    except Exception:
        flash("Tabel feature_flags belum ada. Jalankan migrasi 016.", "warning")
    return render_template("super_admin/feature_flags.html", flags=flags)


@super_bp.route("/api/feature-flags/<flag_id>/toggle", methods=["POST"])
@_sa_required
def toggle_feature_flag(flag_id):
    supabase = get_supabase()
    flag = supabase.table("feature_flags").select("id,enabled,name").eq("id", flag_id).single().execute().data
    if not flag:
        return jsonify({"error": "Flag not found"}), 404
    new_val = not flag["enabled"]
    supabase.table("feature_flags").update({"enabled": new_val}).eq("id", flag_id).execute()
    return jsonify({"success": True, "enabled": new_val, "name": flag["name"]})


# ─── User Management ───

#: The columns the user roster may be ordered by. A name, not an index: the sort
#: arrives in the query string, so it is checked against this table rather than
#: used as a field name — `key=user_supplied` would sort by anything at all, and a
#: name that is not here (or an empty one) simply leaves the list in its own order.
USER_SORTS = {
    "name": lambda u: (u["full_name"] or "").lower(),
    "email": lambda u: (u["email"] or "").lower(),
    "role": lambda u: (u["role"] or "").lower(),
    "status": lambda u: (u["status"] or "").lower(),
    "school": lambda u: (u["school"] or "").lower(),
}


@super_bp.route("/users/manage")
@_sa_required
def user_management():
    supabase = get_supabase()
    q = request.args.get("q", "").strip()
    role = request.args.get("role", "").strip()
    status = request.args.get("status", "").strip()
    school = request.args.get("school", "").strip()
    sort = request.args.get("sort", "").strip()
    if sort not in USER_SORTS:
        sort = ""
    direction = request.args.get("dir", "asc").strip().lower()
    if direction not in ("asc", "desc"):
        direction = "asc"
    page = int(request.args.get("page", 1))
    per_page = 50
    offset = (page - 1) * per_page

    # Every auth user, not the first page of them. `list_users()` answers with a
    # page (50 by default) of a listing this project measures in hundreds, so
    # reading it once showed whichever fifty addresses sorted first — every school
    # admin, teacher and student past that page was invisible, and the page looked
    # complete. See `list_all_auth_users`.
    auth_by_id = {}
    try:
        for u in list_all_auth_users():
            auth_by_id[u.id] = {
                "id": u.id, "email": u.email,
                "created_at": str(u.created_at)[:19] if u.created_at else "",
            }
    except Exception:
        pass

    # Profiles carry the role, status and school, and they travel with the whole
    # auth listing rather than being fetched per page, because the filters and the
    # sort run over the entire set: filtering a slice would filter a slice.
    profile_rows = []
    try:
        start = 0
        while True:
            chunk = (supabase.table("profiles")
                     .select("id,full_name,role,phone,status,school_id,position")
                     .range(start, start + 999).execute().data or [])
            profile_rows.extend(chunk)
            if len(chunk) < 1000:
                break
            start += 1000
    except Exception:
        pass
    prof_map = {p["id"]: p for p in profile_rows}

    school_names = {}
    try:
        for s in (supabase.table("schools").select("id,name").execute().data or []):
            school_names[s["id"]] = s.get("name") or "-"
    except Exception:
        pass

    results = []
    for uid, a in auth_by_id.items():
        email = a["email"] or ""
        if q and q.lower() not in email.lower() and q.lower() not in str(uid)[:12].lower():
            continue
        p = prof_map.get(uid, {})
        sid = p.get("school_id")
        results.append({
            "id": uid,
            "email": a["email"],
            "full_name": p.get("full_name", "-"),
            "role": p.get("role", "-"),
            "phone": p.get("phone", ""),
            "status": p.get("status", "active"),
            "position": p.get("position", "") or "",
            "school_id": sid or "",
            "school": school_names.get(sid, "-"),
        })

    # The menus are filled from the *unfiltered* set, so picking a role or a school
    # cannot remove the others from the list you would use to undo it.
    roles = sorted({u["role"] for u in results if u["role"] and u["role"] != "-"})
    statuses = sorted({u["status"] for u in results if u["status"]})
    schools = sorted({(u["school_id"], u["school"]) for u in results if u["school_id"]},
                     key=lambda pair: pair[1].lower())
    if role:
        results = [u for u in results if u["role"] == role]
    if status:
        results = [u for u in results if u["status"] == status]
    if school:
        results = [u for u in results if u["school_id"] == school]
    if sort:
        results.sort(key=USER_SORTS[sort], reverse=(direction == "desc"))

    total_pages = max(1, -(-len(results) // per_page))
    page_results = results[offset:offset + per_page]

    return render_template("super_admin/user_management.html", users=page_results,
                           q=q, role=role, status=status, school=school,
                           sort=sort, dir=direction,
                           roles=roles, statuses=statuses, schools=schools,
                           page=page, total=len(results), total_pages=total_pages)


@super_bp.route("/api/user/<user_id>/reset-password", methods=["POST"])
@_sa_required
def api_user_reset_password(user_id):
    supabase = get_supabase()
    # `silent=True` matters here: the page's reset button sends the JSON content
    # type with no body, and `get_json()` raises on that — a 400 before this line,
    # so the button's promise never resolved and nothing happened. An absent body
    # and an empty object are the same request: "generate a password for me".
    data = request.get_json(silent=True) or {}
    new_pw = data.get("password") or secrets.token_hex(8)
    supabase.auth.admin.update_user_by_id(user_id, {"password": new_pw})
    return jsonify({"success": True, "password": new_pw})


@super_bp.route("/api/user/<user_id>/update-email", methods=["POST"])
@_sa_required
def api_user_update_email(user_id):
    data = request.get_json(silent=True) or {}
    new_email = data.get("email", "").strip().lower()
    if not new_email or "@" not in new_email:
        return jsonify({"error": "Email tidak valid"}), 400
    supabase = get_supabase()
    supabase.auth.admin.update_user_by_id(user_id, {"email": new_email})
    return jsonify({"success": True, "email": new_email})


@super_bp.route("/api/user/<user_id>/suspend", methods=["POST"])
@_sa_required
def api_user_suspend(user_id):
    supabase = get_supabase()
    supabase.auth.admin.update_user_by_id(user_id, {"ban_duration": "365d"})
    supabase.table("profiles").update({"status": "suspended"}).eq("id", user_id).execute()
    return jsonify({"success": True})


@super_bp.route("/comms")
@_sa_required
def super_admin_comms():
    return render_template("shared/comms.html")


@super_bp.route("/privacy-settings")
@_sa_required
def privacy_settings():
    """Privacy & compliance settings (DPO, PSE, consent)."""
    from app.utils.auth import get_supabase
    supabase = get_supabase()
    settings = {}
    try:
        rows = supabase.table("system_settings").select("key, value").in_("key", ["dpo_contact", "pse_reg_number", "privacy_policy_version", "data_controller_name", "data_controller_email"]).execute().data or []
        for r in rows:
            settings[r["key"]] = r["value"]
    except Exception:
        pass
    return render_template("super_admin/privacy_settings.html", settings=settings)


@super_bp.route("/api/privacy-settings/save", methods=["POST"])
@_sa_required
def api_privacy_settings_save():
    """Save the installation's own settings — DPO contact, PSE number, controller.

    One upsert per key, on `key` (the table's primary key). It used to read
    `select("id")` — a column this table does not have, so every save took the
    `except` branch, and the route answered `{"success": true}` either way. A
    settings page that reports success and stores nothing is worse than one that
    fails: the operator has no reason to look again.
    """
    data = request.get_json() or {}
    supabase = get_supabase()
    allowed = ["dpo_contact", "pse_reg_number", "privacy_policy_version",
               "data_controller_name", "data_controller_email"]
    saved, failed = [], []
    for key, value in data.items():
        if key not in allowed:
            continue
        try:
            supabase.table("system_settings").upsert(
                {"key": key, "value": str(value)}, on_conflict="key"
            ).execute()
            saved.append(key)
        except Exception as exc:
            current_app.logger.error("privacy setting %s not saved: %s", key, exc)
            failed.append(key)
    if failed:
        return jsonify({
            "success": False,
            "error": (
                "Some settings could not be saved: " + ", ".join(failed)
                + ". The `system_settings` table is missing — apply migration 026."
            ),
            "saved": saved,
        }), 500
    return jsonify({"success": True, "saved": saved})


@super_bp.route("/email-settings", methods=["GET", "POST"])
@_sa_required
def email_settings():
    """Where this instance's outbound mailbox is set — without a shell.

    The credential used to live only in ``/opt/scangrade/.env``, whose installer
    line is ``SMTP_PASSWORD=`` (empty), so a hosted box could reach "send the reset
    code" and always fail with no remedy short of root. Resolving it here means the
    one person who owns the mailbox can set it from the panel they already use.

    The password is write-only: it is read for sending and never handed to this
    template, and a blank submit keeps the stored one rather than erasing it.
    """
    from app.services import smtp_settings

    if request.method == "POST":
        data = request.form.to_dict()
        try:
            saved = smtp_settings.save(data)
        except Exception as exc:  # noqa: BLE001 — the operator must see this, not a 500
            current_app.logger.error("SMTP settings not saved: %s", exc)
            flash("smtp_save_failed", "error")
            return redirect("/super-admin/email-settings")
        resolved = smtp_settings.resolve()
        # The password is never echoed into the audit log — only the source that
        # now answers "where does this box's mail come from".
        log_activity("update", "smtp_settings", ",".join(saved) or "none",
                     new_data={"keys": saved, "source": resolved["source"]},
                     user_id=g.user_id)
        flash("smtp_saved", "success")
        return redirect("/super-admin/email-settings")

    from app.services import mail_ledger

    store = smtp_settings.load()
    resolved = smtp_settings.resolve()
    return render_template(
        "super_admin/email_settings.html",
        settings={k: v for k, v in store.items() if k != "smtp_password"},
        configured=resolved["configured"],
        source=resolved["source"],
        password_set=bool((store.get("smtp_password") or "").strip()),
        # What the mailbox *did*, beside what it is configured with. `configured` is
        # `bool(user and password)`: a box holding the wrong app password is configured
        # and broken, and until this card read the ledger that state was invisible to
        # everyone until a user could not get back into their account.
        mail=mail_ledger.snapshot(),
    )


@super_bp.route("/email-settings/test", methods=["POST"])
@_sa_required
def email_settings_test():
    """Send a test message and say exactly what happened.

    Four outcomes map to four sentences on the page, so "sent" can only mean the
    relay accepted the message — never that the button was pressed.
    """
    from app.services import smtp_settings

    target = (request.form.get("test_to") or "").strip()
    if not target:
        target = (smtp_settings.resolve().get("user") or "").strip()
    result = smtp_settings.send_test(target)
    log_activity("create", "smtp_settings_test", result["outcome"], user_id=g.user_id)
    flash(f"smtp_test_{result['outcome']}",
          "success" if result["outcome"] == "sent" else "error")
    return redirect("/super-admin/email-settings")


@super_bp.route("/scanmeet-requests/<request_id>/reject", methods=["POST"])
@_sa_required
def scanmeet_reject_request(request_id):
    from app.routes.scanmeet import reject_request
    try:
        result, code = reject_request(get_supabase(), request_id, g.user_id)
        return jsonify(result), code
    except Exception:
        return jsonify({"error": "Pengajuan belum dapat diperbarui."}), 503


@super_bp.route("/scanmeet-schools", methods=["GET", "POST"])
@_sa_required
def scanmeet_school_licenses():
    """Super Admin licensing by a uniquely resolved NPSN. No automated charge."""
    from datetime import datetime as _datetime, timezone as _timezone
    from app.services import live_school_entitlement as entitlement
    from app.services import livekit_gateway, live_cleanup

    db = get_supabase()
    npsn = (request.values.get("npsn") or "").strip()
    from app.services import scanmeet_admin
    if request.method == "GET":
        from app.routes.scanmeet_rooms import public_event_pages_enabled
        from app.services.live_policy import setting
        return scanmeet_admin.dashboard(db, request.args, render_template,
                                        pilot_npsn=setting(current_app.config, "SCANMEET_ORDINARY_PILOT_NPSN"),
                                        public_event_pages=public_event_pages_enabled())
    incoming = (request.get_json(silent=True) if request.is_json else request.form) or {}
    if incoming.get("action"):
        result, code = scanmeet_admin.mutate(db, incoming, g.user_id, current_app.config, log_activity)
        return jsonify(result), code
    if not re.fullmatch(r"[0-9]{8}", npsn):
        if request.method == "POST":
            return jsonify({"error": "NPSN must contain exactly eight digits"}), 400
        return render_template("super_admin/scanmeet_schools.html", npsn=npsn, school=None, license=None)
    try:
        schools = (db.table("schools").select("id,npsn,name")
                   .eq("npsn", npsn).limit(2).execute().data or [])
        if len(schools) != 1:
            return jsonify({"error": "NPSN not found or not unique"}), 404
        school = schools[0]
        school_id = school["id"]
        rows = (db.table("scanmeet_school_entitlements")
                .select("school_id,enabled,status,valid_until,approved_at")
                .eq("school_id", school_id).limit(1).execute().data or [])
        license_row = rows[0] if rows else None
    except Exception:
        current_app.logger.exception("ScanMeet school license lookup unavailable")
        return jsonify({"error": "License database unavailable (migration 075 required)"}), 503

    if request.method == "GET":
        return render_template("super_admin/scanmeet_schools.html",
                               npsn=npsn, school=school, license=license_row)
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    enabled = payload.get("enabled")
    if enabled in (True, "true", "on", "1"):
        enabled = True
    elif enabled in (False, "false", "off", "0"):
        enabled = False
    else:
        return jsonify({"error": "enabled must be boolean"}), 400
    status = str(payload.get("status") or "disabled").strip()
    valid_until = payload.get("valid_until") or None
    if status not in ("disabled", "trial", "paid", "expired"):
        return jsonify({"error": "Invalid license status"}), 400
    if enabled:
        if status not in ("trial", "paid") or not valid_until:
            return jsonify({"error": "Active license needs trial/paid and expiry"}), 400
        if status == "paid" and str(payload.get("payment_verified") or "").lower() not in ("true", "on", "1"):
            return jsonify({"error": "Paid activation requires payment confirmation"}), 400
        try:
            expiry = _datetime.fromisoformat(str(valid_until).replace("Z", "+00:00"))
            if expiry.tzinfo is None or expiry <= _datetime.now(_timezone.utc):
                raise ValueError("Invalid expiry")
        except (ValueError, TypeError):
            return jsonify({"error": "Expiry must be a future timezone-aware ISO timestamp"}), 400
    else:
        status = "disabled"
        valid_until = None

    entry = {"school_id": school_id, "enabled": enabled, "status": status,
             "valid_until": valid_until, "approved_by": g.user_id,
             "approved_at": _datetime.now(_timezone.utc).isoformat(),
             "updated_at": _datetime.now(_timezone.utc).isoformat()}
    try:
        db.table("scanmeet_school_entitlements").upsert(entry, on_conflict="school_id").execute()
    except Exception:
        current_app.logger.exception("Cannot save ScanMeet license")
        return jsonify({"error": "License could not be saved"}), 503
    try:
        log_activity("update", "scanmeet_school_entitlements", str(school_id),
                     new_data={"npsn": npsn, "enabled": enabled, "status": status,
                               "valid_until": valid_until},
                     user_id=g.user_id)
    except Exception:
        current_app.logger.exception("ScanMeet entitlement audit log failed")
        # Revocation is already stored; do not pretend the change failed.
    revoked = []
    pending = []
    if not enabled:
        try:
            sessions = (db.table("scan_live_sessions")
                        .select("id,room_name,school_id,status")
                        .eq("school_id", school_id).eq("status", "active")
                        .execute().data or [])
            for session in sessions:
                ended = (db.table("scan_live_sessions").update({"status": "ended"})
                         .eq("id", session["id"]).eq("school_id", school_id)
                         .eq("status", "active").execute().data or [])
                if not ended:
                    continue
                revoked.append(session["id"])
                try:
                    livekit_gateway.end_room(current_app.config, session["room_name"])
                except Exception as exc:
                    pending.append(session["id"])
                    try:
                        live_cleanup.enqueue(db, ended[0], reason="school_license_off", error=exc)
                    except Exception:
                        current_app.logger.exception("Live room cleanup debt could not be stored")
        except Exception:
            current_app.logger.exception("ScanMeet school room revocation needs reconciliation")
            return jsonify({"enabled": False, "status": "revoked",
                            "error": "License is OFF; room cleanup requires operator reconciliation",
                            "revoked": revoked, "cleanup_pending": pending}), 202
    return jsonify({"enabled": enabled, "status": status, "npsn": npsn,
                    "revoked": revoked, "cleanup_pending": pending})


@super_bp.post("/scanmeet-schools/public-event-pages")
@_sa_required
@csrf_required
def scanmeet_public_event_pages():
    from app.routes.scanmeet_rooms import public_event_pages_enabled
    if not public_event_pages_enabled():
        abort(404)
    payload = (request.get_json(silent=True) if request.is_json else request.form) or {}
    if not hasattr(payload, "get"):
        abort(400)
    npsn, action = payload.get("npsn"), payload.get("action")
    if not isinstance(npsn, str) or not re.fullmatch(r"[0-9]{8}", npsn) or action not in {"grant", "revoke"} or payload.get("confirm") != "yes":
        return jsonify(error="Confirm a specific school and action."), 400
    result = get_supabase().rpc("scanmeet_set_public_event_school", {
        "p_npsn": npsn, "p_actor": g.user_id, "p_allow": action == "grant",
    }).execute().data
    if result is not True:
        return jsonify(error="School or permission invalid."), 404
    if not request.is_json and request.accept_mimetypes.best != "application/json":
        flash("Public event page permission updated.", "success")
        return redirect(url_for("super_admin.scanmeet_school_licenses", npsn=npsn), code=303)
    return jsonify(saved=True), 200


@super_bp.post("/scanmeet-schools/ordinary-access")
@_sa_required
@csrf_required
def scanmeet_ordinary_access():
    """Change ordinary access for an explicitly selected, licensed school."""
    from app.services import scanmeet_packages as packages
    from app.services.live_policy import setting

    if setting(current_app.config, "SCANMEET_ORDINARY_PILOT_NPSN"):
        return jsonify(error="The exclusive pilot is still configured."), 409
    payload = request.get_json(silent=True) if request.is_json else request.form
    if not hasattr(payload, "get"):
        abort(400)
    npsn, action, version = payload.get("npsn"), payload.get("action"), payload.get("version")
    if (not isinstance(npsn, str) or not re.fullmatch(r"[0-9]{8}", npsn)
            or action not in ("on", "off") or payload.get("confirm") != "yes"
            or not isinstance(version, str) or not packages.parse_time(version)):
        return jsonify(error="Confirm the selected school and reload before saving."), 400
    try:
        result = get_supabase().rpc("scanmeet_set_ordinary_school_access", {
            "p_npsn": npsn, "p_actor": g.user_id, "p_allow": action == "on",
            "p_version": version,
        }).execute().data
    except Exception:
        current_app.logger.warning("ScanMeet ordinary school access update unavailable")
        return jsonify(error="Access could not be confirmed. Reload to check."), 503
    if result == "forbidden":
        abort(403)
    if result in ("no_unique_school", "no_license"):
        return jsonify(error="School or license was not found."), 404
    if result in ("stale", "ineligible", "room_busy"):
        return jsonify(error={
            "stale": "School access changed. Reload before trying again.",
            "ineligible": "An active school license is required.",
            "room_busy": "Wait for the existing room or pilot to end before enabling access.",
        }[result]), 409
    if result not in ("ok", "unchanged"):
        return jsonify(error="Access could not be confirmed. Reload to check."), 503
    if not request.is_json and request.accept_mimetypes.best != "application/json":
        flash("School meeting access updated." if action == "on" else
              "New joins are blocked. Active room shutdown has not yet been verified.", "success")
        return redirect(url_for("super_admin.scanmeet_school_licenses", npsn=npsn) + "#ordinary-access", code=303)
    return jsonify(ok=True, changed=result == "ok",
                   room_shutdown_unverified=action == "off"), 202 if action == "off" else 200


@super_bp.post("/scanmeet-schools/ordinary-pilot")
@_sa_required
@csrf_required
def scanmeet_ordinary_pilot():
    """Only updates ordinary meeting pilot fields; leaves package and exams unchanged."""
    from app.services.live_policy import setting

    scope = setting(current_app.config, "SCANMEET_ORDINARY_PILOT_NPSN")
    if not re.fullmatch(r"[0-9]{8}", scope):
        abort(404)
    payload = (request.get_json(silent=True) if request.is_json else request.form) or {}
    if not hasattr(payload, "get"):
        abort(400)
    npsn = payload.get("npsn")
    action = payload.get("action")
    if npsn != scope:
        abort(404)
    if action not in ("grant", "revoke") or payload.get("confirm") != "yes":
        return jsonify(error="Konfirmasi tindakan pilot terlebih dahulu."), 400
    try:
        result = get_supabase().rpc("scanmeet_set_ordinary_pilot", {
            "p_npsn": npsn, "p_actor": g.user_id, "p_action": action,
        }).execute().data
    except Exception:
        current_app.logger.warning("Ordinary ScanMeet pilot mutation unavailable")
        return jsonify(error="Pilot belum dapat diperbarui."), 503
    if result in ("ok", "unchanged"):
        if action == "revoke":
            # The transaction revokes admission and schedules teardown; it does
            # not confirm that the media provider closed every connection yet.
            return jsonify(ok=True, changed=result == "ok", room_shutdown_unverified=True,
                           message="Izin masuk dicabut. Penutupan ruang media belum terverifikasi."), 202
        return jsonify(ok=True, message="Status pilot ScanMeet tersimpan.", changed=result == "ok")
    if result == "forbidden":
        abort(403)
    if result == "no_unique_school":
        return jsonify(error="NPSN tidak ditemukan atau tidak unik."), 404
    if result in ("no_license", "ineligible", "already_ordinary", "not_pilot", "used", "room_busy"):
        return jsonify(error="Lisensi tidak memenuhi syarat atau jatah pilot telah digunakan."), 409
    return jsonify(error="Pilot belum dapat diperbarui."), 503
