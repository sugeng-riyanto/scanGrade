"""Anonymous ScanMeet attendance capability is separate from the full report."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
import re

import pytest

from app import _register_performance_middleware, _register_request_logging
from app.routes import scanmeet_attendance as route
from tests.unit.test_scanmeet_attendance_shares import (
    ADMIN, BASE, COHOST, CSRF, HOST, OTHER_ADMIN, PUPIL, VALID, browser, grant,
)

PUBLIC = "/scanmeet/attendance/public"


@pytest.fixture
def sharing(browser, monkeypatch):
    app, client, db, sign = browser
    app.config[route.PUBLIC_SHARE_FLAG] = True
    _register_request_logging(app)
    _register_performance_middleware(app)
    db.rows[route.PUBLIC_SHARE_TABLE] = []
    db.minimum_met = True
    db.calls_public = []
    original_rpc = db.rpc

    def rpc(name, params):
        if name not in {"scanmeet_set_attendance_public_link", "scanmeet_get_attendance_public_link"}:
            return original_rpc(name, params)
        def execute():
            now = datetime.now(timezone.utc)
            room = db.rows["scanmeet_class_rooms"][0]
            links = db.rows[route.PUBLIC_SHARE_TABLE]
            db.calls_public.append((name, params))
            if name == "scanmeet_get_attendance_public_link":
                found = next((row["count_floor"] for row in links
                    if row["token_digest"] == params["p_digest"] and row["expires_at"] > now.isoformat()), None)
                return SimpleNamespace(data=found)
            digest = params["p_digest"]
            if room["status"] != "ended":
                return SimpleNamespace(data="denied")
            if digest and not db.minimum_met:
                return SimpleNamespace(data="too_few")
            links.clear()
            if digest:
                links.append(dict(token_digest=digest, room_id=room["id"], count_floor=5,
                                  expires_at=(now + timedelta(days=7)).isoformat()))
            return SimpleNamespace(data="ok")
        return SimpleNamespace(execute=execute)

    monkeypatch.setattr(db, "rpc", rpc)

    def render(template, **context):
        assert template == "scanmeet/attendance_public.html"
        if context.get("minted_link"):
            return str(context["minted_link"])
        return context["copy"]["title"] if context.get("show_summary") else "Under threshold"

    monkeypatch.setattr(route, "render_template", render)
    return app, client, db, sign


def create(client, confirmation="yes"):
    return client.post(BASE + "/public-link", data={CSRF: VALID, "public_confirmation": confirmation})


def read(client, token):
    return client.get(PUBLIC + "/data", headers={"X-ScanMeet-Link": token})


def test_private_by_default_and_public_is_redacted_and_explicit(sharing):
    app, client, db, sign = sharing
    anonymous = app.test_client()
    sign(HOST)
    assert create(client, "no").status_code == 400
    assert client.post(BASE + "/public-link", data={"public_confirmation": "yes"}).status_code == 403
    assert read(anonymous, "Q" * 43).status_code == 404
    assert read(anonymous, "x").status_code == 404
    db.minimum_met = False
    assert create(client).status_code == 409
    assert not db.rows[route.PUBLIC_SHARE_TABLE]
    db.minimum_met = True
    fresh = create(client)
    assert fresh.status_code == 200
    link = urlsplit(fresh.text)
    assert link.path == PUBLIC and not link.netloc
    token = link.fragment
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert token not in str(db.calls_public)
    assert anonymous.get(PUBLIC).text == "Public attendance summary"
    assert anonymous.get(PUBLIC + "?lang=id").text == "Ringkasan kehadiran publik"
    assert anonymous.get(PUBLIC + "?lang=wrong").text == "Public attendance summary"
    allowed = read(anonymous, token)
    assert allowed.json == {"count_min": 5, "count_max": 9}
    assert allowed.cache_control.private and allowed.cache_control.no_store
    assert allowed.headers["Referrer-Policy"] == "no-referrer"
    assert "noindex" in allowed.headers["X-Robots-Tag"]
    assert anonymous.get(BASE + "/export/pdf", headers={"X-ScanMeet-Link": token}).status_code != 200


def test_public_shell_uses_actual_server_locale_without_account_chrome(sharing, monkeypatch):
    from pathlib import Path
    from flask import render_template
    from jinja2 import FileSystemLoader

    app, _, _, _ = sharing
    app.jinja_loader = FileSystemLoader(Path(__file__).resolve().parents[2] / "app" / "templates")
    app.jinja_env.globals["asset_v"] = lambda path: "/static/" + path
    monkeypatch.setattr(route, "render_template", render_template)

    anonymous = app.test_client()
    english = anonymous.get(PUBLIC)
    indonesian = anonymous.get(PUBLIC + "?lang=id")
    for response, locale, heading in (
        (english, "en", "Public attendance summary"),
        (indonesian, "id", "Ringkasan kehadiran publik"),
    ):
        assert response.status_code == 200
        assert f'<html lang="{locale}">' in response.text
        assert heading in response.text
        assert re.search(rf'<a lang="{locale}" data-sm-summary-lang[^>]+aria-current="page"', response.text)
        assert re.search(rf'data-sm-public-download="pdf"[^>]+lang={locale}', response.text)
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.cache_control.no_store
        assert "Synthetic meeting" not in response.text
        assert response.text.count("<script ") == 1
        assert "scanmeet-attendance-links.js" in response.text


def test_manager_controls_revocation_rotation_expiry_and_flag(sharing):
    app, client, db, sign = sharing
    anonymous = app.test_client()
    sign(HOST)
    assert grant(client, ADMIN).status_code == 303
    for who in (ADMIN, OTHER_ADMIN, PUPIL):
        sign(who)
        assert create(client).status_code == 404
    sign(COHOST)
    room = db.rows["scanmeet_class_rooms"][0]
    room["status"] = "active"
    assert create(client).status_code == 404
    room["status"] = "ended"
    old = urlsplit(create(client).text).fragment
    new = urlsplit(create(client).text).fragment
    assert old != new
    assert read(anonymous, old).status_code == 404
    assert read(anonymous, new).status_code == 200
    app.config[route.PUBLIC_SHARE_FLAG] = False
    assert read(anonymous, new).status_code == 404
    assert anonymous.get(PUBLIC).status_code == 404
    app.config[route.PUBLIC_SHARE_FLAG] = True
    sign(HOST)
    assert client.post(BASE + "/public-link/revoke", data={CSRF: VALID}).status_code == 303
    assert read(anonymous, new).status_code == 404
    newer = urlsplit(create(client).text).fragment
    db.rows[route.PUBLIC_SHARE_TABLE][0]["expires_at"] = (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
    assert read(anonymous, newer).status_code == 404

def test_public_downloads_only_include_the_same_bucket(sharing):
    from io import BytesIO
    from zipfile import ZipFile
    from openpyxl import load_workbook
    from pypdf import PdfReader

    app, client, db, sign = sharing
    sign(HOST)
    token = urlsplit(create(client).text).fragment
    anonymous = app.test_client()
    headers = {"X-ScanMeet-Link": token}
    assert anonymous.get(PUBLIC + "/download/pdf").status_code == 404
    assert anonymous.get(PUBLIC + "/download/json", headers=headers).status_code == 404

    xlsx = anonymous.get(PUBLIC + "/download/xlsx", headers=headers)
    assert xlsx.status_code == 200 and xlsx.cache_control.no_store
    assert "scanmeet-public-summary.xlsx" in xlsx.headers["Content-Disposition"]
    book = load_workbook(BytesIO(xlsx.data))
    assert list(book.active.values)[1:3] == [("Minimum in range", "Maximum in range"), (5, 9)]
    with ZipFile(BytesIO(xlsx.data)) as bundle:
        assert not any(name.startswith("docProps/") for name in bundle.namelist())
    assert "Synthetic" not in str(list(book.active.values))

    pdf = anonymous.get(PUBLIC + "/download/pdf", headers=headers)
    assert pdf.status_code == 200 and pdf.cache_control.no_store
    read_pdf = PdfReader(BytesIO(pdf.data))
    text = read_pdf.pages[0].extract_text()
    assert "5–9 participants" in text and "Synthetic" not in text and token not in text
    id_xlsx = anonymous.get(PUBLIC + "/download/xlsx?lang=id", headers=headers)
    assert list(load_workbook(BytesIO(id_xlsx.data)).active.values)[1:3] == [
        ("Kisaran minimum", "Kisaran maksimum"), (5, 9),
    ]
    id_pdf = anonymous.get(PUBLIC + "/download/pdf?lang=id", headers=headers)
    assert "5–9 peserta" in PdfReader(BytesIO(id_pdf.data)).pages[0].extract_text()
    assert client.post(BASE + "/public-link/revoke", data={CSRF: VALID}).status_code == 303
    for kind in ("xlsx", "pdf"):
        assert anonymous.get(PUBLIC + "/download/" + kind, headers=headers).status_code == 404
