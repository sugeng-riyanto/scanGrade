from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.services.scanmeet_parent_event_policy import (
    Account, Event, Lobby, admission, event_access_enabled, publish_sources, sponsoring_school,
)

ADMIN = Account("owner", "admin_sekolah", "school-a", True)
OPERATOR = Account("operator", "super_admin", None, True)
GUEST = Account("parent", "meeting_guest", None, True)
EVENT = Event("event-a", "school-a", ADMIN.id, "active", "seminar")
APPROVED = Lobby(EVENT.id, GUEST.id, "admitted")


def role(actor=GUEST, event=EVENT, lobby=None, *, enabled=True, link=True):
    return admission(actor, event, lobby, enabled_for_school=enabled, opened_event_link=link)


def test_admin_cannot_choose_another_sponsoring_school_and_superadmin_must_choose():
    assert sponsoring_school(ADMIN) == "school-a"
    assert sponsoring_school(ADMIN, "school-b") is None
    assert sponsoring_school(OPERATOR) is None
    assert sponsoring_school(OPERATOR, "school-b") == "school-b"
    assert sponsoring_school(replace(ADMIN, active=False)) is None


@pytest.mark.parametrize("value", ["guru", "murid", "principal", "vice_principal", "meeting_guest"])
def test_other_roles_cannot_create_events(value):
    assert sponsoring_school(replace(ADMIN, role=value), "school-a") is None


def test_authenticated_parent_needs_link_and_host_lobby_decision():
    assert role(None) is None
    assert role(link=False, lobby=APPROVED) is None
    assert role() == "lobby"
    assert role(lobby=replace(APPROVED, user_id="other")) == "lobby"
    assert role(lobby=replace(APPROVED, event_id="other")) == "lobby"
    assert role(lobby=replace(APPROVED, status="waiting")) == "lobby"
    assert role(lobby=replace(APPROVED, status="denied")) is None
    assert role(lobby=APPROVED) == "attendee"
    assert role(replace(GUEST, active=False), lobby=APPROVED) is None


def test_other_school_authenticated_user_is_attendee_not_school_staff_here():
    other = Account("other-admin", "admin_sekolah", "school-b", True)
    assert role(other) == "lobby"
    allowed = Lobby(EVENT.id, other.id, "admitted")
    assert role(other, lobby=allowed) == "attendee"
    assert role(OPERATOR) == "lobby"  # Global admin is not a silent observer.


def test_only_current_bound_host_gets_screen_sharing():
    assert role(ADMIN, link=False) == "host"
    assert role(OPERATOR, replace(EVENT, host_id=OPERATOR.id), link=False) == "host"
    assert role(replace(ADMIN, role="guru"), link=False) is None
    assert role(replace(ADMIN, school_id="school-b"), link=False) is None
    assert publish_sources("attendee") == ("camera", "microphone")
    assert "screen_share" in publish_sources("host")
    assert publish_sources("lobby") == ()


@pytest.mark.parametrize("kind,status,enabled", [
    ("staff", "active", True), ("class", "active", True), ("school", "active", True),
    ("seminar", "ended", True), ("seminar", "ending", True), ("seminar", "active", False),
])
def test_private_closed_or_disabled_rooms_never_use_cross_school_policy(kind, status, enabled):
    assert role(event=replace(EVENT, kind=kind, status=status), lobby=APPROVED, enabled=enabled) is None


def test_explicit_school_allowlist_and_unexpired_non_pilot_entitlement_required():
    now = datetime.now(timezone.utc)
    license = dict(enabled=True, status="paid", class_mode_enabled=True,
                   valid_until=now + timedelta(days=2), class_pilot_until=None, archived_at=None)
    def allowed(*, enabled=True, npsn="90000001", entries=frozenset({"90000001"}), row=license):
        return event_access_enabled(enabled=enabled, npsn=npsn, allowed_npsns=entries, entitlement=row, now=now)
    assert allowed()
    assert not allowed(enabled=False)
    assert not allowed(npsn="90000002")
    assert not allowed(entries=frozenset({"90000001", "all"}))
    assert not allowed(row={**license, "class_pilot_until": now + timedelta(hours=2)})
    assert not allowed(row={**license, "class_pilot_until": now - timedelta(hours=2)})
    assert not allowed(row={**license, "valid_until": now - timedelta(hours=2)})
    untimed = dict(license)
    del untimed["class_pilot_until"]
    assert not allowed(row=untimed)
