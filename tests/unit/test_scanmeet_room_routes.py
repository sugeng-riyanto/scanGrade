from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from flask import Flask, g
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pytest

from app import _register_csrf_protection
from app.routes import scanmeet, scanmeet_rooms
from app.utils import auth
from app.utils.csrf import generate_csrf_token
from tests.unit.scanmeet_package_fixtures import MemoryDB, Query

SCHOOL, FOREIGN, CLASS, OTHER_CLASS, HOST, PUPIL, VISITOR, ADMIN, ROOM = [
    str(UUID(int=idx)) for idx in range(1, 10)
]


class RoomQuery(Query):
    @property
    def not_(self):
        self.invert_next = True
        return self

    def is_(self, key, value):
        invert = getattr(self, "invert_next", False)
        self.invert_next = False
        assert value == "null"
        self.filters.append(lambda row: (row.get(key) is None) != invert)
        return self

    def upsert(self, row, *, on_conflict, ignore_duplicates):
        assert on_conflict == "room_id,user_id" and ignore_duplicates
        self.operation, self.payload = "upsert", dict(row)
        return self

    def neq(self, key, value):
        self.filters.append(lambda row: str(row.get(key)) != str(value))
        return self

    def insert(self, payload, *, returning=None):
        return super().insert(payload)

    def execute(self):
        if self.operation == "insert" and self.name == "scanmeet_room_activity":
            self.payload = {"id": str(uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), **self.payload}
        if self.operation == "insert" and self.name == "scanmeet_class_rooms":
            self.payload = {"status": "scheduled", "approved_by": None, "expires_at": None,
                            "media_ready_at": None, "id": str(uuid4()), **self.payload}
        if self.operation == "upsert":
            table = self.db.rows.setdefault(self.name, [])
            data = self.payload
            if any(all(row[k] == data[k] for k in ("room_id", "user_id")) for row in table):
                return SimpleNamespace(data=[])
            row = {"status": "waiting", "invited_at": None, "cohost_granted_at": None, **data}
            table.append(row)
            return SimpleNamespace(data=[row])
        return super().execute()


class RoomDB(MemoryDB):
    def table(self, name):
        self.calls.append(name)
        return RoomQuery(self, name)


def profile(user_id, role, school_id, class_id=None):
    return dict(id=user_id, role=role, school_id=school_id, class_id=class_id,
                status="active", full_name="Synthetic " + role)


@pytest.fixture
def browser(monkeypatch):
    now = datetime.now(timezone.utc)
    candidate = dict(id=ROOM, school_id=SCHOOL, class_id=CLASS, host_id=HOST,
                     room_kind="class", title="Private synthetic class", status="scheduled",
                     scheduled_at=(now + timedelta(minutes=1)).isoformat(), approved_by=None, expires_at=None, media_ready_at=None)
    db = RoomDB(
        profiles=[profile(HOST, "guru", SCHOOL), profile(PUPIL, "murid", SCHOOL, CLASS),
                  profile(VISITOR, "murid", FOREIGN, OTHER_CLASS), profile(ADMIN, "admin_sekolah", SCHOOL)],
        teacher_assignments=[dict(teacher_id=HOST, school_id=SCHOOL, class_id=CLASS)],
        classes=[dict(id=CLASS, school_id=SCHOOL, name="10A"),
                 dict(id=OTHER_CLASS, school_id=FOREIGN, name="10B")],
        scanmeet_class_rooms=[candidate], scanmeet_class_lobby=[],
        scanmeet_school_entitlements=[dict(school_id=SCHOOL, enabled=True, status="paid",
            class_mode_enabled=True, archived_at=None, valid_until=(now+timedelta(days=1)).isoformat())],
    )
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret-only", SCANGRADE_LIVE_CLASS_ENABLED=True)
    app.jinja_loader = ChoiceLoader([
        DictLoader({"base.html":"{% block content %}{% endblock %}{% block scripts %}{% endblock %}"}),
        FileSystemLoader("app/templates"),
    ])
    app.jinja_env.globals.update(csrf_token=generate_csrf_token, asset_v=lambda _path: "test")
    app.register_blueprint(scanmeet.scanmeet_bp)
    _register_csrf_protection(app)
    monkeypatch.setattr(scanmeet_rooms, "get_supabase", lambda: db)
    monkeypatch.setattr(scanmeet, "get_supabase", lambda: db)
    monkeypatch.setattr(auth, "_session_for", lambda token: token)
    def apply(_session, token):
        g.user_id = token
        g.user_role = "guru"  # Deliberately stale. Authoritative role is read from DB.
        g.user_status = "active"
    monkeypatch.setattr(auth, "_apply_session", apply)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "valid-test-csrf"
    def sign_in(identity):
        client.set_cookie("access_token", identity)
    return app, client, db, sign_in


