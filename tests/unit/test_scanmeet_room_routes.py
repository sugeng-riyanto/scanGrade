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

    def execute(self):
        if self.operation == "insert" and self.name == "scanmeet_class_rooms":
            self.payload = {"status": "scheduled", "approved_by": None, "id": str(uuid4()), **self.payload}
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
                     scheduled_at=(now + timedelta(minutes=1)).isoformat(), approved_by=None)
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
