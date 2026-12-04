"""In-memory ScanMeet archive builder for a future authenticated route.

No datastore, filesystem, cache, network or automatic retention side effects.
"""
import csv
import io
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import PurePosixPath
import unicodedata
from typing import Callable, Iterable
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from app.services import scanmeet_retention_policy as policy


CACHE_CONTROL = "private, no-store"
MAX_TOTAL_BYTES = 48 * 1024 * 1024  # Eight 4 MiB room files plus bounded reports.
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_MEMBERS = 64
WIB = timezone(timedelta(hours=7), "WIB")
FORMATS = {
    "chat": ("Chat", frozenset({".csv", ".txt"})),
    "shared_files": ("File-Rapat", frozenset({".pdf", ".png", ".jpg", ".jpeg"})),
    "whiteboard_results": ("Whiteboard", frozenset({".pdf"})),
    "attendance": ("Kehadiran", frozenset({".pdf", ".xlsx"})),
}


@dataclass(frozen=True)
class Entry:
    room_id: str
    school_id: str
    kind: str
    name: str
    authorized: bool
    read_bytes: Callable[[], bytes]


@dataclass(frozen=True)
class Archive:
    filename: str
    data: io.BytesIO


def _slug(text: str, limit: int, fallback: str) -> str:
    tokens = []
    for char in unicodedata.normalize("NFKC", text or ""):
        if char.isalnum():
            tokens.append(char)
        elif tokens and tokens[-1] != "-":
            tokens.append("-")
        if len(tokens) >= limit:
            break
    return "".join(tokens).strip("-") or fallback


def filename(room_title: str, ended_at: datetime) -> str:
    if ended_at.tzinfo is None or ended_at.utcoffset() is None:
        raise ValueError("Room end must have a timezone")
    date = ended_at.astimezone(WIB).strftime("%Y-%m-%d_%H%M-WIB")
    return f"ScanMeet_Arsip_{_slug(room_title, 56, 'Rapat')}_{date}.zip"


def build_archive(
    *, decision: policy.Decision, room_id: str, school_id: str, room_title: str,
    ended_at: datetime, room_role: str | None, same_school: bool, authorized: bool,
    entries: Iterable[Entry],
) -> Archive:
    """Given verified and fully enumerated entries, emit all authorized items or no archive.

    The real archive adapter must enumerate every permitted row, confirm consistency,
    and recheck the deadline immediately before starting its private response.
    """
    allowed = policy.permitted_downloads(decision, room_role=room_role, same_school=same_school,
                                         authorized=authorized)
    if not room_id or not school_id or not allowed:
        raise PermissionError("This archive is not available")
    archive_name = filename(room_title, ended_at)
    stream = io.BytesIO()
    index = io.StringIO(newline="")
    manifest = csv.writer(index)
    manifest.writerow(["Nomor", "Bagian", "Berkas", "Ukuran Byte"])
    total = count = 0
    try:
        with ZipFile(stream, "w", allowZip64=False) as zip_file:
            for item in entries:
                if item.room_id != room_id or item.school_id != school_id:
                    raise PermissionError("A source does not belong to this meeting")
                if item.kind not in allowed or item.authorized is not True:
                    continue
                folder, formats = FORMATS[item.kind]
                if "/" in item.name or "\\" in item.name:
                    raise ValueError("A source has an invalid filename")
                src = PurePosixPath(item.name)
                suffix = src.suffix.lower()
                if suffix not in formats:
                    raise ValueError("A source has an unsupported format")
                if count >= MAX_MEMBERS:
                    raise ValueError("The archive exceeds the permitted item count")
                body = item.read_bytes()
                if type(body) is not bytes or not body or len(body) > MAX_MEMBER_BYTES:
                    raise ValueError("An archive source could not be loaded within limits")
                total += len(body)
                if total > MAX_TOTAL_BYTES:
                    raise ValueError("The archive exceeds the permitted size")
                count += 1
                member = f"{folder}/{count:03d}-{_slug(src.stem, 72, 'Berkas')}{suffix}"
                zip_file.writestr(member, body,
                                  compress_type=ZIP_DEFLATED if suffix in {".txt", ".csv"} else ZIP_STORED,
                                  compresslevel=1)
                manifest.writerow([count, folder, member, len(body)])
            zip_file.writestr("DAFTAR-ISI.csv", index.getvalue().encode("utf-8-sig"),
                              compress_type=ZIP_DEFLATED, compresslevel=1)
        stream.seek(0)
        return Archive(archive_name, stream)
    except BaseException:
        stream.close()
        raise
