"""Check the lesson dock on the same Jinja room used by the authenticated route."""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

from jinja2 import DictLoader, Environment, select_autoescape
import pytest


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "app/templates/scanmeet/room.html"


def render_room(role, connected=True, collaboration_on=True):
    # Route state is explicit: rendering does not replace the route/access tests.
    room = TEMPLATE.read_text(encoding="utf-8")
    templates = {
        "base.html": "{% block head_extra %}{% endblock %}{% block content %}{% endblock %}"
                     "{% block scripts %}{% endblock %}",
        "scanmeet/room.html": room,
        "scanmeet/_camera_background.html": "",
        "scanmeet/_room_collaboration.html": "<aside>Collaborate</aside>",
        "scanmeet/_youtube_settings.html": "",
        "scanmeet/_room_whiteboard.html": "",
    }
    env = Environment(loader=DictLoader(templates), autoescape=select_autoescape(["html"]))
    env.globals.update({
        "asset_v": lambda key: "/static/" + key,
        "csrf_token": lambda: "synthetic-csrf",
        "url_for": lambda endpoint, **kwargs: "/" + endpoint,
    })
    return env.get_template("scanmeet/room.html").render(
        room=SimpleNamespace(id="room-test", title="Pelajaran Contoh", status="active",
                             participant_limit=8, room_kind="class"),
        role=role, can_connect=connected, collaboration_on=collaboration_on,
        time_label="08.00 WIB", lobby=None, waiting=[], collaborators=[],
        manage=False, media_available=True, board_on=True, background_on=True,
        attendance_on=role == "host", media_moderation_on=False,
    )


def test_essential_controls_are_single_and_before_material():
    html = render_room("host")
    view = html.index("data-sm-view>")
    dock = html.index("data-sm-lesson-dock")
    material = html.index("data-sm-share-focus")
    assert view < dock < material
    for marker in ("data-sm-join", "data-sm-call-camera", "data-sm-call-mic",
                   "data-sm-leave", "data-sm-share"):
        assert html.count(" " + marker + " ") == 1
        assert dock < html.index(" " + marker + " ") < material
    assert "Hanya mengubah tampilan Anda." in html


def test_participant_does_not_get_share_or_host_end():
    host = render_room("host")
    pupil = render_room("participant")
    assert "Keluar sendiri" in host and "Keluar sendiri" in pupil
    assert 'action="/scanmeet.rooms.end"' in host
    assert host.index("sm-lesson-end") < host.index("Akhiri rapat untuk semua")
    assert 'action="/scanmeet.rooms.end"' not in pupil
    assert " data-sm-share " not in pupil


def test_lobby_does_not_get_dock_or_media_but_can_ask():
    html = render_room("lobby", connected=False)
    assert "data-sm-lesson-dock" not in html
    assert " data-sm-join " not in html
    assert 'action="/scanmeet.rooms.ask"' in html


def test_collaboration_controls_respect_existing_flag():
    enabled = render_room("host")
    disabled = render_room("host", collaboration_on=False)
    assert 'data-sm-toggle="chat"' in enabled and 'data-sm-toggle="files"' in enabled
    assert 'data-sm-toggle="chat"' not in disabled and 'data-sm-toggle="files"' not in disabled


def test_clean_target_has_no_presenter_controls_label_or_exit():
    html = render_room("host")
    target = html.split('<div id="sm-shared-material"', 1)[1].split("</div>", 1)[0]
    assert "data-sm-share-media" in target
    for marker in ("data-sm-lesson-dock", "data-sm-clean-close", "data-sm-share-caption",
                   "data-sm-toggle", "data-sm-call-mic", "data-sm-leave"):
        assert marker not in target
    assert 'aria-controls="sm-shared-material"' in html
    assert 'data-sm-clean-close' in html


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules/jsdom").is_dir(),
                    reason="Node.js and jsdom required")
def test_clean_fullscreen_runtime_keeps_media_and_restores_focus():
    subprocess.run(
        ["node", str(ROOT / "tests/js/scanmeet-clean-share.cjs"),
         str(ROOT / "app/static/js/scanmeet-call.js")],
        input=render_room("host"), text=True, timeout=15, check=True, cwd=ROOT,
    )
