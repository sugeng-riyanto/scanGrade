"""Bounds for optional editable graph layers in an existing student's answer.

Named graph metadata never controls scoring or overwrites the legacy teacher-
visible composite. The client raster displayed to teachers remains in canvas.
"""

from base64 import b64decode
from binascii import Error as Base64Error
from io import BytesIO
import math
import re
import struct

from PIL import Image, UnidentifiedImageError

MAX_PER_PAGE = 3
MAX_PER_ATTEMPT = 8
MAX_IMAGE_CHARS = 120_000
MAX_INK_CHARS = 1_800_000
GRAPH_KEYS = ("graph_objects", "graph_ink")
_GRAPH_ID = re.compile(r"[a-zA-Z0-9-]{1,64}")
_GRAPH_SRC = re.compile(r"data:image/jpeg;base64,[A-Za-z0-9+/]+={0,2}")
_INK_PREFIX = "data:image/png;base64,"


def _valid_graph(graph, seen):
    if not isinstance(graph, dict):
        return False
    identifier, source = graph.get("id"), graph.get("src")
    if (not isinstance(identifier, str) or not _GRAPH_ID.fullmatch(identifier) or identifier in seen
            or not isinstance(source, str) or len(source) > MAX_IMAGE_CHARS or not _GRAPH_SRC.fullmatch(source)):
        return False
    bounds = [graph.get(k) for k in ("x", "y", "w", "h")]
    if any(type(v) not in (int, float) or not 0 <= v <= 1 or not math.isfinite(v) for v in bounds):
        return False
    x, y, w, h = bounds
    if min(w, h) < .04 or x + w > 1.0001 or y + h > 1.0001:
        return False
    try:
        data = b64decode(source.split(",", 1)[1], validate=True)
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            return image.format == "JPEG" and 1 < image.width <= 800 and 1 < image.height <= 560
    except (ValueError, Base64Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return False


def _valid_ink(ink):
    if ink is None:
        return True
    if not isinstance(ink, str) or len(ink) > MAX_INK_CHARS or not ink.startswith(_INK_PREFIX):
        return False
    try:
        header = b64decode(ink[len(_INK_PREFIX):len(_INK_PREFIX) + 44], validate=True)
        if not (header.startswith(b'\x89PNG\r\n\x1a\n') and header[12:16] == b'IHDR'):
            return False
        width, height = struct.unpack('>II', header[16:24])
        return width > 0 and height > 0 and width * height <= 8_000_000
    except (Base64Error, ValueError, struct.error):
        return False


def sanitize_graph_answers(answers, question_types, *, enabled=True):
    """Strip invalid/new metadata without dropping handwriting or the answer.

    Operates after the light-save preserve/merge so the eight-object cap includes
    unchanged pages as well. The containing answer row is already exam/pupil
    scoped by the existing caller.
    """
    from app.services.question_types import is_essay

    if not isinstance(answers, dict):
        return answers
    if isinstance(question_types, str):
        import json
        try:
            question_types = json.loads(question_types)
        except (ValueError, TypeError):
            question_types = {}
    types = question_types if isinstance(question_types, dict) else {}
    total = 0
    seen = set()
    for question, answer in answers.items():
        pages = answer.get("pages") if isinstance(answer, dict) else None
        if not isinstance(pages, dict):
            continue
        for page, obj in pages.items():
            if not isinstance(obj, dict) or not any(key in obj for key in GRAPH_KEYS):
                continue
            if not enabled:
                for key in GRAPH_KEYS:
                    obj.pop(key, None)
                continue
            graphs, ink = obj.get("graph_objects"), obj.get("graph_ink")
            index = str(page)
            valid_ink = _valid_ink(ink)
            local_seen = set(seen)
            if (not is_essay(types.get(str(question))) or not re.fullmatch(r"[0-9]{1,3}", index)
                    or not isinstance(graphs, list) or len(graphs) > MAX_PER_PAGE
                    or total + len(graphs) > MAX_PER_ATTEMPT or not valid_ink
                    or any(not _append_valid(graph, local_seen) for graph in graphs)):
                for key in GRAPH_KEYS:
                    obj.pop(key, None)
                continue
            obj["graph_objects"] = [{key: graph[key] for key in ("id", "src", "x", "y", "w", "h")} for graph in graphs]
            obj["graph_ink"] = ink
            total += len(graphs)
            seen = local_seen
    return answers


def _append_valid(graph, seen):
    if not _valid_graph(graph, seen):
        return False
    seen.add(graph["id"])
    return True


def preserve_page_graphs(incoming, stored):
    """A lightweight write can omit layers; explicit []/null are authoritative."""
    if not isinstance(incoming, dict) or not isinstance(stored, dict):
        return
    for name in GRAPH_KEYS:
        if name not in incoming and name in stored:
            incoming[name] = stored[name]
