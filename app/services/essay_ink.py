"""Validated offline handwriting inserts for rich-text essay answers.

The canonical essay owns the placement marker; the map only supplies its
static raster. This service never reads or renders HTML supplied by the pupil.
"""
from base64 import b64decode, b64encode
from binascii import Error as Base64Error, crc32
from collections.abc import Mapping
from io import BytesIO
import json
import re
from struct import unpack_from

from PIL import Image, UnidentifiedImageError

KEY = "ink_inserts"
PREFIX = "data:image/png;base64,"
MAX_PER_ESSAY = 6
MAX_PER_ATTEMPT = 12
MAX_IMAGE_CHARS = 48_000
MAX_WIDTH, MAX_HEIGHT = 864, 288
_MARKER = re.compile(r"\[\[SGINK_([0-9a-f]{32})\]\]")
_PNG = b"\x89PNG\r\n\x1a\n"
# Browser-generated canvas PNGs only. None of these optional chunks carries
# compressed metadata or executable/author-controlled text.
_ANCILLARY = {b"sRGB": 1, b"pHYs": 9, b"gAMA": 4, b"cHRM": 32, b"sBIT": 4}


def _static_png(data):
    if not data.startswith(_PNG):
        return False
    offset, first, idat = len(_PNG), True, False
    while offset + 12 <= len(data):
        length, chunk = unpack_from(">I4s", data, offset)
        end = offset + length + 12
        if end > len(data) or crc32(data[offset + 4:end - 4]) != unpack_from(">I", data, end - 4)[0]:
            return False
        if first:
            if chunk != b"IHDR" or length != 13:
                return False
            width, height, depth, kind = unpack_from(">IIBB", data, offset + 8)
            if not (0 < width <= MAX_WIDTH and 0 < height <= MAX_HEIGHT
                    and depth == 8 and kind in (2, 6)):
                return False
            first = False
        elif chunk == b"IDAT":
            idat = True
        elif chunk == b"IEND":
            return idat and length == 0 and end == len(data)
        elif chunk == b"sBIT":
            if length not in (3, 4):
                return False
        elif chunk not in _ANCILLARY or length != _ANCILLARY[chunk]:
            return False
        offset = end
    return False


def _safe_source(source):
    if (not isinstance(source, str) or len(source) > MAX_IMAGE_CHARS
            or not source.startswith(PREFIX)):
        return None
    try:
        data = b64decode(source[len(PREFIX):], validate=True)
        if not _static_png(data):
            return None
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.load()
        return PREFIX + b64encode(data).decode("ascii")
    except (Base64Error, OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def _registered_sources(answer, text, limit):
    supplied = answer.get(KEY) if isinstance(answer, Mapping) else None
    if not isinstance(supplied, Mapping) or not isinstance(text, str) or limit <= 0:
        return {}
    seen, valid = set(), {}
    for match in _MARKER.finditer(text):
        identifier = match.group(1)
        if identifier in seen or identifier not in supplied:
            continue
        if len(seen) >= MAX_PER_ESSAY:
            break
        seen.add(identifier)
        source = _safe_source(supplied[identifier])
        if source:
            valid[identifier] = source
            if len(valid) >= min(MAX_PER_ESSAY, limit):
                break
    return valid


def sanitize_essay_ink_answers(answers, question_types, *, enabled=True):
    """Remove invalid/orphaned assets, never changing the pupil's text or pages."""
    from app.services.question_types import is_essay

    if not isinstance(answers, dict):
        return answers
    if isinstance(question_types, str):
        try:
            question_types = json.loads(question_types)
        except (ValueError, TypeError):
            question_types = {}
    types = question_types if isinstance(question_types, Mapping) else {}
    remaining = MAX_PER_ATTEMPT
    for question, answer in answers.items():
        if not isinstance(answer, dict) or KEY not in answer:
            continue
        if not enabled:
            answer.pop(KEY, None)
            if isinstance(answer.get("text"), str):
                answer["text"] = _MARKER.sub("", answer["text"])
            for paragraph in answer.get("paragraphs", ()) if isinstance(answer.get("paragraphs"), list) else ():
                if isinstance(paragraph, dict):
                    for field in ("text", "html"):
                        if isinstance(paragraph.get(field), str):
                            paragraph[field] = _MARKER.sub("", paragraph[field])
            continue
        valid = (_registered_sources(answer, answer.get("text"), remaining)
                 if is_essay(types.get(str(question), types.get(question))) else {})
        if valid:
            answer[KEY] = valid
            remaining -= len(valid)
        else:
            answer.pop(KEY, None)
    return answers


def essay_ink_parts(answer, text):
    """Return text and validated image fragments; keep line breaks exactly."""
    if not isinstance(text, str) or not text:
        return []
    sources = _registered_sources(answer, text, MAX_PER_ESSAY)
    if not sources:
        return [{"text": text}]
    out, start = [], 0
    for match in _MARKER.finditer(text):
        source = sources.pop(match.group(1), None)
        if not source:
            continue
        if match.start() > start:
            out.append({"text": text[start:match.start()]})
        out.append({"src": source})
        start = match.end()
    if start < len(text):
        out.append({"text": text[start:]})
    return out


def essay_ink_plain_text(answer, text):
    """Use a human-readable placeholder when the destination cannot show ink."""
    return "".join(part.get("text", "[Tulisan tangan]") for part in essay_ink_parts(answer, text))
