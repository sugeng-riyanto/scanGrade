"""Room-bound external credentials, independent of all ScanGrade login roles."""
import hmac
import re
from secrets import token_urlsafe
from uuid import UUID

LOCAL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", re.ASCII)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


def normalize_guest_email(value: str) -> str:
    """Accept a single mail address; no mail-header data survives validation."""
    raw = value.strip()
    if "\r" in value or "\n" in value or not raw.isascii() or len(raw) > 254 or raw.count("@") != 1:
        raise ValueError("invalid guest email")
    local, domain = raw.split("@")
    domain = domain.lower()
    labels = domain.split(".")
    if (not LOCAL.fullmatch(local) or local.startswith(".") or local.endswith(".")
            or ".." in local or len(labels) < 2 or not all(LABEL.fullmatch(part) for part in labels)):
        raise ValueError("invalid guest email")
    return f"{local}@{domain}"


def new_guest_token() -> str:
    return token_urlsafe(32)


def guest_digest(key: bytes, *, room_id: str, purpose: str, value: str) -> str:
    """HMACs are type- and room-separated; never log the input secret."""
    if len(key) != 32:
        raise ValueError("dedicated guest key required")
    room = str(UUID(room_id))
    if purpose == "email":
        raw = normalize_guest_email(value).lower()  # Bucket address case variations for anti-abuse.
    elif purpose in {"verification", "session"} and TOKEN.fullmatch(value):
        raw = value
    else:
        raise ValueError("invalid guest credential")
    return hmac.digest(key, f"scanmeet-public-guest-v1:{purpose}:{room}:{raw}".encode("ascii"), "sha256").hex()
