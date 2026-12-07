import pytest
from datetime import timedelta, datetime, timezone
from types import SimpleNamespace
from flask import Flask, g

from app import _register_csrf_protection
from app.routes import super_admin as route
from app.services import scanmeet_packages as packages
from app.utils import auth

PATH = "/super-admin/scanmeet-schools/ordinary-pilot"
NPSN = "69893227"
ACTOR = "test-super"
CSRF = {"_csrf_token": "test-token"}


@pytest.fixture
def pilot(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="only-for-tests",
                      SCANMEET_ORDINARY_PILOT_NPSN=NPSN)
    app.register_blueprint(route.super_bp)
    _register_csrf_protection(app)
    actor = {"role": "super_admin"}
    monkeypatch.setattr(auth, "_session_for", lambda token: token)

    def apply(session, token):
        g.user_id = ACTOR
        g.user_role = actor["role"]
        g.user_status = "active"
    monkeypatch.setattr(auth, "_apply_session", apply)
    calls, db_status = [], {"result": "ok"}

    def rpc(name, params):
        calls.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=db_status["result"]))
    monkeypatch.setattr(route, "get_supabase", lambda: SimpleNamespace(rpc=rpc))
    c = app.test_client()
    c.set_cookie("access_token", "synthetic")
    with c.session_transaction() as session:
        session["_csrf_token"] = CSRF["_csrf_token"]
    return (app, c, actor, calls, db_status)


def submit(c, action="grant", npsn=NPSN, confirm="yes", csrf=CSRF):
    return c.post(PATH, json=dict(npsn=npsn, action=action, confirm=confirm),
                  headers={"Accept": "application/json", **({"X-CSRF-Token": csrf["_csrf_token"]} if csrf else {})})


def test_pilot_super_admin_confirmation_scope_and_exact_rpc(pilot):
    app, c, actor, calls, status = pilot
    assert submit(c, csrf=None).status_code == 403
    assert submit(c, confirm="no").status_code == 400
    for role in ("guru", "admin_sekolah", "murid"):
        actor["role"] = role
        assert submit(c).status_code == 403
    actor["role"] = "super_admin"
    assert submit(c, npsn="11111111").status_code == 404
    app.config["SCANMEET_ORDINARY_PILOT_NPSN"] = ""
    assert submit(c).status_code == 404
    assert calls == []
    app.config["SCANMEET_ORDINARY_PILOT_NPSN"] = NPSN
    assert submit(c).json["changed"] is True
    revoked = submit(c, action="revoke")
    assert revoked.status_code == 202
    assert revoked.json["changed"] is True
    assert revoked.json["room_shutdown_unverified"] is True
    assert calls == [
      ("scanmeet_set_ordinary_pilot", {"p_npsn": NPSN, "p_actor": ACTOR, "p_action": action})
      for action in ("grant", "revoke")
    ]
    status["result"] = "no_unique_school"
    assert submit(c).status_code == 404
    status["result"] = "forbidden"
    assert submit(c).status_code == 403
    status["result"] = "already_ordinary"
    assert submit(c).status_code == 409


def test_explicit_pilot_expiry_does_not_inherit_paid_access():
    now = datetime.now(timezone.utc)
    paid = dict(enabled=True, status="paid", valid_until=now + timedelta(days=30),
                class_mode_enabled=True, archived_at=None)
    assert packages.class_access(paid, now=now)
    assert packages.class_access(dict(paid, class_pilot_until=now + timedelta(hours=1)), now=now)
    assert not packages.class_access(dict(paid, class_pilot_until=now - timedelta(seconds=1)), now=now)
    assert not packages.class_access(dict(paid, class_mode_enabled=False), now=now)


