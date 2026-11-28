"""Desktop window departures are charged and rotation is audit evidence."""

from pathlib import Path

from app.services.anti_cheat_service import _as_event

EXAM = Path(__file__).resolve().parents[2] / "app/templates/student/take_exam.html"


def test_desktop_restore_down_use_the_existing_penalty_ladder():
    page = EXAM.read_text(encoding="utf-8")
    assert "window.outerWidth >= screen.availWidth" in page
    assert "window.outerHeight >= screen.availHeight" in page
    assert "requestFullscreen" not in page
    assert "this.maximizeRequired = this.maximizeCapable;" in page
    assert "startAwayGrace('focus_lost', 'window_restore_down')" in page
    assert "startAwayGrace('tab_switch', 'visibilitychange')" in page


def test_rotation_is_an_event_without_a_penalty():
    page = EXAM.read_text(encoding="utf-8")
    rotation = page.split("_noteOrientationShift() {", 1)[1].split("returnToExam()", 1)[0]
    assert "this._ev('orientation_shift');" in rotation
    assert "handleViolation" not in rotation
    assert not _as_event({"violation_type": "orientation_shift"})["charged"]


def test_fullscreen_exit_remains_visible_without_a_penalty():
    event = _as_event({"violation_type": "fullscreen_exit"})
    assert event["label"] == ("Keluar dari layar penuh", "Left fullscreen")
    assert not event["charged"]
