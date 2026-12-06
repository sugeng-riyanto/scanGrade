"""Dedicated explicit-room LiveKit boundary for ordinary ScanMeet meetings."""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from app.services.live_policy import setting


_MEDIA_OPERATION_TIMEOUT = 5.0


def _hostname(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "wss" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or parsed.path not in ("", "/")):
            return ""
        _ = parsed.port  # Reject invalid ports.
        return parsed.hostname.lower().rstrip(".")
    except (TypeError, ValueError):
        return ""


def dedicated_config(config):
    """Never let classroom operations use the exam project's URL or keys."""
    result = {f"LIVEKIT_{name}": setting(config, f"SCANMEET_CLASS_LIVEKIT_{name}")
              for name in ("URL", "API_KEY", "API_SECRET")}
    host = _hostname(result["LIVEKIT_URL"])
    if not host or not all(result.values()):
        raise ValueError("Dedicated ScanMeet media settings are incomplete")
    if any(result[name] == setting(config, name) for name in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")):
        raise ValueError("Dedicated ScanMeet media cannot use the exam credentials")
    exam_endpoint = setting(config, "LIVEKIT_URL")
    if exam_endpoint and (not _hostname(exam_endpoint) or _hostname(exam_endpoint) == host):
        raise ValueError("Dedicated ScanMeet media cannot use the exam endpoint")
    return result


def confirmed(config):
    """Operational gate after proving this SFU does not auto-create rooms."""
    return setting(config, "SCANMEET_CLASS_SFU_CONFIRMED").lower() in {"true", "1", "yes", "on"}


class RoomProvider:
    def __init__(self, config):
        self._settings = dedicated_config(config)

    def _client(self):
        from aiohttp import ClientTimeout
        from livekit import api

        return api.LiveKitAPI(url="https://" + self._settings["LIVEKIT_URL"][6:].rstrip("/"),
                              api_key=self._settings["LIVEKIT_API_KEY"],
                              api_secret=self._settings["LIVEKIT_API_SECRET"],
                              timeout=ClientTimeout(total=_MEDIA_OPERATION_TIMEOUT), failover=False)

    async def _exists(self, room):
        from livekit import api

        async with self._client() as client:
            found = await client.room.list_rooms(api.ListRoomsRequest(names=[room]))
            return any(item.name == room for item in found.rooms)

    async def _provision(self, room, capacity):
        from livekit import api

        async with self._client() as client:
            result = await client.room.create_room(api.CreateRoomRequest(
                name=room, max_participants=capacity, empty_timeout=7200, departure_timeout=7200,
            ))
            if result.name != room or result.max_participants != capacity:
                raise RuntimeError("Unexpected room reservation response")

    async def _delete(self, room):
        from livekit import api
        from livekit.api.twirp_client import TwirpError

        async with self._client() as client:
            try:
                await client.room.delete_room(api.DeleteRoomRequest(room=room))
            except TwirpError as exc:
                if exc.code != "not_found":
                    raise

    @staticmethod
    async def _bounded(operation):
        # The SDK can supply a per-request timeout that overrides the session's
        # default. Bound the whole operation so one provider can't hold the sweep.
        return await asyncio.wait_for(operation, timeout=_MEDIA_OPERATION_TIMEOUT)

    def exists(self, room):
        return asyncio.run(self._bounded(self._exists(room)))

    def provision(self, room, capacity):
        asyncio.run(self._bounded(self._provision(room, capacity)))

    def delete(self, room):
        asyncio.run(self._bounded(self._delete(room)))