def test_pilot_scope_fails_closed_for_missing_duplicate_or_invalid_npsn():
    targets = []
    def lookup(name):
        assert name == "schools"
        q = SimpleNamespace()
        q.select = q.eq = q.limit = lambda *a: q
        q.execute = lambda: SimpleNamespace(data=targets)
        return q
    db = SimpleNamespace(table=lookup)
    assert packages.pilot_scope(db, "") is None
    assert packages.pilot_scope(db, "invalid") == ""
    assert packages.pilot_scope(db, NPSN) == ""
    targets.append({"id": "synthetic-1"})
    assert packages.pilot_scope(db, NPSN) == "synthetic-1"
    targets.append({"id": "synthetic-2"})
    assert packages.pilot_scope(db, NPSN) == ""


def test_pilot_scope_applies_before_room_entitlement_and_worker_admission(monkeypatch):
    from app.routes import scanmeet_rooms
    from app.services import scanmeet_class_worker

    app = Flask(__name__)
    app.config["SCANMEET_ORDINARY_PILOT_NPSN"] = NPSN
    seen = []
    monkeypatch.setattr(packages, "pilot_scope", lambda db, configured: "inside" if configured == NPSN else "")
    monkeypatch.setattr(scanmeet_rooms, "_one", lambda query: {
        "enabled": True, "status": "paid", "class_mode_enabled": True,
        "class_pilot_until": datetime.now(timezone.utc) + timedelta(hours=1),
    })
    db = SimpleNamespace(table=lambda _: SimpleNamespace(
        select=lambda _: SimpleNamespace(eq=lambda *_: None)))
    with app.app_context():
        assert scanmeet_rooms._enabled_school(db, "inside")
        assert not scanmeet_rooms._enabled_school(db, "outside")

    class FakeQuery:
        def __getattr__(self, _):
            return lambda *args, **kwargs: self

        def execute(self):
            return SimpleNamespace(data=[{"school_id": "inside"}, {"school_id": "outside"}])

    monkeypatch.setattr(scanmeet_class_worker, "_run_one",
                        lambda _db, _provider, row, **opts: seen.append((row["school_id"], opts["allow_open"])))
    db = SimpleNamespace(table=lambda _: FakeQuery())
    scanmeet_class_worker.sweep(db, object(), allow_open=True, school_scope="inside")
    assert seen == [("inside", True), ("outside", False)]


def test_general_per_npsn_access_is_separately_gated(pilot):
    app, c, actor, calls, status = pilot
    def general(npsn, action="grant", confirm="yes", csrf=True):
        return c.post("/super-admin/scanmeet-schools/ordinary-access",
                      json=dict(npsn=npsn, action=action, confirm=confirm),
                      headers={"Accept": "application/json", **({"X-CSRF-Token": CSRF["_csrf_token"]} if csrf else {})})
    other = "11111111"
    assert general(other).status_code == 404
    app.config["SCANMEET_ORDINARY_GENERAL_ENABLED"] = "true"
    assert general(other).status_code == 404  # configured pilot must prevail
    app.config["SCANMEET_ORDINARY_PILOT_NPSN"] = ""
    assert general(other, csrf=False).status_code == 403
    assert general(other, confirm="no").status_code == 400
    assert general("invalid").status_code == 400
    actor["role"] = "admin_sekolah"
    assert general(other).status_code == 403
    assert calls == []
    actor["role"] = "super_admin"
    assert general(NPSN).status_code == 200
    assert general(other).status_code == 200
    revoked = general(NPSN, "revoke")
    assert revoked.status_code == 202 and revoked.json["room_shutdown_unverified"]
    assert calls == [
        ("scanmeet_set_ordinary_access", {"p_npsn": school, "p_actor": ACTOR, "p_action": action})
        for school, action in ((NPSN, "grant"), (other, "grant"), (NPSN, "revoke"))
    ]
    for result, expected in (("no_unique_school", 404), ("forbidden", 403),
                             ("ineligible", 409), ("no_license", 409), ("room_busy", 409)):
        status["result"] = result
        assert general(other).status_code == expected
