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


def test_detail_pair_is_scoped_same_size_and_bound_to_exact_input():
    from dataclasses import replace
    from app.services.paper_photo_quality_trial import compare_detail

    raw = synthetic(rotate=True)
    result = compare(raw)
    pair = compare_detail(raw, result, (950, 260, 1170, 490))
    for value in (pair.original_png, pair.jpeg_png):
        with Image.open(BytesIO(value)) as photo:
            assert photo.size == (220, 230)
            assert not photo.getexif()
            red, green, blue = photo.getpixel((100, 100))
            assert blue > green > red
    with pytest.raises(ValueError, match="Original"):
        compare_detail(raw, replace(result, original_sha256="0" * 64), (950, 260, 1170, 490))
    for wrong in ((0, 0, 641, 20), (-1, 30, 9, 90), (0, 2, 0, 6), (1000, 20, 1600, 90)):
        with pytest.raises(ValueError, match="inside"):
            compare_detail(raw, result, wrong)
