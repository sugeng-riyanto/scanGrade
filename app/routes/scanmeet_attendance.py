"""Private attendance for dedicated ScanMeet class rooms, never Exam Live."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from flask import Blueprint, abort, current_app, g, render_template, request, send_file
from postgrest.exceptions import APIError

from app.routes import scanmeet_rooms as rooms
from app.services import scanmeet_attendance as attendance
from app.services.live_policy import participant_identity, setting
from app.services.scanmeet_class_sfu import dedicated_config
from app.utils.auth import get_supabase, login_required
from app.utils.exam_window import parse_dt

attendance_bp = Blueprint("scanmeet_attendance", __name__)
ROOM_FIELDS = rooms.ROOM_FIELDS + ",started_at,ended_at"
EVENT_FIELDS = "user_id,participant_sid,event_type,happened_at"
BODY_LIMIT = 65536
MAX_EVENTS = 4000


def enabled():
    return rooms.class_rooms_enabled() and setting(current_app.config, "SCANMEET_ATTENDANCE_ENABLED").lower() in {"on", "true", "1", "yes"}


def _report_role(db, actor, room):
    if actor.school_id != room["school_id"] or room["status"] not in {"active", "ending", "ended"}:
        return None
    started = parse_dt(room.get("started_at"))
    if not started or datetime.now(timezone.utc) - started > attendance.REPORT_WINDOW:
        return None
    # Cohost access is rechecked on each export. The room ID is not permission.
    lobby = rooms._own_lobby(db, room["id"], actor.id)
    role = rooms._role(db, room, actor, rooms._assignments(db, actor), lobby)
    return role if role in {"host", "cohost"} else None


def _room_report(db, actor, room_id):
    room = rooms._one(db.table("scanmeet_class_rooms").select(ROOM_FIELDS).eq("id", str(room_id)))
    if not room or not _report_role(db, actor, room):
        abort(404)
    return room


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
    hosted = rooms._rows(db.table("scanmeet_class_rooms").select(ROOM_FIELDS)
                        .eq("school_id", actor.school_id).eq("host_id", actor.id)
                        .in_("status", ["active", "ending", "ended"])
                        .order("started_at", desc=True).limit(80))
    grants = rooms._rows(db.table("scanmeet_class_lobby").select("room_id").eq("user_id", actor.id)
                         .eq("status", "admitted").not_.is_("cohost_granted_at", "null")
                         .order("cohost_granted_at", desc=True).limit(80))
    joined = rooms._rows(db.table("scanmeet_class_rooms").select(ROOM_FIELDS)
                        .eq("school_id", actor.school_id)
                        .in_("id", [grant["room_id"] for grant in grants])) if grants else []
    candidates = {row["id"]: row for row in [*hosted, *joined]}
    matched = [row for row in candidates.values() if _report_role(db, actor, row)]
    matched.sort(key=lambda row: row["started_at"], reverse=True)
    return _private(current_app.make_response(render_template("scanmeet/attendance.html", rooms=matched)))


@attendance_bp.get("/scanmeet/attendance/<uuid:room_id>")
@login_required
def detail(room_id):
    if not enabled():
        abort(404)
    db = get_supabase()
    room = _room_report(db, rooms._actor(db, g.user_id), room_id)
    rows = _report_rows(db, room_id)
    return _private(current_app.make_response(render_template("scanmeet/attendance.html", room=room, rows=rows, display_stamp=attendance.display_stamp)))


@attendance_bp.get("/scanmeet/attendance/<uuid:room_id>/export/<kind>")
@login_required
def export(room_id, kind):
    if not enabled() or kind not in {"xlsx", "pdf"}:
        abort(404)
    db = get_supabase()
    room = _room_report(db, rooms._actor(db, g.user_id), room_id)
    rows = _report_rows(db, room_id)
    converter = attendance.export_xlsx if kind == "xlsx" else attendance.export_pdf
    body = converter(room["title"], rows)
    return _private(send_file(body, as_attachment=True, conditional=False,
                              download_name=f"scanmeet-kehadiran-{room_id}.{kind}"))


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
                       .eq("room_id", room["id"]).eq("status", "admitted").order("user_id").limit(300))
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
