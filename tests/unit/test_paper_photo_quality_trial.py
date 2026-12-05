from io import BytesIO

from PIL import Image, ImageDraw
import pytest

from app.services.paper_photo_quality_trial import compare


def synthetic(*, rotate=False):
    # Text and color are invented; no real answer sheet is loaded.
    img = Image.effect_noise((2500, 1500), 14).convert("RGB")
    ImageDraw.Draw(img).rectangle((200, 200, 1400, 550), fill="#004fcc")
    meta = Image.Exif()
    if rotate:
        meta[274] = 6
    b = BytesIO()
    img.save(b, "JPEG", quality=96, exif=meta)
    return b.getvalue()


def test_immutable_source_and_color_orientation_preserved():
    raw = synthetic(rotate=True)
    result = compare(raw)
    assert result.original_dimensions == (1500, 2500)
    assert result.jpeg_dimensions == (1440, 2400)
    assert len(result.jpeg_preview) <= result.original_bytes * .85
    with Image.open(BytesIO(raw)) as source, Image.open(BytesIO(result.jpeg_preview)) as preview:
        assert source.getexif()[274] == 6
        assert 274 not in preview.getexif()
        assert preview.mode == "RGB"
        r, g, b = preview.getpixel((1050, 400))
        assert b > g > r


@pytest.mark.parametrize(("baseline", "candidate", "agree"), [
    ("V = IR", "V=IR", True), ("V=IR", "v=IR", False),
    ("x²+1", "x2+1", False), ("2 − 1", "2 + 1", False),
    ("2H₂O", "", None), ("", "", None),
])
def test_ocr_readback_preserves_critical_marks(baseline, candidate, agree):
    texts = iter((baseline, candidate))
    assert compare(synthetic(), read_text=lambda _: next(texts)).ocr_agrees is agree


def test_small_optimized_photo_does_not_require_extra_copy():
    b = BytesIO()
    Image.new("RGB", (160, 200), "white").save(b, "JPEG", quality=75, optimize=True)
    result = compare(b.getvalue())
    assert result.jpeg_preview is None and result.ocr_agrees is None


def test_refuse_invalid_input_and_never_guess_on_reader_failure():
    with pytest.raises(ValueError):
        compare(b"not a photo")
    def unavailable(image):
        raise RuntimeError("OCR unavailable")
    assert compare(synthetic(), read_text=unavailable).ocr_agrees is None
