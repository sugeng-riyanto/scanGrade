"""Authorized, on-demand archives for explicitly managed ordinary ScanMeet rooms."""
import csv
from datetime import datetime, timezone
from io import StringIO

from flask import Blueprint, abort, current_app, g, render_template, send_file
from postgrest.exceptions import APIError
from werkzeug.exceptions import NotFound

from app.routes import scanmeet_rooms as rooms
from app.services import scanmeet_archive_zip as archive
from app.services import scanmeet_attendance as attendance
from app.services import scanmeet_board as board
from app.services import scanmeet_collaboration as collab
from app.services import scanmeet_retention_policy as policy
from app.services.live_policy import setting
from app.utils.auth import get_supabase, login_required

archives_bp = Blueprint("archives", __name__, url_prefix="/arsip")
ROOM_FIELDS = rooms.ROOM_FIELDS + ",started_at,ended_at,retention_managed,retention_purged_at"
ELIGIBLE = frozenset({"host", "cohost", "participant"})


def enabled():
    return (rooms.class_rooms_enabled() and
            setting(current_app.config, "SCANMEET_ARCHIVE_RETENTION_ENABLED").lower() in {"on", "true", "1", "yes"})


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo is not None and value.utcoffset() is not None else None


def _available(room, now):
    if (not room or room.get("retention_managed") is not True or room.get("retention_purged_at")
            or room.get("status") != "ended" or room.get("room_kind") not in rooms.ROOM_TYPES):
        return None
    started = _timestamp(room.get("started_at"))
    ended = _timestamp(room.get("ended_at"))
    if not started or not ended or not started <= ended <= now:
        return None
    result = policy.plan(managed=True, ended_at=ended, now=now)
    return (result, ended) if result.archive_available else None


def _role(db, room, actor, assignments, lobby):
    if not actor.school_id or actor.school_id != room["school_id"]:
        return None
    role = rooms._role(db, room, actor, assignments, lobby)
    return role if role in ELIGIBLE else None


def _read_access(db, room_id):
    actor = rooms._actor(db, g.user_id)
    if not actor.school_id:
        abort(404)
    room = rooms._one(db.table("scanmeet_class_rooms").select(ROOM_FIELDS)
                      .eq("school_id", actor.school_id).eq("id", room_id))
    available = _available(room, datetime.now(timezone.utc))
    if not available:
        abort(404)
    role = _role(db, room, actor, rooms._assignments(db, actor), rooms._own_lobby(db, room_id, actor.id))
    if not role:
        abort(404)
    return room, role, *available


def _private(response):
    response.headers["Cache-Control"] = archive.CACHE_CONTROL
    response.headers["Surrogate-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _stamp(value):
    return value.astimezone(archive.WIB).strftime("%d/%m/%Y %H:%M WIB")


def _notice_rows(db, user_id, now, room_ids=None):
    query = (db.table("scanmeet_room_retention_notices").select("room_id,deadline_at")
             .eq("user_id", user_id).order("deadline_at"))
    if room_ids:
        query = query.in_("room_id", room_ids)
    rows = rooms._rows(query.limit(len(room_ids) if room_ids else 12))
    return [(row["room_id"], deadline) for row in rows
            if (deadline := _timestamp(row.get("deadline_at"))) and now < deadline]


def pending_notice():
    # A link badge only. No notice contents, writes or externally delivered messages.
    if not enabled() or not g.get("user_id"):
        return False
    db = get_supabase()
    try:
        for room_id, deadline in _notice_rows(db, g.user_id, datetime.now(timezone.utc)):
            try:
                _, _, decision, _ = _read_access(db, room_id)
            except NotFound:
                continue
            if decision.phase is policy.Phase.NOTICE_DUE and decision.delete_at == deadline:
                return True
    except APIError:
        return False
    return False


@archives_bp.get("")
@login_required
def index():
    if not enabled():
        abort(404)
    db = get_supabase()
    actor = rooms._actor(db, g.user_id)
    if not actor.school_id:
        abort(404)
    own_lobby = {row["room_id"]: row for row in rooms._rows(
        db.table("scanmeet_class_lobby").select("room_id," + rooms.LOBBY_FIELDS)
        .eq("user_id", actor.id).eq("status", "admitted").order("requested_at", desc=True).limit(100)
    )}
    def candidates():
        return (db.table("scanmeet_class_rooms").select(ROOM_FIELDS).eq("school_id", actor.school_id)
                .eq("retention_managed", True).eq("status", "ended"))
    hosted = rooms._rows(candidates().eq("host_id", actor.id).order("ended_at", desc=True).limit(100))
    admitted = rooms._rows(candidates().in_("id", sorted(own_lobby)).limit(100)) if own_lobby else []
    found = {room["id"]: room for room in hosted + admitted}
    assignments = rooms._assignments(db, actor)
    now = datetime.now(timezone.utc)
    soon = {}
    result = []
    for room in found.values():
        window = _available(room, now)
        if not window or not _role(db, room, actor, assignments, own_lobby.get(room["id"])):
            continue
        decision, ended = window
        if decision.phase is policy.Phase.NOTICE_DUE:
            soon[room["id"]] = decision.delete_at
        result.append(dict(id=room["id"], title=room["title"], ended=ended, ended_label=_stamp(ended),
                           deadline=_stamp(decision.delete_at), warn=False))
    if soon:
        due = set(_notice_rows(db, actor.id, now, sorted(soon)))
        for row in result:
            row["warn"] = (row["id"], soon.get(row["id"])) in due
    result.sort(key=lambda row: row["ended"], reverse=True)
    return _private(current_app.make_response(render_template("scanmeet/archives.html", archives=result)))


def _checked_rows(db, table, fields, room_id, kind, capacity):
    query = db.table(table).select(fields).eq("room_id", room_id).eq("kind", kind)
    result = rooms._rows(query.order("created_at").order("id").limit(capacity + 1))
    if len(result) > capacity:
        raise ValueError("Room export exceeds its stored-item contract")
    return result


def _cell(value):
    # Protect Excel/Sheets readers of transcript CSV, including after leading spaces.
    text = "" if value is None else str(value)
    leading = text.lstrip()
    if text[:1] in {"\t", "\r", "\n"} or leading[:1] in {"=", "+", "-", "@"}:
        return "'" + text
    return text


def _chat_bytes(rows):
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["Waktu", "Pengirim", "Pesan"])
    for row in rows:
        writer.writerow([_cell(row[k]) for k in ("created_at", "author_name", "message")])
    return out.getvalue().encode("utf-8-sig")


