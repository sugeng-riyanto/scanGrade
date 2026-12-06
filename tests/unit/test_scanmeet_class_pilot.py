from datetime import datetime, timedelta, timezone

import pytest

from app.services import scanmeet_packages as packages

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def enrollment(**changed):
    return {"enabled": True, "status": "paid", "valid_until": NOW-timedelta(days=1),
            "class_mode_enabled": True, "class_pilot_until": NOW+timedelta(days=1), **changed}


def test_ordinary_pilot_does_not_renew_paid_or_exam_state():
    row = enrollment()
    assert packages.class_pilot_active(row, now=NOW)
    assert packages.class_access(row, now=NOW)
    assert packages.describe(row, now=NOW)["effective_status"] == "expired"


@pytest.mark.parametrize("changed", [
    {"enabled": False}, {"class_mode_enabled": False}, {"status": "inactive"},
    {"archived_at": NOW}, {"class_pilot_until": None}, {"class_pilot_until": NOW},
])
def test_revoked_expired_or_unenrolled_school_fails_closed(changed):
    assert not packages.class_access(enrollment(**changed), now=NOW)


def test_current_paid_license_is_not_replaced_by_the_pilot():
    row = enrollment(valid_until=NOW+timedelta(days=10), class_pilot_until=None)
    assert packages.class_access(row, now=NOW)
    assert not packages.class_pilot_active(row, now=NOW)
