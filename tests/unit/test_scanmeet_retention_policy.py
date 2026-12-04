from datetime import datetime, timedelta, timezone
import pytest
from app.services import scanmeet_retention_policy as policy

WIB = timezone(timedelta(hours=7))
CLOSED = datetime(2026, 12, 4, 20, 0, tzinfo=WIB)


def decision(days, delta=timedelta()):
    return policy.plan(managed=True, ended_at=CLOSED, now=CLOSED + timedelta(days=days) + delta)


@pytest.mark.parametrize("days,delta,phase", [
    (0, timedelta(), policy.Phase.RETAINED),
    (30, -timedelta(microseconds=1), policy.Phase.RETAINED),
    (30, timedelta(), policy.Phase.NOTICE_DUE),
    (31, -timedelta(microseconds=1), policy.Phase.NOTICE_DUE),
    (31, timedelta(), policy.Phase.EXPIRED),
    (32, timedelta(), policy.Phase.EXPIRED),
])
def test_elapsed_deadlines_and_exact_cutoff(days, delta, phase):
    result = decision(days, delta)
    assert result.phase is phase
    assert result.warn_at == CLOSED + timedelta(days=30)
    assert result.delete_at == CLOSED + timedelta(days=31)
    assert result.delete_at.tzinfo is timezone.utc
    assert bool(result.purge) is (phase is policy.Phase.EXPIRED)


def test_open_and_legacy_rooms_not_selected():
    open_room = policy.plan(managed=True, ended_at=None, now=CLOSED)
    old_room = policy.plan(managed=False, ended_at=CLOSED, now=CLOSED+timedelta(days=32))
    assert open_room.phase is policy.Phase.OPEN and not open_room.purge
    assert old_room.phase is policy.Phase.UNMANAGED and not old_room.purge


@pytest.mark.parametrize("date", [CLOSED.replace(tzinfo=None), CLOSED+timedelta(seconds=1)])
def test_invalid_or_future_close_fails_without_deletion(date):
    with pytest.raises(ValueError):
        policy.plan(managed=True, ended_at=date, now=CLOSED)


@pytest.mark.parametrize("role,school,allowed,attendance", [
    ("host", True, True, True), ("cohost", True, True, True),
    ("participant", True, True, False),
    ("host", False, True, False), ("cohost", True, False, False),
    ("super_admin", True, True, False), ("admin_sekolah", True, True, False),
    ("principal", True, True, False), ("lobby", True, True, False),
])
def test_authorization_never_expands_and_expiration_applies_to_all(role, school, allowed, attendance):
    kwargs = dict(room_role=role, same_school=school, authorized=allowed)
    available = policy.permitted_downloads(decision(30), **kwargs)
    assert ("attendance" in available) is attendance
    assert bool(available) is (role in {"host", "cohost", "participant"} and school and allowed)
    assert policy.permitted_downloads(decision(31), **kwargs) == frozenset()


def test_notice_is_at_day_30_only_and_deduplicates():
    kw = dict(room_role="cohost", same_school=True, authorized=True, has_downloadable_items=True)
    assert not policy.should_warn(decision(29), notice_exists=False, **kw)
    assert policy.should_warn(decision(30), notice_exists=False, **kw)
    assert not policy.should_warn(decision(30), notice_exists=True, **kw)
    assert not policy.should_warn(decision(30), notice_exists=False, **(kw | {"authorized": False}))
    assert not policy.should_warn(decision(31), notice_exists=False, **kw)


def test_expiry_includes_managed_caches_but_no_recordings_or_secrets():
    scopes = set(decision(31).purge)
    assert {"managed_caches", "generated_exports"} <= scopes
    assert not ({"audio", "video", "recordings", "stream_keys", "user_devices", "youtube"} & scopes)


def test_truthy_placeholders_do_not_count_as_authorization():
    assert not policy.permitted_downloads(
        decision(30), room_role="host", same_school="yes", authorized=True,
    )
    assert not policy.permitted_downloads(
        decision(30), room_role="host", same_school=True, authorized="yes",
    )
