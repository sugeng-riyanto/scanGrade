"""Standalone classroom rules, independent from ScanMeet's exam policies.

Callers must read identities, membership, assignment, and invitation from the
server datastore. None of those observations are accepted from form inputs.
The policy is intentionally separate from feature, entitlement and quota gates.
"""
from dataclasses import dataclass

TEACHER = "guru"
STUDENT = "murid"
SCHOOL_ADMIN = "admin_sekolah"
PLATFORM_ADMIN = "super_admin"
STAFF = frozenset({TEACHER, SCHOOL_ADMIN, "principal", "vice_principal"})
INVITABLE_STAFF = STAFF | {PLATFORM_ADMIN}
ROOM_KINDS = frozenset({"class", "staff", "school", "student", "seminar"})


@dataclass(frozen=True)
class Member:
    id: str
    role: str
    school_id: str | None
    class_id: str | None = None


@dataclass(frozen=True)
class Classroom:
    school_id: str
    class_id: str | None
    host_id: str
    kind: str = "class"
    staff_authorized: bool = False  # Recorded by a verified school approver, not from the browser.


def can_schedule(actor: Member, school_id: str, *, assigned_to_class: bool = False) -> bool:
    return bool(actor.id and school_id and actor.school_id == school_id) and (
        actor.role == SCHOOL_ADMIN or (actor.role == TEACHER and assigned_to_class)
    )


def can_host(actor: Member, room: Classroom, *, assigned_to_class: bool = False) -> bool:
    if not actor.id or not room.school_id or actor.school_id != room.school_id or room.kind not in ROOM_KINDS:
        return False
    if room.kind == "class":
        return bool(room.class_id) and can_schedule(
            actor, room.school_id, assigned_to_class=assigned_to_class
        )
    if room.kind == "staff":
        return actor.role in STAFF
    if room.kind == "school":
        return actor.role == SCHOOL_ADMIN or (actor.role in STAFF and room.staff_authorized)
    # Student meetings keep a staff host even if pupils lead their discussion.
    return actor.role in STAFF and room.staff_authorized


def can_manage_schedule(actor: Member, room: Classroom, *, assigned_to_class: bool = False) -> bool:
    """School staff can manage schedules without being granted media access."""
    return bool(actor.id and room.school_id and actor.school_id == room.school_id and room.kind in ROOM_KINDS) and (
        actor.role == SCHOOL_ADMIN or (
            actor.id == room.host_id and can_host(actor, room, assigned_to_class=assigned_to_class)
        )
    )


def admission_role(
    actor: Member, room: Classroom, *, assigned_to_class: bool = False,
    invited: bool = False, approved_in_lobby: bool = False, cohost_granted: bool = False,
) -> str | None:
    """Return media role or lobby state, never a token. A room link is not permission."""
    if (not actor.id or not room.school_id or not room.host_id or room.kind not in ROOM_KINDS
            or (room.kind == "class" and not room.class_id)):
        return None
    same_school = actor.school_id == room.school_id
    if actor.id == room.host_id and can_host(actor, room, assigned_to_class=assigned_to_class):
        return "host"
    # Public view-only tickets are issued by a distinct public event route.
    # Never derive a seminar speaker role from ordinary membership.
    if room.kind == "seminar":
        return None
    if actor.role == STUDENT:
        eligible = same_school and (
            (room.kind == "class" and actor.class_id == room.class_id)
            or room.kind == "school"
            or (room.kind == "student" and room.staff_authorized and invited)
        )
    elif actor.role in STAFF and room.kind in {"staff", "school"}:
        eligible = same_school
    elif actor.role in INVITABLE_STAFF:
        eligible = invited and (same_school or actor.role == PLATFORM_ADMIN)
    else:
        eligible = False
    if not eligible:
        return None
    if not approved_in_lobby:
        return "lobby"
    if cohost_granted and invited and same_school and actor.role in STAFF:
        return "cohost"
    return "participant"
