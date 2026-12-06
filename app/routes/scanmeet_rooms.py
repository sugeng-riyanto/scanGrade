"""Private ScanMeet scheduling and lobby, isolated from Live Exam."""
from datetime import datetime, timedelta, timezone
from functools import wraps
from hmac import compare_digest
from io import BytesIO
import json
import os
import re
from urllib.parse import unquote, urlsplit
from uuid import UUID

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, send_file, url_for
from postgrest.exceptions import APIError

from app.services import scanmeet_class_policy as policy
from app.services import scanmeet_collaboration as collab
from app.services import scanmeet_board as board
from app.services import scanmeet_class_moderation as moderation
from app.services.live_policy import participant_identity
from app.utils.exam_window import parse_dt
from app.services.scanmeet_class_media import issue_class_ticket, ready_for_admission
from app.services.scanmeet_class_sfu import confirmed, dedicated_config
from app.services import scanmeet_packages as packages
from app.utils.auth import get_supabase, login_required
from app.utils.csrf import csrf_required


rooms_bp = Blueprint("rooms", __name__, url_prefix="/rooms")
ROOM_TYPES = ("staff", "class", "school")
ROOM_FIELDS = "id,school_id,class_id,host_id,room_kind,title,scheduled_at,status,approved_by,expires_at,media_ready_at,media_health_at,participant_limit"
LOBBY_FIELDS = "user_id,status,requested_at,invited_at,cohost_granted_at"
WIB = timezone(timedelta(hours=7), "WIB")
HUB_ROLES = policy.STAFF | {policy.STUDENT, policy.PLATFORM_ADMIN}
ROOM_CODE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE | re.ASCII)


def class_rooms_enabled():
    value = current_app.config.get("SCANGRADE_LIVE_CLASS_ENABLED", os.environ.get("SCANGRADE_LIVE_CLASS_ENABLED"))
    return str(value).lower() in {"true", "yes", "on", "1"}


def collaboration_enabled():
    value = current_app.config.get("SCANMEET_COLLAB_ENABLED", os.environ.get("SCANMEET_COLLAB_ENABLED"))
    return str(value).lower() in {"true", "yes", "on", "1"}


def board_enabled():
    value = current_app.config.get("SCANMEET_BOARD_ENABLED", os.environ.get("SCANMEET_BOARD_ENABLED"))
    return str(value).lower() in {"true", "yes", "on", "1"}


def board_bitmap_enabled():
    flag = "SCANMEET_BOARD_BITMAP_ENABLED"
    value = current_app.config.get(flag, os.environ.get(flag))
    return str(value).lower() in {"true", "yes", "on", "1"}


def background_enabled():
    value = current_app.config.get("SCANMEET_BACKGROUND_ENABLED", os.environ.get("SCANMEET_BACKGROUND_ENABLED"))
    return str(value).lower() in {"true", "yes", "on", "1"}


def media_moderation_enabled():
    value = current_app.config.get("SCANMEET_MEDIA_MODERATION_ENABLED",
                                   os.environ.get("SCANMEET_MEDIA_MODERATION_ENABLED"))
    return str(value).lower() in {"true", "yes", "on", "1"}


def _rows(query):
    return query.execute().data or []


def _one(query):
    rows = _rows(query.limit(1))
    return rows[0] if rows else None


def _actor(db, user_id):
    row = _one(db.table("profiles").select("id,role,school_id,class_id,status").eq("id", user_id))
    if not row or row["status"] != "active":
        abort(403)
    return policy.Member(row["id"], row["role"], row["school_id"], row["class_id"])


def _enabled_school(db, school_id):
    if not school_id:
        return False
    row = _one(db.table("scanmeet_school_entitlements").select(
        "class_mode_enabled,enabled,status,valid_until,archived_at,class_pilot_until"
    ).eq("school_id", school_id))
    return packages.class_access(row)


def _assignments(db, actor):
    if actor.role != policy.TEACHER or not actor.school_id:
        return set()
    return {r["class_id"] for r in _rows(db.table("teacher_assignments").select("class_id")
                                       .eq("teacher_id", actor.id).eq("school_id", actor.school_id))}


def _approved(db, room, actor):
    if room["room_kind"] != "school" or not room["approved_by"] or room["host_id"] != actor.id:
        return False
    return bool(_one(db.table("profiles").select("id").eq("id", room["approved_by"])
                     .eq("school_id", room["school_id"]).eq("role", policy.SCHOOL_ADMIN)
                     .eq("status", "active")))


