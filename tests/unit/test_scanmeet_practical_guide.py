"""Render the actual guide at its integration URL with synthetic view roles."""
from pathlib import Path
import re

from flask import g
from PIL import Image
import pytest

from app.utils import auth
from tests.unit.test_scanmeet_room_routes import browser


ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "app/static/img/scanmeet-guide"
VIEWER = {"lobby", "waiting", "device-check", "phone-controls", "phone-settings"}
HOST = {"desktop-schedule", "desktop-share", "desktop-stop"}


@pytest.fixture
def guide_client(browser, monkeypatch):
    app, client, _, sign_in = browser
    app.jinja_loader.loaders[0].mapping["base.html"] = (
        "{% block head_extra %}{% endblock %}{% block content %}{% endblock %}")
    app.jinja_env.globals["asset_v"] = lambda path: "/static/" + path

    def apply(_session, token):
        g.user_id, g.user_role, g.user_status = "synthetic-guide-user", token, "active"

    monkeypatch.setattr(auth, "_apply_session", apply)
    return client, sign_in


@pytest.mark.parametrize("role,expected", [
    ("murid", VIEWER), ("super_admin", VIEWER), ("guru", VIEWER | HOST),
    ("admin_sekolah", VIEWER | HOST), ("principal", VIEWER | HOST), ("vice_principal", VIEWER | HOST),
])
def test_practical_guide_role_and_local_screenshots(guide_client, role, expected):
    client, sign_in = guide_client
    sign_in(role)
    reply = client.get("/scanmeet/panduan")
    assert reply.status_code == 200
    page = reply.get_data(as_text=True)
    assert 'href="/scanmeet"' in page
    assert 'id="izin-perangkat"' in page and 'href="#izin-perangkat"' in page
    assert ('id="smg-schedule"' in page) == (expected == VIEWER | HOST)
    assert ('id="smg-share"' in page) == (expected == VIEWER | HOST)
    assert 'href="/static/css/scanmeet-guide.css"' in page
    images = re.findall(r'<img src="/static/img/scanmeet-guide/([a-z-]+)\.webp" width="(\d+)" height="(\d+)"', page)
    assert {name for name, _, _ in images} == expected
    assert '<script' not in page
    for name, width, height in images:
        path = IMAGES / f"{name}.webp"
        assert path.stat().st_size < 80_000
        with Image.open(path) as picture:
            assert picture.format == "WEBP" and picture.size == (int(width), int(height))


def test_screenshot_fixtures_are_disclosed_and_permissions_links_are_safe(guide_client):
    client, sign_in = guide_client
    sign_in("guru")
    page = client.get("/scanmeet/panduan").get_data(as_text=True)
    assert "Chromium 158" in page and "simulated media transport" in page
    assert "not a physical phone" in page
    assert not re.search(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", page)
    for link in re.findall(r'<a[^>]+href="https://[^"]+"[^>]*>', page):
        assert 'target="_blank"' in link and 'rel="noopener noreferrer"' in link


def test_guide_is_not_public_or_available_to_unrecognized_roles(guide_client):
    client, sign_in = guide_client
    assert client.get("/scanmeet/panduan").status_code in (302, 401)
    sign_in("unrecognized")
    assert client.get("/scanmeet/panduan").status_code == 403