def _file_bytes(db, room_id, info):
    row = rooms._one(db.table(collab.TABLE).select("filename,size_bytes,media_type,content")
                     .eq("id", info["id"]).eq("room_id", room_id).eq("kind", "file"))
    if not row or any(row[key] != info[key] for key in ("filename", "size_bytes", "media_type")):
        raise ValueError("An attachment disappeared or changed")
    encoded = row["content"]
    if not isinstance(encoded, str) or not encoded.startswith("\\x"):
        raise ValueError("Unrecognized attachment representation")
    size = row["size_bytes"]
    if type(size) is not int or not 0 < size <= collab.MAX_BYTES or len(encoded) != size * 2 + 2:
        raise ValueError("Attachment length changed")
    data = bytes.fromhex(encoded[2:])
    if len(data) != size:
        raise ValueError("Attachment length changed")
    return data


def _source_entries(db, room, allowed):
    room_id, school_id = room["id"], room["school_id"]
    def entry(kind, name, reader):
        return archive.Entry(room_id, school_id, kind, name, True, reader)

    if "chat" in allowed:
        messages = _checked_rows(db, collab.TABLE, "id,author_name,created_at,message", room_id, "message", 250)
        if messages:
            yield entry("chat", "Chat-Rapat.csv", lambda: _chat_bytes(messages))
    if "shared_files" in allowed:
        for item in _checked_rows(db, collab.TABLE, "id,filename,size_bytes,media_type,created_at", room_id, "file", 8):
            yield entry("shared_files", item["filename"], lambda info=item: _file_bytes(db, room_id, info))
    if "whiteboard_results" in allowed:
        state = rooms._one(db.table(board.TABLE).select("result_strokes").eq("room_id", room_id))
        if state and state.get("result_strokes"):
            yield entry("whiteboard_results", "Whiteboard.pdf",
                        lambda: board.render_pdf(room["title"], state["result_strokes"]).getvalue())
    if "attendance" in allowed:
        # The room-role check already excludes attendees and administrators without a room role.
        from app.routes.scanmeet_attendance import _report_rows
        rows = _report_rows(db, room_id)
        if rows:
            yield entry("attendance", "Kehadiran.xlsx",
                        lambda: attendance.export_xlsx(room["title"], rows).getvalue())
            yield entry("attendance", "Kehadiran.pdf",
                        lambda: attendance.export_pdf(room["title"], rows).getvalue())


@archives_bp.get("/<uuid:room_id>.zip")
@login_required
def download(room_id):
    if not enabled():
        abort(404)
    db = get_supabase()
    room_id = str(room_id)
    result = None
    try:
        room, role, decision, ended = _read_access(db, room_id)
        allowed = policy.permitted_downloads(decision, room_role=role, same_school=True, authorized=True)
        result = archive.build_archive(
            decision=decision, room_id=room_id, school_id=room["school_id"], room_title=room["title"],
            ended_at=ended, room_role=role, same_school=True, authorized=True,
            entries=_source_entries(db, room, allowed),
        )
        # Do not send a prepared ZIP if any authorization or cutoff changed during assembly.
        final_room, final_role, _, final_ended = _read_access(db, room_id)
        if (final_room["school_id"] != room["school_id"] or final_role != role or final_ended != ended):
            abort(404)
        response = send_file(result.data, mimetype="application/zip", as_attachment=True,
                             download_name=result.filename, conditional=False, etag=False)
    except (APIError, ValueError, KeyError, TypeError, PermissionError):
        if result is not None:
            result.data.close()
        abort(503)
    except Exception:
        if result is not None:
            result.data.close()
        raise
    return _private(response)