def _room_policy(db, room, actor):
    return policy.Classroom(room["school_id"], room["class_id"], room["host_id"],
                            room["room_kind"], _approved(db, room, actor))


def _own_lobby(db, room_id, actor_id):
    return _one(db.table("scanmeet_class_lobby").select(LOBBY_FIELDS).eq("room_id", room_id).eq("user_id", actor_id))


def _role(db, room, actor, assignments, lobby):
    access = _room_policy(db, room, actor)
    return policy.admission_role(
        actor, access, assigned_to_class=room["class_id"] in assignments,
        invited=bool(lobby and lobby["invited_at"]),
        approved_in_lobby=bool(lobby and lobby["status"] == "admitted"),
        cohost_granted=bool(lobby and lobby["cohost_granted_at"]),
    )


def _room_access(db, actor, room_id):
    room = _one(db.table("scanmeet_class_rooms").select(ROOM_FIELDS).eq("id", str(room_id)))
    if not room or room["room_kind"] not in ROOM_TYPES or room["status"] not in {"scheduled", "active"}:
        abort(404)
    if actor.school_id != room["school_id"] and actor.role != policy.PLATFORM_ADMIN:
        abort(404)
    lobby = _own_lobby(db, room["id"], actor.id)
    if actor.role == policy.PLATFORM_ADMIN and not (lobby and lobby["invited_at"]):
        abort(404)
    if not _enabled_school(db, room["school_id"]):
        abort(404)
    assignments = _assignments(db, actor)
    admission = _role(db, room, actor, assignments, lobby)
    manage = policy.can_manage_schedule(actor, _room_policy(db, room, actor),
                                        assigned_to_class=room["class_id"] in assignments)
    if admission is None and not manage:
        abort(404)
    return room, admission, lobby, manage


def _entry(detail=False, *, hub=False):
    def outer(view):
        @wraps(view)
        @login_required
        def inner(*args, **kwargs):
            if not class_rooms_enabled():
                abort(404)
            db = get_supabase()
            actor = _actor(db, g.user_id)
            if detail:
                access = _room_access(db, actor, kwargs["room_id"])
                return view(db, actor, *access, *args, **kwargs)
            if hub and actor.role not in HUB_ROLES:
                abort(404)
            invite_only = hub and actor.role == policy.PLATFORM_ADMIN
            if not invite_only and not _enabled_school(db, actor.school_id):
                abort(404)
            return view(db, actor, *args, **kwargs)
        return inner
    return outer


def _join_room_id(locator, origin, route_for):
    """Parse a room locator without fetching or redirecting to the supplied URL."""
    value = str(locator or "").strip()
    if not value or len(value) > 512 or re.search(r"[\x00-\x20\x7f]", value):
        return None
    if ROOM_CODE.fullmatch(value):
        return UUID(value)
    try:
        link, here = urlsplit(value), urlsplit(origin)
        if (link.scheme not in {"http", "https"} or link.scheme != here.scheme
                or link.netloc.lower() != here.netloc.lower()
                or link.query or link.fragment or link.username or link.password):
            return None
    except ValueError:
        return None
    code = link.path.rsplit("/", 1)[-1]
    if not ROOM_CODE.fullmatch(code):
        return None
    room_id = UUID(code)
    return room_id if link.path.lower() == route_for(room_id).lower() else None


def _detail_url(room_id):
    return url_for("scanmeet.rooms.detail", room_id=room_id)


@rooms_bp.post("/join")
@_entry(hub=True)
@csrf_required
def join(db, actor):
    room_id = _join_room_id(request.form.get("locator"), request.host_url, _detail_url)
    if room_id is None:
        return redirect(url_for("scanmeet.rooms.index", join_error="format") + "#scanmeet-join", code=303)
    # The code is a locator, not an invitation record, an approval, or a token.
    # Verify the same fresh membership and lobby policy as on a direct room link.
    _room_access(db, actor, room_id)
    return redirect(_detail_url(room_id), code=303)


