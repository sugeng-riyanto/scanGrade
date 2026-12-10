from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

from app.routes import scanmeet_rooms as rooms

TOKEN = "8" * 64
ROOM = "00000000-0000-0000-0000-000000000010"

class Query:
    def __init__(self, row):
        self.row = row
    def select(self, _):
        return self
    def eq(self, *_):
        return self

class DB:
    def __init__(self, data):
        self.data = data
    def table(self, name):
        return Query(self.data.get(name))

def setup(monkeypatch):
    now = datetime.now(timezone.utc)
    data = {
        "scanmeet_public_event_pages": {"room_id":ROOM,"school_id":"school-A","public_title":"Science <day>","revoked_at":None},
        "scanmeet_public_event_school_grants":{"allowed_until":(now+timedelta(hours=1)).isoformat(),"revoked_at":None},
        "scanmeet_class_rooms":{"school_id":"school-A","room_kind":"school","status":"scheduled",
                               "scheduled_at":now.isoformat(),"title":"secret private title"},
    }
    monkeypatch.setattr(rooms, "get_supabase", lambda: DB(data))
    monkeypatch.setattr(rooms, "_one", lambda q: q.row)
    monkeypatch.setattr(rooms, "_enabled_school", lambda db, school: school=="school-A")
    return data

def test_event_404_by_default_and_public_metadata_without_media(app,monkeypatch):
    data=setup(monkeypatch); client=app.test_client(); path="/scanmeet/rooms/public/"+TOKEN
    monkeypatch.setattr(rooms,"public_event_pages_enabled",lambda:False)
    assert client.get(path).status_code==404
    monkeypatch.setattr(rooms,"public_event_pages_enabled",lambda:True)
    answer=client.get(path)
    assert answer.status_code==200
    assert b"Science &lt;day&gt;" in answer.data
    assert b"secret private title" not in answer.data and b"data-sm-join" not in answer.data
    assert b"sign in" in answer.data and answer.cache_control.private and answer.cache_control.no_store
    assert "noindex" in answer.headers["X-Robots-Tag"]
    assert client.get(path+"/join").status_code in (302, 303, 401)
    data["scanmeet_class_rooms"]["room_kind"]="class"
    assert client.get(path).status_code==404
    data["scanmeet_class_rooms"]["room_kind"]="school"
    data["scanmeet_public_event_school_grants"]["revoked_at"]="now"
    assert client.get(path).status_code==404
