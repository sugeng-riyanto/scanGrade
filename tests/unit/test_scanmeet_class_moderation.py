from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services.live_policy import participant_identity
from app.services.scanmeet_class_moderation import ClassMediaModerator
from tests.unit.test_scanmeet_room_routes import ADMIN, FOREIGN, HOST, OTHER_CLASS, PUPIL, ROOM, SCHOOL, VISITOR, browser, profile


CONFIG = {
    "SCANMEET_CLASS_LIVEKIT_URL": "wss://moderation.example.invalid",
    "SCANMEET_CLASS_LIVEKIT_API_KEY": "unit-class-key",
    "SCANMEET_CLASS_LIVEKIT_API_SECRET": "unit-class-secret",
    "SCANMEET_CLASS_SFU_CONFIRMED": True,
}
MEDIA_CONFIG = {"LIVEKIT_API_SECRET": CONFIG["SCANMEET_CLASS_LIVEKIT_API_SECRET"]}
ROOM_NAME = f"class-{ROOM}"
URL = f"/scanmeet/rooms/{ROOM}/moderate-media"


@pytest.fixture
def active_room(browser, monkeypatch):
    app, client, db, sign_in = browser
    app.config.update(CONFIG, SCANMEET_MEDIA_MODERATION_ENABLED=True)
    now = datetime.now(timezone.utc)
    room = db.rows["scanmeet_class_rooms"][0]
    room.update(status="active", expires_at=(now + timedelta(minutes=20)).isoformat(),
                media_ready_at=(now - timedelta(seconds=1)).isoformat(), media_health_at=now.isoformat())
    db.rows["scanmeet_class_lobby"].append(dict(room_id=ROOM, user_id=PUPIL, status="admitted",
                                               invited_at=None, cohost_granted_at=None))
    log = []
    monkeypatch.setattr(ClassMediaModerator, "mute_source",
                        lambda self, room, identity, action: not log.append((room, identity, action)))
    sign_in(HOST)
    return app, client, db, sign_in, log


def identity(person, room=ROOM_NAME):
    return participant_identity(MEDIA_CONFIG, room, person)


def post(client, person=PUPIL, action="mute_microphone", *, csrf=True, **extra):
    headers = {"X-CSRF-Token": "valid-test-csrf"} if csrf else {}
    return client.post(URL, json={"identity": identity(person), "action": action, **extra}, headers=headers)


@pytest.mark.parametrize("action", ["mute_microphone", "stop_camera"])
def test_host_and_fresh_cohost_can_only_mute_admitted_member(active_room, action):
    app, client, db, sign_in, log = active_room
    for actor in (HOST, ADMIN):
        sign_in(actor)
        if actor == ADMIN:
            db.rows["scanmeet_class_lobby"].append(dict(room_id=ROOM, user_id=ADMIN, status="admitted",
                                                       invited_at="now", cohost_granted_at="now"))
        response = post(client, action=action)
        assert response.status_code == 200 and response.json == {"status": "muted"}
        assert response.headers["Cache-Control"] == "private, no-store"
    assert log == [(ROOM_NAME, identity(PUPIL), action)] * 2
    db.rows["scanmeet_class_lobby"][-1]["cohost_granted_at"] = None
    assert post(client).status_code == 403
    assert len(log) == 2


def test_neither_ordinary_pupils_nor_shell_commands_or_host_targets_reach_provider(active_room):
    _, client, db, sign_in, log = active_room
    assert post(client, csrf=False).status_code == 403
    assert post(client, action="unmute_microphone").status_code == 400
    assert post(client, action="start_camera").status_code == 400
    assert post(client, action="mute_screen_share").status_code == 400
    assert post(client, track_sid="TR_any").status_code == 400
    db.rows["scanmeet_class_lobby"].append(dict(room_id=ROOM, user_id=HOST, status="admitted",
                                               invited_at=None, cohost_granted_at=None))
    assert post(client, person=HOST).status_code == 403
    db.rows["scanmeet_class_lobby"].append(dict(room_id=ROOM, user_id=ADMIN, status="admitted",
                                               invited_at="now", cohost_granted_at="now"))
    assert post(client, person=ADMIN).status_code == 403
    sign_in(PUPIL)
    assert post(client).status_code == 403
    assert not log


@pytest.mark.parametrize("disqualifier", ["foreign", "wrong_class", "inactive", "waiting", "other_room"])
def test_fresh_target_membership_required(active_room, disqualifier):
    _, client, db, _, log = active_room
    target = next(p for p in db.rows["profiles"] if p["id"] == PUPIL)
    entry = db.rows["scanmeet_class_lobby"][0]
    if disqualifier == "foreign":
        target["school_id"] = FOREIGN
    elif disqualifier == "wrong_class":
        target["class_id"] = OTHER_CLASS
    elif disqualifier == "inactive":
        target["status"] = "inactive"
    elif disqualifier == "waiting":
        entry["status"] = "waiting"
    else:
        entry["room_id"] = VISITOR
    assert post(client).status_code == 403
    assert not log