@rooms_bp.get("")
@_entry(hub=True)
def index(db, actor):
    from app.routes.scanmeet_public_events import menu_available
    event_schedule_available = menu_available(db, actor)
    if actor.role == policy.PLATFORM_ADMIN:
        return render_template("scanmeet/rooms.html", invite_only=True,
                               event_schedule_available=event_schedule_available,
                               join_error=request.args.get("join_error") == "format")
    assignments = _assignments(db, actor)
    candidates = _rows(db.table("scanmeet_class_rooms").select(ROOM_FIELDS).eq("school_id", actor.school_id)
                       .in_("room_kind", list(ROOM_TYPES)).in_("status", ["scheduled", "active"])
                       .order("scheduled_at").limit(100))
    own_lobby = {}
    if candidates:
        own_lobby = {r["room_id"]: r for r in _rows(db.table("scanmeet_class_lobby")
                     .select("room_id," + LOBBY_FIELDS).eq("user_id", actor.id)
                     .in_("room_id", [r["id"] for r in candidates]))}
    visible = []
    for room in candidates:
        admission = _role(db, room, actor, assignments, own_lobby.get(room["id"]))
        if actor.role == policy.SCHOOL_ADMIN or admission:
            visible.append({**room, "time_label": _time_label(room["scheduled_at"]),
                            "room_url": _detail_url(room["id"]), "can_share": admission == "host"})
    can_staff = actor.role in policy.STAFF
    can_school = actor.role == policy.SCHOOL_ADMIN
    classes = []
    if can_school or assignments:
        query = db.table("classes").select("id,name").eq("school_id", actor.school_id)
        if not can_school:
            query = query.in_("id", sorted(assignments))
        classes = _rows(query.order("name").limit(100))
    from app.routes.scanmeet_attendance import enabled as attendance_enabled
    from app.routes.scanmeet_archives import enabled as archives_enabled, pending_notice
    archives_on = archives_enabled()
    return render_template("scanmeet/rooms.html", archives_on=archives_on,
                           event_schedule_available=event_schedule_available,
                           archive_notice=archives_on and pending_notice(),
                           attendance_on=attendance_enabled() and actor.role in policy.STAFF, rooms=visible, classes=classes,
                           can_staff=can_staff, can_school=can_school,
                           join_error=request.args.get("join_error") == "format")


def _time_label(value):
    time = packages.parse_time(value)
    return time.astimezone(WIB).strftime("%d/%m/%Y %H:%M WIB") if time else ""


def _new_room(db, actor, form, *, now):
    kind = form.get("kind")
    title = str(form.get("title") or "").strip()
    raw_time = str(form.get("scheduled_at") or "")
    if kind not in ROOM_TYPES or not 1 <= len(title) <= 120 or len(raw_time) != 16:
        abort(400)
    try:
        start = datetime.strptime(raw_time, "%Y-%m-%dT%H:%M").replace(tzinfo=WIB)
    except ValueError:
        abort(400)
    if not now - timedelta(minutes=1) <= start <= now + timedelta(days=180):
        abort(400)
    class_id = None
    assigned = False
    if kind == "class":
        try:
            class_id = str(UUID(str(form.get("class_id"))))
        except ValueError:
            abort(400)
        if not _one(db.table("classes").select("id").eq("id", class_id).eq("school_id", actor.school_id)):
            abort(404)
        assigned = class_id in _assignments(db, actor)
    if not policy.can_host(actor, policy.Classroom(actor.school_id, class_id, actor.id, kind),
                           assigned_to_class=assigned):
        abort(403)
    return {"school_id": actor.school_id, "class_id": class_id, "host_id": actor.id, "created_by": actor.id,
            "room_kind": kind, "title": title, "scheduled_at": start.isoformat()}


@rooms_bp.post("")
@_entry()
def create(db, actor):
    payload = _new_room(db, actor, request.form, now=datetime.now(timezone.utc))
    from app.routes.scanmeet_archives import enabled as archives_enabled
    if archives_enabled():
        payload["retention_managed"] = True
    created = _rows(db.table("scanmeet_class_rooms").insert(payload))
    if not created:
        abort(503)
    return redirect(url_for("scanmeet.rooms.detail", room_id=created[0]["id"]), code=303)


