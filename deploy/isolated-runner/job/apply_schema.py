#!/usr/bin/env python3
"""Apply the repo schema to the run's disposable PostgreSQL, fail closed on surprises.

Order: bootstrap.sql (Supabase roles/schemas the repo assumes) -> supabase/schema.sql ->
supabase/_COMPLETE_SETUP.sql -> supabase/migrations/*.sql in name order, one transaction per
file, retrying failed files in later passes (the repo warns that name order is not a
dependency order). Two kinds of deviation are allowed and both are recorded:

* ADAPT - an in-memory edit of schema.sql for its circular FK (profiles.class_id <-> classes);
  the repo file is never written.
* KNOWN_FAILURES - files that fail only because _COMPLETE_SETUP.sql already created the same
  policy. They must fail with "already exists"; any other failure, or a new failing file,
  stops the run.

Refuses every host except 127.0.0.1.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKIP = {"_RUN_ALL_AT_ONCE.sql", "combined_021_024_RUN_ME.sql"}  # aggregates of files applied one by one
ADAPT = {"schema.sql": ("class_id UUID REFERENCES classes(id) ON DELETE SET NULL,",
                        "class_id UUID, -- [isolated runner] FK added after classes exists")}
ADAPT_TAIL = {"schema.sql": "\nALTER TABLE profiles ADD CONSTRAINT profiles_class_id_fkey "
                            "FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE SET NULL;\n"}
# file -> the duplicate object it trips over (verified on f965fc8 and 4255ed0; supabase/ is
# identical between them). The effect of both files is already present from _COMPLETE_SETUP.sql.
KNOWN_FAILURES = {
    "003_add_storage_rls.sql": 'policy "exam_pdfs_select" for table "objects"',
    "007_multi_school_role_hierarchy.sql": 'policy "schools_super_admin_all" for table "schools"',
}
BUCKETS = ["exam-media"]  # provisioned in a real project; no repo SQL creates it


class SchemaError(RuntimeError):
    pass


def run_psql(port, password, path, single=True):
    cmd = ["psql", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-d", "postgres",
           "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(path)]
    if single:
        cmd.insert(1, "--single-transaction")
    env = {"PATH": "/usr/bin:/bin", "PGPASSWORD": password, "LANG": "C.UTF-8",
           "PGOPTIONS": "-c search_path=public,extensions -c client_min_messages=warning"}
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)
    return r.returncode, (r.stderr or "").strip().splitlines()[-3:]


def apply(src, port, password, scratch):
    src, scratch = Path(src), Path(scratch)
    log = {"bootstrap": None, "adaptations": [], "files": [], "known_failures": [], "buckets": BUCKETS}
    rc, err = run_psql(port, password, HERE / "bootstrap.sql")
    if rc:
        raise SchemaError(f"bootstrap.sql failed: {err}")
    log["bootstrap"] = "ok"

    def adapted(path):
        if path.name not in ADAPT:
            return path
        old, new = ADAPT[path.name]
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise SchemaError(f"the {path.name} adaptation no longer matches; refusing to guess")
        out = scratch / f"adapted_{path.name}"
        out.write_text(text.replace(old, new) + ADAPT_TAIL.get(path.name, ""), encoding="utf-8")
        log["adaptations"].append(path.name)
        return out

    files = [src / "supabase" / "schema.sql", src / "supabase" / "_COMPLETE_SETUP.sql"]
    files += sorted(p for p in (src / "supabase" / "migrations").glob("*.sql") if p.name not in SKIP)
    state = {p.name: {"file": p.name, "ok": False, "pass": None, "err": []} for p in files}
    for n in range(1, 6):
        progressed = False
        for p in files:
            if state[p.name]["ok"]:
                continue
            rc, err = run_psql(port, password, adapted(p))
            state[p.name].update(ok=rc == 0, err=[] if rc == 0 else err)
            if rc == 0:
                state[p.name]["pass"] = n
                progressed = True
        if not progressed:
            break
    log["files"] = list(state.values())
    for f in log["files"]:
        if f["ok"]:
            continue
        expected = KNOWN_FAILURES.get(f["file"])
        last = " ".join(f["err"])
        if not expected or expected not in last or "already exists" not in last:
            raise SchemaError(f"migration {f['file']} failed unexpectedly: {last[-300:]}")
        log["known_failures"].append({"file": f["file"], "reason": expected})
    for b in BUCKETS:
        sql = scratch / f"bucket_{b}.sql"
        sql.write_text("INSERT INTO storage.buckets(id,name,public) VALUES "
                       f"('{b}','{b}',false) ON CONFLICT (id) DO NOTHING;\n", encoding="utf-8")
        rc, err = run_psql(port, password, sql)
        if rc:
            raise SchemaError(f"bucket {b}: {err}")
    ok = sum(1 for f in log["files"] if f["ok"])
    log["summary"] = {"applied": ok, "known_failures": len(log["known_failures"]),
                      "total": len(log["files"])}
    return log


if __name__ == "__main__":
    print(json.dumps(apply(sys.argv[1], int(sys.argv[2]), os.environ["PGPASSWORD"], sys.argv[3]), indent=1))