def test_forwarded_link_fails_for_another_school_and_fresh_profile_wins(browser):
    _app, client, db, sign_in = browser
    sign_in(VISITOR)
    assert client.get(f"/scanmeet/rooms/{ROOM}").status_code == 404
    sign_in(PUPIL)
    assert b"Private synthetic class" in client.get("/scanmeet/rooms").data
    db.rows["profiles"][1]["class_id"] = OTHER_CLASS
    assert client.get(f"/scanmeet/rooms/{ROOM}").status_code == 404


def test_feature_disabled_does_not_touch_db(browser):
    app, client, db, sign_in = browser
    sign_in(HOST)
    app.config["SCANGRADE_LIVE_CLASS_ENABLED"] = False
    assert client.get("/scanmeet/rooms").status_code == 404
    assert db.calls == []


def test_guest_ask_and_host_admit_uses_real_csrf_and_is_idempotent(browser):
    _app, client, db, sign_in = browser
    sign_in(PUPIL)
    prefix = f"/scanmeet/rooms/{ROOM}"
    view = client.get(prefix)
    assert b'name="_csrf_token"' in view.data
    assert client.post(prefix+"/lobby").status_code == 403
    data = {"_csrf_token": "valid-test-csrf"}
    assert client.post(prefix+"/lobby", data=data).status_code == 303
    assert client.post(prefix+"/lobby", data=data).status_code == 303
    assert len(db.rows["scanmeet_class_lobby"]) == 1
    data["decision"] = "admitted"
    assert client.post(f"{prefix}/lobby/{PUPIL}", data=data).status_code == 403
    sign_in(HOST)
    assert b"Synthetic murid" in client.get(prefix).data
    assert client.post(f"{prefix}/lobby/{PUPIL}", data=data).status_code == 303
    assert client.post(f"{prefix}/lobby/{PUPIL}", data=data).status_code == 409
    sign_in(PUPIL)
    assert b"Anda sudah diizinkan" in client.get(prefix).data