@rooms_bp.get("/<uuid:room_id>")
@_entry(detail=True)
def detail(db, actor, room, admission, lobby, manage, room_id):
    waiters = []
    if admission in {"host", "cohost"}:
        waiters = _rows(db.table("scanmeet_class_lobby").select("user_id,requested_at")
                        .eq("room_id", room["id"]).eq("status", "waiting")
                        .not_.is_("requested_at", "null").order("requested_at").limit(40))
        if waiters:
            people = _rows(db.table("profiles").select("id,full_name").in_("id", [x["user_id"] for x in waiters]))
            by_id = {p["id"]: p["full_name"] for p in people}
            waiters = [dict(row, name=by_id.get(row["user_id"]) or "Peserta") for row in waiters]
    collaborators = []
    if admission == "host" and room["status"] == "scheduled":
        grants = _rows(db.table("scanmeet_class_lobby").select("user_id").eq("room_id", room["id"])
                       .not_.is_("cohost_granted_at", "null").limit(100))
        invited = {r["user_id"] for r in grants}
        staff = _rows(db.table("profiles").select("id,full_name").eq("school_id", room["school_id"])
                      .eq("status", "active").in_("role", sorted(policy.STAFF)).order("full_name").limit(100))
        collaborators = [{"id": person["id"], "name": person["full_name"] or "Staf",
                          "cohost": person["id"] in invited} for person in staff if person["id"] != actor.id]
    available = bool(_media_configuration())
    can_connect = (available and admission in {"host", "cohost", "participant"} and
                   ready_for_admission(room))
    from app.routes.scanmeet_attendance import enabled as attendance_enabled
    return render_template("scanmeet/room.html", room=room, attendance_on=attendance_enabled() and admission in {"host", "cohost"}, role=admission, lobby=lobby,
                           manage=manage, waiting=waiters, time_label=_time_label(room["scheduled_at"]),
                           media_available=available, can_connect=can_connect, collaborators=collaborators,
                           collaboration_on=can_connect and collaboration_enabled(),
                           board_on=can_connect and board_enabled(), board_bitmap_on=board_bitmap_enabled(),
                           background_on=can_connect and background_enabled(),
                           media_moderation_on=(can_connect and media_moderation_enabled()
                               and actor.school_id == room["school_id"] and admission in {"host", "cohost"}),
                           upload_limit=collab.MAX_BYTES)


@rooms_bp.post("/<uuid:room_id>/lobby")
@_entry(detail=True)
def ask(db, actor, room, admission, lobby, manage, room_id):
    if admission != "lobby" or (lobby and lobby["status"] != "waiting"):
        abort(403)
    at = datetime.now(timezone.utc).isoformat()
    if lobby:
        _rows(db.table("scanmeet_class_lobby").update({"requested_at": at}).eq("room_id", room["id"])
              .eq("user_id", actor.id).eq("status", "waiting").is_("requested_at", "null"))
    else:
        _rows(db.table("scanmeet_class_lobby").upsert({"room_id": room["id"], "user_id": actor.id, "requested_at": at},
              on_conflict="room_id,user_id", ignore_duplicates=True))
    return redirect(url_for("scanmeet.rooms.detail", room_id=room_id), code=303)


@rooms_bp.post("/<uuid:room_id>/lobby/<uuid:user_id>")
@_entry(detail=True)
def decide(db, actor, room, admission, lobby, manage, room_id, user_id):
    if admission not in {"host", "cohost"}:
        abort(403)
    decision = request.form.get("decision")
    if decision not in {"admitted", "denied"}:
        abort(400)
    if decision == "admitted":
        candidate = _actor(db, str(user_id))
        candidate_lobby = _own_lobby(db, room["id"], candidate.id)
        if _role(db, room, candidate, _assignments(db, candidate), candidate_lobby) != "lobby":
            abort(409)
    # This compare-and-set can never reverse someone else's earlier decision.
    updated = _rows(db.table("scanmeet_class_lobby").update({"status": decision, "decided_by": actor.id,
                    "decided_at": datetime.now(timezone.utc).isoformat()}).eq("room_id", room["id"])
                    .eq("user_id", str(user_id)).eq("status", "waiting").not_.is_("requested_at", "null"))
    if not updated:
        abort(409)
    return redirect(url_for("scanmeet.rooms.detail", room_id=room_id), code=303)


@rooms_bp.post("/<uuid:room_id>/cancel")
@_entry(detail=True)
def cancel(db, actor, room, admission, lobby, manage, room_id):
    if not manage:
        abort(403)
    updated = _rows(db.table("scanmeet_class_rooms").update({"status": "cancelled"}).eq("id", room["id"])
                    .eq("school_id", room["school_id"]).eq("status", "scheduled"))
    if not updated:
        abort(409)
    return redirect(url_for("scanmeet.rooms.index"), code=303)


