"""Isolated A/B helper. No upload, persistence, output approval, or auto scoring."""

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
import unicodedata

from PIL import Image, ImageOps

from app.services.paper_answer_images import _read


@dataclass(frozen=True)
class TrialResult:
    original_dimensions: tuple[int, int]
    jpeg_dimensions: tuple[int, int] | None
    original_bytes: int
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
    empty = TrialResult(upright.size, None, len(original), None, None)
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
    return TrialResult(upright.size, preview.size, len(original), jpeg, match)
