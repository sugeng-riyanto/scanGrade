"""Role and runtime checks for the private presenter preview."""
import shutil
import subprocess

import pytest

from tests.unit.test_scanmeet_room_workspace import ROOT, render_room


@pytest.mark.parametrize("role", ["host", "cohost", "participant"])
def test_presenter_preview_markup(role):
    html = render_room(role)
    mirror = 'id="sm-presenter-preview"'
    assert (mirror in html) == (role in {"host", "cohost"})
    if role != "participant":
        assert html.index(mirror) > html.index('id="sm-shared-material"')
        assert "Status dari perangkat Anda, bukan konfirmasi" in html
        assert "kontrol pribadi bisa ikut terlihat" in html


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules/jsdom").is_dir(),
                    reason="Node.js and jsdom required")
@pytest.mark.parametrize("role", ["host", "cohost", "participant"])
def test_presenter_preview_runtime(role):
    subprocess.run(
        ["node", str(ROOT / "tests/js/scanmeet-presenter-preview.cjs"),
         str(ROOT / "app/static/js/scanmeet-call.js"),
         "audience" if role == "participant" else role],
        input=render_room(role), text=True, timeout=15, check=True, cwd=ROOT,
    )
