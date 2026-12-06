import base64
import functools
import hashlib
import json
import logging
import time
from flask import g, request, jsonify, current_app, redirect, flash, url_for
from supabase import Client

from app.utils.auth_messages import auth_error, first

#: Module-level logger: the auth-user lookup below runs outside a request in the
#: helper tests, and a logging call must never be the thing that breaks a lookup.
logger = logging.getLogger(__name__)

# Role-based session timeout (OWASP + UU PDP standard)
SESSION_TIMEOUTS = {
    "super_admin":    {"idle_minutes": 15,  "absolute_hours": 4},
    "admin_sekolah":  {"idle_minutes": 30,  "absolute_hours": 8},
    #: The two officials read reports rather than edit records, so their window
    #: sits between the admin's and a teacher's: a principal leaves the page open
    #: through a meeting and comes back to it.
    "principal":      {"idle_minutes": 45,  "absolute_hours": 10},
    "vice_principal": {"idle_minutes": 45,  "absolute_hours": 10},
    "guru":           {"idle_minutes": 60,  "absolute_hours": 12},
    "murid":          {"idle_minutes": 121, "absolute_hours": 24},
}

#: The two school-official roles, as one vocabulary. They share every door — one
#: decorator, one dashboard template, one demo card shape — and differ only in
#: who they are, so a tuple is the right shape for the question "is this reader
#: an official?" and the wrong place to ask "which one?".
OFFICIAL_ROLES = ("principal", "vice_principal")

#: role -> the page that role lands on after signing in. The single mapping.
#: It used to be written out three times — in `login`, in `login_user`, and
#: inside `role_required`'s refusal branch — which is three chances for a role to
#: land somewhere different depending on how it arrived.
DASHBOARD_FOR_ROLE = {
    "super_admin": "/super-admin/dashboard",
    "admin_sekolah": "/admin-sekolah/dashboard",
    "principal": "/principal/dashboard",
    "vice_principal": "/vice-principal/dashboard",
    "guru": "/teacher/dashboard",
    "murid": "/student/dashboard",
}


def dashboard_for(role=None, default: str | None = None) -> str:
    """Where ``role`` goes after signing in, or after being turned away.

    An unknown role gets ``default`` (a caller that knows a safer page may pass
    one); with no default the admin door is the answer every role can reach.
    """
    return DASHBOARD_FOR_ROLE.get(_normalize_role(role or ""), default or LOGIN_URL_ADMIN)
DEFAULT_SESSION_TIMEOUT = {"idle_minutes": 30, "absolute_hours": 8}

# Role name mapping: old -> new (both accepted in decorators)
ROLE_ALIASES = {
    "admin": "super_admin",
    "teacher": "guru",
    "student": "murid",
}


def _normalize_role(role: str) -> str:
    """Map old role names to new hierarchy."""
    return ROLE_ALIASES.get(role, role)


# ── The one sign-in page, and the doors that still point at it ────
# There were two pages, and which one a reader belonged on was a property of their
# role: admins on one, teachers and students on the other. Neither could sign the
# other's reader in, and the refusal named the page — which is the reader's role,
# so it was the one thing an error may not say. Every path that answers "you are
# not signed in" had to name one of them as well, and naming the wrong one was a
# dead end a teacher could only leave by spotting the small link to the other page.
#
# There is one page now — `LOGIN_URL` — and the two URLs below are *aliases* of it,
# kept because they are published (a printed login card, a bookmark, the four
# public tutorial/demo links), not because a role belongs on one of them.
LOGIN_URL_ADMIN = "/auth/login"
LOGIN_URL_USER = "/auth/login-user"

#: The roles a school holds an account for: its teachers, its pupils and its two
#: officials. What is left of `ALL_ROLES` is the platform pair — a different kind of
#: account, one that administers schools rather than belonging to one. That
#: distinction is what outlived the two doors (it is the admin tab's group), and
#: keeping it derived from one list is what stops a seventh role being placed on
#: neither side.
USER_ROLES = ("guru", "murid", "principal", "vice_principal")

#: The sign-in page itself. One page signs everyone in, and the two doors above
#: are now *aliases* of it: a bookmark, a printed login card or a public tutorial
#: link may still name either one, so both keep answering — a GET forwards the
#: reader here, and a POST still signs them in (a redirect on a POST would drop
#: the credentials).
LOGIN_URL = "/auth/sign-in"

#: Every role this app has, as one vocabulary. It is `DASHBOARD_FOR_ROLE`'s key
#: set rather than a second list, because the two questions are the same question:
#: a role that has a home has a door, and one that has neither is not a role. The
#: sign-in page matches an identifier against all six — the role is what the account
#: *is*, and no tab may narrow the search (a tab is a hint the reader chose, not a
#: claim about them that the server could trust).
ALL_ROLES = tuple(DASHBOARD_FOR_ROLE)

#: The platform pair, derived so the two halves cannot overlap or leave a role out.
ADMIN_ROLES = tuple(role for role in ALL_ROLES if role not in USER_ROLES)

