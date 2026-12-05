from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.services.scanmeet_class_media import issue_class_ticket


@pytest.fixture
def media_config():
    return {
        "LIVEKIT_URL": "wss://media.example.invalid",
        "LIVEKIT_API_KEY": "fake-class-key",
        "LIVEKIT_API_SECRET": "fake-unit-test-signing-key-only",
    }


@pytest.mark.parametrize("role", ["waiting", "lobby", "super_admin", None])
def test_non_media_roles_cannot_issue_tickets(media_config, role):
    with pytest.raises(ValueError, match="not admitted"):
        issue_class_ticket(media_config, "room-a", "user-a", role, None)


def test_terminal_deadline_and_insecure_media_provider_are_refused(media_config):
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="closed"):
        issue_class_ticket(media_config, "room-a", "user-a", "host", now)
    with pytest.raises(ValueError, match="secure"):
        issue_class_ticket({**media_config, "LIVEKIT_URL": "ws://media.example.invalid"},
                           "room-a", "user-a", "host", now + timedelta(minutes=5))


@pytest.mark.parametrize("role,expected_sources", [
    ("participant", ["camera", "microphone"]),
    ("host", ["camera", "microphone", "screen_share", "screen_share_audio"]),
    ("cohost", ["camera", "microphone", "screen_share", "screen_share_audio"]),
])
def test_class_ticket_is_scoped_short_lived_and_never_grants_recording(media_config, role, expected_sources):
    pytest.importorskip("livekit.api")
    now = datetime.now(timezone.utc)
    result = issue_class_ticket(media_config, "room-a", "user-a", role, now + timedelta(seconds=25))
    claims = jwt.decode(result["token"], media_config["LIVEKIT_API_SECRET"],
                        algorithms=["HS256"], issuer=media_config["LIVEKIT_API_KEY"])
    grant = claims["video"]
    assert result["role"] == role
    assert grant["room"] == "class-room-a"
    assert claims["sub"].startswith("p_") and "user-a" not in claims["sub"]
    assert grant["roomJoin"] and grant["canSubscribe"]
    assert not any(grant.get(name) for name in
                   ("roomAdmin", "roomCreate", "roomRecord", "canPublishData", "canUpdateOwnMetadata"))
    assert grant["canPublishSources"] == expected_sources
    assert claims["exp"] <= int((now + timedelta(seconds=26)).timestamp())


@pytest.mark.parametrize("role", ["participant", "host", "cohost"])
def test_large_room_audience_ticket_is_subscribe_only_at_provider(media_config, role):
    pytest.importorskip("livekit.api")
    result = issue_class_ticket(media_config, "room-a", "user-a", role,
                                datetime.now(timezone.utc) + timedelta(minutes=1),
                                media_profile="large_audience")
    grant = jwt.decode(result["token"], media_config["LIVEKIT_API_SECRET"],
                       algorithms=["HS256"], issuer=media_config["LIVEKIT_API_KEY"])["video"]
    assert grant["canSubscribe"] is True
    assert grant["canPublish"] is (role != "participant")
    assert not grant.get("roomRecord")
    if role == "participant":
        assert not grant.get("canPublishSources")
    else:
        assert set(grant["canPublishSources"]) == {"camera", "microphone", "screen_share", "screen_share_audio"}
