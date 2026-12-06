"""Pure policy for future ScanMeet retention adapters. Never performs a write."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

WARNING_AFTER = timedelta(days=30)
DELETE_AFTER = timedelta(days=31)

# Logical scopes, not table names or a deletion API. No audio/video or credentials.
PURGE_SCOPES = (
    "chat", "shared_files", "whiteboard_drafts", "whiteboard_results",
    "attendance", "generated_exports", "managed_caches", "expiry_notices",
)
HOST_DOWNLOADS = frozenset({"chat", "shared_files", "whiteboard_results", "attendance"})
ATTENDEE_DOWNLOADS = frozenset({"chat", "shared_files", "whiteboard_results"})


class Phase(str, Enum):
    UNMANAGED = "unmanaged"
    OPEN = "open"
    RETAINED = "retained"
    NOTICE_DUE = "notice_due"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Decision:
    phase: Phase
    warn_at: datetime | None = None
    delete_at: datetime | None = None

    @property
    def purge(self) -> tuple[str, ...]:
        return PURGE_SCOPES if self.phase is Phase.EXPIRED else ()

    @property
    def archive_available(self) -> bool:
        return self.phase in {Phase.RETAINED, Phase.NOTICE_DUE}


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Retention timestamps must include an explicit time zone")
    return value.astimezone(timezone.utc)


def plan(*, managed: bool, ended_at: datetime | None, now: datetime) -> Decision:
    """Only explicitly enrolled rooms can expire. Old rooms are never enrolled by inference."""
    if managed is not True:
        return Decision(Phase.UNMANAGED)
    current = _utc(now)
    if ended_at is None:
        return Decision(Phase.OPEN)
    closed = _utc(ended_at)
    if current < closed:
        raise ValueError("A room cannot have ended in the future")
    warn_at, delete_at = closed + WARNING_AFTER, closed + DELETE_AFTER
    if current >= delete_at:
        phase = Phase.EXPIRED
    elif current >= warn_at:
        phase = Phase.NOTICE_DUE
    else:
        phase = Phase.RETAINED
    return Decision(phase, warn_at, delete_at)


def permitted_downloads(
    decision: Decision, *, room_role: str | None, same_school: bool, authorized: bool,
) -> frozenset[str]:
    """Room role and authorization must be read server-side, never sent by a client."""
    if not decision.archive_available or same_school is not True or authorized is not True:
        return frozenset()
    if room_role in {"host", "cohost"}:
        return HOST_DOWNLOADS
    if room_role == "participant":
        return ATTENDEE_DOWNLOADS
    return frozenset()


def should_warn(
    decision: Decision, *, room_role: str | None, same_school: bool,
    authorized: bool, notice_exists: bool, has_downloadable_items: bool,
) -> bool:
    """One notice per eligible recipient; authorization is checked again at export."""
    return (
        decision.phase is Phase.NOTICE_DUE and not notice_exists and has_downloadable_items is True
        and bool(permitted_downloads(decision, room_role=room_role,
                                     same_school=same_school, authorized=authorized))
    )