#: The sign-in page's tabs, in order: `(tab id, the roles that tab serves)`. The
#: tab a reader lands on is a hint — it changes the placeholder, the input mode and
#: the helper line, and nothing else. It is not a gate, and it is never sent to the
#: server as a claim:
#:
#: * it is *derived* from the roles rather than written beside them, so the two
#:   cannot disagree about who belongs where;
#: * the four tabs cover `ALL_ROLES` exactly, which is asserted — so a seventh role
#:   cannot be added without somebody deciding which tab explains it.
SIGN_IN_TABS = (
    ("admin", ADMIN_ROLES),
    ("staff", OFFICIAL_ROLES),
    ("guru", ("guru",)),
    ("murid", ("murid",)),
)
SIGN_IN_TAB_FOR_ROLE = {role: tab for tab, roles in SIGN_IN_TABS for role in roles}


def sign_in_tab(role=None) -> str:
    """The tab ``role`` belongs on, or `""` when the role is not known.

    An unknown role gets no tab rather than a guessed one: pre-selecting a group
    for a reader we cannot place tells them, wrongly, which page they are on.
    """
    return SIGN_IN_TAB_FOR_ROLE.get(_normalize_role(role or ""), "")


#: Where a user goes when their password is still the one a school printed on a card.
CHANGE_PASSWORD_URL = "/auth/change-password"

#: Paths that must stay reachable while the change is due.
#:
#: * the page itself, or the redirect loops;
#: * the sign-in page and both doors it answers on, plus logout, because the way
#:   out of the page *is* a fresh login — there is no other way to prove the new
#:   password works;
#: * ``/static/`` for the page's own CSS and icons;
#: * ``/api/``, and this one is a decision, not an oversight. A school reprints
#:   login cards whenever it likes, including in the middle of a sitting. Blocking
#:   writes there would fail a pupil's autosave mid-exam — a real loss of answered
#:   work — for a rule whose whole purpose is what they see, not what they save. The
#:   change is still demanded on the next page they load, which is every page.
_CHANGE_PASSWORD_EXEMPT = (CHANGE_PASSWORD_URL, "/auth/logout", LOGIN_URL,
                           LOGIN_URL_ADMIN, LOGIN_URL_USER, "/static/", "/api/")

# When the role is not known, the URL being opened decides. The space is already
# partitioned by role, and this only chooses which *tab the page opens on*: the form
# signs anyone in whatever it shows, so a misread costs a click rather than an
# authorization call.
_PATH_ROLES = (
    ("/student", "murid"),
    ("/teacher", "guru"),
    # Ahead of nothing and after nothing that could shadow it: "/principal" is not
    # a prefix of "/vice-principal", so the order of these two cannot matter.
    ("/principal", "principal"),
    ("/vice-principal", "vice_principal"),
    ("/admin-sekolah", "admin_sekolah"),
    ("/super-admin", "super_admin"),
)


def login_door_for(role=None, path=None) -> str:
    """The sign-in URL this reader belongs on — the single mapping.

    Every role answers the one page; what the role still decides is the ``?role=``
    hint it carries, and that is the part of "their own door" that outlived the two
    pages: it opens the form on the reader's own group instead of on none. The hint
    is what ``sign_in_tab`` would answer, so an unrecognised role gets no hint
    rather than a guessed one — and no hint is also the answer when neither the role
    nor the path can place the reader.
    """
    role = _normalize_role(role) if role else None
    if not role and path:
        for prefix, prefix_role in _PATH_ROLES:
            if path.startswith(prefix):
                role = prefix_role
                break
    return f"{LOGIN_URL}?role={role}" if role in ALL_ROLES else LOGIN_URL


def session_role(token):
    """The role ``token`` belongs to, or ``None`` when it cannot be resolved.

    Needed because ``g.user_role`` is filled by ``login_required`` and by nothing
    else, so a route that deliberately sits *outside* that decorator sees an empty
    ``g``. Logout is exactly such a route — clearing the cookies has to work for a
    session that has already ended — and the role-based redirect it already
    contained therefore never fired: ``g.get("user_role")`` was always ``None`` and
    all four roles were sent to the admin door.

    The cache is consulted first on purpose: at logout the token is usually still
    inside its session TTL (the user just clicked the button on a page that
    resolved it), and a token that has just expired locally is precisely the case
    where the cached role is the only thing left that still knows it.
    """
    if not token:
        return None
    from app.utils.kv_cache import cache_get

    cached = cache_get(_session_key(token))
    if cached:
        return cached.get("role")
    try:
        return _session_for(token).get("role")
    except Exception:
        return None


def get_supabase() -> Client:
    return current_app.extensions["supabase"]


def get_auth_client() -> Client:
    return current_app.extensions["supabase_auth"]


