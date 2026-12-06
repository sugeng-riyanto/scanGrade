"""Authenticated request paths for the independent, release-dark event lobby."""
from datetime import datetime, timedelta
from uuid import UUID

from flask import g
import pytest

from app.routes import scanmeet_public_events as events
from app.routes.scanmeet_rooms import WIB
from app.utils import auth
from tests.unit.test_scanmeet_room_routes import ADMIN, FOREIGN, HOST, PUPIL, ROOM, SCHOOL, browser, profile

PARENT = str(UUID(int=88))
OPERATOR = str(UUID(int=89))
NPSN = "90000001"
OTHER_NPSN = "90000002"
ROOT = "/scanmeet/events"
CSRF = {"_csrf_token": "valid-test-csrf"}


@pytest.fixture
def event_browser(browser, monkeypatch):
    app, client, db, sign_in = browser
    app.config.update(SCANMEET_PUBLIC_EVENTS_ENABLED=True, SCANMEET_PUBLIC_EVENT_NPSNS=NPSN)
    db.rows["schools"] = [{"id": SCHOOL, "npsn": NPSN, "status": "active"},
                          {"id": FOREIGN, "npsn": OTHER_NPSN, "status": "active"}]
    db.rows["scanmeet_school_entitlements"][0]["class_pilot_until"] = None
    db.rows["profiles"] += [profile(PARENT, "meeting_guest", None), profile(OPERATOR, "super_admin", None)]
    monkeypatch.setattr(events, "get_supabase", lambda: db)

    def fake_session(_session, token):
        g.user_id, g.user_role, g.user_status = token, "super_admin", "active"

    monkeypatch.setattr(auth, "_apply_session", fake_session)
    return app, client, db, sign_in


def draft(client, **extra):
    return client.post(ROOT, data={
        **CSRF, "title": "Synthetic parent meeting",
        "scheduled_at": (datetime.now(WIB) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"), **extra,
    })


def test_default_off_and_not_allowed_via_private_pilot(event_browser):
    app, client, db, sign_in = event_browser
    sign_in(ADMIN)
    app.config["SCANMEET_PUBLIC_EVENTS_ENABLED"] = False
    db.calls.clear()
    assert draft(client).status_code == 404
    assert not db.calls
    app.config["SCANMEET_PUBLIC_EVENTS_ENABLED"] = True
    db.rows["scanmeet_school_entitlements"][0]["class_pilot_until"] = (datetime.now(WIB) + timedelta(hours=1)).isoformat()
    assert draft(client).status_code == 404


@pytest.mark.parametrize("user", [HOST, PUPIL, PARENT])
def test_other_roles_cannot_schedule_even_if_session_claims_admin(event_browser, user):
    _, client, db, sign_in = event_browser
    sign_in(user)
    assert draft(client, npsn=NPSN).status_code == 403
    assert len(db.rows["scanmeet_class_rooms"]) == 1


def test_school_scope_and_superadmin_explicit_sponsor(event_browser):
    _, client, db, sign_in = event_browser
    sign_in(ADMIN)
    assert client.get(ROOT).status_code == 200
    assert draft(client, school_id=FOREIGN).status_code == 403
    assert draft(client, npsn=OTHER_NPSN).status_code == 403
    assert draft(client, host_id=PUPIL, status="active", room_kind="school").status_code == 303
    room = db.rows["scanmeet_class_rooms"][-1]
    assert (room["host_id"], room["school_id"], room["room_kind"], room["status"]) == (ADMIN, SCHOOL, "seminar", "scheduled")
    sign_in(OPERATOR)
    assert draft(client).status_code == 400
    assert draft(client, npsn=OTHER_NPSN).status_code == 404
    assert draft(client, npsn=NPSN).status_code == 303


def test_parent_login_request_and_host_approval_are_room_bound(event_browser):
    _, client, db, sign_in = event_browser
    sign_in(ADMIN)
    room = draft(client).location
    assert room.startswith(ROOT + "/")
    assert client.get(room).headers["Cache-Control"] == "private, no-store"
    client.delete_cookie("access_token")
    assert client.get(room).status_code in (302, 401)
    sign_in(PARENT)
    row = client.get(room)
    assert row.status_code == 200 and b"Synthetic parent meeting" in row.data
    assert row.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert client.get(ROOT).status_code == 403
    assert client.get(f"{ROOT}/{ROOM}").status_code == 404
    assert client.get(room.replace("/events/", "/rooms/")).status_code == 404
    assert client.post(room + "/lobby", data=CSRF).status_code == 303
    assert client.post(room + "/lobby/" + PARENT, data={**CSRF, "decision": "admitted"}).status_code == 403
    sign_in(OPERATOR)
    assert client.post(room + "/lobby/" + PARENT, data={**CSRF, "decision": "admitted"}).status_code == 403
    sign_in(ADMIN)
    assert client.post(room + "/lobby/" + PARENT, data={**CSRF, "decision": "admitted"}).status_code == 303
    assert client.post(room + "/lobby/" + PARENT, data={**CSRF, "decision": "denied"}).status_code == 409
    sign_in(PARENT)
    assert b"Host sudah menerima Anda" in client.get(room).data
    assert client.post(room + "/ticket", data=CSRF).status_code in (404, 405)
    assert db.rows["scanmeet_class_lobby"][0]["status"] == "admitted"
