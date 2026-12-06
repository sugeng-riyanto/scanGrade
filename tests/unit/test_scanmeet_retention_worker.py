"""No live services: worker adapter checks against synthetic ordinary rooms."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from postgrest.exceptions import APIError

from app.services import scanmeet_retention_worker as worker

CLOSED = datetime(2026, 11, 4, 8, tzinfo=timezone.utc)
DUE = CLOSED + timedelta(days=30)
EXPIRED = CLOSED + timedelta(days=31)


def uid(index):
    return str(UUID(int=index))


class Query:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self.fields = None
        self.predicates = []
        self.orders = []
        self.count = None
        self.insert = None
        self.not_ = SimpleNamespace(is_=self._not_is)

    def select(self, fields):
        self.fields = fields
        return self

    def eq(self, key, value):
        self.predicates.append(lambda r: r.get(key) == value)
        return self

    def in_(self, key, values):
        self.predicates.append(lambda r: r.get(key) in values)
        return self

    def is_(self, key, value):
        assert value == "null"
        self.predicates.append(lambda r: r.get(key) is None)
        return self

    def _not_is(self, key, value):
        assert value == "null"
        self.predicates.append(lambda r: r.get(key) is not None)
        return self

    def gt(self, key, value):
        self.predicates.append(lambda r: r.get(key) is not None and r[key] > value)
        return self

    def lte(self, key, value):
        self.predicates.append(lambda r: r.get(key) is not None and r[key] <= value)
        return self

    def or_(self, expression):
        match = re.fullmatch(r"ended_at\.gt\.([^,]+),and\(ended_at\.eq\.([^,]+),id\.gt\.([^,)]+)\)", expression)
        assert match and match[1] == match[2]
        self.predicates.append(lambda r: (r.get("ended_at"), r["id"]) > (match[1], match[3]))
        return self

    def order(self, field):
        self.orders.append(field)
        return self

    def limit(self, count):
        self.count = count
        return self

    def upsert(self, payloads, *, on_conflict, ignore_duplicates):
        assert self.table == worker.OUTBOX
        assert on_conflict == "room_id,user_id,deadline_at" and ignore_duplicates is True
        self.insert = payloads
        return self

    def execute(self):
        self.db.calls.append((self.table, self.fields, self.count))
        if self.table == worker.ROOMS and self.fields == "retention_managed" and self.db.probe_error:
            raise self.db.probe_error
        if self.insert is not None:
            changed = []
            for row in self.insert:
                key = tuple(row[k] for k in ("room_id", "user_id", "deadline_at"))
                if key not in self.db.notice:
                    self.db.notice[key] = deepcopy(row)
                    changed.append(row)
            return SimpleNamespace(data=changed)
        selected = []
        for row in self.db.data.get(self.table, ()):
            if self.fields and "!inner" in self.fields:
                room = next((r for r in self.db.data.get(worker.ROOMS, ()) if r["id"] == row["room_id"]), None)
                if not room:
                    continue
                row = dict(row, **{"scanmeet_class_rooms.retention_managed": room["retention_managed"]})
            if all(pred(row) for pred in self.predicates):
                selected.append(row)
        if self.orders:
            selected.sort(key=lambda r: tuple(r.get(k) for k in self.orders))
        return SimpleNamespace(data=selected if self.count is None else selected[:self.count])


class Database:
    def __init__(self, data):
        self.data = deepcopy(data)
        self.notice = {}
        self.probe_error = None
        self.rpc_calls = []
        self.calls = []
        self.purge_result = 0

    def table(self, name):
        return Query(self, name)

    def rpc(self, name, args):
        self.rpc_calls.append((name, args))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.purge_result))


def profile(user, *, school="school-a", role="murid", cls="class-a", status="active"):
    return {"id": uid(user), "status": status, "school_id": school, "class_id": cls, "role": role}


def room(ident=1, *, closed=CLOSED, managed=True, status="ended", host=11):
    return {"id": uid(ident), "school_id": "school-a", "class_id": "class-a", "host_id": uid(host),
            "room_kind": "class", "approved_by": None,
            "started_at": (closed - timedelta(minutes=30)).isoformat(), "ended_at": closed.isoformat(),
            "retention_managed": managed, "retention_purged_at": None, "status": status}


def admitted(user, *, ident=1, invite=False, cohost=False, status="admitted"):
    return {"room_id": uid(ident), "user_id": uid(user), "status": status,
            "invited_at": DUE if invite else None, "cohost_granted_at": DUE if cohost else None}


def fixture(*, contents="chat"):
    return Database({
        worker.ROOMS: [room(), room(2, managed=False), room(3, status="active")],
        worker.LOBBY: [
            admitted(12, invite=True, cohost=True),
            admitted(13), admitted(14), admitted(15), admitted(16, status="waiting"),
            admitted(17), admitted(19, status="denied"),
        ],
        "profiles": [
            profile(11, role="guru"), profile(12, role="guru"), profile(13),
            profile(14, school="school-b"), profile(15, status="suspended"), profile(16),
            profile(17, cls="class-b"), profile(18, role="admin_sekolah"), profile(19),
        ],
        "teacher_assignments": [{"teacher_id": uid(11), "school_id": "school-a", "class_id": "class-a"}],
        worker.ACTIVITY: [] if contents != "chat" else [
            {"id": "msg-1", "room_id": uid(1), "kind": "message", "message": "Never copy content"},
            {"id": "legacy", "room_id": uid(2), "kind": "message"},
        ],
        worker.BOARD: [] if contents != "draft" else [
            {"room_id": uid(1), "result_strokes": None, "strokes": ["private draft"]},
        ],
        worker.ATTENDANCE: [] if contents != "attendance" else [
            {"id": "event", "room_id": uid(1), "event_type": "participant_joined"},
        ],
    })


def notice_users(db):
    return {value["user_id"] for value in db.notice.values()}


def test_flag_is_disabled_by_default_and_parser_matches_worker_convention(monkeypatch):
    monkeypatch.delenv(worker.FLAG, raising=False)
    assert not worker.enabled({})
    assert not worker.enabled({worker.FLAG: "false"})
    assert worker.enabled({worker.FLAG: "YES"})
    monkeypatch.setenv(worker.FLAG, "true")
    assert worker.enabled({})
    assert not worker.enabled({worker.FLAG: False})


def test_notice_boundary_is_inclusive_at_day30_and_exclusive_at_day31():
    before = fixture()
    assert worker.Sweep().run(before, now=DUE - timedelta(microseconds=1))["queued"] == 0
    due = fixture()
    assert worker.Sweep().run(due, now=DUE)["queued"] == 3
    assert notice_users(due) == {uid(11), uid(12), uid(13)}
    assert all(row == {"room_id": uid(1), "user_id": row["user_id"], "deadline_at": EXPIRED.isoformat()}
               for row in due.notice.values())
    assert worker.Sweep().run(due, now=DUE + timedelta(hours=1))["queued"] == 0
    assert worker.Sweep().run(due, now=EXPIRED)["queued"] == 0
    assert worker.Sweep().run(fixture(), now=EXPIRED)["queued"] == 0


def test_bad_start_time_does_not_warn_or_stall_later_rooms():
    db = fixture()
    db.data[worker.ROOMS][0]["started_at"] = (CLOSED + timedelta(minutes=1)).isoformat()
    db.data[worker.ROOMS][1] = room(2)
    result = worker.Sweep().run(db, now=DUE)
    assert result["rooms"] == 2 and result["queued"] == 1
    assert all(row["room_id"] == uid(2) for row in db.notice.values())


def test_purge_rpc_runs_once_and_does_not_wait_for_notices():
    db = fixture()
    db.purge_result = 2
    assert worker.Sweep().run(db, now=EXPIRED) == {"purged": 2, "rooms": 0, "queued": 0}
    assert db.rpc_calls == [("scanmeet_purge_expired_rooms", {"p_limit": 25})]
    db.purge_result = True
    with pytest.raises(ValueError, match="Unexpected room purge"):
        worker.Sweep().run(db, now=EXPIRED)


def test_attendance_only_does_not_notify_attendees_and_drafts_notify_nobody():
    db = fixture(contents="attendance")
    worker.Sweep().run(db, now=DUE)
    assert notice_users(db) == {uid(11), uid(12)}
    assert all(name not in {worker.ACTIVITY, worker.BOARD, worker.ATTENDANCE}
               or fields in {"id", "room_id"} for name, fields, _ in db.calls)
    db = fixture(contents="draft")
    worker.Sweep().run(db, now=DUE)
    assert not db.notice


def test_host_assignment_and_cohost_grant_are_current_not_a_past_label():
    db = fixture(contents="attendance")
    db.data["teacher_assignments"] = []
    db.data[worker.LOBBY][0]["invited_at"] = None
    worker.Sweep().run(db, now=DUE)
    assert not db.notice


def test_cursors_bound_and_resume_a_large_admitted_roster(monkeypatch):
    monkeypatch.setattr(worker, "_MAX_ROOMS", 1)
    monkeypatch.setattr(worker, "_MAX_ATTENDEES", 2)
    db = fixture()
    db.data["profiles"] += [profile(20), profile(21)]
    db.data[worker.LOBBY] = [admitted(x) for x in (12, 13, 20, 21)]
    db.data[worker.ACTIVITY].append({"id": "due-2", "room_id": uid(4), "kind": "message"})
    db.data[worker.ROOMS].append(room(4))
    sweep = worker.Sweep()
    assert sweep.run(db, now=DUE)["queued"] == 2  # Host and still-eligible attendee; uninvited guru is not admitted.
    assert sweep.run(db, now=DUE)["queued"] == 2  # The next admitted page.
    assert sweep.run(db, now=DUE)["queued"] == 1  # Next room with identical ended_at.
    assert all(count is None or count <= 3 for _, _, count in db.calls)
    assert sweep.run(db, now=DUE)["queued"] == 0


def test_legacy_pruning_never_targets_managed_rooms_even_after_flag_is_disabled():
    db = fixture(contents="attendance")
    db.data[worker.ATTENDANCE].append({"id": "old-event", "room_id": uid(2)})
    for flag in True, False:
        selected = worker.legacy_media_query(db, table=worker.ATTENDANCE, fields="id",
                                             feature_enabled=flag).execute().data
        assert [row["id"] for row in selected] == ["old-event"]
    db.probe_error = APIError({"code": "42703", "message": "column retention_managed does not exist"})
    assert len(worker.legacy_media_query(db, table=worker.ATTENDANCE, fields="id",
                                         feature_enabled=False).execute().data) == 2
    with pytest.raises(APIError):
        worker.legacy_media_query(db, table=worker.ATTENDANCE, fields="id", feature_enabled=True)
    db.probe_error = APIError({"code": "503", "message": "could not read schema"})
    with pytest.raises(APIError):
        worker.legacy_media_query(db, table=worker.ATTENDANCE, fields="id", feature_enabled=False)
