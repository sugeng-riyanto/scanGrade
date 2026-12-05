"""Validate a direct Google Drive file or folder link without contacting Google."""
import re
from urllib.parse import urlsplit

_ID = r"([A-Za-z0-9_-]{10,128})"
_FILE_PATH = re.compile(rf"/file/d/{_ID}/(?:view|preview)")
_FOLDER_PATH = re.compile(rf"/drive/(?:u/[0-9]{{1,2}}/)?folders/{_ID}/?")
_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def drive_material_url(value):
    if not isinstance(value, str) or len(value) > 512 or any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
        raise ValueError("Invalid link")
    path = urlsplit(value)
    if path.scheme != "https" or path.netloc != "drive.google.com" or "#" in value:
        raise ValueError("Use a Google Drive link")
    file_match = _FILE_PATH.fullmatch(path.path)
    folder_match = _FOLDER_PATH.fullmatch(path.path)
    if not (file_match or folder_match):
        raise ValueError("Use a Google Drive file or folder link")
    query = {}
    for part in path.query.split("&") if path.query else ():
        key, separator, val = part.partition("=")
        if not separator or key not in {"usp", "resourcekey"} or key in query or not _RESOURCE.fullmatch(val):
            raise ValueError("Invalid Drive link options")
        query[key] = val
    path = f"/file/d/{file_match[1]}/view" if file_match else f"/drive/folders/{folder_match[1]}"
    canonical = "https://drive.google.com" + path
    return canonical + ("?resourcekey=" + query["resourcekey"] if "resourcekey" in query else "")


def material_label(canonical_url):
    """Label the path type, not the unknown media or content."""
    return "folder" if canonical_url.startswith("https://drive.google.com/drive/folders/") else "file"


def can_edit(role, actor_id, record):
    return role == "host" or (
        role == "cohost" and (record is None or
                              (record["created_by"] == actor_id and record["visibility"] == "private"))
    )