def _media_configuration():
    if confirmed(current_app.config):
        try:
            return dedicated_config(current_app.config)
        except ValueError:
            pass
    return None


def _ticket_settings():
    result = _media_configuration()
    if result is None:
        abort(503)
    return result


@rooms_bp.post("/<uuid:room_id>/start")
@_entry(detail=True)
@csrf_required
def start(db, actor, room, admission, lobby, manage, room_id):
    if admission != "host":
        abort(403)
    _ticket_settings()
    try:
        rows = _rows(db.rpc("scanmeet_start_class_room", {
            "p_school_id": room["school_id"], "p_room_id": str(room_id), "p_host_id": actor.id,
        }))
    except APIError as exc:
        conflicts = {"scanmeet_license_inactive", "scanmeet_room_unavailable",
                     "scanmeet_session_allowance_exhausted", "scanmeet_school_room_busy"}
        if exc.message in conflicts:
            abort(409)
        abort(503)
    if not rows:
        abort(503)
    return redirect(url_for("scanmeet.rooms.detail", room_id=room_id), code=303)


@rooms_bp.post("/<uuid:room_id>/ticket")
@_entry(detail=True)
@csrf_required
def ticket(db, actor, room, admission, lobby, manage, room_id):
    if admission not in {"host", "cohost", "participant"}:
        abort(403)
    if not ready_for_admission(room):
        abort(409)
    settings = _ticket_settings()
    try:
        info = issue_class_ticket(settings, str(room_id), actor.id, admission, room["expires_at"])
    except ValueError:
        abort(409)
    except (RuntimeError, ImportError):
        abort(503)
    response = jsonify(info)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@rooms_bp.post("/<uuid:room_id>/end")
@_entry(detail=True)
@csrf_required
def end(db, actor, room, admission, lobby, manage, room_id):
    if admission != "host":
        abort(403)
    updated = _rows(db.table("scanmeet_class_rooms").update({
        "status": "ending", "media_check_after": datetime.now(timezone.utc).isoformat(),
    }).eq("id", str(room_id)).eq("school_id", actor.school_id).eq("status", "active").eq("host_id", actor.id))
    if not updated:
        abort(409)
    return redirect(url_for("scanmeet.rooms.index"), code=303)



@rooms_bp.post("/<uuid:room_id>/cohosts")
@_entry(detail=True)
@csrf_required
def cohost(db, actor, room, admission, lobby, manage, room_id):
    if admission != "host":
        abort(403)
    choice = request.form.get("cohost_action")
    if choice not in {"appoint", "remove"}:
        abort(400)
    try:
        member = str(UUID(str(request.form.get("staff_id"))))
    except ValueError:
        abort(400)
    try:
        done = db.rpc("scanmeet_set_class_cohost", {
            "p_room_id": str(room_id), "p_school_id": room["school_id"], "p_host_id": actor.id,
            "p_user_id": member, "p_enabled": choice == "appoint",
        }).execute().data
    except APIError:
        abort(503)
    if done is not True:
        abort(409)
    return redirect(url_for("scanmeet.rooms.detail", room_id=room_id), code=303)


def _collaboration_access(room, admission):
    if not collaboration_enabled():
        abort(404)
    if admission not in {"host", "cohost", "participant"}:
        abort(403)
    end = parse_dt(room.get("expires_at"))
    if room.get("status") != "active" or not end or end <= datetime.now(timezone.utc):
        abort(409)


def _room_json(value, status=200):
    response = jsonify(value)
    response.status_code = status
    response.headers["Cache-Control"] = "private, no-store"
    return response


