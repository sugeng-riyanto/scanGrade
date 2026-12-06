from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from flask import Flask, g
from jinja2 import ChoiceLoader, DictLoader

from app import _register_csrf_protection
from app.routes import super_admin as route
from app.services import scanmeet_tls_admin as tls
from app.utils import auth

PANEL = "/super-admin/scanmeet-media-operations"
TOKEN = "fixture-token"


@pytest.fixture
def operations(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="no-real-secrets", SCANMEET_TLS_ADMIN_ENABLED=True)
    app.jinja_loader = ChoiceLoader([DictLoader({"super_admin/scanmeet_media_operations.html":
        "{{ state.state }}:{{ state.result or '' }}:{{ notice or '' }}"}), app.jinja_loader])
    app.register_blueprint(route.super_bp)
    _register_csrf_protection(app)

    actor = {"role": "super_admin"}
    monkeypatch.setattr(auth, "_session_for", lambda token: token)

    def apply(_session, _token):
        g.user_id = "synthetic-super-admin"
        g.user_role = actor["role"]
        g.user_status = "active"

    monkeypatch.setattr(auth, "_apply_session", apply)
    calls = []
    result = {"scanmeet_tls_status": {"state": "idle", "operator_ready": True},
              "scanmeet_tls_request": "queued"}

    def rpc(name, args):
        calls.append((name, args))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=result[name]))
    monkeypatch.setattr(route, "get_supabase", lambda: SimpleNamespace(rpc=rpc))
    client = app.test_client()
    client.set_cookie("access_token", "synthetic")
    with client.session_transaction() as session:
        session["_csrf_token"] = TOKEN
    return app, client, actor, calls, result


def submit(client, fields=None, suffix=""):
    if fields is None:
        fields = {"_csrf_token": TOKEN, "confirm": "yes"}
    return client.post(PANEL + "/renew" + suffix, data=fields, headers={"Accept": "application/json"})


def test_only_super_admin_with_csrf_and_fixed_confirmed_request_can_queue(operations):
    app, client, actor, calls, _ = operations
    for role in ("admin_sekolah", "guru", "murid"):
        actor["role"] = role
        assert submit(client).status_code == 403
        assert client.get(PANEL, headers={"Accept": "application/json"}).status_code == 403
    actor["role"] = "super_admin"
    assert submit(client, {"confirm": "yes"}).status_code == 403
    assert submit(client, {"_csrf_token": TOKEN, "confirm": "no"}).status_code == 400
    assert submit(client, {"_csrf_token": TOKEN, "confirm": "yes", "host": "example.test"}).status_code == 400
    assert submit(client, suffix="?cmd=ignored").status_code == 400
    assert all(name != "scanmeet_tls_request" for name, _ in calls)
    resp = submit(client)
    assert resp.status_code == 303 and resp.headers["Location"] == PANEL
    assert calls[-1] == ("scanmeet_tls_request", {"p_actor": "synthetic-super-admin"})
    app.config["SCANMEET_TLS_ADMIN_ENABLED"] = "false"
    calls.clear()
    assert submit(client).status_code == 404
    assert client.get(PANEL).text.startswith("disabled:")
    assert not calls


def test_status_uses_reported_receipt_not_request_and_hides_host_data(operations):
    _, client, _, _, replies = operations
    replies["scanmeet_tls_request"] = "operator_unavailable"
    assert submit(client).status_code == 503
    resp = client.get(PANEL)
    assert resp.text.startswith("idle:")
    assert resp.cache_control.no_store and resp.headers["Referrer-Policy"] == "no-referrer"

    replies["scanmeet_tls_status"] = {"state":"succeeded", "operator_ready":True, "result":"renewed"}
    assert client.get(PANEL).text.startswith("unavailable:")  # incomplete receipt
    stamp = datetime.now(timezone.utc).isoformat()
    replies["scanmeet_tls_status"].update(requested_at=stamp, finished_at=stamp,
        host="not-for-the-view.test", lease_nonce="not-for-the-view")
    response = client.get(PANEL)
    assert response.status_code == 200 and response.text.startswith("succeeded:renewed")
    assert "not-for-the-view" not in response.text
    replies["scanmeet_tls_status"]["result"] = "successful arbitrary output"
    assert client.get(PANEL).text.startswith("unavailable:")
    replies["scanmeet_tls_status"] = {"state":"forbidden"}
    assert client.get(PANEL).status_code == 403


def test_service_does_not_treat_untrusted_response_as_success():
    def connect(data):
        return lambda: SimpleNamespace(rpc=lambda *_: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=data)))
    assert tls.request_renewal(connect({"ok": True}), "fixture") == "unavailable"
    assert tls.status(connect({"state":"succeeded", "operator_ready":True, "result":"maybe"}), "fixture") == {
        "state": "unavailable",
    }
