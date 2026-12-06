"""Post-meeting recording links for ordinary ScanMeet; no media or Drive API."""
import os
from datetime import datetime, timezone
from uuid import uuid4

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for
from postgrest.exceptions import APIError

from app.routes import scanmeet_rooms as rooms
from app.services import scanmeet_class_policy as policy
from app.services.audit_service import log_activity
from app.services.scanmeet_recording_links import can_edit, drive_material_url, material_label
from app.utils.auth import get_supabase, login_required
from app.utils.csrf import csrf_required

recordings_bp = Blueprint("recordings", __name__, url_prefix="/recordings")
_TABLE = "scanmeet_recording_links"
_FIELDS = "room_id,drive_url,visibility,public_id,revision,created_by"
_ROOM_FIELDS = rooms.ROOM_FIELDS + ",ended_at"


def enabled():
    flag = "SCANMEET_RECORDING_LINKS_ENABLED"
    value = current_app.config.get(flag, os.environ.get(flag, ""))
    return rooms.class_rooms_enabled() and str(value).strip().lower() in {
        "true", "on", "yes", "1"
    }


def _room(db, room_id):
    row = rooms._one(db.table("scanmeet_class_rooms").select(_ROOM_FIELDS).eq("id", str(room_id)))
    if not row or row["status"] != "ended" or not row["ended_at"] or row["room_kind"] not in rooms.ROOM_TYPES:
        abort(404)
    return row


def _on():
    if not enabled():
        abort(404)


def _role(db, actor, room, assignments):
    if actor.school_id != room["school_id"]:
        return None
    lobby = rooms._own_lobby(db, room["id"], actor.id)
    return rooms._role(db, room, actor, assignments, lobby)


def _active_owner_role(db, room, owner_id):
    owner = rooms._one(db.table("profiles").select("id,role,school_id,class_id,status").eq("id", owner_id))
    if not owner or owner["status"] != "active" or owner["school_id"] != room["school_id"]:
        return None
    member = policy.Member(owner["id"], owner["role"], owner["school_id"], owner["class_id"])
    return _role(db, member, room, rooms._assignments(db, member))


def _context(room_id):
    _on()
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    room = _room(db, room_id)
    if actor.school_id != room["school_id"] or not rooms._enabled_school(db, room["school_id"]):
        abort(404)
    admission = _role(db, actor, room, rooms._assignments(db, actor))
    if admission not in {"host", "cohost", "participant"}:
        abort(404)
    row = rooms._one(db.table(_TABLE).select(_FIELDS).eq("room_id", str(room_id)))
    if row:
        if row["created_by"] == actor.id:
            if admission not in {"host", "cohost"}:
                abort(404)
            owner_role = admission
        else:
            owner_role = _active_owner_role(db, room, row["created_by"])
        row = dict(row, suspended=owner_role not in {"host", "cohost"} or
                   (row["visibility"] == "public" and owner_role != "host"))
    return db, actor, room, admission, row


@recordings_bp.errorhandler(APIError)
def data_unavailable(_exc):
    # A database exception can contain the rejected row and private Drive link.
    current_app.logger.warning("ScanMeet recording link database operation unavailable")
    return "Materi pascarapat belum dapat dimuat. Coba lagi.", 503