@rooms_bp.post("/<uuid:room_id>/moderate-media")
@_entry(detail=True)
@csrf_required
def moderate_media(db, actor, room, admission, lobby, manage, room_id):
    if not media_moderation_enabled():
        return _room_json({"error": "media_moderation_disabled"}, 404)
    if actor.school_id != room["school_id"] or admission not in {"host", "cohost"}:
        return _room_json({"error": "media_moderation_forbidden"}, 403)
    if not ready_for_admission(room):
        return _room_json({"error": "room_not_active"}, 409)
    if request.content_length is None or request.content_length > 1024:
        return _room_json({"error": "invalid_media_moderation"}, 413)
    value = request.get_json(silent=True)
    if not isinstance(value, dict) or set(value) != {"identity", "action"}:
        return _room_json({"error": "invalid_media_moderation"}, 400)
    identity, action = value["identity"], value["action"]
    if (not isinstance(identity, str) or not moderation.IDENTITY.fullmatch(identity)
            or not isinstance(action, str) or action not in moderation.ACTIONS):
        return _room_json({"error": "invalid_media_moderation"}, 400)

    settings = _media_configuration()
    if settings is None:
        return _room_json({"error": "media_unavailable"}, 503)
    room_name = f"class-{room_id}"
    try:
        # Resolve the opaque media identity only against current admissions in
        # this room. Never convert a browser-supplied UUID or track into authority.
        admitted = _rows(db.table("scanmeet_class_lobby").select(LOBBY_FIELDS)
                         .eq("room_id", str(room_id)).eq("status", "admitted")
                         .order("user_id").limit(200))
        target_lobby = next((row for row in admitted
                             if compare_digest(identity, participant_identity(
                                 settings, room_name, row["user_id"]))), None)
        if (not target_lobby or target_lobby["user_id"] in {room["host_id"], actor.id}
                or target_lobby["cohost_granted_at"]):
            return _room_json({"error": "media_target_forbidden"}, 403)
        target = _actor(db, target_lobby["user_id"])
        if (target.school_id != room["school_id"]
                or _role(db, room, target, _assignments(db, target), target_lobby) != "participant"):
            return _room_json({"error": "media_target_forbidden"}, 403)
        changed = moderation.ClassMediaModerator(current_app.config).mute_source(room_name, identity, action)
    except APIError:
        return _room_json({"error": "media_unavailable"}, 503)
    except Exception as exc:
        # Provider errors may carry user identifiers or transport details. Do
        # not include request IDs, credentials, or raw upstream messages here.
        from werkzeug.exceptions import HTTPException
        if isinstance(exc, HTTPException):
            raise
        current_app.logger.warning("ScanMeet media moderation unavailable (%s)", type(exc).__name__)
        return _room_json({"error": "media_unavailable"}, 503)
    return _room_json({"status": "muted" if changed else "already_off"})


def _publish_room_activity(db, actor, room_id, payload):
    person = _one(db.table("profiles").select("full_name").eq("id", actor.id))
    name = ((person or {}).get("full_name") or "Peserta").strip()[:120] or "Peserta"
    try:
        db.table(collab.TABLE).insert(dict(
            payload, room_id=str(room_id), author_id=actor.id, author_name=name,
        ), returning="minimal").execute()
    except APIError as exc:
        if exc.code == "P0001":
            if exc.message == "scanmeet_room_closed":
                return _room_json({"error": "room_closed"}, 409)
            if exc.message == "scanmeet_room_limit":
                return _room_json({"error": "room_limit"}, 409)
            if exc.message == "scanmeet_room_slow_down":
                return _room_json({"error": "slow_down"}, 429)
        return _room_json({"error": "unavailable"}, 503)
    return _room_json({"ok": True}, 201)


@rooms_bp.get("/<uuid:room_id>/activity")
@_entry(detail=True)
def activity(db, actor, room, admission, lobby, manage, room_id):
    _collaboration_access(room, admission)
    try:
        common = "id,author_name,created_at"
        messages = _rows(db.table(collab.TABLE).select(common + ",message")
                         .eq("room_id", str(room_id)).eq("kind", "message")
                         .order("created_at", desc=True).order("id", desc=True).limit(60))
        files = _rows(db.table(collab.TABLE).select(common + ",filename,size_bytes")
                      .eq("room_id", str(room_id)).eq("kind", "file")
                      .order("created_at", desc=True).limit(8))
    except APIError:
        return _room_json({"error": "unavailable"}, 503)
    def public_row(row, *fields):
        return {key: row[key] for key in ("id", "author_name", "created_at", *fields)}

    return _room_json({
        "messages": [public_row(row, "message") for row in reversed(messages)],
        "files": [{**public_row(row, "filename", "size_bytes"), "url": url_for(
            "scanmeet.rooms.download_room_file", room_id=room_id, file_id=row["id"])}
            for row in files],
    })


