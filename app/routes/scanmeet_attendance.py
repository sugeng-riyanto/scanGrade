"""Private attendance for dedicated ScanMeet class rooms, never Exam Live."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, send_file, url_for
from postgrest.exceptions import APIError

from app.routes import scanmeet_rooms as rooms
from app.services import scanmeet_attendance as attendance
from app.services import scanmeet_public_attendance as public_attendance
from app.services.live_policy import participant_identity, setting
from app.services.scanmeet_class_sfu import dedicated_config
from app.utils.auth import get_supabase, login_required
from app.utils.csrf import csrf_required
from app.utils.exam_window import parse_dt

attendance_bp = Blueprint("scanmeet_attendance", __name__)
ROOM_FIELDS = rooms.ROOM_FIELDS + ",started_at,ended_at"
EVENT_FIELDS = "user_id,participant_sid,event_type,happened_at"
BODY_LIMIT = 65536
MAX_EVENTS = 4000
SHARES_TABLE = "scanmeet_attendance_shares"
SHARE_RPC = "scanmeet_set_attendance_share"
SHARE_FLAG = "SCANMEET_ATTENDANCE_SHARING_ENABLED"
MAX_SHARES = 32
PUBLIC_SHARE_FLAG = "SCANMEET_ATTENDANCE_PUBLIC_SUMMARY_ENABLED"
PUBLIC_SHARE_TABLE = "scanmeet_attendance_public_links"
PUBLIC_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")


def enabled():
    return rooms.class_rooms_enabled() and setting(current_app.config, "SCANMEET_ATTENDANCE_ENABLED").lower() in {"on", "true", "1", "yes"}


def sharing_enabled():
    return enabled() and setting(current_app.config, SHARE_FLAG).lower() in {"on", "true", "1", "yes"}


def public_sharing_enabled():
    return sharing_enabled() and setting(current_app.config, PUBLIC_SHARE_FLAG).lower() in {"on", "true", "1", "yes"}


def _room_fields():
    return ROOM_FIELDS + ",retention_purged_at" if sharing_enabled() else ROOM_FIELDS


def _report_role(db, actor, room):
    if (not actor.school_id or actor.school_id != room["school_id"] or room["room_kind"] not in rooms.ROOM_TYPES
            or room["status"] not in {"active", "ending", "ended"} or room.get("retention_purged_at")):
        return None
    started = parse_dt(room.get("started_at"))
    now = datetime.now(timezone.utc)
    if not started or not started <= now < started + attendance.REPORT_WINDOW:
        return None
    # Check current co-host status before looking for any separate admin grant.
    lobby = rooms._own_lobby(db, room["id"], actor.id)
    role = rooms._role(db, room, actor, rooms._assignments(db, actor), lobby)
    if role in {"host", "cohost"}:
        return role
    if actor.role != rooms.policy.SCHOOL_ADMIN or not sharing_enabled():
        return None
    grant = rooms._one(db.table(SHARES_TABLE).select("admin_id")
                       .eq("room_id", room["id"]).eq("school_id", room["school_id"])
                       .eq("admin_id", actor.id).gt("expires_at", now.isoformat()))
    return "shared_admin" if grant else None


def _room_report(db, actor, room_id, *, manage_shares=False):
    room = rooms._one(db.table("scanmeet_class_rooms").select(_room_fields()).eq("id", str(room_id)))
    role = _report_role(db, actor, room) if room else None
    if not role or (manage_shares and role not in {"host", "cohost"}):
        abort(404)
    return room


def _share_context(db, actor, room):
    manage = sharing_enabled() and _report_role(db, actor, room) in {"host", "cohost"}
    if not manage:
        return {"can_manage_attendance_shares": False, "attendance_share_candidates": [], "attendance_shares": []}
    candidates = rooms._rows(db.table("profiles").select("id,full_name")
                             .eq("school_id", room["school_id"]).eq("role", rooms.policy.SCHOOL_ADMIN)
                             .eq("status", "active").order("full_name").limit(100))
    grants = rooms._rows(db.table(SHARES_TABLE).select("admin_id,granted_at").eq("room_id", room["id"])
                         .eq("school_id", room["school_id"]).gt("expires_at", datetime.now(timezone.utc).isoformat())
                         .order("granted_at", desc=True).limit(MAX_SHARES))
    names = {row["id"]: row.get("full_name") or "Admin sekolah" for row in candidates}
    granted = {row["admin_id"] for row in grants}
    return {
        "can_manage_attendance_shares": True,
        "attendance_share_candidates": [row for row in candidates if row["id"] not in granted and row["id"] != actor.id],
        "attendance_shares": [{"admin_id": row["admin_id"], "full_name": names.get(row["admin_id"], "Admin tidak dalam daftar aktif")}
                              for row in grants],
    }


def _set_share(room_id, admin_id, allow):
    if not sharing_enabled():
        abort(404)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    _room_report(db, actor, room_id, manage_shares=True)
    try:
        changed = db.rpc(SHARE_RPC, {"p_room_id": str(room_id), "p_actor_id": actor.id,
                                   "p_admin_id": str(admin_id), "p_allow": allow}).execute().data
    except APIError as exc:
        if exc.code == "23514":
            abort(409)
        if exc.code == "42501":
            abort(404)
        abort(503)
    if changed is not True:
        abort(404)
    return _private(redirect(url_for("scanmeet_attendance.detail", room_id=room_id), code=303))


@attendance_bp.post("/scanmeet/attendance/<uuid:room_id>/shares")
@login_required
@csrf_required
def share_grant(room_id):
    if not sharing_enabled():
        abort(404)
    try:
        admin_id = UUID(request.form.get("admin_id", ""))
    except ValueError:
        abort(400)
    return _set_share(room_id, admin_id, True)


@attendance_bp.post("/scanmeet/attendance/<uuid:room_id>/shares/<uuid:admin_id>/revoke")
@login_required
@csrf_required
def share_revoke(room_id, admin_id):
    return _set_share(room_id, admin_id, False)


def _public_context(db, room, can_manage):
    if not can_manage or not public_sharing_enabled() or room["status"] != "ended" or not room.get("ended_at"):
        return {}
    try:
        link = rooms._one(db.table(PUBLIC_SHARE_TABLE).select("expires_at")
                          .eq("room_id", room["id"]).gt("expires_at", datetime.now(timezone.utc).isoformat()))
    except APIError:
        return {}
    return {"can_manage_public_attendance": True,
            "public_attendance_expires": attendance.display_stamp(parse_dt(link["expires_at"])) if link else None}


def _public_response(response):
    response = _private(current_app.make_response(response))
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


def _public_lang(value):
    return value if value in public_attendance.LANGUAGES else "en"


def _public_page(lang, **context):
    return render_template("scanmeet/attendance_public.html", report_locale=lang,
                           copy=public_attendance.LANGUAGES[lang], **context)


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@attendance_bp.post("/scanmeet/attendance/<uuid:room_id>/public-link")
@login_required
@csrf_required
def public_link_create(room_id):
    if not public_sharing_enabled():
        abort(404)
    if request.form.get("public_confirmation") != "yes":
        abort(400)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    _room_report(db, actor, room_id, manage_shares=True)
    token = secrets.token_urlsafe(32)
    try:
        outcome = db.rpc("scanmeet_set_attendance_public_link", {
            "p_room_id": str(room_id), "p_actor_id": actor.id, "p_digest": _digest(token),
        }).execute().data
    except APIError:
        abort(503)
    lang = _public_lang(request.form.get("lang"))
    if outcome == "ok":
        href = url_for("scanmeet_attendance.public_summary", **({"lang": "id"} if lang == "id" else {})) + "#" + token
        return _public_response(_public_page(lang, minted_link=href,
            return_link=url_for("scanmeet_attendance.detail", room_id=room_id)))
    if outcome == "too_few":
        return _public_response((_public_page(lang, too_few=True,
            return_link=url_for("scanmeet_attendance.detail", room_id=room_id)), 409))
    abort(404)


@attendance_bp.post("/scanmeet/attendance/<uuid:room_id>/public-link/revoke")
@login_required
@csrf_required
def public_link_revoke(room_id):
    if not public_sharing_enabled():
        abort(404)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    _room_report(db, actor, room_id, manage_shares=True)
    try:
        outcome = db.rpc("scanmeet_set_attendance_public_link", {
            "p_room_id": str(room_id), "p_actor_id": actor.id, "p_digest": None,
        }).execute().data
    except APIError:
        abort(503)
    if outcome != "ok":
        abort(404)
    return _private(redirect(url_for("scanmeet_attendance.detail", room_id=room_id), code=303))


@attendance_bp.get("/scanmeet/attendance/public")
def public_summary():
    if not public_sharing_enabled():
        return _public_response(("Not available", 404))
    return _public_response(_public_page(_public_lang(request.args.get("lang")), show_summary=True))


def _public_count():
    # A custom request header keeps capability material out of ordinary URL
    # access logs without granting access to a session or the detailed report.
    token = request.headers.get("X-ScanMeet-Link", "")
    if not public_sharing_enabled() or not PUBLIC_TOKEN.fullmatch(token):
        return None
    try:
        floor = get_supabase().rpc("scanmeet_get_attendance_public_link", {
            "p_digest": _digest(token),
        }).execute().data
    except APIError:
        return None
    return floor if public_attendance.valid_floor(floor) else None


@attendance_bp.get("/scanmeet/attendance/public/data")
def public_summary_data():
    floor = _public_count()
    if floor is None:
        return _public_response((jsonify(available=False), 404))
    return _public_response(jsonify(count_min=floor, count_max=floor + 4))


@attendance_bp.get("/scanmeet/attendance/public/download/<kind>")
def public_summary_download(kind):
    floor = _public_count() if kind in {"xlsx", "pdf"} else None
    if floor is None:
        return _public_response((jsonify(available=False), 404))
    lang = _public_lang(request.args.get("lang"))
    body = public_attendance.download(kind, floor, lang)
    filename = "scanmeet-ringkasan-publik" if lang == "id" else "scanmeet-public-summary"
    return _public_response(send_file(body, as_attachment=True, conditional=False,
                                     download_name=f"{filename}.{kind}"))


def _visuals(rows, room):
    builder = getattr(attendance, "report_visuals", None)
    return builder(rows, room) if builder is not None else None


def _report_rows(db, room_id):
    events = []
    for start in range(0, MAX_EVENTS, 500):
        page = rooms._rows(db.table(attendance.TABLE).select(EVENT_FIELDS)
                           .eq("room_id", str(room_id)).order("happened_at").order("id")
                           .range(start, start + 499))
        events.extend(page)
        if len(page) < 500:
            break
    else:
        # Never silently show a partial event log as a complete report.
        abort(503)
    ids = sorted({row["user_id"] for row in events if row["user_id"]})
    names = {}
    for start in range(0, len(ids), 100):
        profiles = rooms._rows(db.table("profiles").select("id,full_name").in_("id", ids[start:start+100]))
        names.update({row["id"]: row["full_name"] for row in profiles})
    return attendance.derive_attendance(events, names)


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@attendance_bp.get("/scanmeet/attendance")
@login_required
def index():
    if not enabled():
        abort(404)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    if not actor.school_id or actor.role not in rooms.policy.STAFF | {rooms.policy.SCHOOL_ADMIN}:
        abort(404)
    hosted = rooms._rows(db.table("scanmeet_class_rooms").select(_room_fields())
                        .eq("school_id", actor.school_id).eq("host_id", actor.id)
                        .in_("status", ["active", "ending", "ended"])
                        .order("started_at", desc=True).limit(80))
    grants = rooms._rows(db.table("scanmeet_class_lobby").select("room_id").eq("user_id", actor.id)
                         .eq("status", "admitted").not_.is_("cohost_granted_at", "null")
                         .order("cohost_granted_at", desc=True).limit(80))
    joined = rooms._rows(db.table("scanmeet_class_rooms").select(_room_fields())
                        .eq("school_id", actor.school_id)
                        .in_("id", [grant["room_id"] for grant in grants])) if grants else []
    explicitly_shared = []
    if actor.role == rooms.policy.SCHOOL_ADMIN and sharing_enabled():
        access = rooms._rows(db.table(SHARES_TABLE).select("room_id")
                            .eq("school_id", actor.school_id).eq("admin_id", actor.id)
                            .gt("expires_at", datetime.now(timezone.utc).isoformat())
                            .order("expires_at", desc=True).limit(80))
        if access:
            explicitly_shared = rooms._rows(db.table("scanmeet_class_rooms").select(_room_fields())
                                             .eq("school_id", actor.school_id)
                                             .in_("id", [row["room_id"] for row in access]))
    candidates = {row["id"]: row for row in [*hosted, *joined, *explicitly_shared]}
    matched = [row for row in candidates.values() if _report_role(db, actor, row)]
    matched.sort(key=lambda row: row["started_at"], reverse=True)
    return _private(current_app.make_response(render_template("scanmeet/attendance.html", rooms=matched)))


@attendance_bp.get("/scanmeet/attendance/<uuid:room_id>")
@login_required
def detail(room_id):
    if not enabled():
        abort(404)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    room = _room_report(db, actor, room_id)
    rows = _report_rows(db, room_id)
    context = _share_context(db, actor, room)
    host_view = _report_role(db, actor, room) in {"host", "cohost"}
    context.update(can_copy_private_attendance=host_view)
    context.update(_public_context(db, room, context["can_manage_attendance_shares"]))
    # Recheck active profile and visibility after reading events, before giving
    # any of those events to the HTML response.
    _room_report(db, rooms._actor(db, g.user_id), room_id)
    return _private(current_app.make_response(render_template(
        "scanmeet/attendance.html", room=room, rows=rows, display_stamp=attendance.display_stamp,
        visuals=_visuals(rows, room), **context,
    )))


@attendance_bp.get("/scanmeet/attendance/<uuid:room_id>/export/<kind>")
@login_required
def export(room_id, kind):
    if not enabled() or kind not in {"xlsx", "pdf"}:
        abort(404)
    db = get_supabase()
    room = _room_report(db, rooms._actor(db, g.user_id), room_id)
    rows = _report_rows(db, room_id)
    converter = attendance.export_xlsx if kind == "xlsx" else attendance.export_pdf
    visuals = _visuals(rows, room)
    language = "id" if request.args.get("lang") == "id" else "en"
    body = converter(room["title"], rows, visuals=visuals, language=language)
    _room_report(db, rooms._actor(db, g.user_id), room_id)
    filename = "scanmeet-kehadiran" if language == "id" else "scanmeet-attendance"
    response = _private(send_file(body, as_attachment=True, conditional=False,
                                  download_name=f"{filename}-{room_id}.{kind}"))
    response.headers["Content-Language"] = language
    return response


def _known_member(db, settings, room, who, sid, kind, name):
    if kind == "participant_left":
        seen = rooms._one(db.table(attendance.TABLE).select("user_id")
                         .eq("room_id", room["id"]).eq("event_type", "participant_joined").eq("participant_sid", sid))
        if seen and participant_identity(settings, name, seen["user_id"]) == who:
            return seen["user_id"]
    eligible = [room["host_id"]]
    if participant_identity(settings, name, room["host_id"]) == who:
        return room["host_id"]
    lobby = rooms._rows(db.table("scanmeet_class_lobby").select("user_id")
                       .eq("room_id", room["id"]).eq("status", "admitted").limit(100))
    eligible += [row["user_id"] for row in lobby]
    return next((user for user in eligible if participant_identity(settings, name, user) == who), None)


@attendance_bp.post("/webhook/scanmeet-attendance")
def media_event():
    # Signed with the classroom key only. This endpoint does not use cookie auth.
    if not enabled():
        abort(404)
    if request.content_length and request.content_length > BODY_LIMIT:
        abort(413)
    raw = request.stream.read(BODY_LIMIT + 1)
    if len(raw) > BODY_LIMIT:
        abort(413)
    auth = request.headers.get("Authorization", "")
    if not auth or not raw:
        abort(401)
    try:
        settings = dedicated_config(current_app.config)
    except ValueError:
        abort(503)
    try:
        from livekit import api
        verifier = api.TokenVerifier(settings["LIVEKIT_API_KEY"], settings["LIVEKIT_API_SECRET"])
        event = api.WebhookReceiver(verifier).receive(raw.decode("utf-8"), auth)
    except (TypeError, ValueError, UnicodeError):
        abort(401)
    except Exception:
        # Provider SDK versions can raise their own signature exceptions.
        abort(401)

    kind = event.event
    name = event.room.name
    event_key = event.id
    if kind not in attendance.TYPES or not name.startswith("class-") or not 0 < len(event_key) <= 80:
        return "", 204
    try:
        room_id = UUID(name[6:])
        if name != f"class-{room_id}":
            return "", 204
        stamp = datetime.fromtimestamp(event.created_at, timezone.utc)
    except (ValueError, OSError, OverflowError):
        return "", 204
    now = datetime.now(timezone.utc)
    if not now - timedelta(days=1) <= stamp <= now + timedelta(seconds=30):
        return "", 204
    try:
        db = get_supabase()
        room = rooms._one(db.table("scanmeet_class_rooms").select("id,host_id,started_at,expires_at,ended_at,status")
                          .eq("id", str(room_id)))
        if not room or room["status"] not in {"active", "ending", "ended"}:
            return "", 204
        start, stop = parse_dt(room["started_at"]), parse_dt(room["expires_at"])
        closed = parse_dt(room["ended_at"])
        if not start or not stop or stamp < start - timedelta(seconds=2) or stamp > (closed or stop) + timedelta(minutes=5):
            return "", 204
        if kind == "room_finished":
            user, sid = None, None
        else:
            sid, who = event.participant.sid, event.participant.identity
            if not 0 < len(sid) <= 80 or not 0 < len(who) <= 80:
                return "", 204
            user = _known_member(db, settings, room, who, sid, kind, name)
            if not user:
                return "", 204
        db.table(attendance.TABLE).insert({
            "room_id": str(room_id), "user_id": user, "participant_sid": sid,
            "event_type": kind, "event_key": event_key, "happened_at": stamp.isoformat(),
        }, returning="minimal").execute()
    except APIError as exc:
        if exc.code != "23505":
            abort(503)
    return "", 204
