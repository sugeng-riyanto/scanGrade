"""Private attendance grant checks through actual authenticated Flask endpoints."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID

from flask import Flask, g
from jinja2 import DictLoader
import pytest

from app import _register_csrf_protection
from app.routes import scanmeet_attendance as route
from app.utils import auth
from tests.unit.scanmeet_package_fixtures import MemoryDB, Query

SCHOOL, FOREIGN, HOST, COHOST, ADMIN, OTHER_ADMIN, PUPIL, ROOM, OTHER_ROOM = [
    str(UUID(int=n)) for n in range(101, 110)
]
CSRF = "_csrf_token"
VALID = "test-only"
BASE = f"/scanmeet/attendance/{ROOM}"


class GrantQuery(Query):
    @property
    def not_(self):
        self.inverted = True
        return self

    def is_(self, key, value):
        assert value == "null"
        invert = getattr(self, "inverted", False)
        self.inverted = False
        self.filters.append(lambda row: (row.get(key) is None) != invert)
        return self

    def gt(self, key, value):
        self.filters.append(lambda row: str(row.get(key) or "") > str(value))
        return self


class GrantDB(MemoryDB):
    def table(self, name):
        self.calls.append(name)
        return GrantQuery(self, name)

    def rpc(self, name, params):
        # SQL atomic privilege checks are tested against PostgreSQL separately.
        assert name == route.SHARE_RPC
        def execute():
            grants = self.rows[route.SHARES_TABLE]
            actor = params["p_actor_id"]
            admin = params["p_admin_id"]
            room = next(row for row in self.rows["scanmeet_class_rooms"] if row["id"] == params["p_room_id"])
            who = next((p for p in self.rows["profiles"] if p["id"] == admin), {})
            if params["p_allow"] and (
                who.get("role") != "admin_sekolah" or who.get("school_id") != room["school_id"]
                or who.get("status") != "active" or actor == admin
            ):
                return SimpleNamespace(data=False)
            grants[:] = [g for g in grants if not (g["room_id"] == room["id"] and g["admin_id"] == admin)]
            if params["p_allow"]:
                now = datetime.now(timezone.utc)
                grants.append(dict(room_id=room["id"], school_id=room["school_id"], admin_id=admin,
                                   granted_at=now.isoformat(), expires_at=(now + timedelta(days=1)).isoformat()))
            return SimpleNamespace(data=True)
        return SimpleNamespace(execute=execute)


@pytest.fixture
def browser(monkeypatch):
    now = datetime.now(timezone.utc)
    room = dict(id=ROOM, school_id=SCHOOL, class_id=None, host_id=HOST, room_kind="staff",
                title="Synthetic meeting A", status="ended", started_at=(now-timedelta(hours=1)).isoformat(),
                ended_at=now.isoformat(), approved_by=None, retention_purged_at=None)
    profiles = [
        dict(id=i, school_id=s, role=r, status="active", class_id=None, full_name="Synthetic " + r)
        for i, s, r in ((HOST,SCHOOL,"guru"), (COHOST,SCHOOL,"guru"), (ADMIN,SCHOOL,"admin_sekolah"),
                        (OTHER_ADMIN,FOREIGN,"admin_sekolah"), (PUPIL,SCHOOL,"murid"))
    ]
    lobby = [dict(room_id=ROOM, user_id=COHOST, status="admitted", invited_at=now.isoformat(),
                  cohost_granted_at=now.isoformat())]
    db = GrantDB(profiles=profiles, scanmeet_class_lobby=lobby, scanmeet_attendance_shares=[],
                 scanmeet_class_rooms=[room, {**room, "id": OTHER_ROOM, "title": "Synthetic meeting B"}])
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="demo-only", SCANGRADE_LIVE_CLASS_ENABLED=True,
                      SCANMEET_ATTENDANCE_ENABLED=True, SCANMEET_ATTENDANCE_SHARING_ENABLED=True)
    app.jinja_loader = DictLoader({"scanmeet/attendance.html":
        "{{ room.title if room else '' }}{% for x in rooms %}{{ x.title }}{% endfor %}"
        "{% if can_manage_attendance_shares %}:MANAGE{% endif %}"})
    app.register_blueprint(route.attendance_bp)
    _register_csrf_protection(app)
    monkeypatch.setattr(route, "get_supabase", lambda: db)
    monkeypatch.setattr(auth, "_session_for", lambda token: token)
    def apply(_session, token):
        g.user_id = token
        g.user_role = "guru"  # The stale session role must not determine sharing.
        g.user_status = "active"
    monkeypatch.setattr(auth, "_apply_session", apply)
    monkeypatch.setattr(route, "_report_rows", lambda db, room: [])
    def export(*args, **kwargs):
        return BytesIO(b"safe synthetic export")
    monkeypatch.setattr(route.attendance, "export_pdf", export)
    monkeypatch.setattr(route.attendance, "export_xlsx", export)
    c = app.test_client()
    with c.session_transaction() as session:
        session[CSRF] = VALID
    return app, c, db, lambda actor: c.set_cookie("access_token", actor)


def grant(c, who):
    return c.post(BASE + "/shares", data={CSRF: VALID, "admin_id": who})


def revoke(c, who):
    return c.post(BASE + f"/shares/{who}/revoke", data={CSRF: VALID})


def every_report(c):
    return [c.get(BASE + endpoint) for endpoint in ("", "/export/pdf", "/export/xlsx")]


def test_same_school_admin_requires_named_per_room_grant_and_revocation_is_immediate(browser):
    _, c, db, sign_as = browser
    sign_as(ADMIN)
    assert all(response.status_code == 404 for response in every_report(c))
    assert b"Synthetic meeting A" not in c.get("/scanmeet/attendance").data
    sign_as(HOST)
    assert b":MANAGE" in c.get(BASE).data
    assert c.post(BASE + "/shares", data={"admin_id": ADMIN}).status_code == 403
    assert grant(c, ADMIN).status_code == 303
    sign_as(ADMIN)
    for response in every_report(c):
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    assert b":MANAGE" not in c.get(BASE).data
    assert b"Synthetic meeting A" in c.get("/scanmeet/attendance").data
    assert b"Synthetic meeting B" not in c.get("/scanmeet/attendance").data
    assert c.get(f"/scanmeet/attendance/{OTHER_ROOM}").status_code == 404
    assert grant(c, OTHER_ADMIN).status_code == 404
    assert revoke(c, ADMIN).status_code == 404
    sign_as(HOST)
    assert revoke(c, ADMIN).status_code == 303
    assert not db.rows[route.SHARES_TABLE]
    sign_as(ADMIN)
    assert all(response.status_code == 404 for response in every_report(c))


def test_cross_school_inactive_and_role_changed_admin_fail_closed(browser):
    _, c, db, sign_as = browser
    sign_as(HOST)
    assert grant(c, OTHER_ADMIN).status_code == 404
    assert grant(c, PUPIL).status_code == 404
    assert grant(c, ADMIN).status_code == 303
    sign_as(OTHER_ADMIN)
    assert all(response.status_code == 404 for response in every_report(c))
    sign_as(ADMIN)
    profile = next(x for x in db.rows["profiles"] if x["id"] == ADMIN)
    profile["school_id"] = FOREIGN
    assert all(response.status_code == 404 for response in every_report(c))
    profile.update(school_id=SCHOOL, role="guru")
    assert all(response.status_code == 404 for response in every_report(c))
    profile.update(role="admin_sekolah", status="suspended")
    assert all(response.status_code in {403,404} for response in every_report(c))


def test_current_cohost_can_share_but_former_cohost_can_neither_read_nor_manage(browser):
    _, c, db, sign_as = browser
    sign_as(COHOST)
    assert all(response.status_code == 200 for response in every_report(c))
    assert grant(c, ADMIN).status_code == 303
    assert revoke(c, ADMIN).status_code == 303
    assert grant(c, ADMIN).status_code == 303
    db.rows["scanmeet_class_lobby"][0]["cohost_granted_at"] = None
    assert all(response.status_code == 404 for response in every_report(c))
    assert grant(c, ADMIN).status_code == 404
    assert revoke(c, ADMIN).status_code == 404


def test_expiry_and_disable_do_not_reactivate_shares(browser):
    app, c, db, sign_as = browser
    sign_as(HOST)
    assert grant(c, ADMIN).status_code == 303
    sign_as(ADMIN)
    app.config["SCANMEET_ATTENDANCE_SHARING_ENABLED"] = False
    assert all(response.status_code == 404 for response in every_report(c))
    assert route.SHARES_TABLE not in db.calls[-3:]  # no missing-schema lookup while disabled
    app.config["SCANMEET_ATTENDANCE_SHARING_ENABLED"] = True
    db.rows["scanmeet_class_rooms"][0]["retention_purged_at"] = datetime.now(timezone.utc).isoformat()
    assert all(response.status_code == 404 for response in every_report(c))


def test_export_rechecks_authorization_after_generating_file(browser, monkeypatch):
    _, c, db, sign_as = browser
    sign_as(HOST)
    assert grant(c, ADMIN).status_code == 303
    sign_as(ADMIN)
    def revoked(*_args, **_kwargs):
        db.rows[route.SHARES_TABLE].clear()
        return BytesIO(b"not delivered")
    monkeypatch.setattr(route.attendance, "export_pdf", revoked)
    response = c.get(BASE + "/export/pdf")
    assert response.status_code == 404
    assert b"not delivered" not in response.data


def test_private_export_locale_is_explicit_and_access_is_unchanged(browser, monkeypatch):
    _, c, db, sign_as = browser
    calls = []

    def convert(title, rows, *, language, visuals=None):
        calls.append(language)
        return BytesIO(b"synthetic file")

    monkeypatch.setattr(route.attendance, "export_pdf", convert)
    monkeypatch.setattr(route.attendance, "export_xlsx", convert)
    sign_as(PUPIL)
    assert c.get(BASE + "/export/xlsx?lang=id").status_code == 404
    assert calls == []
    sign_as(HOST)
    for ext in ("xlsx", "pdf"):
        for param, expected, label in (("", "en", "attendance"), ("?lang=id", "id", "kehadiran"),
                                       ("?lang=other", "en", "attendance")):
            res = c.get(BASE + "/export/" + ext + param)
            assert res.status_code == 200
            assert calls[-1] == res.headers["Content-Language"] == expected
            assert f"scanmeet-{label}-" in res.headers["Content-Disposition"]
            assert res.headers["Cache-Control"] == "private, no-store"


def test_private_report_language_defaults_and_controls_both_downloads():
    import shutil
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from jinja2 import Environment

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "node_modules/jsdom").is_dir():
        pytest.skip("Node.js and jsdom are required")
    template = (root / "app/templates/scanmeet/attendance.html").read_text(encoding="utf-8")
    env = Environment(loader=DictLoader({
        "report": template,
        "base.html": ('{% block head_extra %}{% endblock %}'
                      '<div x-data="{lang:\'id\', t(id,en){return this.lang===\'id\'?id:en;}}">'
                      '{% block content %}{% endblock %}</div>{% block scripts %}{% endblock %}'),
    }), autoescape=True)
    env.globals.update(asset_v=lambda p: "/static/" + p,
                       url_for=lambda key, **kw: "/report/" + kw.get("kind", "index"))
    html = env.get_template("report").render(
        room=SimpleNamespace(id="synthetic", title="Synthetic meeting"), can_copy_private_attendance=False,
        display_stamp=lambda _: "—",
        rows=[SimpleNamespace(name="Synthetic pupil", status="Parsial", first=None,
                              last=None, minutes=None, connections=1)],
    )
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const w = new JSDOM(fs.readFileSync(0,'utf8'), {runScripts:'outside-only', url:'https://scanmeet.invalid/'}).window;
w.eval(fs.readFileSync('app/static/vendor/alpine.min.js','utf8'));
const wait = () => new Promise(resolve => w.setTimeout(resolve,20));
(async()=>{
  await wait();
  const d=w.document;
  const form=d.querySelector('.sma-export');
  const select=d.querySelector('#sma-export-language');
  assert.equal(select.value,'en');
  assert.equal(d.querySelector('h1').textContent,'Meeting attendance');
  assert.equal(d.querySelector('tbody td').textContent,'Partial');
  assert.equal(new w.FormData(form).get('lang'),'en');
  assert.equal(form.getAttribute('action'),'/report/xlsx');
  assert.equal(form.querySelector('[formaction]').getAttribute('formaction'),'/report/pdf');
  select.value='id'; select.dispatchEvent(new w.Event('change',{bubbles:true}));
  await wait();
  assert.equal(d.querySelector('.sma-shell').lang,'id');
  assert.equal(d.querySelector('h1').textContent,'Kehadiran rapat');
  assert.equal(d.querySelector('tbody td').textContent,'Parsial');
  assert.equal(new w.FormData(form).get('lang'),'id');
  w.close();
})().catch(err=>{ console.error(err); process.exitCode=1; w.close(); });
"""
    subprocess.run([node, "-e", script], cwd=root, input=html, text=True, check=True, timeout=15)