@rooms_bp.post("/<uuid:room_id>/messages")
@_entry(detail=True)
@csrf_required
def send_room_message(db, actor, room, admission, lobby, manage, room_id):
    _collaboration_access(room, admission)
    if request.content_length is None or request.content_length > 8192:
        return _room_json({"error": "invalid_message"}, 413)
    value = request.get_json(silent=True)
    try:
        message = collab.validate_message(value.get("message") if isinstance(value, dict) else None)
    except ValueError:
        return _room_json({"error": "invalid_message"}, 400)
    return _publish_room_activity(db, actor, room_id, {"kind": "message", "message": message})


@rooms_bp.post("/<uuid:room_id>/files")
@_entry(detail=True)
@csrf_required
def upload_room_file(db, actor, room, admission, lobby, manage, room_id):
    _collaboration_access(room, admission)
    if admission not in {"host", "cohost"}:
        abort(403)
    size = request.content_length
    if size is None or not 0 < size <= collab.MAX_BYTES:
        return _room_json({"error": "file_size"}, 413)
    if request.mimetype != "application/octet-stream":
        return _room_json({"error": "invalid_file"}, 415)
    name = unquote(request.headers.get("X-ScanMeet-File", "")[:1440], errors="replace").strip()
    content = request.stream.read(collab.MAX_BYTES + 1)
    if len(content) != size:
        return _room_json({"error": "file_size"}, 413)
    try:
        kind = collab.validate_file(name, content)
    except ValueError as exc:
        return _room_json({"error": str(exc)}, 400)
    return _publish_room_activity(db, actor, room_id, {
        "kind": "file", "filename": name, "media_type": kind,
        "size_bytes": len(content), "content": "\\x" + content.hex(),
    })


