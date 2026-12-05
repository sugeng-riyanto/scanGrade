"""Reconcile desired classroom state with the dedicated SFU.

Run only on the designated worker host, through the locking CLI. The web
workers never call CreateRoom or DeleteRoom. All operations are idempotent;
never recreate a room once a join ticket might have been issued.
"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.services import scanmeet_packages as packages

TABLE = "scanmeet_class_rooms"
FIELDS = "id,school_id,status,expires_at,media_ready_at,media_check_after,participant_limit,requested_event_capacity"
CHECK_INTERVAL = timedelta(seconds=25)


def _update(db, row, values, *, pending=False):
    q = db.table(TABLE).update(values).eq("id", row["id"]).eq("status", row["status"])
    if pending:
        q = q.is_("media_ready_at", "null")
    return bool(q.execute().data)


def _entitled(db, school, now):
    data = db.table("scanmeet_school_entitlements").select(
        "enabled,status,valid_until,archived_at,class_mode_enabled,class_pilot_until"
    ).eq("school_id", school).limit(1).execute().data or []
    return bool(data and packages.class_access(data[0], now=now))


def _run_one(db, provider, row, *, now, allow_open):
    name = f"class-{UUID(row['id'])}"
    if row["status"] == "ending":
        provider.delete(name)
        if provider.exists(name):
            raise RuntimeError("Provider has not yet closed the room")
        _update(db, row, {"status": "ended", "ended_at": now.isoformat()})
        return
    expiration = packages.parse_time(row["expires_at"])
    if not allow_open or not expiration or expiration <= now or not _entitled(db, row["school_id"], now):
        _update(db, row, {"status": "ending", "media_check_after": now.isoformat()})
        return
    if row["media_ready_at"]:
        if not provider.exists(name):
            _update(db, row, {"status": "ending", "media_check_after": now.isoformat()})
            return
        _update(db, row, {"media_health_at": now.isoformat(), "media_check_after": (now + CHECK_INTERVAL).isoformat()})
        return

    capacity = row["participant_limit"]
    requested = row.get("requested_event_capacity")
    event_valid = type(requested) is int and requested == capacity and 41 <= requested <= 300
    ordinary_valid = requested is None and type(capacity) is int and 2 <= capacity <= 40
    if not (type(capacity) is int and (ordinary_valid or event_valid)):
        raise ValueError("Invalid reserved classroom capacity")
    provider.provision(name, capacity)
    # A concurrent host end can switch active -> ending while provision is in
    # flight. Then this CAS cannot publish readiness; the next worker pass closes it.
    _update(db, row, {"media_ready_at": now.isoformat(), "media_health_at": now.isoformat(),
                      "media_check_after": (now + CHECK_INTERVAL).isoformat()}, pending=True)


def sweep(db, provider, *, allow_open, now=None, limit=25, on_error=None):
    now = now or datetime.now(timezone.utc)
    rows = db.table(TABLE).select(FIELDS).in_("status", ["active", "ending"]).lte(
        "media_check_after", now.isoformat()).order("media_check_after").order("id").limit(limit).execute().data or []
    failed = 0
    for row in rows:
        try:
            _run_one(db, provider, row, now=now, allow_open=allow_open)
        except Exception as exc:
            failed += 1
            # Only classify the exception. URLs, authorization headers and
            # participant data are not safe operational log fields.
            if on_error:
                on_error(type(exc).__name__)
            _update(db, row, {"media_check_after": (now + timedelta(seconds=15)).isoformat()})
    return {"seen": len(rows), "failed": failed}
