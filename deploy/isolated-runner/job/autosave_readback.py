#!/usr/bin/env python3
"""Authenticated answer write, reload and readback against the isolated app (loopback only).

Uses the app's normal routes, as a browser would, with one teacher and one pupil from the
synthetic roster that the load probes did not need:

  1. the teacher signs in and publishes a one-question essay exam to the pupil's class
     (POST /teacher/exams/new, action=publish);
  2. the pupil signs in, opens the exam (GET /student/exams/<id>, which opens the sitting)
     and autosaves a unique marker through POST /api/student/sync-draft;
  3. the page is reloaded (`?restore=1`, the app's own restore path) in the same session, and
     again in a NEW session after a fresh sign-in; each reload must carry back exactly the
     marker and the revision the save returned.

Setup the routes cannot do: provision_loadtest.py creates no subject and no teacher
assignment, and a guru's exam builder only offers the classes an admin assigned. So this
tool writes ONE subject and ONE teacher_assignments row through the REST API with the run's
service key (step "setup_assignment", marked D in the report). The service key comes from
the SGPERF_SERVICE_KEY environment variable, never argv; the REST URL must be loopback.

Prints one JSON object and exits 0 only when every step passed.
"""
import argparse
import os
import datetime
import json
import re
import secrets
import sys
import time

import httpx

CSRF_RE = re.compile(r'name="csrf-token"\s+content="([^"]+)"')
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


class ReadbackError(RuntimeError):
    pass


def client(base):
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+", base):
        raise ReadbackError(f"refusing a non-loopback base URL: {base}")

    def guard(request):
        if request.url.host != "127.0.0.1":
            raise ReadbackError(f"refusing a request off loopback: {request.url}")

    return httpx.Client(base_url=base, timeout=60.0, follow_redirects=True,
                        event_hooks={"request": [guard]})


def csrf_of(text):
    m = CSRF_RE.search(text)
    return m.group(1) if m else ""


def login(base, email, password):
    c = client(base)
    page = c.get("/auth/login-user")
    token = csrf_of(page.text)
    r = c.post("/auth/login-user", data={"email": email, "password": password, "_csrf_token": token},
               headers={"X-CSRF-Token": token})
    if "/dashboard" not in str(r.url):
        raise ReadbackError(f"sign-in failed for {email}: ended at {r.url.path} ({r.status_code})")
    return c


RECOVERY_RE = re.compile(r"const SG_RECOVERY_ANSWERS = (.*?);\s*$", re.M)