@rooms_bp.get("/<uuid:room_id>/files/<uuid:file_id>")
@_entry(detail=True)
def download_room_file(db, actor, room, admission, lobby, manage, room_id, file_id):
    _collaboration_access(room, admission)
    try:
        row = _one(db.table(collab.TABLE).select("filename,media_type,size_bytes,content")
                   .eq("room_id", str(room_id)).eq("id", str(file_id)).eq("kind", "file"))
    except APIError:
        abort(503)
    if not row:
        abort(404)
    encoded = row["content"]
    if not isinstance(encoded, str) or not encoded.startswith("\\x"):
        abort(503)
    try:
        content = bytes.fromhex(encoded[2:])
    except ValueError:
        abort(503)
    if len(content) != row["size_bytes"] or len(content) > collab.MAX_BYTES:
        abort(503)
    response = send_file(BytesIO(content), mimetype="application/octet-stream",
                         as_attachment=True, download_name=row["filename"], conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


def _board_active(room, admission, *, edit=False):
    if not board_enabled():
        abort(404)
    allowed = {"host", "cohost"} if edit else {"host", "cohost", "participant"}
    if admission not in allowed:
        abort(403)
    end = parse_dt(room.get("expires_at"))
    if room["status"] != "active" or not end or end <= datetime.now(timezone.utc):
        abort(409)


def _board_conflict(exc):
    if exc.code in {"23505", "P0001"}:
        return _room_json({"error": "board_changed_or_closed"}, 409)
    return _room_json({"error": "unavailable"}, 503)


def _board_revision(value):
    return type(value) is int and 0 <= value < 2_147_483_647


@rooms_bp.get("/<uuid:room_id>/whiteboard")
@_entry(detail=True)
def whiteboard(db, actor, room, admission, lobby, manage, room_id):
    _board_active(room, admission)
    known = request.args.get("revision", default=-1, type=int)
    row = _one(db.table(board.TABLE).select("revision,strokes").eq("room_id", str(room_id)).neq("revision", known))
    if row:
        return _room_json({"revision": row["revision"], "strokes": row["strokes"]})
    if known > 0:
        return _room_json({"unchanged": True})
    return _room_json({"revision": 0, "strokes": []})


@rooms_bp.post("/<uuid:room_id>/whiteboard")
@_entry(detail=True)
@csrf_required
def update_whiteboard(db, actor, room, admission, lobby, manage, room_id):
    _board_active(room, admission, edit=True)
    if request.content_length is None or request.content_length > board.SIZE_LIMIT:
        return _room_json({"error": "board_limit"}, 413)
    raw = request.get_json(silent=True)
    if not isinstance(raw, dict) or not _board_revision(raw.get("revision")):
        return _room_json({"error": "invalid_board"}, 400)
    try:
        strokes = board.validate_strokes(raw.get("strokes"))
    except (ValueError, OverflowError):
        return _room_json({"error": "invalid_board"}, 400)
    expected = raw["revision"]
    changed = {"revision": expected + 1, "strokes": strokes}
    images = [shape for shape in strokes if shape["tool"] == "bitmap"]
    if images:
        if not board_bitmap_enabled():
            # Rollback switch refuses new images but doesn't strand an existing board.
            prior = _one(db.table(board.TABLE).select("strokes")
                         .eq("room_id", str(room_id)).eq("revision", expected))
            existing = [shape for shape in (prior or {}).get("strokes", []) if shape.get("tool") == "bitmap"]
            for shape in images:
                if shape not in existing:
                    return _room_json({"error": "board_bitmap_disabled"}, 400)
                existing.remove(shape)
        if len(json.dumps(changed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > board.SIZE_LIMIT - 48:
            return _room_json({"error": "board_limit"}, 413)
    try:
        if expected == 0:
            db.table(board.TABLE).insert(dict(changed, room_id=str(room_id)), returning="minimal").execute()
        else:
            updated = _rows(db.table(board.TABLE).update(changed).eq("room_id", str(room_id))
                            .eq("revision", expected))
            if not updated:
                return _room_json({"error": "board_changed_or_closed"}, 409)
    except APIError as exc:
        return _board_conflict(exc)
    return _room_json(changed if images else {"revision": expected + 1})


@rooms_bp.post("/<uuid:room_id>/whiteboard/publish")
@_entry(detail=True)
@csrf_required
def publish_whiteboard(db, actor, room, admission, lobby, manage, room_id):
    _board_active(room, admission, edit=True)
    if request.content_length is None or request.content_length > 1024:
        return _room_json({"error": "invalid_board"}, 413)
    body = request.get_json(silent=True)
    expected = body.get("revision") if isinstance(body, dict) else None
    if not _board_revision(expected) or expected == 0:
        return _room_json({"error": "invalid_board"}, 400)
    row = _one(db.table(board.TABLE).select("revision,strokes").eq("room_id", str(room_id)).eq("revision", expected))
    if not row:
        return _room_json({"error": "board_changed_or_closed"}, 409)
    if not row["strokes"]:
        return _room_json({"error": "empty_board"}, 400)
    try:
        updated = _rows(db.table(board.TABLE).update({
            "result_strokes": row["strokes"], "result_until": (datetime.now(timezone.utc)+timedelta(days=30)).isoformat(),
        }).eq("room_id", str(room_id)).eq("revision", expected))
    except APIError as exc:
        return _board_conflict(exc)
    if not updated:
        return _room_json({"error": "board_changed_or_closed"}, 409)
    link = url_for("scanmeet.rooms.whiteboard_result", room_id=room_id)
    return _room_json({"url": link})


def _board_result(room_id):
    if not class_rooms_enabled() or not board_enabled():
        abort(404)
    db = get_supabase()
    actor = _actor(db, g.user_id)
    room = _one(db.table("scanmeet_class_rooms").select(ROOM_FIELDS).eq("id", str(room_id)))
    if not room or room["school_id"] != actor.school_id or room["status"] not in {"active", "ending", "ended"}:
        abort(404)
    if not _enabled_school(db, room["school_id"]):
        abort(404)
    lobby = _own_lobby(db, room["id"], actor.id)
    if _role(db, room, actor, _assignments(db, actor), lobby) not in {"host", "cohost", "participant"}:
        abort(404)
    row = _one(db.table(board.TABLE).select("result_strokes,result_until").eq("room_id", str(room_id)))
    exp = parse_dt(row["result_until"]) if row else None
    if not exp or exp <= datetime.now(timezone.utc):
        abort(404)
    return room, row["result_strokes"]


@rooms_bp.get("/<uuid:room_id>/whiteboard/result")
@login_required
def whiteboard_result(room_id):
    room, strokes = _board_result(room_id)
    response = current_app.make_response(render_template("scanmeet/whiteboard_result.html", room=room, strokes=strokes))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@rooms_bp.get("/<uuid:room_id>/whiteboard/result.pdf")
@login_required
def whiteboard_pdf(room_id):
    room, strokes = _board_result(room_id)
    response = send_file(board.render_pdf(room["title"], strokes), as_attachment=True, conditional=False,
                         download_name=f"scanmeet-anotasi-{room_id}.pdf", mimetype="application/pdf")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
