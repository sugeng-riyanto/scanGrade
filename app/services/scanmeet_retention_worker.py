"""Bounded ordinary-room retention; no content, user labels, or external sends.

A private outbox row is the notice. Its database primary key makes recording
one notice safe across repeated passes or worker restarts; never mirror it to a
non-idempotent messaging API. Consumers must recheck current room eligibility
and the deadline before displaying it.
"""
from datetime import datetime, timezone
from uuid import UUID

from postgrest.exceptions import APIError

from app.services import scanmeet_class_policy as room_policy
from app.services import scanmeet_retention_policy as retention
from app.services.live_policy import setting

FLAG = "SCANMEET_ARCHIVE_RETENTION_ENABLED"
ROOMS = "scanmeet_class_rooms"
LOBBY = "scanmeet_class_lobby"
OUTBOX = "scanmeet_room_retention_notices"
ACTIVITY = "scanmeet_room_activity"
BOARD = "scanmeet_whiteboards"
ATTENDANCE = "scanmeet_room_attendance"
PURGE_RPC = "scanmeet_purge_expired_rooms"
ROOM_KINDS = ("class", "staff", "school")
ROOM_SELECT = "id,school_id,class_id,host_id,room_kind,approved_by,started_at,ended_at,retention_managed"
LOBBY_SELECT = "user_id,status,invited_at,cohost_granted_at"
PROFILE_SELECT = "id,school_id,class_id,role,status"
_MAX_ROOMS = 5
_MAX_ATTENDEES = 50
_MAX_PURGE = 25


def enabled(config):
    configured = config.get(FLAG)
    value = setting(config, FLAG) if configured is None else str(configured).strip()
    return value.lower() in {"true", "yes", "on", "1"}


def _rows(query):
    return query.execute().data or []


def _has(query):
    return bool(_rows(query.limit(1)))


def _uuid(value):
    return str(UUID(str(value)))


def _time(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime) or parsed.utcoffset() is None:
        raise ValueError("Retention timestamp must have a time zone")
    return parsed.astimezone(timezone.utc)


def eligible_room_role(db, room, profile, lobby):
    """Re-evaluate this non-guest's current role, not their historical role."""
    if (not profile or profile.get("status") != "active" or not room.get("school_id")
            or profile.get("school_id") != room["school_id"] or not profile.get("id")):
        return None
    if room.get("room_kind") not in ROOM_KINDS:
        return None
    actor = room_policy.Member(profile["id"], profile.get("role"), profile["school_id"],
                               profile.get("class_id"))
    host = actor.id == room.get("host_id")
    if not host and (not lobby or lobby.get("status") != "admitted"):
        return None
    assigned = bool(host and actor.role == room_policy.TEACHER and room.get("class_id") and _has(
        db.table("teacher_assignments").select("class_id").eq("teacher_id", actor.id)
        .eq("school_id", room["school_id"]).eq("class_id", room["class_id"])
    ))
    approved = bool(host and room["room_kind"] == "school" and room.get("approved_by") and _has(
        db.table("profiles").select("id").eq("id", room["approved_by"])
        .eq("school_id", room["school_id"]).eq("role", room_policy.SCHOOL_ADMIN)
        .eq("status", "active")
    ))
    classroom = room_policy.Classroom(room["school_id"], room.get("class_id"), room["host_id"],
                                     room["room_kind"], approved is True and host)
    role = room_policy.admission_role(
        actor, classroom, assigned_to_class=assigned, invited=bool(lobby and lobby.get("invited_at")),
        approved_in_lobby=bool(lobby and lobby.get("status") == "admitted"),
        cohost_granted=bool(lobby and lobby.get("cohost_granted_at")),
    )
    return role if role in {"host", "cohost", "participant"} else None


def _notice_payloads(db, room, lobby_rows, *, now, include_host):
    ended = _time(room["ended_at"])
    if not room.get("started_at") or _time(room["started_at"]) > ended:
        return []
    decision = retention.plan(managed=room["retention_managed"], ended_at=ended, now=now)
    if decision.phase is not retention.Phase.NOTICE_DUE:
        return []
    room_id = _uuid(room["id"])
    host_id = _uuid(room["host_id"])
    # DB-enforced per-room membership uniqueness. Inactive and other-school
    # identities are omitted even before application-side role evaluation.
    lobby_by_id = {_uuid(row["user_id"]): row for row in lobby_rows}
    candidates = list(lobby_by_id)
    if include_host and host_id not in lobby_by_id:
        candidates.append(host_id)
    if not candidates:
        return []
    profiles = _rows(db.table("profiles").select(PROFILE_SELECT)
                     .eq("school_id", room["school_id"]).eq("status", "active").in_("id", candidates))
    roles = {
        profile["id"]: role for profile in profiles
        if (role := eligible_room_role(db, room, profile, lobby_by_id.get(profile["id"])))
    }
    if not roles:
        return []
    # Store only existence booleans. No message, name, file bytes, strokes, or
    # attendance rows are loaded into the worker or into the private notice.
    shared = _has(db.table(ACTIVITY).select("id").eq("room_id", room_id).in_("kind", ["message", "file"]))
    if not shared:
        shared = _has(db.table(BOARD).select("room_id").eq("room_id", room_id)
                      .not_.is_("result_strokes", "null"))
    host_attendance = bool(not shared and any(role in {"host", "cohost"} for role in roles.values())
                           and _has(db.table(ATTENDANCE).select("id").eq("room_id", room_id)
                                    .eq("event_type", "participant_joined")))
    return [
        {"room_id": room_id, "user_id": _uuid(user), "deadline_at": decision.delete_at.isoformat()}
        for user, role in roles.items()
        if retention.should_warn(
            decision, room_role=role, same_school=True, authorized=True, notice_exists=False,
            has_downloadable_items=shared or (host_attendance and role in {"host", "cohost"}),
        )
    ]


