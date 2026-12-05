"""Issue short-lived media tickets only after the route admits a class member."""
from datetime import datetime, timedelta, timezone

from app.services.live_policy import client_ready, participant_identity, server_api_url, setting
from app.services.scanmeet_capacity import MEDIA_PROFILES
from app.services.scanmeet_packages import parse_time



def ready_for_admission(room, *, now=None):
    """A past provision is not a recent provider health observation."""
    now = now or datetime.now(timezone.utc)
    expires = parse_time(room.get("expires_at"))
    ready = parse_time(room.get("media_ready_at"))
    health = parse_time(room.get("media_health_at"))
    return bool(room.get("status") == "active" and expires and expires > now
                and ready and health and ready <= health <= now + timedelta(seconds=5)
                and health >= now - timedelta(seconds=75))


def issue_class_ticket(config, room_id, user_id, media_role, ends_at, *, media_profile='interactive'):
    if media_role not in {"host", "cohost", "participant"} or not room_id or not user_id:
        raise ValueError("The user is not admitted")
    if not isinstance(media_profile, str) or media_profile not in MEDIA_PROFILES:
        raise ValueError("Unknown media profile")
    deadline = parse_time(ends_at)
    remaining = (deadline - datetime.now(timezone.utc)).total_seconds() if deadline else 0
    if remaining < 1:
        raise ValueError("The room is closed")
    if not client_ready(config):
        raise RuntimeError("Media service is unavailable")
    server_api_url(config)
    from livekit import api

    room_name = f"class-{room_id}"
    identity = participant_identity(config, room_name, user_id)
    sources = ["camera", "microphone"]
    if media_role in {"host", "cohost"}:
        sources += ["screen_share", "screen_share_audio"]
    # Subscribe-only is enforced by the SFU token, not merely by hidden buttons.
    if media_profile == "large_audience" and media_role == "participant":
        sources = []
    grants = api.VideoGrants(
        room=room_name, room_join=True, room_admin=False, room_record=False,
        room_create=False, can_publish=bool(sources), can_subscribe=True, can_publish_data=False,
        can_update_own_metadata=False, can_publish_sources=sources,
    )
    token = (api.AccessToken(setting(config, "LIVEKIT_API_KEY"), setting(config, "LIVEKIT_API_SECRET"))
             .with_identity(identity).with_grants(grants)
             .with_ttl(timedelta(seconds=min(90, remaining))).to_jwt())
    return {"url": setting(config, "LIVEKIT_URL"), "token": token, "role": media_role}
