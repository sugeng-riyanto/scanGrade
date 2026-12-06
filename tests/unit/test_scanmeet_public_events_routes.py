"""Authenticated request paths for the independent, release-dark event lobby."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from flask import Blueprint, g
from urllib.parse import parse_qs, urlsplit
import pytest

from app.routes import scanmeet_public_events as events
from app.routes.scanmeet_rooms import WIB
from app.utils import auth
from app.services import scanmeet_event_invitation as invites
from tests.unit.test_scanmeet_room_routes import ADMIN, FOREIGN, HOST, PUPIL, ROOM, SCHOOL, browser, profile

PARENT = str(UUID(int=88))
OPERATOR = str(UUID(int=89))
NPSN = "90000001"
OTHER_NPSN = "90000002"
ROOT = "/scanmeet/events"
MOCK_KEY = "a" * 64
CSRF = {"_csrf_token": "valid-test-csrf"}


@pytest.fixture
def event_browser(browser, monkeypatch):
    app, client, db, sign_in = browser
    sign_in_routes = Blueprint("auth", __name__, url_prefix="/auth")
    sign_in_routes.add_url_rule("/sign-in", "sign_in", lambda: "sign in")
    app.register_blueprint(sign_in_routes)

    app.config.update(SCANMEET_PUBLIC_EVENTS_ENABLED=True, SCANMEET_PUBLIC_EVENT_NPSNS=NPSN,
                      SCANMEET_PUBLIC_EVENT_PIN_KEY=MOCK_KEY)
    db.rows["schools"] = [{"id": SCHOOL, "npsn": NPSN, "status": "active"},
                          {"id": FOREIGN, "npsn": OTHER_NPSN, "status": "active"}]
    db.rows["scanmeet_school_entitlements"][0]["class_pilot_until"] = None
    db.rows["profiles"] += [profile(PARENT, "meeting_guest", None), profile(OPERATOR, "super_admin", None)]
    monkeypatch.setattr(events, "get_supabase", lambda: db)
    calls = []
    db.join_calls = calls
    db.rows[events.ACCESS] = []
    db.rows[events.ADMISSION] = []

    def rpc(name, args):
        def execute():
            x = {k[2:]: v for k, v in args.items()}
            if name == "scanmeet_create_public_event":
                db.rows[events.ROOMS].append(dict(id=x["room_id"], school_id=x["school_id"],
                    host_id=x["host_id"], title=x["title"], status="scheduled", room_kind="seminar",
                    scheduled_at=x["scheduled_at"]))
                db.rows[events.ACCESS].append(dict(room_id=x["room_id"], pin_digest=x["pin_digest"],
                                                  terms_version=x["terms_version"]))
                return SimpleNamespace(data=x["room_id"])
            assert name == "scanmeet_request_public_event"
            calls.append(x)
            event_access = next(r for r in db.rows[events.ACCESS] if r["room_id"] == x["room_id"])
            if event_access["pin_digest"] != x["pin_digest"]:
                failed = sum(y["room_id"] == x["room_id"] and y["user_id"] == x["user_id"]
                             and y["pin_digest"] != event_access["pin_digest"] for y in calls)
                return SimpleNamespace(data="rate_limited" if failed > 5 else "invalid_pin")
            db.rows[events.LOBBY].append(dict(room_id=x["room_id"], user_id=x["user_id"], status="waiting", requested_at="now"))
            db.rows[events.ADMISSION].append({k:x[k] for k in
                ("room_id","user_id","display_name","origin","terms_version","terms_lang")})
            return SimpleNamespace(data="requested")
        return SimpleNamespace(execute=execute)

    monkeypatch.setattr(db, "rpc", rpc, raising=False)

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
    host_page = client.get(room)
    assert host_page.headers["Cache-Control"] == "private, no-store"
    assert b'data-sm-event-passcode' in host_page.data
    client.delete_cookie("access_token")
    redir = client.get(room)
    assert redir.status_code == 302 and urlsplit(redir.location).path == "/auth/sign-in"
    assert parse_qs(urlsplit(redir.location).query).get("next") == [room]
    sign_in(PARENT)
    row = client.get(room)
    assert row.status_code == 200 and b"Synthetic parent meeting" in row.data
    assert row.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert b'data-sm-event-passcode' not in row.data
    assert client.get(ROOT).status_code == 403
    assert client.get(f"{ROOT}/{ROOM}").status_code == 404
    assert client.get(room.replace("/events/", "/rooms/")).status_code == 404
    room_id = room.rsplit("/", 1)[1]
    pin = invites.issue_passcode(invites.invitation_key(MOCK_KEY), room_id)
    assert "?" not in room
    payload = {**CSRF, "display_name": "Synthetic Parent", "origin": "Synthetic Community",
               "terms_lang": "en", "terms_version": invites.TERMS_VERSION, "passcode": pin}
    assert client.post(room + "/lobby", data=payload).status_code == 400
    assert not db.join_calls
    wrong_pin = "0000" if pin != "0000" else "0001"
    assert client.post(room + "/lobby", data={**payload, "passcode": wrong_pin,
                                              "accepted_terms": "yes"}).status_code == 400
    assert "passcode" not in db.join_calls[-1]
    assert client.post(room + "/lobby", data={**payload, "accepted_terms": "yes"}).status_code == 303
    assert db.rows[events.ADMISSION][0]["terms_lang"] == "en"
    assert db.rows[events.ADMISSION][0]["display_name"] == "Synthetic Parent"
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


def test_bad_or_missing_server_key_fails_closed(event_browser):
    app, client, db, sign_in = event_browser
    sign_in(ADMIN)
    app.config["SCANMEET_PUBLIC_EVENT_PIN_KEY"] = ""
    db.calls.clear()
    assert client.get(ROOT).status_code == 503
    assert not db.calls


def test_terms_language_must_be_supported_and_terms_version_current(event_browser):
    _, client, db, sign_in = event_browser
    sign_in(ADMIN)
    room = draft(client).location
    pin = invites.issue_passcode(invites.invitation_key(MOCK_KEY), room.rsplit("/", 1)[1])
    sign_in(PARENT)
    payload = {**CSRF, "display_name": "Guest", "origin": "School", "accepted_terms": "yes",
               "terms_lang": "id", "terms_version": invites.TERMS_VERSION, "passcode": pin}
    for overrides in ({"terms_lang": "fr"}, {"terms_version": "obsolete"},
                      {"display_name": "a" * 81}, {"origin": "Line\nbreak"}, {"passcode": "0O00"}):
        assert client.post(room + "/lobby", data={**payload, **overrides}).status_code == 400
    assert not db.join_calls


def test_join_return_cannot_go_to_another_site_or_carry_a_passcode():
    path = f"{ROOT}/{ROOM}"
    assert invites.resume_path(path) == path
    for candidate in (path + "?passcode=0000", "//other.test" + path,
                      "https://other.test" + path, "/scanmeet/events/../admin", path + "/ticket"):
        assert invites.resume_path(candidate) is None


def test_invite_codes_use_four_digits_including_zero_padded_format():
    key = invites.invitation_key(MOCK_KEY)
    assert len(invites.issue_passcode(key, ROOM)) == 4
    assert set(invites.issue_passcode(key, ROOM)) <= set("0123456789")
    assert invites.verify_digest(key, ROOM, "0042") != invites.verify_digest(key, FOREIGN, "0042")
    with pytest.raises(ValueError):
        invites.verify_digest(key, ROOM, "42")


def test_changed_secret_never_displays_a_nonfunctional_code(event_browser):
    app, client, _, sign_in = event_browser
    sign_in(ADMIN)
    room = draft(client).location
    app.config["SCANMEET_PUBLIC_EVENT_PIN_KEY"] = "b" * 64
    response = client.get(room)
    assert response.status_code == 409
    assert b"data-sm-event-passcode" not in response.data
