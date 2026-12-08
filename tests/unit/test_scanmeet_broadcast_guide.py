from flask import g
import pytest

from app.routes import scanmeet
from app.utils import auth


GUIDE = "/scanmeet/panduan/siaran"
AUDIENCES = [
    ("super_admin", "admin"), ("admin_sekolah", "admin"), ("principal", "admin"),
    ("vice_principal", "admin"), ("guru", "teacher"), ("murid", "viewer"),
]


def simulate_role(monkeypatch, role, status="active"):
    def apply(_session, _token):
        g.user_id = "synthetic-account"
        g.user_name = "Demo"
        g.user_email = "demo@example.invalid"
        g.user_role = role
        g.user_school_id = None
        g.tz_offset = 7
        g.user_status = status

    monkeypatch.setattr(auth, "_session_for", lambda token: token)
    monkeypatch.setattr(auth, "_apply_session", apply)


def test_all_roles_are_covered():
    assert {role for role, _ in AUDIENCES} == set(auth.ALL_ROLES)


@pytest.mark.parametrize("role,audience", AUDIENCES)
def test_official_guide_and_entry_points_for_each_role(app, monkeypatch, role, audience):
    simulate_role(monkeypatch, role)

    def unexpected_database_call():
        raise AssertionError("reading the official guide must not access school records")

    monkeypatch.setattr(scanmeet, "get_supabase", unexpected_database_call)
    with app.test_client() as client:
        client.set_cookie("access_token", "synthetic-token")
        response = client.get(GUIDE)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert f'data-audience="{audience}"' in html
        assert 'href="#opsi-obs"' in html and 'href="#opsi-studio"' in html
        assert 'href="#rekaman-lokal"' in html
        assert 'data-sm-youtube-settings' not in html
        assert 'name="stream_key"' not in html
        assert 'href="/scanmeet/panduan/siaran"' in html
        offer = client.get("/scanmeet")
        assert offer.status_code == 200
        assert b'href="/scanmeet/panduan"' in offer.data
        guide = client.get("/scanmeet/panduan")
        assert guide.status_code == 200 and b'href="/scanmeet/panduan/siaran"' in guide.data
        is_package_admin = role in {"super_admin", "admin_sekolah"}
        assert (b'href="/scanmeet/packages"' in offer.data) is is_package_admin
        assert client.get("/scanmeet/packages").status_code == (200 if is_package_admin else 403)


def test_official_guide_requires_a_signed_in_active_account(app, monkeypatch):
    with app.test_client() as client:
        anonymous = client.get(GUIDE)
        assert anonymous.status_code == 302 and "/auth/sign-in" in anonymous.location
    simulate_role(monkeypatch, "murid", "pending")
    with app.test_client() as client:
        client.set_cookie("access_token", "synthetic-token")
        pending = client.get(GUIDE)
        assert pending.status_code == 302 and "/auth/activate" in pending.location
