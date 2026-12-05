import pytest

from app.services.scanmeet_capacity import validate_requested_capacity


@pytest.mark.parametrize(("requested", "kind", "profile", "entitled", "verified", "expected"), [
    (40, "class", "interactive", 300, None, 40),
    (41, "school", "interactive", 300, 300, None),
    (300, "school", "large_audience", 300, 300, 300),
    (301, "school", "large_audience", 500, 500, None),
    (300, "school", "large_audience", 200, 300, None),
    (300, "school", "large_audience", 300, 200, None),
    (200, "school", "large_audience", 300, 200, 200),
    (300, "school", "large_audience", 300, None, None),
    (40, "school", "large_audience", 300, 40, None),
    (100, "class", "large_audience", 300, 300, None),
    (100, "seminar", "large_audience", 300, 300, None),
    (1, "school", "large_audience", 300, 300, None),
    (True, "school", "large_audience", 300, 300, None),
    ("300", "school", "large_audience", 300, 300, None),
    (100, "school", "unknown", 300, 300, None),
])
def test_capacity_requires_approved_profile_entitlement_and_staging_limit(
        requested, kind, profile, entitled, verified, expected):
    options = dict(room_kind=kind, media_profile=profile, entitlement_cap=entitled, verified_cap=verified)
    if expected is None:
        with pytest.raises(ValueError):
            validate_requested_capacity(requested, **options)
    else:
        assert validate_requested_capacity(requested, **options) == expected