@recordings_bp.after_request
def privacy(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


@recordings_bp.get("")
@login_required
def index():
    _on()
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    if not rooms._enabled_school(db, actor.school_id):
        abort(404)
    assignments = rooms._assignments(db, actor)
    recent = rooms._rows(db.table("scanmeet_class_rooms").select(_ROOM_FIELDS)
                        .eq("school_id", actor.school_id).eq("status", "ended")
                        .in_("room_kind", list(rooms.ROOM_TYPES)).order("ended_at", desc=True).limit(40))
    visible = [row for row in recent if row["ended_at"] and
               _role(db, actor, row, assignments) in {"host", "cohost", "participant"}]
    return render_template("scanmeet/recording_links.html", meetings=visible)


def _screen(room, admission, actor, row, error="", status=200):
    suspended = bool(row and row["suspended"])
    visible = None if suspended and not can_edit(admission, actor.id, row) else row
    return render_template("scanmeet/recording_links.html", room=room, record=visible,
                           material_kind=material_label(visible["drive_url"]) if visible else None,
                           suspended=suspended and admission == "host",
                           edit=can_edit(admission, actor.id, row), host=(admission == "host"), error=error), status


@recordings_bp.get("/room/<uuid:room_id>")
@login_required
def detail(room_id):
    _, actor, room, admission, row = _context(room_id)
    return _screen(room, admission, actor, row)


@recordings_bp.post("/room/<uuid:room_id>")
@login_required
@csrf_required
def mutate(room_id):
    db, actor, room, admission, row = _context(room_id)
    if not can_edit(admission, actor.id, row):
        abort(403)
    form = request.form
    expected = row["revision"] if row else ""
    operation = form.get("action")
    if form.get("revision") != expected:
        return _screen(room, admission, actor, row, "changed", 409)
    if operation == "delete":
        if not row:
            abort(404)
        action = "delete"
        changed = db.table(_TABLE).delete().eq("room_id", str(room_id)).eq("created_by", actor.id).eq("revision", expected).execute().data
        visibility = None
    elif operation == "save":
        visibility = form.get("visibility", "private")
        if visibility not in {"private", "public"}:
            abort(400)
        if visibility == "public":
            if admission != "host":
                abort(403)
            if form.get("confirm_public") != "yes":
                return _screen(room, admission, actor, row, "confirm_public", 400)
        try:
            link = drive_material_url(form.get("drive_url", "").strip())
        except ValueError:
            return _screen(room, admission, actor, row, "bad_drive_url", 400)
        public_id = None
        if visibility == "public":
            public_id = (row["public_id"] if row and row["drive_url"] == link and row["public_id"]
                         else str(uuid4()))
        values = {"drive_url": link, "visibility": visibility, "public_id": public_id,
                  "revision": str(uuid4()), "updated_at": datetime.now(timezone.utc).isoformat()}
        if row:
            action = "update"
            changed = db.table(_TABLE).update(values).eq("room_id", str(room_id)).eq("created_by", actor.id).eq("revision", expected).execute().data
        else:
            action = "create"
            try:
                changed = db.table(_TABLE).insert(dict(values, room_id=str(room_id), created_by=actor.id)).execute().data
            except APIError as exc:
                if exc.code != "23505":
                    raise
                changed = None
    else:
        abort(400)
    if not changed:
        return _screen(room, admission, actor, row, "changed", 409)
    log_activity(action, _TABLE, room_id, old_data={"visibility": row["visibility"]} if row else None,
                 new_data={"visibility": visibility} if visibility else None)
    return redirect(url_for("scanmeet.recordings.detail", room_id=room_id), code=303)


@recordings_bp.get("/public/<uuid:public_id>")
def public(public_id):
    _on()
    db = get_supabase()
    row = rooms._one(db.table(_TABLE).select("room_id,drive_url,created_by").eq("public_id", str(public_id))
                     .eq("visibility", "public"))
    if not row:
        abort(404)
    room = _room(db, row["room_id"])
    if not rooms._enabled_school(db, room["school_id"]) or (
        row["created_by"] != room["host_id"] or _active_owner_role(db, room, row["created_by"]) != "host"
    ):
        abort(404)
    # Intentionally expose neither school, meeting title, room ID, nor uploader.
    lang = request.accept_languages.best_match(("id", "en"), default="id")
    response = current_app.make_response(render_template(
        "scanmeet/recording_public.html", drive_url=row["drive_url"],
        material_kind=material_label(row["drive_url"]), content_lang=lang,
    ))
    response.vary.add("Accept-Language")
    return response
