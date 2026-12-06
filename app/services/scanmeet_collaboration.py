"""Validation and private, short-lived collaboration for ordinary ScanMeet rooms."""
import io
from pathlib import PurePath
import unicodedata

from PIL import Image, UnidentifiedImageError

MAX_BYTES = 4 * 1024 * 1024
MAX_MESSAGE = 1200
TABLE = "scanmeet_room_activity"
FORMATS = {".pdf": "application/pdf", ".png": "image/png",
           ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def validate_message(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_MESSAGE:
        raise ValueError("invalid_message")
    value = value.strip()
    if any(unicodedata.category(char) == "Cc" and char not in "\r\n\t" for char in value):
        raise ValueError("invalid_message")
    return value


def validate_file(name, data):
    if not name or len(name) > 120 or "/" in name or "\\" in name or any(
        unicodedata.category(char).startswith("C") for char in name
    ):
        raise ValueError("invalid_file")
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError("file_size")
    kind = FORMATS.get(PurePath(name).suffix.lower())
    if kind == "application/pdf":
        # Never preview uploads in the app. File type checks are not malware scanning.
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
            raise ValueError("invalid_file")
    elif kind:
        try:
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as image:
                if Image.MIME.get(image.format) != kind or image.width * image.height > 16_000_000:
                    raise ValueError("invalid_file")
                image.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("invalid_file") from exc
    else:
        raise ValueError("invalid_file")
    return kind
