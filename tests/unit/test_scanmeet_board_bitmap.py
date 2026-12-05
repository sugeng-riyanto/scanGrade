from base64 import b64decode, b64encode
from io import BytesIO

from PIL import Image, PngImagePlugin
import pytest

from app.services.scanmeet_board import render_pdf, validate_strokes
from app.services.scanmeet_board_bitmap import normalize_bitmap
from tests.unit.test_scanmeet_room_routes import (
    CSRF, HOST, PUPIL, ROOM_ACTIVITY, VISITOR, browser, enable_collaboration,
)


def image_uri(fmt="PNG", size=(80, 40), **options):
    buffer = BytesIO()
    Image.new("RGB", size, "#1766be").save(buffer, format=fmt, **options)
    return f"data:image/{fmt.lower()};base64," + b64encode(buffer.getvalue()).decode("ascii")


def shape(uri):
    return {"tool": "bitmap", "bitmap": uri, "points": [[25, 60], [105, 100]]}


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_real_bitmaps_are_reencoded_idempotently_and_included_in_pdf(fmt):
    stroke = validate_strokes([shape(image_uri(fmt))])[0]
    assert stroke["bitmap"].startswith("data:image/png;base64,")
    assert validate_strokes([stroke]) == [stroke]
    with Image.open(BytesIO(b64decode(stroke["bitmap"].split(",")[1]))) as saved:
        assert saved.size == (80, 40)
        assert not saved.info
        assert saved.convert("RGB").getpixel((20, 20))[2] > 120
    pdf = render_pdf("Synthetic", [stroke]).read()
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" in pdf


@pytest.mark.parametrize("unsafe", [
    "https://example.invalid/example.png", "data:image/svg+xml;base64,PHN2Zz4=",
    "data:image/png;base64,PHN2Zz4=", "data:image/png;base64,abc?",
    "data:image/png;base64," + ("A" * 110000),
])
def test_no_remote_markup_or_unbounded_input(unsafe):
    with pytest.raises(ValueError):
        normalize_bitmap(unsafe)


def test_mime_geometry_dimensions_and_total_limit():
    with pytest.raises(ValueError):
        normalize_bitmap(image_uri("JPEG").replace("image/jpeg", "image/png"))
    with pytest.raises(ValueError):
        normalize_bitmap(image_uri(size=(601, 430)))
    with pytest.raises(ValueError):
        normalize_bitmap(image_uri(size=(641, 10)))
    uri = image_uri()
    with pytest.raises(ValueError):
        validate_strokes([{**shape(uri), "points": [[42, 30],[10, 1]]}])
    with pytest.raises(ValueError):
        validate_strokes([shape(uri)] * 4)


def test_png_compressed_ancillary_metadata_is_rejected():
    meta = PngImagePlugin.PngInfo()
    meta.add_text("synthetic", "nonpixel " * 5000, zip=True)
    with pytest.raises(ValueError):
        normalize_bitmap(image_uri(pnginfo=meta))


def test_existing_room_access_revision_publish_and_rollback_switch(browser):
    app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    app.config["SCANMEET_BOARD_ENABLED"] = True
    app.config["SCANMEET_BOARD_BITMAP_ENABLED"] = False
    route = ROOM_ACTIVITY + "/whiteboard"
    snapshot = [shape(image_uri("JPEG"))]
    sign_in(HOST)
    assert client.post(route, json={"revision": 0, "strokes": snapshot}, headers=CSRF).status_code == 400
    app.config["SCANMEET_BOARD_BITMAP_ENABLED"] = True
    sign_in(VISITOR)
    assert client.post(route, json={"revision": 0, "strokes": snapshot}, headers=CSRF).status_code == 404
    sign_in(PUPIL)
    assert client.post(route, json={"revision": 0, "strokes": snapshot}, headers=CSRF).status_code == 403
    sign_in(HOST)
    response = client.post(route, json={"revision": 0, "strokes": snapshot}, headers=CSRF)
    assert response.status_code == 200
    strokes = response.json["strokes"]
    assert strokes[0]["bitmap"].startswith("data:image/png;base64,")
    assert client.post(route, json={"revision": 5, "strokes": strokes}, headers=CSRF).status_code == 409
    sign_in(PUPIL)
    assert client.get(route).json["strokes"] == strokes
    sign_in(HOST)
    assert client.post(route + "/publish", json={"revision": 1}, headers=CSRF).status_code == 200
    app.config["SCANMEET_BOARD_BITMAP_ENABLED"] = False
    mark = {"tool": "line", "color": "#1766be", "width": 4, "points": [[0, 0], [50, 52]]}
    assert client.post(route, json={"revision": 1, "strokes": strokes * 2}, headers=CSRF).status_code == 400
    assert client.post(route, json={"revision": 1, "strokes": strokes + [mark]}, headers=CSRF).status_code == 200
    assert client.post(route, json={"revision": 2, "strokes": [mark]}, headers=CSRF).status_code == 200
    sign_in(PUPIL)
    db.rows["scanmeet_class_rooms"][0]["status"] = "ended"
    result = client.get(route + "/result")
    assert result.status_code == 200 and b"data:image/png;base64," in result.data
    assert b"data-board-paste" not in result.data
    pdf = client.get(route + "/result.pdf")
    assert pdf.status_code == 200 and b"/Subtype /Image" in pdf.data
