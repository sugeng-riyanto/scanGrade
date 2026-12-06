"""Isolated A/B helper. No upload, persistence, output approval, or auto scoring."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import unicodedata

from PIL import Image, ImageOps

from app.services.paper_answer_images import _read


@dataclass(frozen=True)
class TrialResult:
    original_dimensions: tuple[int, int]
    jpeg_dimensions: tuple[int, int] | None
    original_bytes: int
    original_sha256: str
    jpeg_preview: bytes | None
    ocr_agrees: bool | None


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(canvas, rgba).convert("RGB")
    return image.convert("RGB")


def _encode(image: Image.Image) -> bytes:
    buf = BytesIO()
    # Starting point from the printed pilot, never a fixed target byte size.
    # Preserve chroma detail on colored diagrams, annotations and fine strokes.
    image.save(buf, format="JPEG", quality=82, subsampling=0, optimize=True)
    return buf.getvalue()


def _comparison_text(text: str) -> str:
    # Ignore layout whitespace; preserve case, signs, units, digits and
    # superscripts/subscripts. NFC rather than NFKC to preserve notation.
    return "".join(unicodedata.normalize("NFC", text).split())


def compare(raw: bytes, *, read_text: Callable[[Image.Image], str] | None = None) -> TrialResult:
    """Return a candidate for manual comparison; source bytes are never modified.

    An OCR agreement is not an accuracy claim. Even identical drafts may have
    missed a critical mark; only a blinded human review can approve a profile.
    No candidate is returned if savings are under 15% or JPEG encoding fails.
    """
    original, _, _, decoded = _read(BytesIO(raw))
    upright = _to_rgb(ImageOps.exif_transpose(decoded))
    preview = upright.copy()
    preview.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    digest = sha256(original).hexdigest()
    empty = TrialResult(upright.size, None, len(original), digest, None, None)
    try:
        # The fresh canvas deliberately drops EXIF, ICC and other source
        # metadata for the preview; the source stays the evidentiary original.
        plain = Image.new("RGB", preview.size)
        plain.paste(preview)
        jpeg = _encode(plain)
    except OSError:
        return empty
    if len(jpeg) * 100 > len(original) * 85:
        return empty
    match = None
    if read_text is not None:
        try:
            base = _comparison_text(read_text(upright.copy()))
            with Image.open(BytesIO(jpeg)) as saved:
                compact = _comparison_text(read_text(saved.copy()))
            if base and compact:
                match = base == compact
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            # Do not treat an unavailable recognizer as a comparison pass.
            pass
    return TrialResult(upright.size, preview.size, len(original), digest, jpeg, match)


@dataclass(frozen=True)
class DetailPair:
    original_png: bytes
    jpeg_png: bytes


def compare_detail(raw: bytes, result: TrialResult, box: tuple[int, int, int, int]) -> DetailPair:
    """Return lossless, same-size crops for a side-by-side human review.

    Coordinates are from the upright original. This helper accepts only a
    small region so a blinded reviewer can examine a mark without exporting
    a new copy of the full image. It writes no files and changes no originals.
    """
    if result.jpeg_preview is None or result.jpeg_dimensions is None:
        raise ValueError("No JPEG candidate to inspect.")
    if len(box) != 4 or any(type(number) is not int for number in box):
        raise ValueError("Invalid detail coordinates.")
    x, y, right, bottom = box
    width, height = result.original_dimensions
    if not (0 <= x < right <= width and 0 <= y < bottom <= height
            and right-x <= 640 and bottom-y <= 640):
        raise ValueError("Detail must be inside the image and no larger than 640 px.")
    source, _, _, decoded = _read(BytesIO(raw))
    original = _to_rgb(ImageOps.exif_transpose(decoded))
    if sha256(source).hexdigest() != result.original_sha256 or original.size != result.original_dimensions:
        raise ValueError("Original does not match the trial.")
    jwidth, jheight = result.jpeg_dimensions
    with Image.open(BytesIO(result.jpeg_preview)) as candidate:
        if candidate.size != (jwidth, jheight):
            raise ValueError("JPEG dimensions do not match the trial.")
        # Floating source coordinates avoid expanding a narrow symbol by
        # rounding each boundary independently. NEAREST shows actual pixels.
        jbox = (x*jwidth/width, y*jheight/height, right*jwidth/width, bottom*jheight/height)
        jpeg_crop = candidate.resize((right-x, bottom-y), Image.Resampling.NEAREST, box=jbox)
    def png(image):
        plain = Image.new("RGB", image.size)
        plain.paste(image)
        out = BytesIO()
        plain.save(out, "PNG")
        return out.getvalue()
    return DetailPair(png(original.crop(box)), png(jpeg_crop))