def get_auth_admin():
    """The GoTrue **admin** interface, on the service-role client.

    These are two different keys for two different jobs and there is no single
    client that is right for both. `get_auth_client()` is the anon-key client:
    sign-in, `set_session`, `update_user` and `sign_out` are *user* calls and
    belong on it. `admin.list_users()` / `get_user_by_id()` /
    `update_user_by_id()` are the GoTrue **admin** API and need the service
    role — the anon key is refused with `AuthApiError: User not allowed`.

    The password-reset flow asked the anon client for all three, inside
    `except Exception: pass`, so the refusal never reached a log and a box in
    perfect health answered "Email atau NISN tidak ditemukan" for accounts that
    sign in fine. `extensions["supabase"]` already holds the service-role client
    (`RetryingClient` passes `.auth` through unchanged), so this is the key that
    was always there, under a name that says which job it is for.
    """
    return current_app.extensions["supabase"].auth.admin


#: How far :func:`find_auth_user_by_email` will page before giving up. The
#: project holds ~800 users; the cap exists so a runaway tenant cannot turn one
#: reset request into an unbounded series of calls to the auth service.
AUTH_USER_LOOKUP_MAX_PAGES = 25


def find_auth_user_by_email(email: str, *, per_page: int = 1000,
                            max_pages: int = AUTH_USER_LOOKUP_MAX_PAGES):
    """The GoTrue user whose address is *email*, or ``None``.

    `admin.list_users()` is **paged** — 50 users by default — and this project
    has hundreds, so reading it once was never a search. The addresses past the
    first page were invisible even to a caller holding the right key, which is
    why a wrong key was not the only reason the reset flow found nobody.

    It walks until a page comes back **empty**, not until a page looks "short":
    the page size is the server's to decide (asking for 1000 does not promise
    1000), so a short page is no proof of the end — and taking it for one is the
    same mistake, a layer down, that hid these accounts in the first place. One
    extra call on a miss is the price of never losing an account.

    Comparison is case-insensitive because the address arrives from a form. A
    refusal is logged rather than swallowed: "the auth service said no" and
    "nobody has that address" are different answers with different remedies, and
    conflating them is what hid this for so long.
    """
    wanted = (email or "").strip().lower()
    if not wanted:
        return None
    admin = get_auth_admin()
    for page in range(1, max_pages + 1):
        try:
            users = admin.list_users(page=page, per_page=per_page)
        except Exception:
            logger.warning("auth user lookup for %s refused on page %s",
                           wanted, page, exc_info=True)
            return None
        if not users:
            return None          # past the end of the listing
        for user in users:
            if user.email and user.email.lower() == wanted:
                return user
    logger.warning("auth user lookup for %s stopped after %s page(s) without "
                   "a match", wanted, max_pages)
    return None


def list_all_auth_users(*, per_page: int = 1000,
                        max_pages: int = AUTH_USER_LOOKUP_MAX_PAGES):
    """Every GoTrue user, walking the pages until one comes back empty.

    `admin.list_users()` returns a **page** — 50 by default — of a listing this
    project measures in hundreds. A screen that read it once therefore showed the
    first fifty accounts and nothing else: no school admin, no teacher, no student
    from any school but whichever addresses sorted first. That is the same defect
    `find_auth_user_by_email` was fixed for, one layer up: a single call is not a
    listing.

    It stops on an **empty** page, never on a short one, because the page size is
    the server's to decide — asking for 1000 is not a promise of 1000, and treating
    a short page as the end is how the accounts past the first page were lost.

    Bounded by `max_pages` so a server that keeps answering cannot spin forever; a
    refusal is logged rather than swallowed, and whatever was collected is returned
    so a partial listing says so by its count instead of looking complete.
    """
    admin = get_auth_admin()
    users = []
    for page in range(1, max_pages + 1):
        try:
            batch = admin.list_users(page=page, per_page=per_page)
        except Exception:
            logger.warning("auth user listing refused on page %s", page, exc_info=True)
            break
        if not batch:
            break
        users.extend(batch)
    else:
        logger.warning("auth user listing stopped at the %s-page bound", max_pages)
    return users


def _wants_json():
    """Does the caller read a JSON body, rather than a page it will render?

    Any path segment named ``api``, not only a route that *starts* with one. This app
    nests its API endpoints under a role prefix — ``/super-admin/api/...``,
    ``/teacher/api/...``, ``/wb/teacher/api/...`` — and those were exactly the ones
    where a refusal answered an HTML redirect to code that does
    ``.then(r => r.json())``, so the promise threw and the button looked dead. Every
    route whose path names an ``api`` segment without *starting* with ``/api/``
    serves JSON (checked against the app's own rule set), so the wider test is the
    honest one.
    """
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or "/api/" in request.path


def set_auth_cookie(response, key, value, max_age=86400, httponly=True):
    """Set an auth-bearing cookie, Secure whenever the app is served over HTTPS.

    `access_token` and `refresh_token` are credentials, and they were written
    without `Secure` while `SESSION_COOKIE_SECURE` already declared that cookies
    must never travel on plain HTTP. Deriving the flag from that same setting
    keeps local development on http:// working (where it is False) without
    leaving the real deployment exposed to a http:// request.
    """
    response.set_cookie(
        key,
        value,
        httponly=httponly,
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
        samesite="Lax",
        path="/",
        max_age=max_age,
    )
    return response


