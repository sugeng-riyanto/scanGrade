import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import UUID

import pytest

from app.services import scanmeet_class_sfu
from app.services.scanmeet_class_sfu import RoomProvider, confirmed, dedicated_config
from app.services.scanmeet_class_worker import _run_one
from tests.unit.scanmeet_package_fixtures import MemoryDB, Query

NOW = datetime(2026, 12, 3, 13, tzinfo=timezone.utc)
ROOM = str(UUID(int=1))
NAME = "class-" + ROOM
CONFIG = {
    "LIVEKIT_URL": "wss://exam.example.invalid",
    "LIVEKIT_API_KEY": "synthetic-exam-key",
    "LIVEKIT_API_SECRET": "synthetic-exam-secret",
    "SCANMEET_CLASS_LIVEKIT_URL": "wss://class.example.invalid",
    "SCANMEET_CLASS_LIVEKIT_API_KEY": "synthetic-class-key",
    "SCANMEET_CLASS_LIVEKIT_API_SECRET": "synthetic-class-secret",
}


class WorkerQuery(Query):
    def is_(self, key, value):
        assert value == "null"
        self.filters.append(lambda row: row.get(key) is None)
        return self


class WorkerDB(MemoryDB):
    def table(self, name):
        return WorkerQuery(self, name)


def _state(**extra):
    room = dict(id=ROOM, school_id="demo-school", status="active", participant_limit=24,
                media_ready_at=None, expires_at=(NOW + timedelta(minutes=1)).isoformat())
    room.update(extra)
    db = WorkerDB(scanmeet_class_rooms=[room],
                  scanmeet_school_entitlements=[dict(school_id="demo-school", status="paid",
                      enabled=True, class_mode_enabled=True, archived_at=None,
                      valid_until=(NOW+timedelta(days=1)).isoformat())])
    return db, dict(room), db.rows["scanmeet_class_rooms"][0]


@pytest.mark.parametrize("settings", [
    {"SCANMEET_CLASS_LIVEKIT_URL": ""},
    {"SCANMEET_CLASS_LIVEKIT_URL": "ws://class.example.invalid"},
    {"SCANMEET_CLASS_LIVEKIT_URL": "wss://exam.example.invalid:9443"},
    {"SCANMEET_CLASS_LIVEKIT_URL": "wss://someone@other.example.invalid"},
    {"SCANMEET_CLASS_LIVEKIT_API_KEY": "synthetic-exam-key"},
    {"SCANMEET_CLASS_LIVEKIT_API_SECRET": "synthetic-exam-secret"},
])
def test_media_provider_refuses_non_dedicated_settings(settings):
    with pytest.raises(ValueError):
        dedicated_config({**CONFIG, **settings})


def test_dedicated_media_grants_never_fall_back_to_exam_settings():
    assert dedicated_config(CONFIG) == {
        "LIVEKIT_URL": CONFIG["SCANMEET_CLASS_LIVEKIT_URL"],
        "LIVEKIT_API_KEY": CONFIG["SCANMEET_CLASS_LIVEKIT_API_KEY"],
        "LIVEKIT_API_SECRET": CONFIG["SCANMEET_CLASS_LIVEKIT_API_SECRET"],
    }
    assert not confirmed(dict(CONFIG, SCANMEET_CLASS_SFU_CONFIRMED="false"))
    assert confirmed(dict(CONFIG, SCANMEET_CLASS_SFU_CONFIRMED="true"))


def test_room_becomes_ready_only_when_provider_confirms_creation():
    db, before, latest = _state()
    provider = Mock()
    provider.provision.side_effect = RuntimeError("test outage")
    with pytest.raises(RuntimeError):
        _run_one(db, provider, before, now=NOW, allow_open=True)
    assert latest["media_ready_at"] is None
    provider.provision.side_effect = None
    _run_one(db, provider, before, now=NOW, allow_open=True)
    provider.provision.assert_called_with(NAME,24)
    assert latest["media_ready_at"] == latest["media_health_at"] == NOW.isoformat()


def test_concurrent_end_never_publishes_room_readiness():
    db, before, latest = _state()
    provider = Mock()
    provider.provision.side_effect = lambda *_: latest.update(status="ending")
    _run_one(db, provider, before, now=NOW, allow_open=True)
    assert latest["status"] == "ending" and latest["media_ready_at"] is None


def test_missing_ready_room_is_ended_not_recreated_to_avoid_reusing_old_tickets():
    db, before, latest = _state(media_ready_at=NOW.isoformat())
    provider = Mock()
    provider.exists.return_value = False
    _run_one(db, provider, before, now=NOW, allow_open=True)
    provider.provision.assert_not_called()
    assert latest["status"] == "ending"


def test_end_state_retains_reservation_until_provider_confirms_absence():
    db, before, latest = _state(status="ending", media_ready_at=NOW.isoformat())
    provider = Mock()
    provider.exists.side_effect = [True, False]
    with pytest.raises(RuntimeError):
        _run_one(db, provider, before, now=NOW, allow_open=False)
    assert latest["status"] == "ending"
    _run_one(db, provider, before, now=NOW, allow_open=False)
    assert latest["status"] == "ended" and latest["ended_at"] == NOW.isoformat()


@pytest.mark.parametrize("cause", ["global_off", "expired", "school_revoked"])
def test_disable_and_expiry_request_durable_shutdown(cause):
    db, before, latest = _state()
    if cause == "expired":
        before["expires_at"] = (NOW-timedelta(seconds=1)).isoformat()
    if cause == "school_revoked":
        db.rows["scanmeet_school_entitlements"][0]["class_mode_enabled"] = False
    provider = Mock()
    _run_one(db, provider, before, now=NOW, allow_open=cause != "global_off")
    assert latest["status"] == "ending"
    provider.provision.assert_not_called()



def test_successful_recheck_refreshes_health_without_reopening_room():
    db, before, latest = _state(media_ready_at=(NOW-timedelta(seconds=40)).isoformat())
    provider = Mock()
    provider.exists.return_value = True
    _run_one(db, provider, before, now=NOW, allow_open=True)
    provider.provision.assert_not_called()
    assert latest["media_health_at"] == NOW.isoformat()
    assert latest["media_ready_at"] == before["media_ready_at"]


@pytest.mark.parametrize(("method", "args"), [
    ("exists", (NAME,)), ("provision", (NAME, 8)), ("delete", (NAME,)),
])
def test_provider_bounds_each_operation_if_transport_does_not_time_out(monkeypatch, method, args):
    finished = []

    async def indefinitely_wait_for_provider(*_args):
        try:
            await asyncio.Event().wait()
        finally:
            finished.append(True)

    provider = RoomProvider(CONFIG)
    monkeypatch.setattr(provider, "_" + method, indefinitely_wait_for_provider)
    monkeypatch.setattr(scanmeet_class_sfu, "_MEDIA_OPERATION_TIMEOUT", 0.02)
    with pytest.raises(TimeoutError):
        getattr(provider, method)(*args)
    assert finished == [True]