def test_class_schedule_cannot_forge_school_or_host(browser):
    _, client, db, sign_in = browser
    sign_in(HOST)
    form = dict(_csrf_token="valid-test-csrf", title="Sample", kind="class", class_id=OTHER_CLASS,
                scheduled_at=(datetime.now(scanmeet_rooms.WIB)+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                school_id=FOREIGN, host_id=ADMIN)
    assert client.post("/scanmeet/rooms", data=form).status_code == 404
    form["class_id"] = CLASS
    response = client.post("/scanmeet/rooms", data=form)
    assert response.status_code == 303
    stored = db.rows["scanmeet_class_rooms"][-1]
    assert stored["school_id"] == SCHOOL and stored["host_id"] == HOST
    assert client.get(response.location).status_code == 200


def test_media_ticket_requires_approved_role_and_provider_readiness(browser, monkeypatch):
    app, client, db, sign_in = browser
    app.config.update(SCANMEET_CLASS_SFU_CONFIRMED=True, SCANMEET_CLASS_LIVEKIT_URL="wss://class.example.invalid",
                      SCANMEET_CLASS_LIVEKIT_API_KEY="test-class-only", SCANMEET_CLASS_LIVEKIT_API_SECRET="test-secret-only")
    sign_in(PUPIL)
    route = f"/scanmeet/rooms/{ROOM}/ticket"
    data = {"_csrf_token": "valid-test-csrf"}
    assert client.post(route, data=data).status_code == 403
    sign_in(HOST)
    assert client.post(route, data=data).status_code == 409
    live = db.rows["scanmeet_class_rooms"][0]
    now = datetime.now(timezone.utc)
    live.update(status="active", expires_at=(now+timedelta(minutes=3)).isoformat())
    assert client.post(route, data=data).status_code == 409
    live["media_ready_at"] = (now - timedelta(seconds=100)).isoformat()
    live["media_health_at"] = (now - timedelta(seconds=90)).isoformat()
    assert client.post(route, data=data).status_code == 409
    live["media_health_at"] = now.isoformat()
    monkeypatch.setattr(scanmeet_rooms, "issue_class_ticket",
                        lambda settings, wanted, actor, admission, expires: dict(
                            url=settings["LIVEKIT_URL"], token="synthetic-test-ticket", role=admission))
    result = client.post(route, data=data)
    assert result.status_code == 200 and result.get_json()["role"] == "host"
    assert "no-store" in result.headers["Cache-Control"]
    assert client.post(f"/scanmeet/rooms/{ROOM}/end", data=data).status_code == 303
    assert live["status"] == "ending"
    assert client.post(route, data=data).status_code == 404


def test_only_host_can_request_lifecycle_start(browser, monkeypatch):
    app, client, db, sign_in = browser
    app.config.update(SCANMEET_CLASS_SFU_CONFIRMED=True, SCANMEET_CLASS_LIVEKIT_URL="wss://class.example.invalid",
                      SCANMEET_CLASS_LIVEKIT_API_KEY="test-class-only", SCANMEET_CLASS_LIVEKIT_API_SECRET="test-secret-only")
    calls = []
    def rpc(method, args):
        calls.append((method,args))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=[{"id": ROOM}]))
    monkeypatch.setattr(db, "rpc", rpc, raising=False)
    path = f"/scanmeet/rooms/{ROOM}/start"
    data = {"_csrf_token": "valid-test-csrf", "p_host_id": ADMIN, "p_school_id": FOREIGN}
    sign_in(ADMIN)
    assert client.post(path, data=data).status_code == 403
    sign_in(HOST)
    assert client.post(path, data=data).status_code == 303
    assert calls == [("scanmeet_start_class_room",
                      {"p_room_id": ROOM, "p_host_id": HOST, "p_school_id": SCHOOL})]


def test_cohost_selections_use_authoritative_private_room_and_require_primary_host(browser, monkeypatch):
    _, client, _db, sign_in = browser
    def rpc(method, args):
        assert method == "scanmeet_set_class_cohost"
        assert args == {"p_room_id": ROOM, "p_school_id": SCHOOL, "p_host_id": HOST,
                        "p_user_id": ADMIN, "p_enabled": True}
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=True))
    monkeypatch.setattr(_db, "rpc", rpc, raising=False)
    path = f"/scanmeet/rooms/{ROOM}/cohosts"
    data = {"_csrf_token": "valid-test-csrf", "staff_id": ADMIN, "cohost_action": "appoint",
            "p_school_id": FOREIGN, "p_host_id": PUPIL}
    sign_in(ADMIN)
    assert client.post(path, data=data).status_code == 403
    sign_in(HOST)
    assert b"Manage co-hosts" in client.get(f"/scanmeet/rooms/{ROOM}").data
    assert client.post(path, data=data).status_code == 303


ROOM_ACTIVITY = f"/scanmeet/rooms/{ROOM}"
CSRF = {"X-CSRF-Token": "valid-test-csrf"}
PDF = b"%PDF-1.4\n% synthetic fixture\n%%EOF\n"


def enable_collaboration(browser, *, admitted=False):
    app, client, db, sign_in = browser
    now = datetime.now(timezone.utc)
    app.config.update(SCANMEET_COLLAB_ENABLED=True, SCANMEET_CLASS_SFU_CONFIRMED=True,
                      SCANMEET_CLASS_LIVEKIT_URL="wss://class.example.invalid",
                      SCANMEET_CLASS_LIVEKIT_API_KEY="test-class-only",
                      SCANMEET_CLASS_LIVEKIT_API_SECRET="test-secret-only")
    db.rows["scanmeet_class_rooms"][0].update(status="active", expires_at=(now + timedelta(minutes=3)).isoformat(),
                                             media_ready_at=now.isoformat(), media_health_at=now.isoformat())
    db.rows["scanmeet_class_lobby"] = [dict(
        room_id=ROOM, user_id=PUPIL, status="admitted" if admitted else "waiting",
        invited_at=None, cohost_granted_at=None,
    )]
    return app, client, db, sign_in