def check_subscription_write(school_id=None):
    """Check if school subscription is active. Returns (allowed, error_msg).
    If not allowed, returns (False, 'message'). If allowed, returns (True, None)."""
    sid = school_id or g.get("user_school_id")
    if not sid:
        return True, None  # No school = super admin, always allowed

    # Import here to avoid circular imports
    from app.services.midtrans_service import is_school_active
    if is_school_active(sid):
        return True, None

    msg = "Masa langganan sekolah Anda telah berakhir. Fitur tulis dinonaktifkan. Hubungi Super Admin untuk perpanjangan."
    return False, msg


# ── Session resolution cache ─────────────────────────────────────
# Validating a token and reading the profile costs two Supabase round-trips
# (~290 ms measured from this deployment) and used to be paid on *every*
# authenticated request. Caching the resolved session takes that off the hot
# path. The TTL is deliberately short so a role or status change still
# propagates within seconds, and logout invalidates explicitly so a revoked
# token can't ride the cache. Set AUTH_SESSION_CACHE_TTL=0 to disable.
AUTH_SESSION_TTL_DEFAULT = 30


def _session_ttl():
    try:
        return int(current_app.config.get("AUTH_SESSION_CACHE_TTL", AUTH_SESSION_TTL_DEFAULT) or 0)
    except Exception:
        return AUTH_SESSION_TTL_DEFAULT


