"""Run private ScanMeet media reconciliation on one designated worker host."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from time import monotonic
import json
import os
import signal
import stat
from threading import Event

from postgrest.exceptions import APIError

from app import create_app
from app.services.scanmeet_class_sfu import RoomProvider, confirmed
from app.services import scanmeet_attendance as attendance
from app.services import scanmeet_board as board
from app.services import scanmeet_retention_worker as retention
from app.services.live_policy import setting
from app.services.scanmeet_class_worker import sweep
from app.utils.auth import get_supabase


@contextmanager
def host_lock(path):
    import fcntl  # Linux worker only; other platforms may import the loop tests.
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, mode=0o600)
    try:
        mode = os.fstat(fd)
        if not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
            raise ValueError("Worker lock must be a private regular file owned by the service")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def serve(run_once, interval, stop, on_failure, on_result):
    """Keep a single application in memory and back off on transient failures."""
    failures = 0
    while not stop.is_set():
        try:
            result = run_once()
            failed = bool(result["failed"])
            on_result(result)
        except Exception as exc:
            on_failure(type(exc).__name__)
            failed = True
        if not interval:
            return int(failed)
        failures = min(4, failures + 1) if failed else 0
        delay = max(interval, min(60, interval * 2 ** failures))
        stop.wait(delay)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", default="/run/scanmeet-class-worker/worker.lock")
    parser.add_argument("--interval", type=int, default=0, help="Seconds between passes; 0 checks once.")
    args = parser.parse_args()
    if args.interval != 0 and not 3 <= args.interval <= 60:
        parser.error("--interval must be zero or between 3 and 60 seconds")
    with host_lock(args.lock) as acquired:
        if not acquired:
            # An operator's one-shot probe never contends with a running worker.
            return 73 if args.interval else 0
        stop = Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        app = create_app()
        with app.app_context():
            from app.routes.scanmeet_rooms import class_rooms_enabled

            retention_enabled = retention.enabled(app.config)
            def warning(reason):
                app.logger.warning("Class worker operation: %s", reason)
            try:
                provider = RoomProvider(app.config)
            except ValueError as exc:
                if not retention_enabled:
                    raise
                # Media credential loss must not suspend data expiry for already
                # enrolled, ended rooms. This does not open nor end SFU rooms.
                warning("Media unavailable: " + type(exc).__name__)
                provider = None
            allow_open = provider is not None and class_rooms_enabled() and confirmed(app.config)
            cleanup = setting(app.config, "SCANMEET_ATTENDANCE_RETENTION_ENABLED").lower() in {"true", "yes", "on", "1"}
            sharing = setting(app.config, "SCANMEET_ATTENDANCE_SHARING_ENABLED").lower() in {"true", "yes", "on", "1"}
            cleanup_board = setting(app.config, "SCANMEET_BOARD_RETENTION_ENABLED").lower() in {"true", "yes", "on", "1"}
            public_sharing = setting(app.config, "SCANMEET_ATTENDANCE_PUBLIC_SUMMARY_ENABLED").lower() in {"true", "yes", "on", "1"}
            retention_sweep = retention.Sweep() if retention_enabled else None
            next_retention = next_prune = next_prune_board = next_share_cleanup = next_public_share_cleanup = 0.0
            def run_once():
                nonlocal next_retention, next_prune, next_prune_board, next_share_cleanup, next_public_share_cleanup
                db = get_supabase()
                try:
                    result = (sweep(db, provider, allow_open=allow_open, on_error=warning)
                              if provider is not None else {"seen": 0, "failed": 1})
                except Exception as exc:
                    if retention_sweep is None:
                        raise
                    warning("Media reconciliation: " + type(exc).__name__)
                    result = {"seen": 0, "failed": 1}
                if retention_sweep is not None and monotonic() >= next_retention:
                    try:
                        result["room_retention"] = retention_sweep.run(db)
                        next_retention = monotonic() + (15 if result["room_retention"]["rooms"] else 60)
                    except Exception as exc:
                        warning("Room retention: " + type(exc).__name__)
                        next_retention = monotonic() + 300
                        result["failed"] += 1
                if cleanup and monotonic() >= next_prune:
                    try:
                        cutoff = (datetime.now(timezone.utc) - attendance.REPORT_WINDOW).isoformat()
                        rows = (retention.legacy_media_query(
                            db, table=attendance.TABLE, fields="id", feature_enabled=retention_enabled
                            ).lt("received_at", cutoff)
                                .order("received_at").limit(500).execute().data or [])
                        if rows:
                            db.table(attendance.TABLE).delete(returning="minimal").in_(
                                "id", [row["id"] for row in rows]).execute()
                        next_prune = monotonic() + (60 if len(rows) == 500 else 3600)
                    except Exception as exc:
                        warning("Attendance pruning: " + type(exc).__name__)
                        next_prune = monotonic() + 300
                # A grant outlives neither an expired report nor the managed
                # purge. Continue pruning previously created grants when the
                # share switch is off but attendance retention is still on.
                if (sharing or cleanup or retention_enabled) and monotonic() >= next_share_cleanup:
                    function = "scanmeet_prune_attendance_shares"
                    try:
                        count = db.rpc(function, {"p_limit": 250}).execute().data
                        if type(count) is not int or not 0 <= count <= 250:
                            raise ValueError("Unexpected attendance share purge result")
                        next_share_cleanup = monotonic() + (60 if count == 250 else 3600)
                    except APIError as exc:
                        if not sharing and exc.code == "PGRST202" and function in str(exc.message):
                            next_share_cleanup = monotonic() + 3600  # known pre-migration installation
                        else:
                            warning("Attendance share pruning: " + type(exc).__name__)
                            next_share_cleanup = monotonic() + 300
                            result["failed"] += 1
                    except Exception as exc:
                        warning("Attendance share pruning: " + type(exc).__name__)
                        next_share_cleanup = monotonic() + 300
                        result["failed"] += 1
                if (public_sharing or sharing or cleanup or retention_enabled) and monotonic() >= next_public_share_cleanup:
                    function = "scanmeet_prune_attendance_public_links"
                    try:
                        count = db.rpc(function, {"p_limit": 250}).execute().data
                        if type(count) is not int or not 0 <= count <= 250:
                            raise ValueError("Unexpected attendance share purge result")
                        next_public_share_cleanup = monotonic() + (60 if count == 250 else 3600)
                    except APIError as exc:
                        if not public_sharing and exc.code == "PGRST202" and function in str(exc.message):
                            next_public_share_cleanup = monotonic() + 3600  # known pre-migration installation
                        else:
                            warning("Public attendance link pruning: " + type(exc).__name__)
                            next_public_share_cleanup = monotonic() + 300
                            result["failed"] += 1
                    except Exception as exc:
                        warning("Public attendance link pruning: " + type(exc).__name__)
                        next_public_share_cleanup = monotonic() + 300
                        result["failed"] += 1
                if cleanup_board and monotonic() >= next_prune_board:
                    try:
                        cutoff = (datetime.now(timezone.utc) - attendance.REPORT_WINDOW).isoformat()
                        stale = (retention.legacy_media_query(
                            db, table=board.TABLE, fields="room_id", feature_enabled=retention_enabled
                            ).lt("updated_at", cutoff)
                                 .order("updated_at").limit(100).execute().data or [])
                        if stale:
                            db.table(board.TABLE).delete(returning="minimal").in_(
                                "room_id", [row["room_id"] for row in stale]).lt("updated_at", cutoff).execute()
                        next_prune_board = monotonic() + (60 if len(stale) == 100 else 3600)
                    except Exception as exc:
                        warning("Whiteboard pruning: " + type(exc).__name__)
                        next_prune_board = monotonic() + 300
                return result
            def record(result):
                retained = result.get("room_retention", {})
                if result["seen"] or result["failed"] or retained.get("queued") or retained.get("purged") or not args.interval:
                    print(json.dumps(result), flush=True)
            return serve(run_once, args.interval, stop, warning, record)


if __name__ == "__main__":
    raise SystemExit(main())