def test_feature_room_health_and_identity_are_fail_closed(active_room, monkeypatch):
    app, client, db, _, log = active_room
    del app.config["SCANMEET_MEDIA_MODERATION_ENABLED"]
    monkeypatch.delenv("SCANMEET_MEDIA_MODERATION_ENABLED", raising=False)
    assert post(client).status_code == 404
    app.config["SCANMEET_MEDIA_MODERATION_ENABLED"] = True
    replay = client.post(URL, json={"identity": identity(PUPIL, "class-another-room"),
                                     "action": "stop_camera"},
                         headers={"X-CSRF-Token": "valid-test-csrf"})
    assert replay.status_code == 403
    db.rows["scanmeet_class_rooms"][0]["media_health_at"] = None
    assert post(client).status_code == 409
    assert not log


def test_route_provider_off_is_idempotent_and_errors_are_redacted(active_room, monkeypatch):
    _, client, _, _, _ = active_room
    monkeypatch.setattr(ClassMediaModerator, "mute_source", lambda *_: False)
    assert post(client, action="stop_camera").json == {"status": "already_off"}

    def unavailable(*_):
        raise RuntimeError("sensitive upstream details")

    monkeypatch.setattr(ClassMediaModerator, "mute_source", unavailable)
    response = post(client)
    assert response.status_code == 503 and response.json == {"error": "media_unavailable"}
    assert b"sensitive" not in response.data


@pytest.fixture
def fake_provider(monkeypatch):
    api = pytest.importorskip("livekit.api")
    moderator = ClassMediaModerator(CONFIG)
    fake = SimpleNamespace(fetches=[], mutes=[], state=api.ParticipantInfo.State.ACTIVE,
                           tracks=[], identity=identity(PUPIL), vanished=False)

    async def get(request):
        fake.fetches.append(request)
        return api.ParticipantInfo(identity=fake.identity, state=fake.state, tracks=fake.tracks)

    async def mute(request):
        fake.mutes.append(request)
        if fake.vanished:
            from livekit.api.twirp_client import TwirpError
            raise TwirpError("not_found", "removed", status=404)
        track = next(t for t in fake.tracks if t.sid == request.track_sid)
        return api.MuteRoomTrackResponse(track=api.TrackInfo(
            sid=track.sid, source=track.source, type=track.type, muted=request.muted))

    @asynccontextmanager
    async def connection():
        yield SimpleNamespace(room=SimpleNamespace(get_participant=get, mute_published_track=mute))

    monkeypatch.setattr(moderator, "_client", connection)
    return api, moderator, fake


@pytest.mark.parametrize(("action", "sid"), [("mute_microphone", "TR_mic"), ("stop_camera", "TR_camera")])
def test_provider_selects_only_the_requested_current_track_source(fake_provider, action, sid):
    api, moderator, fake = fake_provider
    fake.tracks = [
        api.TrackInfo(sid="TR_cam_wrong", source=api.TrackSource.CAMERA, type=api.TrackType.AUDIO),
        api.TrackInfo(sid="TR_mic", source=api.TrackSource.MICROPHONE, type=api.TrackType.AUDIO),
        api.TrackInfo(sid="TR_camera", source=api.TrackSource.CAMERA, type=api.TrackType.VIDEO),
        api.TrackInfo(sid="TR_disabled", source=api.TrackSource.MICROPHONE, type=api.TrackType.AUDIO, muted=True),
        api.TrackInfo(sid="TR_screen", source=api.TrackSource.SCREEN_SHARE, type=api.TrackType.VIDEO),
        api.TrackInfo(sid="TR_screen_audio", source=api.TrackSource.SCREEN_SHARE_AUDIO, type=api.TrackType.AUDIO),
    ]
    assert moderator.mute_source(ROOM_NAME, identity(PUPIL), action) is True
    assert [(r.room, r.identity) for r in fake.fetches] == [(ROOM_NAME, identity(PUPIL))]
    assert [(r.room, r.identity, r.track_sid, r.muted) for r in fake.mutes] == [
        (ROOM_NAME, identity(PUPIL), sid, True)]


def test_no_track_or_disconnect_is_idempotent_and_no_live_exam_room(fake_provider):
    api, moderator, fake = fake_provider
    assert moderator.mute_source(ROOM_NAME, identity(PUPIL), "stop_camera") is False
    fake.state = api.ParticipantInfo.State.DISCONNECTED
    assert moderator.mute_source(ROOM_NAME, identity(PUPIL), "stop_camera") is False
    with pytest.raises(ValueError):
        moderator.mute_source("exam-" + ROOM, identity(PUPIL), "stop_camera")
    assert not fake.mutes
    fake.state = api.ParticipantInfo.State.ACTIVE
    fake.tracks = [api.TrackInfo(sid="TR_camera", source=api.TrackSource.CAMERA, type=api.TrackType.VIDEO)]
    fake.vanished = True
    assert moderator.mute_source(ROOM_NAME, identity(PUPIL), "stop_camera") is False