def _session_key(token):
    return "authsess:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def _jwt_expired(token):
    """Read `exp` from the JWT payload.

    The signature was already verified by Supabase when the session was cached,
    so this local read is only used to stop an expired token from riding the
    cache for the remainder of its TTL.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8")).get("exp")
        return bool(exp) and time.time() >= float(exp)
    except Exception:
        return False


#: The profile columns a session has always read. Kept as one string so the
#: fallback below is the same read minus one column.
#:
#: `full_name` is here because it is the *source of truth* for the name shown on
#: every page. It was read from Auth `user_metadata` instead, which no rename ever
#: updates — so an account renamed after creation (or created from a pasted
#: message) wore the stale Auth value on the dashboard forever. `profiles` is the
#: row the school edits, so the session reads its name from there.
_PROFILE_COLUMNS = "role, school_id, status, class_id, full_name"

#: The columns that arrived after this code did, newest last. A select naming one the
#: database has not been migrated for is refused by PostgREST, and losing the whole
#: profile over it would lose the identity with it. Dropping from this end is exact,
#: not a guess: migrations apply in file order, so a later column can be missing while
#: every earlier one is present, and never the other way round.
_OPTIONAL_PROFILE_COLUMNS = ("preferences", "must_change_password")

#: Set once per process when the database has no `preferences` column yet. The
#: column arrives with migration 036, and PostgREST refuses a select that names a
#: column it cannot find (42703) **in full** — so asking for it unconditionally
#: during the window between a deploy and the migration being applied would blank
#: the session's whole identity (role, school, class), not only the preferences.
#: The first refusal is remembered, and every later request trusts the legacy
#: columns until the process restarts (which a deploy does), so the window costs
#: one wasted read per worker rather than one per request.
_preferences_unavailable = False

#: The same guard, for the same reason, for `must_change_password` (migration 040).
#: Until it is applied the flag reads as False, which is the pre-040 behaviour and
#: the honest one: nothing could have asked anyone to replace a password if there is
#: nowhere to record the asking.
_must_change_unavailable = False

#: ``column -> the flag that records it is missing``.
_UNAVAILABLE_FLAG = {
    "preferences": "_preferences_unavailable",
    "must_change_password": "_must_change_unavailable",
}


def _missing_optional_column(column: str) -> bool:
    return bool(globals().get(_UNAVAILABLE_FLAG.get(column, ""), False))


def _mark_optional_column_missing(column: str) -> None:
    name = _UNAVAILABLE_FLAG.get(column)
    if name:
        globals()[name] = True


def _optional_columns_for_the_select() -> list[str]:
    """The optional columns this process has not already learned are absent."""
    return [c for c in _OPTIONAL_PROFILE_COLUMNS if not _missing_optional_column(c)]


def activation_columns_available() -> bool:
    """Whether the columns migration 040 adds are known to exist in this process.

    Public because a *writer* needs the same answer the session read already paid
    for. Reported live: clearing `must_change_password` on a database without the
    column is refused by PostgREST (``PGRST204``) **after** the password has been
    replaced by the admin API, so a change that landed was shown as unsaved.

    One column answers for all three — `must_change_password`, `password_changed_at`
    and `email` are added by one file and applied in one transaction, so they cannot
    be present one at a time. The newest is the one the opt-in read already tracks.
    """
    return not _missing_optional_column("must_change_password")


def password_change_record(user_id: str):
    """Why a completed password change is written down, and where.

    Returned as a ``(fields, write)`` pair rather than a bare dict, because the two
    callers disagree about what a failure *means* and neither should have to know how
    the write is made:

    * ``fields`` is empty on a database without migration 040's columns. Asking for a
      column that is not there is refused *after* the password has already been
      replaced, and the gate reads an absent marker as False — so there is nothing to
      write and nothing left undone.
    * ``write`` performs the update and lets a real failure out, so the caller decides.
      ``/auth/change-password`` reports it (its page is the only door the reader has);
      ``/auth/set-new-password`` logs and continues (the password is the reset, and
      bookkeeping must not tell a visitor their reset failed after it succeeded).

    Two verbs need this — changing a password and resetting one by code — and both are
    the same fact: this account's owner replaced their own password. Kept in one place
    because the second copy is a second chance to forget the availability guard, and
    because ``password_changed_at`` is the school's own record of when a password was
    last replaced; a path that skips it reports the wrong date for exactly the accounts
    that replaced their own.
    """
    fields = {}
    if activation_columns_available():
        from datetime import datetime, timezone
        fields = {
            "must_change_password": False,
            "password_changed_at": datetime.now(timezone.utc).isoformat(),
        }

    def write(supabase) -> None:
        if fields:
            supabase.table("profiles").update(fields).eq("id", user_id).execute()

    return fields, write


def _fetch_session(token):
    """The two Supabase round-trips: validate the token, then read the profile.

    ``class_id`` rides along because almost every student page wants it (the
    dashboard, the exam list, the whiteboard) and each of them was fetching the
    same profile row again to get it — three or four extra round-trips per page
    for a column this query already had in hand.

    ``preferences`` rides along for the same reason: theme, language and the alert
    level follow a user across devices because they live on the profile, and this
    row is already being read, so carrying them costs nothing. See
    app/services/user_preferences.py.
    """
    user = get_auth_client().auth.get_user(token)
    meta = user.user.user_metadata or {}

    def _read(cols):
        return (
            get_supabase()
            .table("profiles")
            .select(cols)
            .eq("id", user.user.id)
            .single()
            .execute()
            .data
            or {}
        )

    # A database that has not been migrated yet refuses the select that names the
    # column it lacks, and PostgREST refuses it **in full** — so the newest column is
    # dropped and the read retried, down to the columns that have always existed,
    # rather than losing the identity with it. Which column was missing is remembered
    # for the rest of the process (a deploy restarts it), so the window between a
    # release and its migration costs one wasted read per worker, not one per request.
    optional = _optional_columns_for_the_select()
    while True:
        columns = ", ".join([_PROFILE_COLUMNS, *optional]) if optional else _PROFILE_COLUMNS
        try:
            pd = _read(columns)
            break
        except Exception:
            if not optional:
                pd = {}
                break
            _mark_optional_column_missing(optional.pop())

    school_id = pd.get("school_id") or meta.get("school_id")
    if school_id == "None":
        school_id = None
    class_id = pd.get("class_id") or meta.get("class_id")
    if class_id in ("None", ""):
        class_id = None
    from app.services.user_preferences import normalize as _normalize_prefs

    return {
        "user_id": user.user.id,
        "email": user.user.email,
        # The profile's own name first — it is what every rename writes and what
        # the school sees. Auth metadata is the fallback for a row that has none.
        "name": pd.get("full_name") or meta.get("full_name", ""),
        "role": _normalize_role(pd.get("role") or meta.get("role", "murid")),
        "school_id": school_id,
        "class_id": class_id,
        "status": pd.get("status", "active"),
        "prefs": _normalize_prefs(pd.get("preferences") or {}),
        "must_change_password": bool(pd.get("must_change_password")),
    }


def _session_for(token):
    """Resolve a token to session data, via the cache when possible."""
    if _jwt_expired(token):
        # Same outcome as a rejected token: let the caller try a refresh.
        raise ValueError("access token expired")

    from app.utils.kv_cache import cache_get, cache_set

    cached = cache_get(_session_key(token))
    if cached:
        return cached

    data = _fetch_session(token)
    cache_set(_session_key(token), data, _session_ttl())
    return data


def _resolved_school(token, data):
    """The school THIS request is for — resolved, not read off the session row.

    For a pupil or a school admin it is ``profiles.school_id``, unchanged, and the
    membership table is never consulted. For the roles that may belong to more than
    one school (guru, principal, vice_principal) it is the verified active
    membership, read fresh once per request: that is what makes a closure total
    rather than eventual, because the session cache holds the *profile* (whose
    `school_id` is the home school) and never the resolved answer, so nothing in a
    cache can keep serving a school a membership row no longer grants.

    See ``app/services/school_membership.py`` for the order of the resolution and
    for why a database that cannot answer leaves the home school in place: a
    closure narrows, an outage narrows nothing.
    """
    from app.services.school_membership import (is_cross_school_role,
                                                resolve_for_request)
    school = data.get("school_id")
    role = data.get("role", "murid")
    if not is_cross_school_role(role):
        return school
    try:
        return resolve_for_request(token, data.get("user_id"), school, role)
    except Exception:
        # An *unexpected* failure is treated exactly like a read that failed: it
        # narrows nothing. Without this guard the exception lands in
        # `login_required`'s own handler, which tries a token refresh and then signs
        # the reader out — so a membership lookup nobody could answer would end every
        # teacher's session, the worst outcome available here. The rule cannot be
        # smuggled through this door either: a closure arrives as *rows*, never as an
        # exception, so no exception can keep a closed school alive.
        logger.debug("membership resolution failed; keeping the profile's school",
                     exc_info=True)
        return school


def filing_school_for_request(requested_school_id=None):
    """`(school_id, error)` for the caller of *this* request: the school a row it
    writes must be filed under.

    The one reader of the session for the write side, the way
    `check_subscription_write` is one reader for billing: the rule itself lives in
    ``app/services/school_membership.filing_school`` (pure, and pinned by its own
    guard file), and this wrapper exists so a route does not have to reassemble the
    four facts that decide it — the resolved school, the *home* school, the role and
    the user — from `g` each time, with the one mistake that matters being to pass
    the resolved school where the home school belongs.

    ``g.user_home_school_id`` is the profile's own school, kept beside the resolved
    one because the resolution needs both: the home school is who the teacher is on
    paper, the resolved school is where they are working now, and the rule that
    decides whether the second may be written to needs to tell them apart.
    """
    from app.services.school_membership import filing_school
    return filing_school(
        role=g.get("user_role"),
        user_id=g.get("user_id"),
        active_school_id=g.get("user_school_id"),
        home_school_id=g.get("user_home_school_id"),
        requested_school_id=requested_school_id,
    )


def _apply_session(data, token):
    g.user_id = data["user_id"]
    g.user_token = token
    g.user_email = data.get("email", "")
    g.user_name = data.get("name", "")
    g.user_role = data.get("role", "murid")
    # The profile's school — who this account is on paper — and then the school this
    # request is for. They are the same value for every role but the three that may
    # hold more than one membership, and both are kept because the write side has to
    # tell them apart (see `filing_school_for_request`).
    g.user_home_school_id = data.get("school_id")
    g.user_school_id = _resolved_school(token, data)
    g.user_class_id = data.get("class_id")
    g.user_status = data.get("status", "active")
    # Whether the password on this account is still the one the school printed. False
    # for a database that has not run migration 040 yet.
    g.must_change_password = bool(data.get("must_change_password"))
    # The UI preferences (theme, language, alert level) the user set on any device.
    # Empty for a database that has not run migration 036 yet.
    g.user_prefs = data.get("prefs") or {}


def set_session_prefs(token, prefs):
    """Keep the cached session in step with a preference just written.

    Without this the session cache serves the *old* choice for the rest of its
    TTL, so the very next page on the device that just changed the theme renders
    it back — the toggle appears to undo itself. Best-effort: a cache miss simply
    means the next request re-reads the profile.
    """
    if not token:
        return
    from app.utils.kv_cache import cache_get, cache_set
    cached = cache_get(_session_key(token))
    if not cached:
        return
    cached["prefs"] = prefs
    cache_set(_session_key(token), cached, _session_ttl())


def peek_identity():
    """Best-effort identity for the current request, from the cache only.

    The rate-limit hook runs in ``before_request``, i.e. *before*
    ``login_required`` has applied the session to ``g``. Reading
    ``g.get("user_id")`` there therefore always returned ``None``, so the hook's
    ``user_id or ip`` fell back to the IP for **every** request — including
    authenticated ones. Schools reach the internet through one NAT'd address,
    so a whole class ended up sharing a single 120 req/min bucket and got 429'd
    in bulk (measured: 61 of 221 requests from one IP with 44 users).

    Resolving the session here keys authenticated traffic on the user instead.

    Deliberately **cache-only**:

    * The hook must stay cheap; it runs on every request.
    * A request carrying a forged token must not be able to trigger Supabase
      lookups before any limit has been applied.

    A cache miss returns ``None`` so the caller falls back to its per-IP flood
    bucket. That costs at most one request per user per TTL window.
    """
    if getattr(g, "user_id", None):
        return g.user_id
    token = _extract_token()
    if not token:
        return None
    from app.utils.kv_cache import cache_get
    data = cache_get(_session_key(token))
    return (data or {}).get("user_id")


def invalidate_session(token):
    """Drop a cached session so the token stops working immediately (logout)."""
    if not token:
        return
    from app.utils.kv_cache import cache_delete
    cache_delete(_session_key(token))


def _change_password_exempt(path: str) -> bool:
    """Whether ``path`` stays open while a password change is due."""
    return any(path == p or (p.endswith("/") and path.startswith(p))
               for p in _CHANGE_PASSWORD_EXEMPT)


def login_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        token = _extract_token()
        if not token:
            return _unauthorized()
        try:
            _apply_session(_session_for(token), token)
        except Exception:
            # A provider access token can expire before this application's session.
            token = _refresh_token()
            if not token:
                return _unauthorized()
            g.user_token = token

        # Block pending users from accessing protected routes
        if g.get("user_status") == "pending":
            return redirect("/auth/activate?email={}&pending=1".format(g.user_email))

        # A password a school printed on a login card is a one-time password.
        # Until its owner replaces it, every page is closed — the same shape as
        # the pending branch above, and it is a *redirect* rather than a 403 on
        # purpose: the reader is not being refused, they are being sent to the
        # one page that lets them in.
        if g.get("must_change_password") and not _change_password_exempt(
                request.path):
            return redirect(CHANGE_PASSWORD_URL)

        # Session timeout check (idle + absolute)
        role = g.get("user_role")
        to = SESSION_TIMEOUTS.get(role, DEFAULT_SESSION_TIMEOUT)
        now = time.time()
        try:
            last_act = float(request.cookies.get("last_activity", "0"))
        except Exception:
            last_act = 0.0
        try:
            sess_start = float(request.cookies.get("session_start", "0"))
        except Exception:
            sess_start = 0.0

        # The idle clock can never predate the session it belongs to. This
        # cookie is only refreshed by an authenticated response, so a browser
        # that kept one from an earlier session arrives with a stale value —
        # and logging in does not overwrite it, which meant every re-login was
        # rejected on its very first request and the account stayed locked out
        # until the cookie expired 24h later. Signing in issues a fresh
        # session_start, so clamping to it gives a new login a fresh window.
        idle_base = max(last_act, sess_start)
        if idle_base > 0 and now - idle_base > to["idle_minutes"] * 60:
            return _expire_session(auth_error("session_idle", minutes=to["idle_minutes"]))
        if sess_start > 0 and now - sess_start > to["absolute_hours"] * 3600:
            return _expire_session(auth_error("session_absolute", hours=to["absolute_hours"]))
        return f(*args, **kwargs)

    return wrapper


def _expire_session(message):
    from flask import make_response

    g.session_expired = True
    response = make_response(_unauthorized(message))
    for key in ("access_token", "refresh_token", "session_start", "last_activity"):
        set_auth_cookie(response, key, "", max_age=0)
    return response


def _refresh_token():
    """Try to refresh Supabase session. Returns new access_token or None."""
    rt = request.cookies.get("refresh_token")
    if not rt:
        return None
    # The access token this refresh is *for*. A refresh is the same session with a
    # new token, so anything the session had chosen has to move with it — the active
    # school is kept server-side under the token, and re-keying it here is what stops
    # an hourly refresh from quietly returning a cross-school teacher to the school
    # their profile names (which is the school their next paper would be filed in).
    previous_token = _extract_token()
    try:
        supabase = get_auth_client()
        res = supabase.auth.refresh_session(rt)
        if not res or not res.session or not res.session.access_token:
            return None
        token = res.session.access_token
        g.user_id = res.user.id
        # Re-key the session's chosen school onto the new token **before** anything
        # below resolves a school against it. Carrying it afterwards left exactly one
        # request — this one — resolving a cross-school teacher into the school their
        # profile names, because the resolution reads the choice off the token it is
        # given and the new token had none yet; if that request was a save, that is
        # the school the paper went to.
        _carry_active_school(previous_token, token)
        g.user_email = res.user.email
        _meta = res.user.user_metadata or {}
        g.user_name = _meta.get("full_name", "")
        db = get_supabase()
        try:
            pd = db.table("profiles").select("*").eq("id", g.user_id).single().execute().data or {}
        except Exception:
            pd = {}
        # Same rule as `_fetch_session`: the profile is the name, Auth the fallback.
        if pd.get("full_name"):
            g.user_name = pd["full_name"]
        if pd:
            g.user_role = _normalize_role(pd.get("role", "murid"))
            g.user_home_school_id = pd.get("school_id") or res.user.user_metadata.get("school_id")
            if g.user_home_school_id == "None": g.user_home_school_id = None
            # The same resolution the cached-session path makes: a refreshed token
            # for a cross-school role must land in a verified membership, not in the
            # profile's home school — otherwise refreshing would be a way back into
            # a school a closure removed.
            g.user_school_id = _resolved_school(token, {
                "user_id": g.user_id, "role": g.user_role,
                "school_id": g.user_home_school_id})
            g.user_class_id = pd.get("class_id")
            if g.user_class_id in ("None", ""): g.user_class_id = None
            g.user_status = pd.get("status", "active")
            g.must_change_password = bool(pd.get("must_change_password"))
        else:
            meta = res.user.user_metadata
            g.user_role = _normalize_role(meta.get("role", "murid"))
            g.user_home_school_id = meta.get("school_id")
            if g.user_home_school_id == "None": g.user_home_school_id = None
            # The metadata branch resolves too, for the same reason: a database that
            # has not run a migration yet, or a profile row that could not be read,
            # must not be the door a cross-school teacher is returned home through.
            g.user_school_id = _resolved_school(token, {
                "user_id": g.user_id, "role": g.user_role,
                "school_id": g.user_home_school_id})
            g.user_class_id = meta.get("class_id")
            if g.user_class_id == "None": g.user_class_id = None
            g.user_status = "active"
            g.must_change_password = False
        g._new_access_token = token
        g._new_refresh_token = getattr(res.session, "refresh_token", None)
        return token
    except Exception:
        return None


def _carry_active_school(previous_token, token) -> None:
    """Move this session's chosen school onto its new token (and drop the old key).

    Best-effort by design: a cache miss simply means the next request resolves the
    school from the memberships, which is the same answer the choice was checked
    against. Nothing here decides access — the choice is only ever honoured while an
    active membership grants it (`school_membership.resolve_for_request`).
    """
    if not previous_token or not token or previous_token == token:
        return
    try:
        from app.services.school_membership import (clear_active_school,
                                                    get_active_school,
                                                    set_active_school)
        chosen = get_active_school(previous_token)
        if chosen:
            set_active_school(token, chosen)
        clear_active_school(previous_token)
    except Exception:
        logger.debug("could not carry the chosen school across a token refresh",
                     exc_info=True)


def _check_roles(user_role: str, allowed_roles: tuple) -> bool:
    """Check user role against allowed roles (supports both old and new names)."""
    normalized_user = _normalize_role(user_role)
    return normalized_user in allowed_roles or any(
        _normalize_role(r) == normalized_user for r in allowed_roles
    )


def role_required(*roles):
    normalized_allowed = tuple(
        _normalize_role(r) for r in roles
    )

    def decorator(f):
        @functools.wraps(f)
        @login_required
        def wrapper(*args, **kwargs):
            if not _check_roles(g.get("user_role", ""), normalized_allowed):
                if _wants_json():
                    return jsonify({"error": "Forbidden"}), 403
                # Their own home, not the login page: a reader who is signed in
                # and simply not allowed here should land somewhere useful.
                return redirect(dashboard_for(g.get("user_role")))
            return f(*args, **kwargs)

        return wrapper

    return decorator


# ── Shortcuts (new role names) ──────────────────
def super_admin_required(f):
    return role_required("super_admin")(f)


def admin_sekolah_required(f):
    return role_required("admin_sekolah")(f)


def guru_required(f):
    return role_required("guru")(f)


def murid_required(f):
    return role_required("murid")(f)


def school_official_required(f):
    """Either school official — kepala sekolah or wakil kepala sekolah."""
    return role_required(*OFFICIAL_ROLES)(f)


def principal_required(f):
    return role_required("principal")(f)


def vice_principal_required(f):
    return role_required("vice_principal")(f)


# ── Shortcuts (backward-compatible with old names) ──
def teacher_required(f):
    return role_required("teacher", "guru")(f)


def admin_required(f):
    return role_required("admin", "super_admin", "admin_sekolah")(f)


def teacher_or_admin_required(f):
    """The teacher workspace: a guru, the school admin, and the two officials.

    A head of school or their deputy is admitted here because the school may
    assign them a subject to teach (see `app/services/teacher_assignments.py`).
    Admission is not a widening of their power: every write behind this gate is
    bound by `assignments.SCOPED_ROLES` (the pairs they hold) and by
    `exam_access.can_manage_exam` (their own papers), so an official with no
    assignment can reach the workspace and do nothing in it.
    """
    return role_required("teacher", "admin", "guru", "admin_sekolah",
                         "principal", "vice_principal")(f)


def teacher_or_admin_sekolah_required(f):
    return role_required("guru", "admin_sekolah")(f)


def _unauthorized(message=None):
    """Send the caller back to the login page, saying why.

    A single blanket message made an expired session indistinguishable from a
    permissions problem: the user was told to "log in first" while logged in.
    Callers that know the reason (the two session-timeout checks) pass it.

    The message is an ``(id, en)`` pair from ``auth_messages``, because the page
    that shows it is rendered long before the language is known — it lives in
    ``localStorage``, which the server never sees. The login template renders
    whichever half the reader chose. An API caller gets the Indonesian half: its
    ``error`` field is a string and a client that reads it would get an array.
    """
    message = message or auth_error("session_required")
    if _wants_json():
        return jsonify({"error": first(message)}), 401
    flash(message, "error")
    # The door that matches the reader. On an idle or absolute timeout
    # ``_apply_session`` has already run, so the role is in hand; when the token
    # itself could not be resolved the URL being opened still says whose it was.
    if request.method == "GET" and request.endpoint == "admin.registration_request_detail":
        return redirect(url_for("auth.sign_in", next=request.full_path.rstrip("?")))
    if request.method == "GET" and request.endpoint == "scanmeet.events.detail":
        return redirect(url_for("auth.sign_in", next=request.path))
    return redirect(login_door_for(g.get("user_role"), request.path))


def _extract_token():
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]
    return request.cookies.get("access_token")


def subscription_write_required(f):
    """Decorator: blocks write access if school subscription is expired.
    Teachers/students/admins cannot create/update/delete data when expired.
    Read-only (GET) is always allowed."""
    @functools.wraps(f)
    @login_required
    def wrapper(*args, **kwargs):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return f(*args, **kwargs)
        allowed, msg = check_subscription_write()
        if not allowed:
            if _wants_json():
                return jsonify({"error": msg}), 403
            flash(msg, "error")
            ref = request.referrer or "/"
            return redirect(ref)
        return f(*args, **kwargs)
    return wrapper
