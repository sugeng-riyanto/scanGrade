"""Sanitize small clipboard pictures without fetching or storing remote URLs."""
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from io import BytesIO
import re
from struct import unpack_from

from PIL import Image, UnidentifiedImageError

MAX_IMAGES = 3
MAX_BYTES = 76_000
MAX_PIXELS = 250_000
MAX_SIDE = 640
_PREFIX = re.compile(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})")
_FORMAT = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}
_PNG_SAFE = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND", b"sRGB", b"gAMA", b"pHYs", b"cHRM"}


def _skip_png_metadata(data):
    # Reject expandable ancillary chunks before Pillow's PNG parser sees them.
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("invalid_board")
    offset = 8
    while offset + 12 <= len(data):
        size, kind = unpack_from(">I4s", data, offset)
        offset += size + 12
        if kind not in _PNG_SAFE or offset > len(data):
            raise ValueError("invalid_board")
        if kind == b"IEND" and size == 0 and offset == len(data):
            return
    raise ValueError("invalid_board")


def _payload(value):
    if not isinstance(value, str) or len(value) > 4 * ((MAX_BYTES + 2) // 3) + 32:
        raise ValueError("invalid_board")
    match = _PREFIX.fullmatch(value)
    if not match:
        raise ValueError("invalid_board")
    try:
        data = b64decode(match[2], validate=True)
    except Base64Error as exc:
        raise ValueError("invalid_board") from exc
    if not data or len(data) > MAX_BYTES:
        raise ValueError("invalid_board")
    return match[1], data


def normalize_bitmap(value):
    mime, data = _payload(value)
    if mime == "png":
        _skip_png_metadata(data)
    fmt = _FORMAT[mime]
    try:
        with Image.open(BytesIO(data), formats=(fmt,)) as source:
            w, h = source.size
            if not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE and w*h <= MAX_PIXELS):
                raise ValueError("invalid_board")
            if source.format != fmt or getattr(source, "n_frames", 1) != 1:
                raise ValueError("invalid_board")
            source.verify()
        with Image.open(BytesIO(data), formats=(fmt,)) as source:
            source.load()
            if mime == "png" and source.mode == "P" and "transparency" not in source.info:
                # Preserve canonical pixels and palette across later board updates.
                indexed = Image.frombytes("P", source.size, source.tobytes())
                indexed.putpalette(source.getpalette())
            else:
                rgba = source.convert("RGBA")
                flat = Image.new("RGB", source.size, "white")
                flat.paste(rgba, mask=rgba.getchannel("A"))
                indexed = flat.quantize(colors=96, dither=Image.Dither.NONE)
            dest = BytesIO()
            indexed.save(dest, format="PNG", optimize=True)
            normalized = dest.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid_board") from exc
    if len(normalized) > MAX_BYTES:
        raise ValueError("invalid_board")
    return "data:image/png;base64," + b64encode(normalized).decode("ascii")


def pdf_bitmap(value):
    from reportlab.lib.utils import ImageReader

    _, data = _payload(value)  # render_pdf has already validated and sanitized the stroke.
    return ImageReader(BytesIO(data))