def test_private_room_chat_uses_current_membership_and_csrf(browser):
    app, client, db, sign_in = enable_collaboration(browser)
    sign_in(PUPIL)
    assert client.get(f"{ROOM_ACTIVITY}/activity").status_code == 403
    assert b"data-sm-collab" not in client.get(ROOM_ACTIVITY).data
    db.rows["scanmeet_class_lobby"][0]["status"] = "admitted"
    assert b"data-sm-collab" in client.get(ROOM_ACTIVITY).data
    assert b"data-sm-file-form" not in client.get(ROOM_ACTIVITY).data
    assert client.post(f"{ROOM_ACTIVITY}/messages", json={"message": "unchecked"}).status_code == 403
    assert client.post(f"{ROOM_ACTIVITY}/messages", json={"message": "  "}, headers=CSRF).status_code == 400
    plain = "<b>not HTML</b> \u4f60\u597d"
    assert client.post(f"{ROOM_ACTIVITY}/messages", json={"message": plain}, headers=CSRF).status_code == 201
    sign_in(HOST)
    feed = client.get(f"{ROOM_ACTIVITY}/activity")
    assert feed.status_code == 200 and feed.json["messages"][0]["message"] == plain
    assert "no-store" in feed.headers["Cache-Control"]
    assert "author_id" not in feed.json["messages"][0]
    db.rows["scanmeet_class_lobby"][0]["status"] = "denied"
    sign_in(PUPIL)
    assert client.get(f"{ROOM_ACTIVITY}/activity").status_code == 403
    sign_in(VISITOR)
    assert client.get(f"{ROOM_ACTIVITY}/activity").status_code == 404
    sign_in(HOST)
    app.config["SCANMEET_COLLAB_ENABLED"] = False
    assert client.get(f"{ROOM_ACTIVITY}/activity").status_code == 404


