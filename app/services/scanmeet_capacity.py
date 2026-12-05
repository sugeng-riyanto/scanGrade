"""Room capacity limits for the future large-school-room rollout.

Inputs other than the requested capacity must come from trusted server policy,
billing and deployment configuration. This module never enables a room.
"""

INTERACTIVE_MAX = 40
LARGE_ROOM_MAX = 300
MEDIA_PROFILES = frozenset({"interactive", "large_audience"})


def validate_requested_capacity(requested, *, room_kind, media_profile, entitlement_cap,
                                verified_cap=None):
    """Return the exact permitted seat count; never silently sell fewer seats.

    The count includes the host and cohosts. An absent signed capacity approval
    leaves the large profile unavailable. No existing room is modified.
    """
    if type(requested) is not int or type(entitlement_cap) is not int:
        raise ValueError("Invalid seat count")
    if not isinstance(media_profile, str) or media_profile not in MEDIA_PROFILES:
        raise ValueError("Unknown media profile")
    if media_profile == "interactive":
        limit = min(INTERACTIVE_MAX, entitlement_cap)
    else:
        if room_kind != "school" or type(verified_cap) is not int or verified_cap <= INTERACTIVE_MAX:
            raise ValueError("Large audience is not available for this room")
        limit = min(LARGE_ROOM_MAX, entitlement_cap, verified_cap)
    if requested < 2 or requested > limit:
        raise ValueError("Requested seats exceed the available capacity")
    return requested