def _candidate_rooms(db, now):
    return (db.table(ROOMS).select(ROOM_SELECT).eq("retention_managed", True)
            .eq("status", "ended").is_("retention_purged_at", "null").in_("room_kind", list(ROOM_KINDS))
            .not_.is_("started_at", "null")
            .gt("ended_at", (now - retention.DELETE_AFTER).isoformat())
            .lte("ended_at", (now - retention.WARNING_AFTER).isoformat()))


class Sweep:
    """Worker-local keyset cursor; correctness survives losing it on restart."""
    def __init__(self):
        self.after_room = None
        self.after_user = None

    def run(self, db, *, now=None):
        moment = _time(now if now is not None else datetime.now(timezone.utc))
        # Cleanup never waits for a queue/presentation failure. Scope, cutoff,
        # limits and transactional deletion are enforced by the database RPC.
        purged = db.rpc(PURGE_RPC, {"p_limit": _MAX_PURGE}).execute().data
        if type(purged) is not int or not 0 <= purged <= _MAX_PURGE:
            raise ValueError("Unexpected room purge result")

        summary = {"purged": purged, "rooms": 0, "queued": 0}
        for _ in range(_MAX_ROOMS):
            query = _candidate_rooms(db, moment)
            if self.after_room:
                closed, identifier = self.after_room
                if self.after_user:
                    room = _rows(query.eq("id", identifier).limit(1))
                    if not room:
                        self.after_user = None
                        continue
                else:
                    # Both cursor components are canonicalized by local code,
                    # never taken from a request or from free-form room data.
                    room = _rows(query.or_(
                        f"ended_at.gt.{closed},and(ended_at.eq.{closed},id.gt.{identifier})"
                    ).order("ended_at").order("id").limit(1))
            else:
                room = _rows(query.order("ended_at").order("id").limit(1))
            if not room:
                self.after_room = None
                break
            room = room[0]
            room_id = _uuid(room["id"])
            query = db.table(LOBBY).select(LOBBY_SELECT).eq("room_id", room_id).eq("status", "admitted")
            if self.after_user:
                query = query.gt("user_id", self.after_user)
            lobby = _rows(query.order("user_id").limit(_MAX_ATTENDEES + 1))
            payloads = _notice_payloads(db, room, lobby[:_MAX_ATTENDEES], now=moment,
                                        include_host=self.after_user is None)
            if payloads:
                written = _rows(db.table(OUTBOX).upsert(
                    payloads, on_conflict="room_id,user_id,deadline_at", ignore_duplicates=True,
                ))
                summary["queued"] += len(written)
            # Advance only after success. Otherwise replay this page; the
            # outbox's atomic conflict key makes a lost response harmless.
            self.after_room = (_time(room["ended_at"]).isoformat(), room_id)
            summary["rooms"] += 1
            if len(lobby) > _MAX_ATTENDEES:
                self.after_user = _uuid(lobby[_MAX_ATTENDEES - 1]["user_id"])
                break
            self.after_user = None
        return summary


def legacy_media_query(db, *, table, fields, feature_enabled):
    """Never feed managed rows to the old date-only attendance/board deletes.

    Also protect queued managed rooms if the feature switch is later turned
    off. The sole fallback is a confirmed pre-migration database and a switch
    that is off. An unavailable/ambiguous schema never authorizes a delete.
    """
    try:
        db.table(ROOMS).select("retention_managed").limit(0).execute()
    except APIError as exc:
        if (feature_enabled or exc.code != "42703"
                or "retention_managed" not in str(exc.message)):
            raise
        return db.table(table).select(fields)
    return (db.table(table).select(fields + ",scanmeet_class_rooms!inner(retention_managed)")
            .eq("scanmeet_class_rooms.retention_managed", False))
