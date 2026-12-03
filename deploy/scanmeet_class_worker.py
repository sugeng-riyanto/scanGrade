"""One bounded private ScanMeet reconciliation pass for the worker host."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
import stat

from app import create_app
from app.services.scanmeet_class_sfu import RoomProvider, confirmed
from app.services.scanmeet_class_worker import sweep
from app.utils.auth import get_supabase


@contextmanager
def host_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, mode=0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Worker lock must be a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", default="/run/scanmeet-class-worker/worker.lock")
    args = parser.parse_args()
    with host_lock(args.lock) as acquired:
        if not acquired:
            return 0
        app = create_app()
        with app.app_context():
            from app.routes.scanmeet_rooms import class_rooms_enabled

            provider = RoomProvider(app.config)
            result = sweep(get_supabase(), provider,
                           allow_open=class_rooms_enabled() and confirmed(app.config),
                           on_error=lambda reason: app.logger.warning("Class media operation: %s", reason))
            print(json.dumps(result))
            return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
