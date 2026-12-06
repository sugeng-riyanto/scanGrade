"""Event-scoped four-digit supplemental codes; not an authentication factor."""
import hashlib
import hmac
import re
from uuid import UUID

TERMS_VERSION = "meeting-v1"
TERMS_LANGUAGES = frozenset({"id", "en"})
DIGITS = re.compile(r"[0-9]{4}", re.ASCII)
JOIN_PATH = re.compile(r"/scanmeet/events/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII)


def invitation_key(value: str) -> bytes | None:
    """The feature fails closed unless there is a separate high-entropy server key."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return None
    return bytes.fromhex(value)


def _digest(key: bytes, purpose: str, room_id: str, value: str = "") -> bytes:
    canonical = str(UUID(str(room_id)))
    return hmac.digest(key, f"scanmeet-event-v1:{purpose}:{canonical}:{value}".encode("ascii"), hashlib.sha256)


def issue_passcode(key: bytes, room_id: str) -> str:
    return f"{int.from_bytes(_digest(key, 'display', room_id)[:8], 'big') % 10_000:04d}"


def verify_digest(key: bytes, room_id: str, passcode: str) -> str:
    if not DIGITS.fullmatch(passcode):
        raise ValueError("four ASCII digits required")
    return _digest(key, "admission", room_id, passcode).hex()


def resume_path(value: str) -> str | None:
    """Only a specific same-site event; never a user-controlled redirect."""
    return value if JOIN_PATH.fullmatch(value) else None