def test_host_shares_file_privately_and_download_is_attachment(browser):
    _app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    headers = dict(CSRF, **{"X-ScanMeet-File":"Materi%20rapat.pdf"})
    sign_in(PUPIL)
    assert client.post(f"{ROOM_ACTIVITY}/files", data=PDF, headers=headers,
                       content_type="application/octet-stream").status_code == 403
    sign_in(HOST)
    assert b"data-sm-file-form" in client.get(ROOM_ACTIVITY).data
    assert client.post(f"{ROOM_ACTIVITY}/files", data=b"Not a PDF", headers=headers,
                       content_type="application/octet-stream").status_code == 400
    assert client.post(f"{ROOM_ACTIVITY}/files", data=PDF, headers=headers,
                       content_type="application/octet-stream").status_code == 201
    sign_in(PUPIL)
    shared, = client.get(f"{ROOM_ACTIVITY}/activity").json["files"]
    assert shared["filename"] == "Materi rapat.pdf"
    assert {"content", "author_id"} .isdisjoint(shared)
    download = client.get(shared["url"])
    assert download.data == PDF and download.mimetype == "application/octet-stream"
    assert "attachment" in download.headers["Content-Disposition"]
    assert download.headers["X-Content-Type-Options"] == "nosniff"
    sign_in(VISITOR)
    assert client.get(shared["url"]).status_code == 404
    sign_in(HOST)
    db.rows["scanmeet_class_rooms"][0]["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    assert client.get(shared["url"]).status_code == 409


def test_signed_attendance_receives_only_dedicated_media_and_protects_export(browser, monkeypatch):
    import base64
    import hashlib
    import json

    api = pytest.importorskip("livekit.api")
    from app.routes import scanmeet_attendance
    from app.services.live_policy import participant_identity

    app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    app.config["SCANMEET_ATTENDANCE_ENABLED"] = True
    app.register_blueprint(scanmeet_attendance.attendance_bp)
    monkeypatch.setattr(scanmeet_attendance, "get_supabase", lambda: db)
    current = datetime.now(timezone.utc)
    db.rows["scanmeet_class_rooms"][0].update(started_at=(current-timedelta(minutes=10)).isoformat(), ended_at=None)
    route = "/webhook/scanmeet-attendance"
    report = f"/scanmeet/attendance/{ROOM}"
    room = f"class-{ROOM}"
    settings = {"LIVEKIT_API_SECRET": app.config["SCANMEET_CLASS_LIVEKIT_API_SECRET"]}
    identity = participant_identity(settings, room, PUPIL)

    def post(kind, sid, when, token_secret, who=identity):
        payload = json.dumps({"room": {"name": room}, "event": kind, "id": str(uuid4()),
                              "participant": {"sid": sid, "identity": who},
                              "createdAt": str(int(when.timestamp()))})
        proof = base64.b64encode(hashlib.sha256(payload.encode()).digest()).decode("ascii")
        token = api.AccessToken(app.config["SCANMEET_CLASS_LIVEKIT_API_KEY"], token_secret
                                ).with_sha256(proof).to_jwt()
        return client.post(route, data=payload, content_type="application/webhook+json",
                           headers={"Authorization": token})

    assert post("participant_joined", "PA_1", current, "untrusted-other-project").status_code == 401
    token_secret = settings["LIVEKIT_API_SECRET"]
    assert post("participant_joined", "PA_unknown", current, token_secret, who="unmatched").status_code == 204
    assert "scanmeet_room_attendance" not in db.rows
    assert post("participant_joined", "PA_1", current-timedelta(minutes=5), token_secret).status_code == 204
    assert post("participant_left", "PA_1", current, token_secret).status_code == 204
    assert [v["user_id"] for v in db.rows["scanmeet_room_attendance"]] == [PUPIL, PUPIL]
    sign_in(PUPIL)
    assert client.get(report).status_code == 404
    assert client.get(f"{report}/export/pdf").status_code == 404
    sign_in(HOST)
    assert b"Synthetic murid" in client.get(report).data
    xlsx = client.get(f"{report}/export/xlsx")
    assert xlsx.status_code == 200 and xlsx.data.startswith(b"PK")
    assert "no-store" in xlsx.headers["Cache-Control"]
    assert client.get(f"{report}/export/pdf").data.startswith(b"%PDF-")


def test_whiteboard_permissions_revision_shared_version_and_pdf(browser):
    app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    app.config["SCANMEET_BOARD_ENABLED"] = True
    route = f"{ROOM_ACTIVITY}/whiteboard"
    marks = [{"tool": "arrow", "color": "#1766be", "width": 4, "points": [[5, 12], [52, 85]]}]
    sign_in(PUPIL)
    assert client.get(route).json == {"revision": 0, "strokes": []}
    assert client.post(route, json={"revision": 0, "strokes": marks}, headers=CSRF).status_code == 403
    sign_in(VISITOR)
    assert client.get(route).status_code == 404
    sign_in(HOST)
    assert client.post(route, json={"revision": 0, "strokes": marks}).status_code == 403
    assert client.post(route, json={"revision": 0, "strokes": marks}, headers=CSRF).json == {"revision": 1}
    assert client.post(route, json={"revision": 8, "strokes": marks}, headers=CSRF).status_code == 409
    assert client.get(route + "?revision=1").json == {"unchanged": True}
    link = client.post(route + "/publish", json={"revision": 1}, headers=CSRF).json["url"]
    assert link == route + "/result"
    # Later edits do not affect the last explicitly shared snapshot.
    assert client.post(route, json={"revision": 1, "strokes": []}, headers=CSRF).json == {"revision": 2}
    assert client.get(route).json["strokes"] == []
    sign_in(PUPIL)
    db.rows["scanmeet_class_rooms"][0]["status"] = "ended"
    result = client.get(link)
    assert result.status_code == 200 and b"arrow" in result.data
    export = client.get(link + ".pdf")
    assert export.data.startswith(b"%PDF-") and "attachment" in export.headers["Content-Disposition"]
    assert "no-store" in export.headers["Cache-Control"]
    db.rows["scanmeet_class_lobby"][0]["status"] = "denied"
    assert client.get(link).status_code == 404
    sign_in(VISITOR)
    assert client.get(link + ".pdf").status_code == 404


def test_backgrounds_flag_is_off_until_configured_and_only_in_room(browser):
    app, client, _db, sign_in = enable_collaboration(browser, admitted=True)
    sign_in(HOST)
    assert b"data-sm-background" not in client.get(ROOM_ACTIVITY).data
    app.config["SCANMEET_BACKGROUND_ENABLED"] = True
    page = client.get(ROOM_ACTIVITY).data
    assert b"data-sm-background" in page and b"data-bg-green" in page
    for option in (b"blur", b"office", b"cozy", b"sage", b"navy", b"violet", b"motion", b"file"):
        assert b'value="' + option + b'"' in page
    sign_in(VISITOR)
    assert client.get(ROOM_ACTIVITY).status_code == 404


def test_board_layout_keeps_read_only_zoom_and_editor_controls_separate(browser):
    app, client, _db, sign_in = enable_collaboration(browser, admitted=True)
    app.config["SCANMEET_BOARD_ENABLED"] = True
    sign_in(HOST)
    host = client.get(ROOM_ACTIVITY)
    assert host.status_code == 200
    assert all(token in host.data for token in (
        b'Alat inti', b'Bentuk', b'Riwayat', b'data-board-tool="pen"',
        b'data-board-tool="erase"', b'data-board-undo', b'data-board-redo',
        b'data-board-publish', b'data-board-stage',
    ))
    assert b'data-board-zoom' not in host.data
    sign_in(PUPIL)
    pupil = client.get(ROOM_ACTIVITY)
    assert pupil.status_code == 200
    assert all(token in pupil.data for token in (
        b'data-can-edit="no"', b'data-board-zoom', b'aria-controls="sm-board-stage"',
        b'data-board-stage', b'tabindex="0"',
    ))
    assert b'data-board-tool=' not in pupil.data
    assert b'data-board-publish class=' not in pupil.data


def test_youtube_menu_is_host_or_cohost_only_and_has_no_stream_key_field(browser):
    app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    sign_in(HOST)
    host = client.get(ROOM_ACTIVITY)
    assert host.status_code == 200
    assert all(token in host.data for token in (
        b'data-sm-youtube-settings', b'data-sm-youtube-open', b'YouTube Studio: webcam',
        b'data-bitrate="4500"', b'data-bitrate="2200"', b'data-sm-youtube-copy-text',
        b'rel="noopener noreferrer"',
    ))
    assert b'name="stream_key"' not in host.data
    db.rows["scanmeet_class_rooms"][0]["status"] = "scheduled"
    scheduled = client.get(ROOM_ACTIVITY)
    assert b'data-sm-youtube-settings' in scheduled.data
    assert b'data-sm-youtube-open' not in scheduled.data
    db.rows["scanmeet_class_rooms"][0]["status"] = "active"
    now = datetime.now(timezone.utc).isoformat()
    db.rows["scanmeet_class_lobby"].append(dict(
        room_id=ROOM, user_id=ADMIN, status="admitted", invited_at=now, cohost_granted_at=now,
    ))
    sign_in(ADMIN)
    assert b'data-sm-youtube-settings' in client.get(ROOM_ACTIVITY).data
    db.rows["scanmeet_class_lobby"][-1]["cohost_granted_at"] = None
    assert b'data-sm-youtube-settings' not in client.get(ROOM_ACTIVITY).data
    sign_in(PUPIL)
    assert b'data-sm-youtube-settings' not in client.get(ROOM_ACTIVITY).data
    sign_in(VISITOR)
    assert client.get(ROOM_ACTIVITY).status_code == 404


def _hub_join(client, locator):
    return client.post("/scanmeet/rooms/join",
                       data={"_csrf_token": "valid-test-csrf", "locator": locator})


def test_private_hub_schedule_and_invite_are_role_aware(browser):
    _app, client, db, sign_in = browser
    sign_in(HOST)
    page = client.get("/scanmeet/rooms")
    assert page.status_code == 200
    assert b'id="scanmeet-create"' in page.data
    assert b'data-room-code="' + ROOM.encode() + b'"' in page.data
    assert b'<table' in page.data and b'<time datetime=' in page.data
    sign_in(PUPIL)
    page = client.get("/scanmeet/rooms")
    assert b"Private synthetic class" in page.data
    assert b'id="scanmeet-create"' not in page.data
    assert b"data-room-code" not in page.data
    assert b'id="scanmeet-locator"' in page.data


def test_private_hub_locators_recheck_school_class_and_preserve_lobby(browser):
    _app, client, db, sign_in = browser
    path = f"/scanmeet/rooms/{ROOM}"
    sign_in(PUPIL)
    for locator in (ROOM, f"http://localhost{path}"):
        result = _hub_join(client, locator)
        assert result.status_code == 303 and result.location == path
    assert not db.rows["scanmeet_class_lobby"]
    assert client.post("/scanmeet/rooms/join", data={"locator": ROOM}).status_code == 403
    db.rows["profiles"][1]["class_id"] = OTHER_CLASS
    assert _hub_join(client, ROOM).status_code == 404
    assert b"Private synthetic class" not in client.get("/scanmeet/rooms").data
    sign_in(VISITOR)
    assert _hub_join(client, f"http://localhost{path}").status_code == 404


@pytest.mark.parametrize("other_origin", [
    "https://other.example.invalid", "//localhost", "https://localhost",
    "http://localhost.other.example.invalid", "http://localhost@other.example.invalid",
    "http://localhost:9443",
])
def test_private_hub_rejects_external_or_protocol_relative_invitations(browser, other_origin):
    _app, client, _db, sign_in = browser
    sign_in(PUPIL)
    response = _hub_join(client, f"{other_origin}/scanmeet/rooms/{ROOM}")
    assert response.status_code == 303
    assert response.location == "/scanmeet/rooms?join_error=format#scanmeet-join"
    assert b'aria-invalid="true"' in client.get(response.location).data


def test_private_hub_platform_admin_is_invite_only(browser):
    _app, client, db, sign_in = browser
    operator = str(uuid4())
    db.rows["profiles"].append(profile(operator, "super_admin", None))
    sign_in(operator)
    page = client.get("/scanmeet/rooms")
    assert page.status_code == 200 and b'id="scanmeet-locator"' in page.data
    assert b"Private synthetic class" not in page.data and b'id="scanmeet-create"' not in page.data
    assert _hub_join(client, ROOM).status_code == 404
    db.rows["scanmeet_class_lobby"].append(dict(
        room_id=ROOM, user_id=operator, invited_at="2026-12-01T00:00:00Z",
        status="waiting", requested_at=None, cohost_granted_at=None))
    assert _hub_join(client, ROOM).status_code == 303
    assert db.rows["scanmeet_class_lobby"][0]["status"] == "waiting"
    assert not db.rows["scanmeet_class_lobby"][0]["requested_at"]
    db.rows["scanmeet_school_entitlements"][0]["class_mode_enabled"] = False
    assert _hub_join(client, ROOM).status_code == 404


@pytest.mark.parametrize("role", ["guru", "murid", "admin_sekolah", "principal", "vice_principal", "super_admin"])
def test_scanmeet_entry_is_meetings_not_prices_for_each_supported_role(browser, role):
    app, client, db, sign_in = browser
    db.rows["profiles"].append(profile("supported-role", role, SCHOOL if role != "super_admin" else None, CLASS))
    sign_in("supported-role")
    db.calls.clear()
    response = client.get("/scanmeet")
    assert response.status_code == 302 and response.location == "/scanmeet/rooms"
    page = client.get(response.location)
    assert page.status_code == 200 and b'data-scanmeet-hub' in page.data
    assert b"/scanmeet/panduan" in page.data and b"/scanmeet/packages" not in page.data
    assert "scanmeet_plan_requests" not in db.calls
    if role == "super_admin":
        assert b'id="scanmeet-create"' not in page.data
    else:
        db.rows["scanmeet_school_entitlements"][0]["class_mode_enabled"] = False
        page = client.get("/scanmeet")
        assert page.status_code == 200 and b"data-scanmeet-unavailable" in page.data
        assert b"data-scanmeet-offers" not in page.data and b"/scanmeet/packages" not in page.data
        assert client.get("/scanmeet/rooms").status_code == 404
    app.config["SCANGRADE_LIVE_CLASS_ENABLED"] = False
    assert b"data-scanmeet-unavailable" in client.get("/scanmeet").data


def test_packages_are_admin_only_and_school_is_taken_from_fresh_profile(browser, monkeypatch):
    app, client, db, sign_in = browser
    from flask import Blueprint
    operator = Blueprint("super_admin", __name__, url_prefix="/super-admin")
    operator.add_url_rule("/scanmeet-schools", "scanmeet_school_licenses", lambda: "licenses")
    app.register_blueprint(operator)
    db.rows["schools"] = [dict(id=SCHOOL, npsn="90000001", name="Synthetic Own School"),
                          dict(id=FOREIGN, npsn="90000002", name="Foreign School Must Not Appear")]
    db.rows["scanmeet_plan_requests"] = []
    db.rows["profiles"].append(profile("synthetic-operator", "super_admin", None))

    def apply(_session, token):
        g.user_id = token
        g.user_role = {ADMIN: "admin_sekolah", "synthetic-operator": "super_admin",
                       PUPIL: "murid", HOST: "guru"}.get(token, "principal")
        g.user_school_id = FOREIGN  # Not authoritative; deliberately stale.
        g.user_status = "active"

    monkeypatch.setattr(auth, "_apply_session", apply)
    for user in (PUPIL, HOST, "not-an-admin"):
        sign_in(user)
        db.calls.clear()
        assert client.get("/scanmeet/packages").status_code == 403
        assert client.post("/scanmeet/requests", data={"plan_code": "trial", "_csrf_token": "valid-test-csrf"}).status_code == 403
        assert not db.calls
    sign_in(ADMIN)
    page = client.get("/scanmeet/packages?npsn=90000002&school_id=" + FOREIGN)
    assert page.status_code == 200 and b"Synthetic Own School" in page.data
    assert b"Foreign School Must Not Appear" not in page.data and b"data-scanmeet-offers" in page.data
    db.rows["profiles"][3]["role"] = "guru"  # Session still claims admin.
    assert client.get("/scanmeet/packages").status_code == 403
    assert client.post("/scanmeet/requests", data={"plan_code": "trial", "_csrf_token": "valid-test-csrf"}).status_code == 403
    sign_in("synthetic-operator")
    response = client.get("/scanmeet/packages")
    assert response.status_code == 302 and response.location == "/super-admin/scanmeet-schools"
    assert client.post("/scanmeet/requests", data={"plan_code": "trial", "_csrf_token": "valid-test-csrf"}).status_code == 403


def test_hub_prioritizes_current_meeting_and_keeps_scheduling_role_scoped(browser):
    _app, client, db, sign_in = browser
    sign_in(HOST)
    planned = db.rows["scanmeet_class_rooms"][0]
    page = client.get("/scanmeet/rooms").data
    assert b'<strong class="smh-featured-title">Private synthetic class</strong>' in page
    assert b'<details class="smh-panel smh-create" id="scanmeet-create">' in page
    db.rows["scanmeet_class_rooms"].append({
        **planned, "id": str(uuid4()), "title": "Now teaching", "status": "active",
        "scheduled_at": (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(),
    })
    page = client.get("/scanmeet/rooms").data
    assert b'<strong class="smh-featured-title">Now teaching</strong>' in page
    assert page.split(b"<tbody>", 1)[1].count(b"<tr>") == 2
    db.rows["scanmeet_class_rooms"].clear()
    assert b"data-smh-open-create" in client.get("/scanmeet/rooms").data
    sign_in(PUPIL)
    page = client.get("/scanmeet/rooms?join_error=format").data
    assert b'id="scanmeet-create"' not in page
    assert b'class="smh-empty"' in page and b'class="smh-button smh-primary"' in page
    assert b'aria-invalid="true" autofocus' in page and b'role="alert"' in page
