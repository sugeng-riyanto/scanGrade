"""Validate a direct Google Drive file link without contacting Google."""
import re
from urllib.parse import urlsplit

_PATH = re.compile(r"/file/d/([A-Za-z0-9_-]{10,128})/(?:view|preview)")
_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def drive_video_url(value):
    if not isinstance(value, str) or len(value) > 512 or any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
        raise ValueError("Invalid link")
    path = urlsplit(value)
    match = _PATH.fullmatch(path.path)
    if path.scheme != "https" or path.netloc != "drive.google.com" or path.fragment or not match:
        raise ValueError("Use a Google Drive file link")
    query = {}
    for part in path.query.split("&") if path.query else ():
        key, separator, val = part.partition("=")
        if not separator or key not in {"usp", "resourcekey"} or key in query or not _RESOURCE.fullmatch(val):
            raise ValueError("Invalid Drive link options")
        query[key] = val
    canonical = f"https://drive.google.com/file/d/{match[1]}/view"
    return canonical + ("?resourcekey=" + query["resourcekey"] if "resourcekey" in query else "")


def can_edit(role, actor_id, record):
    return role == "host" or (
        role == "cohost" and (record is None or
                              (record["created_by"] == actor_id and record["visibility"] == "private"))
    )
