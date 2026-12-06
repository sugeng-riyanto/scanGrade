"""Bounded larger original pages, using decimal bytes and no resampling."""
from io import BytesIO
from random import Random

from PIL import Image
import pytest
from werkzeug.datastructures import FileStorage, MultiDict
from werkzeug.test import stream_encode_multipart

from app.config import Config
from app.services import paper_answer_images as paper_answers


def test_six_originals_fit_the_app_multipart_budget_with_headroom():
    assert paper_answers.MAX_MB == 8
    assert paper_answers.MAX_BYTES == 8_000_000
    assert paper_answers.MAX_IMAGES * paper_answers.MAX_BYTES + 2_000_000 <= Config.MAX_CONTENT_LENGTH
    payload = bytes(paper_answers.MAX_BYTES)
    form = MultiDict([("submission_id", "synthetic"), ("class_id", "scope-test")])
    for i in range(paper_answers.MAX_IMAGES):
        form.add("photos", FileStorage(BytesIO(payload), filename=f"page-{i}.jpg",
                                       content_type="image/jpeg"))
    # Use in-memory multipart framing; this test never uploads to object storage.
    _, size, _ = stream_encode_multipart(form, use_tempfile=False)
    assert paper_answers.MAX_IMAGES * paper_answers.MAX_BYTES < size < Config.MAX_CONTENT_LENGTH


def test_pillow_validates_and_preserves_a_genuine_image_above_former_cap():
    # Seeded incompressible pixels produce a genuine ~5.4 MB PNG at classroom scale.
    width, height = 1800, 1000
    image = Image.frombytes("RGB", (width, height), Random(20261205).randbytes(width * height * 3))
    encoded = BytesIO()
    image.save(encoded, format="PNG")
    source = encoded.getvalue()
    assert 4 * 1024 * 1024 < len(source) <= paper_answers.MAX_BYTES
    original, suffix, content_type, doc = paper_answers._read(BytesIO(source))
    assert original == source and doc.size == (width, height)
    assert (suffix, content_type) == ("png", "image/png")


def test_new_cap_still_rejects_oversized_files():
    with pytest.raises(ValueError, match="8 MB"):
        paper_answers._read(BytesIO(bytes(paper_answers.MAX_BYTES + 1)))