def recovered(text):
    """The draft the page restores (`?restore=1` reads it from the server's sitting row)."""
    m = RECOVERY_RE.search(text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def exam_ids(text):
    return set(re.findall(r"/teacher/exams/(" + UUID + ")", text))


def setup_assignment(rest, service_key, teacher, pupil):
    """[D] one subject + one active assignment for `teacher` on `pupil`'s class."""
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+", rest):
        raise ReadbackError(f"refusing a non-loopback REST URL: {rest}")
    h = {"apikey": service_key, "Authorization": f"Bearer {service_key}",
         "Content-Type": "application/json", "Prefer": "return=representation"}
    with httpx.Client(base_url=rest + "/rest/v1", headers=h, timeout=30.0) as c:
        prof = c.get("/profiles", params={"id": f"eq.{pupil['id']}", "select": "school_id,class_id"}).json()
        if not prof or not prof[0].get("class_id"):
            raise ReadbackError("the pupil has no class to target")
        school_id, class_id = prof[0]["school_id"], prof[0]["class_id"]
        subj = c.post("/subjects", json={"school_id": school_id, "name": "Bahasa Sintetis",
                                         "code": "SINT-RB"}).json()
        r = c.post("/teacher_assignments", json={"teacher_id": teacher["id"], "class_id": class_id,
                                                 "subject_id": subj[0]["id"], "school_id": school_id,
                                                 "status": "active"})
        if r.status_code not in (200, 201):
            raise ReadbackError(f"assignment insert answered {r.status_code}: {r.text[:200]}")
    return class_id, subj[0]["id"]


def run(base, roster, password, rest=None, service_key=None):
    steps = []

    def step(name, ok, **extra):
        steps.append({"step": name, "ok": bool(ok), **extra})
        if not ok:
            raise ReadbackError(f"{name} failed: {extra}")

    teacher = [a for a in roster if a.get("role") == "guru"][-1]
    pupil = [a for a in roster if a.get("role") == "murid"][-1]
    class_id, subject_id = setup_assignment(rest, service_key, teacher, pupil)
    step("setup_assignment", True, mark="D", note="one subject + one teacher_assignments row via REST")
    t = login(base, teacher["email"], password)
    step("teacher_sign_in", True)
    before = exam_ids(t.get("/teacher/exams").text)
    # The builder reads assignments through a 60 s cache (req_cache.ASSIGNMENT_TTL); the
    # readback teacher is never used before, but wait out one TTL rather than guess.
    deadline = time.time() + 75
    while True:
        form = t.get("/teacher/exams/new")
        if (form.status_code == 200 and class_id in form.text) or time.time() > deadline:
            break
        time.sleep(5)
    step("class_offered_by_builder", form.status_code == 200 and class_id in form.text,
         status=form.status_code)
    classes = [class_id]
    now = datetime.datetime.now()
    r = t.post("/teacher/exams/new", data={
        "action": "publish", "title": "Ujian Sintetis Isolated Readback", "subject": "Bahasa Sintetis",
        "subject_id": subject_id,
        "class_ids": classes, "total_questions": "1", "max_attempts": "1", "duration_minutes": "120",
        "question_types": json.dumps({"0": "essay_text"}), "question_weights": json.dumps({"0": 10}),
        "answer_key": json.dumps({}),
        "start_at": (now - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
        "end_at": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"), "publish_mode": "manual",
    }, headers={"X-CSRF-Token": csrf_of(form.text), "Accept": "application/json"})
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    new = exam_ids(t.get("/teacher/exams").text) - before
    step("exam_published", r.status_code == 200 and body.get("ok") and len(new) == 1,
         status=r.status_code, response=str(body)[:200])
    exam_id = next(iter(new))

    marker = "isolated-readback-" + secrets.token_hex(8)
    s = login(base, pupil["email"], password)
    step("pupil_sign_in", True)
    page = s.get(f"/student/exams/{exam_id}")
    step("sitting_opened", page.status_code == 200 and str(page.url).endswith(f"/student/exams/{exam_id}"),
         status=page.status_code, path=page.url.path)
    token = csrf_of(page.text)
    saved = None
    for _ in range(6):            # the draft route throttles a row written < 3 s ago
        time.sleep(3.5)
        r = s.post("/api/student/sync-draft", json={"exam_id": exam_id, "light": True,
                                                     "answers": {"0": marker}},
                   headers={"X-CSRF-Token": token})
        saved = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if not saved.get("throttled") and not saved.get("busy"):
            break
    step("autosave_write", r.status_code == 200 and saved.get("saved") is True,
         status=r.status_code, response={k: saved.get(k) for k in ("saved", "rev", "error", "denied")})

    again = s.get(f"/student/exams/{exam_id}", params={"restore": "1"})
    got = recovered(again.text) or {}
    step("reload_same_session_reads_back", again.status_code == 200 and got.get("0") == marker
         and got.get("_rev") == saved.get("rev"), status=again.status_code, rev=got.get("_rev"))
    fresh = login(base, pupil["email"], password)
    page2 = fresh.get(f"/student/exams/{exam_id}", params={"restore": "1"})
    got2 = recovered(page2.text) or {}
    step("reload_new_session_reads_back", page2.status_code == 200 and got2.get("0") == marker
         and got2.get("_rev") == saved.get("rev"), status=page2.status_code, rev=got2.get("_rev"))
    return {"passed": True, "exam_id": exam_id, "rev": saved.get("rev"), "steps": steps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--roster", required=True)
    ap.add_argument("--rest", required=True, help="the loopback gateway origin (REST setup only)")
    ap.add_argument("--password", default="LoadTest123!")  # provision_loadtest.py's synthetic password
    args = ap.parse_args()
    roster = json.loads(open(args.roster, encoding="utf-8").read())
    try:
        out = run(args.base, roster, args.password, args.rest, os.environ.get("SGPERF_SERVICE_KEY", ""))
    except (ReadbackError, httpx.HTTPError, ValueError, StopIteration) as e:
        out = {"passed": False, "error": str(e)[:500]}
    print(json.dumps(out))
    sys.exit(0 if out["passed"] else 1)


if __name__ == "__main__":
    main()
