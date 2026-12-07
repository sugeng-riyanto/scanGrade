#!/usr/bin/env python3
"""Loopback-only Supabase-compatible gateway for the isolated performance runner (synthetic data only).

Part of the trusted runner tooling (deploy/isolated-runner/job); it runs as the runner user,
never as the candidate app user, and is identical for the baseline and the candidate run.

  /rest/v1/*     -> proxied verbatim to a real PostgREST (which talks to real Postgres
                    carrying the repo's schema + migrations)
  /auth/v1/*     -> GoTrue-compatible SHIM over the real `auth.users` table
                    (bcrypt via pgcrypto, HS256 JWTs signed with a per-run random secret)
  /storage/v1/*  -> Storage-compatible SHIM: bytes on local disk + a row in storage.objects

It binds 127.0.0.1 only and refuses to start otherwise. It never calls out to the internet.
The shims implement exactly the calls the app makes (see README); anything else answers 501.
"""
import hashlib, http.client, json, os, secrets, sys, threading, time, urllib.parse
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool
from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response

HOST = "127.0.0.1"


sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script dir
from jwtlite import b64d, b64u, jwt_decode, jwt_encode  # noqa: E402,F401


def iso(dt):
    return dt.isoformat() if dt else None


class Gateway:
    def __init__(self, pg_dsn, postgrest_port, jwt_secret, storage_dir):
        self.dsn, self.prest, self.secret = pg_dsn, postgrest_port, jwt_secret
        self.storage = Path(storage_dir); self.storage.mkdir(parents=True, exist_ok=True)
        size = int(os.environ.get("LS_PG_POOL", "20"))
        self.pool = psycopg2.pool.ThreadedConnectionPool(1, size, pg_dsn)
        self.slots = threading.BoundedSemaphore(size)  # wait for a connection, never fail on a full pool
        self.refresh = {}
        self.calls = {}

    # ── helpers ──────────────────────────────────────────────────────────────
    def q(self, sql, args=(), one=False):
        # A bounded pool, so 50 concurrent logins do not open 50 fresh connections each
        # (the shim is in the measured path; per-call connects would inflate both runs).
        self.slots.acquire()
        try:
            return self._q(sql, args, one)
        finally:
            self.slots.release()

    def _q(self, sql, args, one):
        c = self.pool.getconn()
        try:
            c.autocommit = True
            with c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, args)
                rows = cur.fetchall() if cur.description else []
        except Exception:
            self.pool.putconn(c, close=True)
            raise
        self.pool.putconn(c)
        return (rows[0] if rows else None) if one else rows

    def j(self, obj, status=200):
        return Response(json.dumps(obj, default=str), status=status, content_type="application/json")

    def err(self, status, msg, code=None):
        # carries both the GoTrue (code/error_code/msg) and the Storage (statusCode/error/message) shapes
        return self.j({"code": status, "error_code": code or "local_shim", "msg": msg, "message": msg,
                       "statusCode": str(status), "error": code or "local_shim"}, status)

    def bucket_json(self, row):
        return {"id": row["id"], "name": row["name"], "owner": "", "public": bool(row["public"]),
                "file_size_limit": row["file_size_limit"], "allowed_mime_types": row["allowed_mime_types"],
                "created_at": iso(row["created_at"]), "updated_at": iso(row["updated_at"])}

    def user_json(self, r):
        return {"id": str(r["id"]), "aud": "authenticated", "role": "authenticated", "email": r["email"],
                "email_confirmed_at": iso(r["email_confirmed_at"]), "phone": r.get("phone") or "",
                "confirmed_at": iso(r["email_confirmed_at"]), "last_sign_in_at": iso(r["last_sign_in_at"]),
                "app_metadata": r["raw_app_meta_data"] or {}, "user_metadata": r["raw_user_meta_data"] or {},
                "identities": [], "created_at": iso(r["created_at"]), "updated_at": iso(r["updated_at"]),
                "banned_until": iso(r.get("banned_until")), "is_anonymous": False}

    def bearer(self, req):
        a = req.headers.get("Authorization", "")
        return a[7:] if a.lower().startswith("bearer ") else ""

    def is_service(self, req):
        c = jwt_decode(self.bearer(req), self.secret) or jwt_decode(req.headers.get("apikey", ""), self.secret)
        return bool(c and c.get("role") == "service_role")

    def session(self, row):
        now = int(time.time())
        claims = {"sub": str(row["id"]), "aud": "authenticated", "role": "authenticated", "email": row["email"],
                  "iat": now, "exp": now + 3600, "session_id": secrets.token_hex(8), "iss": "local-disposable-shim",
                  "user_metadata": row["raw_user_meta_data"] or {}, "app_metadata": row["raw_app_meta_data"] or {}}
        rt = secrets.token_urlsafe(24)
        self.refresh[rt] = str(row["id"])
        return {"access_token": jwt_encode(claims, self.secret), "token_type": "bearer", "expires_in": 3600,
                "expires_at": now + 3600, "refresh_token": rt, "user": self.user_json(row)}

    # ── WSGI ─────────────────────────────────────────────────────────────────
    def __call__(self, environ, start_response):
        req = Request(environ)
        p = req.path
        key = p.split("/")[1] if p.count("/") > 1 else p
        self.calls[key] = self.calls.get(key, 0) + 1
        try:
            if p.startswith("/rest/v1"):
                resp = self.proxy(req)
            elif p.startswith("/auth/v1/"):
                resp = self.auth(req, p[len("/auth/v1/"):])
            elif p.startswith("/storage/v1/"):
                resp = self.store(req, p[len("/storage/v1/"):])
            elif p == "/__calls":
                resp = self.j(self.calls)
            else:
                resp = self.err(404, "not found")
        except Exception as e:  # surfaced to the app as a 500 with the class name only
            resp = self.err(500, f"shim error: {type(e).__name__}: {e}")
        return resp(environ, start_response)

    # ── PostgREST proxy ──────────────────────────────────────────────────────
    def proxy(self, req):
        path = req.full_path[len("/rest/v1"):] or "/"
        if path.endswith("?") and "?" not in path[:-1]:
            path = path[:-1]
        body = req.get_data()
        hop = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding"}
        headers = {k: v for k, v in req.headers.items() if k.lower() not in hop}
        c = http.client.HTTPConnection(HOST, self.prest, timeout=120)
        c.request(req.method, path, body=body or None, headers=headers)
        r = c.getresponse()
        data = r.read()
        out = Response(data, status=r.status)
        for k, v in r.getheaders():
            if k.lower() not in hop | {"server", "date"}:
                out.headers[k] = v
        c.close()
        return out

    # ── GoTrue shim ──────────────────────────────────────────────────────────
    def auth(self, req, sub):
        body = req.get_json(silent=True) or {}
        if sub == "token" and req.method == "POST":
            gt = req.args.get("grant_type")
            if gt == "password":
                row = self.q("SELECT * FROM auth.users WHERE lower(email)=lower(%s) AND deleted_at IS NULL "
                             "AND encrypted_password = extensions.crypt(%s, encrypted_password)",
                             (body.get("email", ""), body.get("password", "")), one=True)
                if not row:
                    return self.err(400, "Invalid login credentials", "invalid_credentials")
                if row.get("banned_until") and row["banned_until"].timestamp() > time.time():
                    return self.err(400, "User is banned", "user_banned")
                self.q("UPDATE auth.users SET last_sign_in_at=now() WHERE id=%s", (row["id"],))
                return self.j(self.session(row))
            if gt == "refresh_token":
                uid = self.refresh.pop(body.get("refresh_token", ""), None)
                row = uid and self.q("SELECT * FROM auth.users WHERE id=%s", (uid,), one=True)
                return self.j(self.session(row)) if row else self.err(400, "Invalid Refresh Token", "refresh_token_not_found")
            return self.err(501, f"grant_type {gt} not implemented by the local shim")
        if sub == "user":
            claims = jwt_decode(self.bearer(req), self.secret)
            if not claims or claims.get("role") != "authenticated":
                return self.err(401, "invalid JWT", "bad_jwt")
            row = self.q("SELECT * FROM auth.users WHERE id=%s AND deleted_at IS NULL", (claims["sub"],), one=True)
            if not row:
                return self.err(403, "User from sub claim in JWT does not exist", "user_not_found")
            if req.method == "GET":
                return self.j(self.user_json(row))
            if req.method == "PUT":
                return self.update_user(row["id"], body)
        if sub == "logout":
            return Response(status=204)
        if sub.startswith("admin/users"):
            if not self.is_service(req):
                return self.err(403, "service role required", "not_admin")
            rest = sub[len("admin/users"):].strip("/")
            if not rest and req.method == "POST":
                return self.create_user(body)
            if not rest and req.method == "GET":
                page = int(req.args.get("page", 1)); per = int(req.args.get("per_page", 50))
                rows = self.q("SELECT * FROM auth.users WHERE deleted_at IS NULL ORDER BY created_at, id "
                              "LIMIT %s OFFSET %s", (per, (page - 1) * per))
                return self.j({"users": [self.user_json(r) for r in rows], "aud": "authenticated"})
            if rest and "/" not in rest:
                row = self.q("SELECT * FROM auth.users WHERE id::text=%s", (rest,), one=True)
                if not row:
                    return self.err(404, "User not found", "user_not_found")
                if req.method == "GET":
                    return self.j(self.user_json(row))
                if req.method == "PUT":
                    return self.update_user(row["id"], body)
                if req.method == "DELETE":
                    self.q("DELETE FROM auth.users WHERE id=%s", (row["id"],))
                    return self.j({})
        return self.err(501, f"auth endpoint {req.method} {sub} not implemented by the local shim")

    def create_user(self, b):
        email = (b.get("email") or "").strip().lower()
        if not email:
            return self.err(422, "email required", "validation_failed")
        if self.q("SELECT 1 FROM auth.users WHERE lower(email)=%s", (email,), one=True):
            return self.err(422, "A user with this email address has already been registered", "email_exists")
        row = self.q(
            "INSERT INTO auth.users (id, aud, role, email, encrypted_password, email_confirmed_at, "
            "raw_user_meta_data, raw_app_meta_data, phone) VALUES (gen_random_uuid(),'authenticated','authenticated',"
            "%s, CASE WHEN %s::text IS NULL THEN NULL ELSE extensions.crypt(%s, extensions.gen_salt('bf')) END, "
            "CASE WHEN %s THEN now() END, %s, %s, %s) RETURNING *",
            (email, b.get("password"), b.get("password"), bool(b.get("email_confirm", True)),
             json.dumps(b.get("user_metadata") or b.get("data") or {}),
             json.dumps({"provider": "email", "providers": ["email"], **(b.get("app_metadata") or {})}),
             b.get("phone")), one=True)
        return self.j(self.user_json(row))

    def update_user(self, uid, b):
        sets, args = [], []
        if b.get("password"):
            sets.append("encrypted_password = extensions.crypt(%s, extensions.gen_salt('bf'))"); args.append(b["password"])
        if b.get("email"):
            sets.append("email = %s"); args.append(b["email"].lower())
        if "user_metadata" in b or "data" in b:
            sets.append("raw_user_meta_data = coalesce(raw_user_meta_data,'{}'::jsonb) || %s::jsonb")
            args.append(json.dumps(b.get("user_metadata") or b.get("data") or {}))
        if "app_metadata" in b:
            sets.append("raw_app_meta_data = coalesce(raw_app_meta_data,'{}'::jsonb) || %s::jsonb")
            args.append(json.dumps(b["app_metadata"] or {}))
        if b.get("email_confirm"):
            sets.append("email_confirmed_at = coalesce(email_confirmed_at, now())")
        if "ban_duration" in b:
            bd = b["ban_duration"]
            sets.append("banned_until = %s")
            args.append(None if bd in (None, "none") else "infinity")
        sets.append("updated_at = now()")
        row = self.q(f"UPDATE auth.users SET {', '.join(sets)} WHERE id=%s RETURNING *", (*args, uid), one=True)
        return self.j(self.user_json(row))

    # ── Storage shim ─────────────────────────────────────────────────────────
    def _file(self, bucket, name):
        p = (self.storage / bucket / name).resolve()
        if not str(p).startswith(str(self.storage.resolve())):
            raise ValueError("path escapes storage root")
        return p

    def store(self, req, sub):
        if not self.is_service(req):
            return self.err(403, "service role required (local shim)", "not_admin")
        parts = sub.split("/")
        if sub == "bucket" or sub.startswith("bucket/"):
            bid = sub[len("bucket/"):] if sub.startswith("bucket/") else ""
            if req.method == "GET" and not bid:
                return self.j([self.bucket_json(r) for r in self.q("SELECT * FROM storage.buckets ORDER BY id")])
            if req.method == "GET":
                row = self.q("SELECT * FROM storage.buckets WHERE id=%s", (bid,), one=True)
                return self.j(self.bucket_json(row)) if row else self.err(404, "Bucket not found", "not_found")
            if req.method == "POST" and not bid:
                b = req.get_json() or {}
                name = b.get("id")
                if not isinstance(name, str) or not isinstance(b.get("name", name), str):
                    # the real storage API validates both as strings; so does this shim
                    return self.err(400, "body/name must be string", "InvalidRequest")
                if self.q("SELECT 1 FROM storage.buckets WHERE id=%s", (name,), one=True):
                    return self.err(409, "The resource already exists", "Duplicate")
                self.q("INSERT INTO storage.buckets(id,name,public,file_size_limit,allowed_mime_types) VALUES (%s,%s,%s,%s,%s)",
                       (name, b.get("name") or name, bool(b.get("public")), b.get("file_size_limit"), b.get("allowed_mime_types")))
                (self.storage / name).mkdir(exist_ok=True)
                return self.j({"name": name})
        if parts[0] != "object":
            return self.err(501, f"storage {sub} not implemented by the local shim")
        op = parts[1] if len(parts) > 1 else ""
        if op in ("copy", "move") and req.method == "POST":
            b = req.get_json() or {}
            src, dst = self._file(b["bucketId"], b["sourceKey"]), self._file(b["bucketId"], b["destinationKey"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            if op == "move":
                src.unlink()
            return self.j({"Key": f"{b['bucketId']}/{b['destinationKey']}"})
        if op == "list" and req.method == "POST":
            bucket = parts[2]; b = req.get_json() or {}
            base = self._file(bucket, b.get("prefix", "") or ".")
            items = sorted(base.iterdir()) if base.is_dir() else []
            return self.j([{"name": i.name, "id": None if i.is_dir() else i.name,
                            "metadata": None if i.is_dir() else {"size": i.stat().st_size}} for i in items])
        if op == "sign":
            if req.method == "POST":
                bucket, name = parts[2], "/".join(parts[3:])
                tok = jwt_encode({"url": f"{bucket}/{name}", "exp": int(time.time()) + int((req.get_json() or {}).get("expiresIn", 60))}, self.secret)
                return self.j({"signedURL": f"/object/sign/{bucket}/{name}?token={tok}"})
            return self.err(501, "signed download not served by the local shim")
        if op in ("authenticated", "public"):
            parts = [parts[0]] + parts[2:]
        if op == "info":
            parts = [parts[0]] + parts[2:]
        bucket, name = parts[1], "/".join(parts[2:])
        if req.method in ("POST", "PUT") and name:
            f = req.files.get("file")
            data = f.read() if f else req.get_data()
            if not self.q("SELECT 1 FROM storage.buckets WHERE id=%s", (bucket,), one=True):
                return self.err(404, "Bucket not found", "Bucket not found")
            path = self._file(bucket, name)
            if path.exists() and req.method == "POST" and req.headers.get("x-upsert", "false") != "true":
                return self.err(409, "The resource already exists", "Duplicate")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.q("INSERT INTO storage.objects(bucket_id,name,metadata) VALUES (%s,%s,%s) ON CONFLICT (bucket_id,name) "
                   "DO UPDATE SET metadata=EXCLUDED.metadata, updated_at=now()",
                   (bucket, name, json.dumps({"size": len(data), "mimetype": f.mimetype if f else req.content_type,
                                              "sha256": hashlib.sha256(data).hexdigest()})))
            return self.j({"Key": f"{bucket}/{name}", "Id": name})
        if req.method == "GET" and name:
            path = self._file(bucket, name)
            if not path.is_file():
                return self.err(400, "Object not found", "not_found")
            if op == "info":
                return self.j({"name": name, "size": path.stat().st_size})
            return Response(path.read_bytes(), content_type="application/octet-stream")
        if req.method == "DELETE" and not name:
            out = []
            for pfx in (req.get_json() or {}).get("prefixes", []):
                path = self._file(bucket, pfx)
                if path.is_file():
                    path.unlink(); out.append({"name": pfx})
                self.q("DELETE FROM storage.objects WHERE bucket_id=%s AND name=%s", (bucket, pfx))
            return self.j(out)
        return self.err(501, f"storage {req.method} {sub} not implemented by the local shim")


def main():
    port = int(os.environ.get("LS_GW_PORT", "0"))
    gw = Gateway(os.environ["LS_PG_DSN"], int(os.environ["LS_POSTGREST_PORT"]),
                 os.environ["LS_JWT_SECRET"], os.environ["LS_STORAGE_DIR"])
    srv = make_server(HOST, port, gw, threaded=True)
    print(f"GATEWAY_PORT {srv.server_port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
