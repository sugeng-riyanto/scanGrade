"""Release-dark policy for invitation-link meetings, including parent meetings.

This module does not change the ordinary classroom's scope. Callers must use
fresh account and school records, a trusted event locator, and the event's own
lobby record. Browser-submitted roles, schools and lobby decisions are not
authoritative.
"""
from dataclasses import dataclass
from datetime import datetime
import re

from app.services import scanmeet_packages as packages

EVENT_KIND = "seminar"
HOST_ROLES = frozenset({"admin_sekolah", "super_admin"})
ATTENDEE_ROLES = HOST_ROLES | {"guru", "principal", "vice_principal", "murid", "meeting_guest"}
NPSN = re.compile(r"[0-9]{8}", re.ASCII)


@dataclass(frozen=True)
class Account:
    id: str
    role: str
    school_id: str | None
    active: bool


@dataclass(frozen=True)
class Event:
    id: str
    school_id: str
    host_id: str
    status: str
    kind: str


@dataclass(frozen=True)
class Lobby:
    event_id: str
    user_id: str
    status: str


def sponsoring_school(actor: Account | None, selected_school_id: str | None = None) -> str | None:
    """Super Admin must select an explicit target; school admin cannot switch scope."""
    if not actor or not actor.active or not actor.id:
        return None
    if actor.role == "super_admin":
        return selected_school_id or None
    if actor.role == "admin_sekolah" and actor.school_id:
        if selected_school_id is None or selected_school_id == actor.school_id:
            return actor.school_id
    return None


def event_access_enabled(*, enabled: bool, npsn: str, allowed_npsns: frozenset[str],
                         entitlement: dict | None, now: datetime) -> bool:
    """Fail closed: no public events from private-pilot or unapproved school access."""
    if enabled is not True or not isinstance(npsn, str) or not NPSN.fullmatch(npsn):
        return False
    if not allowed_npsns or any(not isinstance(item, str) or not NPSN.fullmatch(item) for item in allowed_npsns):
        return False
    return bool(npsn in allowed_npsns and entitlement
                and "class_pilot_until" in entitlement and entitlement["class_pilot_until"] is None
                and packages.class_access(entitlement, now=now))


def admission(actor: Account | None, event: Event, lobby: Lobby | None, *,
              enabled_for_school: bool, opened_event_link: bool) -> str | None:
    """A signed-in visitor with the link can ask for entry, not self-approve."""
    if not enabled_for_school or not event.id or not event.school_id or not event.host_id:
        return None
    if event.kind != EVENT_KIND or event.status not in {"scheduled", "active"}:
        return None
    if not actor or not actor.active or not actor.id or actor.role not in ATTENDEE_ROLES:
        return None
    if actor.id == event.host_id:
        return "host" if sponsoring_school(actor, event.school_id) == event.school_id else None
    if not opened_event_link:
        return None
    if not lobby or (lobby.event_id, lobby.user_id) != (event.id, actor.id):
        return "lobby"
    if lobby.status == "admitted":
        return "attendee"
    return "lobby" if lobby.status == "waiting" else None


def publish_sources(seat: str | None) -> tuple[str, ...]:
    """Parent attendees can speak and use a camera; sharing stays with the host."""
    if seat == "host":
        return ("camera", "microphone", "screen_share", "screen_share_audio")
    if seat == "attendee":
        return ("camera", "microphone")
    return ()
