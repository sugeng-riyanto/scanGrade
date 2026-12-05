"""Mute a verified publication on the dedicated ordinary ScanMeet SFU."""

import asyncio
import re
from uuid import UUID

from app.services.scanmeet_class_sfu import RoomProvider


ACTIONS = frozenset({"mute_microphone", "stop_camera"})
IDENTITY = re.compile(r"p_[0-9a-f]{32}")


class ClassMediaModerator(RoomProvider):
    def mute_source(self, room, identity, action):
        """Return False when the participant is absent or the source is already off."""
        if (not room.startswith("class-") or str(UUID(room[6:])) != room[6:]
                or action not in ACTIONS or not IDENTITY.fullmatch(identity)):
            raise ValueError("Invalid moderation request")
        return asyncio.run(self._mute_source(room, identity, action))

    async def _mute_source(self, room, identity, action):
        from livekit import api
        from livekit.api.twirp_client import TwirpError

        source, kind = {
            "mute_microphone": (api.TrackSource.MICROPHONE, api.TrackType.AUDIO),
            "stop_camera": (api.TrackSource.CAMERA, api.TrackType.VIDEO),
        }[action]
        changed = False
        try:
            async with asyncio.timeout(12), self._client() as client:
                participant = await client.room.get_participant(api.RoomParticipantIdentity(
                    room=room, identity=identity,
                ))
                if participant.identity != identity:
                    raise RuntimeError("Unexpected participant response")
                if participant.state != api.ParticipantInfo.State.ACTIVE:
                    return False
                # The provider—not the request—determines the track SID and its
                # current source. Never affect screen or screen-shared audio.
                tracks = [track for track in participant.tracks
                          if track.source == source and track.type == kind and not track.muted]
                if len(tracks) > 4 or any(not track.sid for track in tracks):
                    raise RuntimeError("Unexpected publication response")
                for track in tracks:
                    try:
                        updated = await client.room.mute_published_track(api.MuteRoomTrackRequest(
                            room=room, identity=identity, track_sid=track.sid, muted=True,
                        ))
                    except TwirpError as exc:
                        if exc.code != "not_found":
                            raise
                        continue  # A participant can unpublish or disconnect during the call.
                    if (updated.track.sid != track.sid or updated.track.source != source
                            or updated.track.type != kind or not updated.track.muted):
                        raise RuntimeError("Unexpected mute response")
                    changed = True
        except TwirpError as exc:
            if exc.code != "not_found":
                raise
        return changed
