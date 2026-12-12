import os
import logging
import math as _math
import time
from datetime import datetime, timedelta, timezone
import click
from flask import Flask, g, request, jsonify, redirect, render_template, make_response
from flask_cors import CORS
from supabase import create_client, Client
from app.utils import query_meter
from app.utils.auth import login_required, super_admin_required
from app.utils.supabase_retry import RetryingClient

from app.config import get_config

DEFAULT_TZ_OFFSET = 7

_lru_cache = {}
_lru_cache_ttl = {}
_lru_max = 256


def cache_get(key, ttl=60):
    now = time.time()
    if key in _lru_cache and now - _lru_cache_ttl.get(key, 0) < ttl:
        return _lru_cache[key]
    return None


def cache_set(key, value):
    if len(_lru_cache) >= _lru_max:
        oldest = min(_lru_cache_ttl, key=_lru_cache_ttl.get)
        _lru_cache.pop(oldest, None)
        _lru_cache_ttl.pop(oldest, None)
    _lru_cache[key] = value
    _lru_cache_ttl[key] = time.time()


#: The age past which an entry in the page cache above cannot be a hit any more.
#: `cache_get(key, ttl)` compares the entry's **age** against the ttl the *caller*
#: passes, so nothing here records the ttl an entry was written under; 3600 s is
#: comfortably above the largest one any caller in this repository passes (300 s,
#: `ANALYTICS_TTL`/`REPORT_TTL`), and being generous is the safe direction — an
#: entry kept too long is a few kilobytes, an entry dropped too early is a cache
#: miss the weekly sweep invented.
PAGE_CACHE_MAX_AGE = 3600


def drop_expired_page_cache() -> int:
    """Remove page-cache entries that can no longer be a hit, and return how many.

    Called by the weekly sweep. Stated plainly: **this cache holds nothing today** —
    nothing imports these two functions, so every entry it has ever held was put
    there by a caller that no longer exists. It is swept anyway, for two reasons: the
    sweep's contract is "no process cache may grow without a reader", and a
    reintroduced caller would otherwise inherit a dictionary with no eviction path.
    """
    cutoff = time.time() - PAGE_CACHE_MAX_AGE
    dropped = 0
    for key in [k for k, stamped in _lru_cache_ttl.items() if stamped < cutoff]:
        _lru_cache.pop(key, None)
        _lru_cache_ttl.pop(key, None)
        dropped += 1
    return dropped


# served-commit:start
#
# What this *process* is serving, published so a deploy can ask it.
#
# `app/utils/build_info.py` reads the commit the code at this package's root was
# loaded from, once, and never again — so the value below is fixed until the
# process is replaced, which is exactly what "the reload took" means. Every other
# reading the deploy has describes the box (the checkout's `HEAD`, what the runner
# would do next), and all of them read perfectly well while the process answering
# is still running the previous release.
#
# It is published on `/health` because that is the machine endpoint: no session, no
# template, and the one path a post-release check can ask. `deploy/
# served_commit_gate.py` compares this with the commit the runner just merged, and
# `deploy/scangrade-deploy.sh` refuses (and quarantines) a release whose reload
# silently did nothing.
#
# The projection is deliberately narrower than `build_info.snapshot()`: the sha and
# when it was loaded are what a machine check needs, and `/health` is reachable
# without a session, so the commit's *message* — the part that can name unreleased
# work — is not published. `tests/unit/test_served_commit_gate.py` asserts that set,
# so a field added here has to be a decision rather than a widening.
#
# The fence's name is spelled here and in `deploy/served_commit_gate.py`'s
# `REPORTER_MARKER`, and the two are held together by that same test: the gate asks
# a release's own file whether it ships this block, because only then is an app that
# cannot name a commit evidence that the reload did not take, rather than an older
# release that simply predates the reading.
def served_commit():
    from app.utils import build_info
    reading = build_info.snapshot()
    return {
        "available": bool(reading.get("available")),
        "reason_key": reading.get("reason_key"),
        "commit": reading.get("commit"),
        "full_commit": reading.get("full_commit"),
        "loaded_at": reading.get("loaded_at"),
    }
# served-commit:end


# ── the rest of the box's workers ────────────────────────────────────────────
#
# `served_commit` above is one worker's answer, and `/health` is answered by
# whichever worker the connection reached — so a box where one worker cannot read
# its own checkout looked exactly like a healthy one, once per sample. That is not
# hypothetical: one worker in three answered `unreadable` for two days while every
# page kept serving.
#
# `app/utils/commit_readers.py` collects each worker's frozen reading into a marker
# at import, so this route can count them in one request: how many named a commit,
# how many could not and why, whether they named the *same* commit (a reload that
# landed in some of them is the other half of "mixed"), and how many are missing
# against `GUNICORN_WORKERS`.
#
# The site stays 200 and keeps `status: "ok"` when this block says `mixed`: a blind
# worker needs a restart, not an outage, and a health endpoint that takes the box
# out of rotation for a bookkeeping fault is a worse failure than the one it
# reports. Nothing new is published about the release either — the sha and a reason
# are what `served_commit` already carries publicly; the commit's subject is not.
#: What `/health` publishes about the box's workers: a projection rather than the
#: service's own dict, for the same reason `served_commit` is one. The marker
#: directory is a path on this host and is nobody's business, and a field added to
#: `commit_readers.state()` from here on has to be a decision rather than a
#: widening. `tests/unit/test_commit_readers.py` asserts this exact set.
COMMIT_READERS_FIELDS = ("key", "seen", "blind", "commits", "reasons", "skipped",
                         "expected", "unregistered", "detail")


def commit_readers_state() -> dict:
    """The workers this request did not reach, counted from their own markers."""
    try:
        from app.utils import build_info, commit_readers
        reading = commit_readers.state(repo=build_info.CODE_ROOT)
    except Exception as exc:  # a reading the endpoint cannot take is not a 500
        reading = {"key": "unmeasured", "detail": "%s: %s" % (type(exc).__name__, exc)}
    return {field: reading.get(field) for field in COMMIT_READERS_FIELDS}


def _configure_backends(app, cfg):
    supabase: Client = create_client(cfg.SUPABASE_URL, cfg.SUPABASE_SERVICE_KEY)
    # Wrapped, so a keep-alive connection the server has already closed is retried
    # instead of reaching a view as `Server disconnected` — see app/utils/supabase_retry.py.
    app.extensions["supabase"] = RetryingClient(supabase)
    app.extensions["supabase_auth"] = create_client(cfg.SUPABASE_URL, cfg.SUPABASE_ANON_KEY)


def create_app(env=None, *, worker_only=False):
    app = Flask(__name__, static_folder=None if worker_only else "static")
    cfg = get_config(env)
    app.config.from_object(cfg)
    cfg.validate()

    # ── the code being served must be the code of its own commit ─────────────
    #
    # A checkout can hold a path the commit it is on cannot produce — a blob
    # committed around its own `.gitattributes` filter, which this project shipped
    # once as 108 carriage returns inside `app/routes/admin_sekolah.py`. Every
    # checkout of that commit reads the path as modified for ever, so the release
    # can neither be merged nor explained while the site keeps answering 200.
    #
    # Asked of the app about to serve, not only of the deploy's probe, and that is
    # the difference from the armament check below: a release refused there keeps
    # the previous commit up, but the same state in a *serving* process is code
    # nobody can reconcile with the commit it reports — and silence about that is
    # exactly how the box stayed stuck for hours. Only measured evidence refuses;
    # see `app/utils/checkout_integrity.py` for why a hand edit, an untracked file
    # and a box with no git do not take the site down.
    #
    # The exception is the scan *cap* — the one refusal that is the absence of a
    # measurement rather than a measurement — and it is granted by
    # `dev_allowance`, which needs the variable **and** a config that is neither
    # `IS_PRODUCTION` nor the probe. Without it a checkout with more files in flight
    # than `SCAN_LIMIT` cannot construct the app, so the suite that would prove the
    # change green cannot run in place and the workaround is a linked worktree.
    # The waiver prints `ALLOWED_MARKER`, so a permitted run never reads as a clean
    # one, and a `ProductionConfig` app can never be the one that is permitted.
    from app.utils import checkout_integrity

    _unreproducible = checkout_integrity.unreproducible_reason(
        allow_unmeasured=checkout_integrity.dev_allowance(app.config))
    if _unreproducible:
        message = (
            f"{checkout_integrity.MARKER}: refusing to serve a checkout its own "
            f"commit cannot reproduce.\n"
            f"{_unreproducible}\n"
            f"The code this process would serve is not the code of the commit it "
            f"would report, so it does not serve at all."
        )
        print(message)
        raise SystemExit(1)

    # ── the deploy's probe is refused when this box cannot check a release ────
    #
    # A runner that is an installed *copy* of an older deploy script cannot judge
    # itself (nothing inside it can apply the checkout's logic to itself), and the
    # one thing on that box which is guaranteed to be the new commit is the app the
    # copy is about to reload. So the probe that proves the new commit constructs
    # also asks whether the runner staging it is armed — and answers by refusing,
    # which fails the release and leaves the previous commit serving.
    #
    # Only the probe asks: `DEPLOY_PROBE` is set by the deploy's construct gate and
    # by nothing else, so gunicorn constructing the same app never reaches this.
    # The report goes to stderr AND stdout because the probe captures both, and it
    # carries MARKER so the journal names the runner rather than a Python fault.
    # See app/utils/armament.py for why the answer comes from the shell checker
    # that already exists instead of a second implementation here.
    if app.config.get("DEPLOY_PROBE"):
        from app.utils import armament

        _reason = armament.unarmed_reason()
        if _reason:
            message = (
                f"{armament.MARKER}: refusing to be deployed by an unarmed runner.\n"
                f"{_reason}\n"
                f"This box cannot check a release, so the release must not be kept.\n"
                f"Fix the runner once, as root: bash "
                f"{armament.REPO_ROOT / 'deploy' / 'arm-auto-deploy.sh'}"
            )
            print(message)
            raise SystemExit(1)

    # Behind nginx every request arrives from the proxy's address, so without
    # this the client IP is 127.0.0.1 for everyone. That silently breaks per-IP
    # rate limiting (all users share one bucket), audit logging, and anti-cheat
    # device-mismatch detection. Only enabled when the config declares a trusted
    # proxy, so a directly-reachable instance can't have X-Forwarded-For spoofed.
    _proxy_hops = int(app.config.get("TRUSTED_PROXY_HOPS", 0) or 0)
    if _proxy_hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=_proxy_hops,
            x_proto=_proxy_hops,
            x_host=_proxy_hops,
            x_port=_proxy_hops,
        )
        app.logger.info("ProxyFix enabled (trusting %d proxy hop(s) of X-Forwarded-For)", _proxy_hops)

    # Structured logging
    from app.utils.logger import setup_logging
    setup_logging(app)

    if worker_only:
        # The reconciler needs the same validated config and database client,
        # not HTTP routes, browser middleware or the web app's schedulers.
        _configure_backends(app, cfg)
        return app

    # Sentry initialization
    if cfg.SENTRY_DSN:
        try:
            import sentry_sdk
            from sentry_sdk.integrations.flask import FlaskIntegration
            sentry_sdk.init(
                dsn=cfg.SENTRY_DSN,
                environment=cfg.SENTRY_ENVIRONMENT,
                integrations=[FlaskIntegration()],
                traces_sample_rate=0.1,
            )
            sentry_sdk.set_tag("app", "scangrade")
            sentry_sdk.set_tag("version", cfg.APP_VERSION)
            app.logger.info("Sentry initialized for %s", cfg.SENTRY_ENVIRONMENT)
        except Exception as e:
            app.logger.warning("Sentry init failed: %s", e)

    # Flask-Limiter (rate limiting ΓÇö uses memory:// by default, Redis if explicitly configured)
    try:
        from flask_limiter import Limiter
        from flask_limiter.util import get_remote_address
        from app.utils import rate_limiter as rl_module

        # The storage, decided in this order: a config that *names* it (a test
        # config names "memory://") is obeyed outright and the environment is not
        # consulted — otherwise `REDIS_URL` from the checkout's own `.env` overrode
        # the test config's explicit "" and every construct spent four seconds
        # failing to reach a Redis the tests never use. Otherwise the configured
        # Redis is used when it answers, and memory:// when it does not.
        named = getattr(cfg, "RATELIMIT_STORAGE_URI", "")
        redis_url = ""
        if named:
            storage_uri = named
        else:
            redis_url = cfg.REDIS_URL or os.environ.get("REDIS_URL", "")
            storage_uri = redis_url or "memory://"
            if redis_url:
                try:
                    from redis import Redis
                    r = Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=5)
                    r.ping()
                    storage_uri = redis_url
                    r.close()
                    app.logger.info("Redis connected for Flask-Limiter")
                except Exception as e:
                    storage_uri = "memory://"
                    app.logger.warning("Redis not available for Flask-Limiter (%s) — falling back to memory://", e)

        limiter = Limiter(
            app=app,
            key_func=get_remote_address,
            storage_uri=storage_uri,
            default_limits=[],
        )
        app.extensions["limiter"] = limiter
        # Adopted rather than assigned: the views decorated at import time hold only
        # a weak proxy to a limiter, so replacing this without keeping the old one
        # alive leaves every one of them dead on the next request (see
        # rate_limiter._limiters).
        rl_module.remember_limiter(limiter)

        app.config["RATELIMIT_ENABLED"] = True
        app.config["REDIS_URL"] = redis_url
        app.logger.info("Flask-Limiter initialized (storage: %s)", storage_uri.split("@")[-1] if "@" in storage_uri else storage_uri)
    except ImportError:
        app.logger.info("Flask-Limiter not installed")
    except Exception as e:
        app.logger.warning("Flask-Limiter init failed: %s", e)

    CORS(
        app,
        origins=[
            "http://localhost:5000",
            "http://localhost:3000",
            f"https://{cfg.NGROK_DOMAIN}" if cfg.NGROK_DOMAIN else "",
        ],
        supports_credentials=True,
    )

    _configure_backends(app, cfg)

    _register_blueprints(app)
    _register_legacy_admin_urls(app)
    _register_error_handlers(app)
    _register_request_logging(app)
    _register_performance_middleware(app)
    _register_rate_limiter(app)
    _register_csrf_protection(app)

    import json as _json

    @app.template_filter("from_json")
    def from_json_filter(val):
        if val is None:
            return None
        if isinstance(val, (dict, list)):
            return val
        if isinstance(val, str):
            try:
                return _json.loads(val)
            except (TypeError, ValueError):
                return None
        return val

    @app.template_filter("tz")
    def tz_format_filter(val, fmt="%d %b %Y %H:%M"):
        if not val:
            return "-"
        try:
            if isinstance(val, str):
                for fmt_in in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                    try:
                        dt = datetime.strptime(val, fmt_in)
                        break
                    except ValueError:
                        continue
                else:
                    return val[:16].replace("T", " ")
            elif isinstance(val, datetime):
                dt = val
            else:
                return str(val)
            offset = getattr(g, "tz_offset", DEFAULT_TZ_OFFSET)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone(timedelta(hours=offset)))
            return dt.strftime(fmt)
        except Exception:
            return str(val)[:16] if val else "-"

    @app.template_filter("tz_short")
    def tz_short_filter(val):
        offset = getattr(g, "tz_offset", DEFAULT_TZ_OFFSET)
        sign = "+" if offset >= 0 else ""
        return f"UTC{sign}{offset}"

    app.jinja_env.globals["cos"] = _math.cos
    app.jinja_env.globals["sin"] = _math.sin

    # The topbar's trail. Structure in the module (which crumbs a path has, where
    # each points, which one is the page being read) and the words in the template
    # beside every other string the reader sees — see `app/utils/breadcrumbs.py`.
    from app.utils.breadcrumbs import trail as _breadcrumb_trail
    app.jinja_env.globals["breadcrumb_trail"] = _breadcrumb_trail

    from app.utils.csrf import generate_csrf_token, csrf_required
    from app.utils.auth import login_required
    app.jinja_env.globals["csrf_token"] = generate_csrf_token

    def get_demo_settings():
        """Return demo settings dict, cached per request via g."""
        from flask import g as flask_g
        if hasattr(flask_g, '_demo_settings'):
            return flask_g._demo_settings
        try:
            supabase = app.extensions["supabase"]
            data = supabase.table("school_settings").select("demo_settings").eq("id", 1).single().execute().data or {}
            result = data.get("demo_settings") or {}
        except Exception:
            result = {}
        flask_g._demo_settings = result
        return result
    app.jinja_env.globals["get_demo_settings"] = get_demo_settings

    # Which demo items a page renders, in the order the super admin arranged
    # them. Exposed as one global so `/demo` and the landing page cannot read the
    # blob differently — see `app/services/demo_settings.py` for why that matters.
    from app.services.demo_settings import (
        demo_items as _demo_items,
        demo_link_on as _demo_link_on,
        demo_order as _demo_order,
    )
    app.jinja_env.globals["demo_items"] = _demo_items
    # The settings page needs the *unfiltered* order, because it is where a
    # switched-off item is switched back on — `demo_items` would hide its own row.
    app.jinja_env.globals["demo_order"] = _demo_order
    # The `Demo` link has no row of its own; it follows the master toggle.
    app.jinja_env.globals["demo_link_on"] = _demo_link_on

    def get_whatsapp_number():
        from flask import g as flask_g
        if hasattr(flask_g, '_whatsapp_number'):
            return flask_g._whatsapp_number
        try:
            supabase = app.extensions["supabase"]
            data = supabase.table("school_settings").select("whatsapp_number").eq("id", 1).single().execute().data or {}
            result = data.get("whatsapp_number", "")
        except Exception:
            result = ""
        flask_g._whatsapp_number = result
        return result
    app.jinja_env.globals["get_whatsapp_number"] = get_whatsapp_number

    def get_school_features(school_id=None):
        """Feature flags for a school (whiteboard_enabled, …).

        A shared row, not a per-request one: it is identical for every student
        and teacher in the school, and a student page reads it on every load, so
        a school was paying one round-trip per page view for the same JSON.

        The dict this replaced was keyed by `id(request)` and never cleared — it
        grew for the life of the worker, and CPython reusing a request object's
        address could have served a request another request's features.
        """
        from app.utils.req_cache import school_features
        sid = school_id or getattr(g, "user_school_id", None)
        return school_features(sid) if sid else {}
    app.jinja_env.globals["get_school_features"] = get_school_features

    def active_assessment_period():
        """The school's running assessment period, or None.

        A template global because the answer is one row per school per request and
        three different areas read it: a teacher marking a paper, a pupil reading
        their list, a head reading a report. Reaching it through each page's own
        route would be three places that could disagree about which period is
        running — and disagreeing about that is exactly what makes the teacher's
        page and the pupil's list name different periods for the same paper.
        """
        sid = getattr(g, "user_school_id", None)
        if not sid:
            return None
        try:
            from app.services import assessment_periods
            from app.utils.auth import get_supabase
            return assessment_periods.active_period(get_supabase(), sid)
        except Exception:                                      # noqa: BLE001
            return None
    app.jinja_env.globals["active_assessment_period"] = active_assessment_period

    # Stylesheet URLs carry a content hash. nginx serves /static/ with
    # `immutable, max-age=31536000`, which is right for a phone on a weak
    # signal — but a stylesheet that keeps its URL is then never re-fetched, so
    # an edit to it would reach only browsers that had never loaded it. See
    # app/utils/asset_version.py.
    from app.utils.asset_version import asset_v
    app.jinja_env.globals["asset_v"] = asset_v

    # Question types, so a template branches on the *family* of a question rather
    # than on a comparison with the one type it was written for. That comparison is
    # how a page decides a new objective type is an essay — it is not the type the
    # page knows, so it must be an essay — and then renders a canvas for a
    # true/false question and shows the pupil no way to answer it. The names live in
    # app/services/question_types.py; these are the four doors a page needs (see the
    # module docstring).
    from app.services.question_types import (
        describe_answer, grade_answer, is_essay, is_objective, part_factor,
        partial_credit, pgk_review, public_options, question_kind, vocabulary,
    )
    # A report used to decide "is this answer right" with its own comparison of
    # letters, which cannot express a matching answer at all and marks every one
    # of them wrong. The grader is the same object the score comes from.
    app.jinja_env.globals["q_correct"] = grade_answer
    app.jinja_env.globals["q_is_objective"] = is_objective
    app.jinja_env.globals["q_is_essay"] = is_essay
    app.jinja_env.globals["q_kind"] = question_kind
    app.jinja_env.globals["q_answer_text"] = describe_answer
    app.jinja_env.globals["q_public_options"] = public_options
    # The pupil's essay as text, from whichever shape the answer was stored in.
    # The marking page used `student_text[:300]` and the queue `text[:100]`, so a
    # teacher marked a preview of a paper the database held in full; one reader,
    # and no surface truncates it on the way to a marker (see the module).
    from app.services.essay_text import essay_answer_text
    app.jinja_env.globals["essay_answer_text"] = essay_answer_text
    from app.services.essay_ink import essay_ink_parts
    app.jinja_env.globals["essay_ink_parts"] = essay_ink_parts
    # The subject a paper is for. `exams.subject` is a legacy text column the
    # builder no longer writes, so a sheet that read `exam.get('subject', '-')`
    # printed the literal word `None` — `.get`'s default only covers an absent
    # key, and the key is present with a null value. One resolver, so the exam
    # sheet, the report card and the pupil's PDF cannot disagree.
    from app.services.subject_lookup import display_name as _subject_name, \
        label as _subject_label
    app.jinja_env.globals["subject_label"] = _subject_label
    app.jinja_env.globals["subject_name"] = _subject_name
    # A complex multiple choice answer judged statement by statement, for the pupil
    # reviewing a released paper and the teacher reviewing the same paper. One
    # builder for both, so the two screens cannot describe one answer differently.
    app.jinja_env.globals["q_pgk_review"] = pgk_review
    # The mark scheme, for a page that shows what a question earned. These are the
    # same functions the score is computed with, so a report cannot show a
    # different number from the one it was added up from — which is exactly what a
    # second implementation here would eventually do.
    app.jinja_env.globals["q_part_factor"] = part_factor
    app.jinja_env.globals["q_partial_credit"] = partial_credit
    # The pages that classify a question in JavaScript get the names from here
    # rather than writing their own list, which is how a Python change and a
    # JavaScript change stop meaning the same thing.
    app.jinja_env.globals["q_vocabulary"] = vocabulary
    # The measurement vocabulary — the four education frameworks and the cognitive
    # levels a kisi-kisi is written in. A page that offers "which analysis?" and a
    # page that lets a teacher label a question must offer the same four and the
    # same six, so both read them from app/services/analysis_frameworks.py rather
    # than each writing a list that drifts from the other.
    from app.services.analysis_frameworks import (
        bands_payload, catalogue, levels_payload,
    )
    app.jinja_env.globals["frameworks_catalogue"] = catalogue
    app.jinja_env.globals["cognitive_levels"] = levels_payload
    app.jinja_env.globals["cognitive_bands"] = bands_payload

    def q_any_essay(types):
        """Does this exam contain a question a teacher has to mark by hand?

        A page asking "does this exam have essays" used to ask it with a list of
        the three essay names, which is a list that stops being right the moment a
        fourth exists — and reads as an essay icon for a true/false question.
        """
        return any(is_essay(value) for value in (types or []))

    app.jinja_env.globals["q_any_essay"] = q_any_essay

    # How long a paper may run, read the same way on every page. `duration_minutes`
    # of 0 is the teacher's *Tak terbatas / Unlimited*, and four pages read that one
    # column four different ways — the exam list as 60 minutes, the dashboard as
    # "0 min", the builder's form as a selected 60-minute option, and the exam paper
    # correctly, in JavaScript of its own. `exam_window.duration_facts` is that one
    # reading; a page that decides for itself what the sentinel means is how the
    # fifth copy gets written.
    from app.utils.exam_window import duration_facts
    app.jinja_env.globals["duration_facts"] = duration_facts

    @app.template_global()
    def school_favicon(school_info=None):
        """Generate a simple SVG favicon from school initials or default."""
        if school_info and school_info.get("logo_url"):
            return school_info["logo_url"]
        name = (school_info or {}).get("name", "SG")
        initials = "".join(w[0] for w in name.split()[:2]).upper()[:2] if len(name.split()) > 1 else name[:2].upper()
        color = "#4338CA"
        return f"data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='6' fill='{color}'/><text x='16' y='22' text-anchor='middle' font-size='16' font-weight='bold' fill='white'>{initials}</text></svg>"

    @app.template_global()
    def greeting():
        offset = getattr(g, "tz_offset", DEFAULT_TZ_OFFSET)
        from datetime import timedelta, timezone as _tz
        now = datetime.now(_tz(timedelta(hours=offset)))
        h = now.hour
        if 5 <= h < 11:
            return "pagi"
        elif 11 <= h < 15:
            return "siang"
        elif 15 <= h < 18:
            return "sore"
        else:
            return "malam"

    @app.template_global()
    def greeting_en():
        offset = getattr(g, "tz_offset", DEFAULT_TZ_OFFSET)
        from datetime import timedelta, timezone as _tz
        now = datetime.now(_tz(timedelta(hours=offset)))
        h = now.hour
        if 5 <= h < 11:
            return "morning"
        elif 11 <= h < 15:
            return "afternoon"
        elif 15 <= h < 18:
            return "evening"
        else:
            return "evening"

    @app.route("/")
    def index():
        token = request.cookies.get("access_token")
        if token:
            try:
                user = app.extensions["supabase_auth"].auth.get_user(token)
                from app.utils.auth import get_supabase
                db = get_supabase()
                try:
                    profile = db.table("profiles").select("role").eq("id", user.user.id).single().execute()
                    role = profile.data.get("role", "murid")
                except Exception:
                    role = user.user.user_metadata.get("role", "murid")
                redirect_map = {"super_admin": "/super-admin/dashboard", "admin_sekolah": "/admin-sekolah/dashboard", "guru": "/teacher/dashboard", "murid": "/student/dashboard"}
                return redirect(redirect_map.get(role, "/student/dashboard"))
            except Exception:
                pass
        # No language argument: English is base.html's default for every page, so
        # asking for it here would be a second source of truth — and the one that
        # could silently disagree. The toggle writes `sg_lang`, so a visitor who
        # picks Indonesian keeps it across the whole app.
        # The one figure the landing page prints that is a *behaviour* rather than a
        # measurement: the countdown the exam screen gives before it records an
        # absence. Read from the constant the screen counts with, the same way the
        # student tutorial reads it — a page that promises a number it does not count
        # with is how this class of drift reads.
        from app.services.anti_cheat_service import AWAY_GRACE_SECONDS
        resp = make_response(render_template("landing.html",
                                             away_grace_seconds=AWAY_GRACE_SECONDS))
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        return resp

    @app.route("/demo")
    def demo_page():
        return render_template("demo.html")

    @app.route("/tutorial/guru")
    def tutorial_guru():
        return render_template("tutorial_guru.html")

    @app.route("/tutorial/admin-sekolah")
    def tutorial_admin():
        return render_template("tutorial_admin_sekolah.html")

    @app.route("/tutorial/murid")
    def tutorial_murid():
        # Default anti-cheat values (dapat diubah admin di pengaturan sekolah)
        ac = {
            "penalty_per_violation": 5,
            "max_violations": 5,
            "auto_submit_on_max": True,
        }
        try:
            supabase = app.extensions["supabase"]
            exam_sample = supabase.table("exams").select("penalty_per_violation,max_violations,auto_submit_on_max").limit(1).execute()
            if exam_sample.data:
                ac.update({k: v for k, v in exam_sample.data[0].items() if v is not None})
        except Exception:
            pass
        # The countdown the exam screen gives before it records an absence, named
        # here with the same two constants the screen counts with — a tutorial is
        # where a student forms the expectation the exam then has to meet.
        from app.services.anti_cheat_service import AWAY_GRACE_CHANCES, AWAY_GRACE_SECONDS
        return render_template("tutorial_murid.html", ac=ac,
                               away_grace_seconds=AWAY_GRACE_SECONDS,
                               away_grace_chances=AWAY_GRACE_CHANCES)

    @app.route("/health")
    def health():
        from app.utils.rate_limiter import get_redis_status
        redis_info = get_redis_status()
        return jsonify({
            "status": "ok",
            "supabase": "connected",
            "redis": redis_info,
            "workers": os.environ.get("GUNICORN_WORKERS", "1"),
            "cache_size": len(_lru_cache),
            "uptime_ms": int((time.time() - app._start_time) * 1000) if hasattr(app, '_start_time') else 0,
            # The commit this process is serving — see `served_commit` above. The
            # post-release check in `deploy/scangrade-deploy.sh` compares it with the
            # commit it just merged, so a reload that silently did nothing is refused
            # instead of serving stale code behind gates that describe the wrong release.
            "commit": served_commit(),
            # And the same reading for the workers that did not answer this request —
            # `commit_readers_state` above. `key: "mixed"` is the sentence a single
            # sample could never produce.
            "commit_readers": commit_readers_state(),
        })

    @app.route("/monitor")
    @login_required
    def monitor_page():
        """Simple server monitoring page ΓÇö reads /var/log/scangrade-monitor.log."""
        log_path = "/var/log/scangrade-monitor.log"
        lines = []
        if os.path.exists(log_path):
            try:
                with open(log_path, "r") as f:
                    raw = f.readlines()
                lines = [l.strip() for l in raw if l.strip() and "ALERT" not in l][-200:]
            except Exception:
                pass
        return render_template("monitor.html", log_lines=lines)

    @app.route("/debug/exam/<exam_id>")
    @login_required
    def debug_exam(exam_id):
        try:
            supabase = app.extensions["supabase"]
            exam = supabase.table("exams").select("id,title,status,is_published,school_id,teacher_id,class_ids,start_at").eq("id", exam_id).single().execute().data
            if not exam:
                return jsonify({"error": "not found"}), 404
            teacher_id = exam.get("teacher_id", "")
            school_id = exam.get("school_id", "")
            if g.user_id != teacher_id and g.get("user_school_id") != school_id and g.get("user_role") not in ("admin_sekolah", "super_admin"):
                return jsonify({"error": "forbidden"}), 403
            return jsonify({k: str(v) if not isinstance(v, (bool, int, float, list, dict)) and v is not None else v for k, v in exam.items()})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    app._start_time = time.time()

    # Both loops run a pass as soon as they start, and the retention one purges.
    # Constructing the app must not mutate data, so callers that only need an app
    # object (the test suite, the deploy smoke test) turn this off.
    if app.config.get("START_BACKGROUND_SCHEDULERS", True):
        # Start background cleanup scheduler
        try:
            from app.services.cleanup_service import start_cleanup_scheduler
            start_cleanup_scheduler(interval=1800)
        except Exception as e:
            app.logger.warning("Failed to start cleanup scheduler: %s", e)

        # Start data retention scheduler (daily purge)
        try:
            from app.services.data_retention_service import start_retention_scheduler
            # Pass the app so the purge loop can push an application context.
            start_retention_scheduler(interval=86400, app=app)
        except Exception as e:
            app.logger.warning("Failed to start retention scheduler: %s", e)

        # Close sittings whose deadline has passed. Until this existed the only
        # thing that ended a sitting was the exam page's own countdown, so a
        # browser that closed at minute 59 left the row a `draft` forever — not a
        # submission, so absent from the teacher's list, the analysis and the
        # exam's statistics. The arithmetic is `exam_window`'s and the write is
        # `finish_sitting`'s, so a clock-closed paper is recorded like any other.
        try:
            from app.services.deadline_service import start_deadline_scheduler
            start_deadline_scheduler(
                interval=app.config.get("DEADLINE_SWEEP_INTERVAL_SECONDS"), app=app)
        except Exception as e:
            app.logger.warning("Failed to start deadline sweep: %s", e)

        # Re-derive every exam's assessment-period tag once a day. The doors keep the
        # tags current for everything the app writes, but a tag written by SQL — or by
        # any path around a door — is invisible to both, and a report grouped by period
        # then counts a paper under the wrong period. Same rule as the doors, on a timer.
        try:
            from app.services.period_reconcile_service import (
                start_period_reconcile_scheduler)
            start_period_reconcile_scheduler(
                interval=app.config.get("PERIOD_RECONCILE_INTERVAL_SECONDS"), app=app)
        except Exception as e:
            app.logger.warning("Failed to start period reconcile sweep: %s", e)

        # Roll the platform's own traffic counters into the summary tables. Same
        # shape as the loops above — a daemon thread in each worker, started here
        # and only here — because this app has no Celery beat process and nothing
        # depends on one (see `docs/features/analytics-dashboard.md`). It flushes
        # its own worker's buffer, which is the arithmetic being done correctly:
        # three workers carry three disjoint shares of the same hour.
        try:
            from app.services.traffic_rollup_service import start_rollup_scheduler
            start_rollup_scheduler(
                interval=app.config.get("TRAFFIC_ROLLUP_INTERVAL_SECONDS"), app=app)
        except Exception as e:
            app.logger.warning("Failed to start traffic rollup: %s", e)

        # The weekly cache sweep: expired process-cache entries and the Redis keys
        # in this app's own namespace that have no expiry at all. It stands down
        # while a sitting is in progress — the full reasoning is in
        # app/services/cache_maintenance_service.py, and the short version is that
        # clearing a school's cached rows mid-exam costs a round-trip per row for
        # every pupil in it.
        try:
            from app.services.cache_maintenance_service import (
                start_cache_sweep_scheduler)
            start_cache_sweep_scheduler(app=app)
        except Exception as e:
            app.logger.warning("Failed to start cache sweep: %s", e)

        # Start the deploy-staleness alert loop. It mails the super admins when the
        # runner falls behind the checkout, so staleness is noticed the day it
        # happens instead of the day somebody opens the status page. It never
        # sends on a box it cannot read (a laptop, an unreadable runner) and never
        # sends twice for the same reading, so starting it is always safe.
        try:
            from app.services.deploy_alert_service import start_deploy_alert_scheduler
            start_deploy_alert_scheduler(
                interval=app.config.get("DEPLOY_ALERT_INTERVAL_SECONDS"), app=app)
        except Exception as e:
            app.logger.warning("Failed to start deploy alert scheduler: %s", e)

        # ScanMeet's media housekeeping. Two jobs, both restart-safe because both
        # read a table rather than a variable: retry a room deletion that failed
        # (`live_cleanup`), and park a session whose room has vanished
        # (`live_reconcile`).
        #
        # Started on the *credentials*, not on the two feature flags. That was the
        # release-blocking deadlock the review found in 421d0e1: a failed
        # `delete_room` is recorded, then a teacher revokes ScanMeet, and the only
        # worker that could finish the deletion is never started — so the room keeps
        # carrying pupil video while the debt waits for a switch nobody is going to
        # turn back on. The flags still gate creation, sessions and tokens, which
        # every route checks by itself. A box with no LiveKit credentials (today's
        # production) starts no thread at all.
        try:
            from app.services import live_policy
            if live_policy.client_ready(app.config):
                from app.services.live_cleanup import start_cleanup_scheduler
                start_cleanup_scheduler(
                    interval=app.config.get("SCANMEET_CLEANUP_INTERVAL_SECONDS"),
                    app=app)
        except Exception as e:
            app.logger.warning("Failed to start ScanMeet cleanup: %s", e)

    # CLI commands
    @app.cli.command("purge-data")
    def purge_data_command():
        """Manual trigger for data retention purge (soft-delete old records)."""
        from app.services.data_retention_service import purge_all
        result = purge_all()
        click.echo(f"Purge complete: {result}")

    @app.cli.command("export-user")
    @click.argument("user_id")
    def export_user_command(user_id):
        """Export all data for a given user_id."""
        from app.services.data_retention_service import export_user_data
        import json
        data = export_user_data(user_id)
        click.echo(json.dumps(data, indent=2, default=str))

    @app.cli.command("scanmeet-maintenance")
    def scanmeet_maintenance_command():
        """One ScanMeet housekeeping pass: drain cleanup debt, reconcile rooms.

        The same pass the scheduler runs on its own loop, for an operator at a
        console — and the only way to drain the queue on a box whose feature
        flags have since been switched off.
        """
        import json
        from app.services.live_cleanup import run_once
        click.echo(json.dumps(run_once(app), indent=2, default=str))

    return app


def _register_legacy_admin_urls(app):
    """One rule per moved admin URL: a 308 to the page that owns it now.

    Deliberately unguarded. Where a URL lives is not a permission, and the page
    it lands on carries its own guard — which also makes the redirect correct for
    whichever role follows it: a school admin sent to `/super-admin/dashboard` is
    bounced on to `/admin-sekolah/dashboard` by `role_required`, the same place
    their own bookmark would have taken them.

    The query string is carried over. A permanent redirect that silently drops
    `?page=3` lands the reader on a page that looks fine and is the wrong one.
    """
    from app.utils.legacy_urls import LEGACY_ADMIN_PAGES, legacy_endpoint

    def _mover(target):
        def move():
            query = request.query_string.decode()
            return redirect(target + ("?" + query if query else ""), code=308)
        return move

    for old, new in LEGACY_ADMIN_PAGES.items():
        app.add_url_rule(old, legacy_endpoint(old), _mover(new), methods=["GET"])


def _register_blueprints(app):
    from app.routes.auth import auth_bp
    from app.routes.exam import exam_bp
    from app.routes.admin import admin_bp
    from app.routes.teacher import teacher_bp
    from app.routes.student import student_bp
    from app.routes.api import api_bp
    from app.routes.publish import publish_bp
    from app.routes.webhook import webhook_bp
    from app.routes.admin_sekolah import admin_sekolah_bp
    from app.routes.membership_routes import (membership_bp,
                                              teacher_membership_bp)
    from app.routes.principal import principal_bp
    from app.routes.tools import tools_bp
    from app.routes.super_admin import super_bp
    from app.routes.public import public_bp
    from app.routes.guide import guide_bp
    from app.routes.students import student_bp as students_bp
    from app.routes.media import media_bp
    from app.routes.seb import seb_bp
    from app.routes.live import live_bp, live_ui_bp
    from app.routes.scanmeet import scanmeet_bp
    from app.routes.live_webhook import live_webhook_bp
    from app.routes.scanmeet_attendance import attendance_bp as scanmeet_attendance_bp

    app.register_blueprint(super_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(guide_bp, url_prefix="/guide")
    app.register_blueprint(students_bp)
    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(exam_bp, url_prefix="/exam")
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(teacher_bp, url_prefix="/teacher")
    app.register_blueprint(student_bp, url_prefix="/student")
    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(publish_bp, url_prefix="/publish")
    app.register_blueprint(webhook_bp, url_prefix="/webhook")
    app.register_blueprint(admin_sekolah_bp, url_prefix="/admin-sekolah")
    # Keanggotaan lintas sekolah: keputusan/penutupan/pembukaan kembali. Prefix yang
    # sama dengan admin sekolah karena URL-nya memang di sana — modulnya dipisah
    # hanya supaya perubahan sesi ini tidak menumpuk di berkas yang sedang diubah
    # sesi lain.
    app.register_blueprint(membership_bp, url_prefix="/admin-sekolah")
    # The teacher's half of the same feature: the destination search that a request is
    # made from. Its own prefix, because that is where a teacher's pages live.
    app.register_blueprint(teacher_membership_bp, url_prefix="/teacher")
    # The two school officials mount at their own prefixes, each its own page —
    # the sidebar, the breadcrumb area and the login redirect all name one of
    # them, so a single shared prefix would put two readers on one address.
    app.register_blueprint(principal_bp)
    app.register_blueprint(tools_bp, url_prefix="/tools")
    # Question media is served at its own root rather than under a role prefix: the
    # same URL is handed to a pupil sitting the paper and to the teacher previewing
    # it, and the token — not the path — says who may fetch it.
    app.register_blueprint(media_bp)
    # Safe Exam Browser mounts with no prefix: it is one feature with three
    # audiences — a teacher panel, a pupil's file and a page that must work
    # without a login — so each route carries the path its reader expects
    # (`/teacher/…`, `/student/…`, `/panduan/…`) rather than a prefix that would
    # have to lie about one of them.
    app.register_blueprint(seb_bp)
    # Dormant unless both SCANGRADE_LIVE_* feature flags are enabled.
    app.register_blueprint(live_bp)
    app.register_blueprint(live_ui_bp)
    app.register_blueprint(scanmeet_bp)
    app.register_blueprint(live_webhook_bp)
    app.register_blueprint(scanmeet_attendance_bp)

    # Whiteboard blueprints (registered but heavy imports deferred)
    try:
        from app.routes.whiteboard_teacher import whiteboard_teacher_bp
        from app.routes.whiteboard_student import whiteboard_student_bp
        app.register_blueprint(whiteboard_teacher_bp, url_prefix="/wb/teacher")
        app.register_blueprint(whiteboard_student_bp, url_prefix="/wb/student")
    except Exception:
        pass


def _register_error_handlers(app):
    from app.handlers.error_handlers import register_error_handlers
    register_error_handlers(app)


def _register_rate_limiter(app):
    from app.utils.rate_limiter import get_rate_limiter
    get_rate_limiter(app)


def _register_csrf_protection(app):
    """Global CSRF protection — validates token on all state-changing requests.

    Exemptions:
    - Bearer token auth (Authorization: Bearer ...) — API keys are CSRF-safe
    - Webhook endpoints — external callbacks with their own auth
    - Public read-only endpoints
    - LOAD_TEST mode (existing bypass)
    """
    from app.utils.csrf import validate_csrf
    from flask import session as _session

    @app.before_request
    def csrf_protect():
        if request.method not in ('POST', 'PUT', 'DELETE', 'PATCH'):
            return None
        if request.endpoint == "public.demo_request":
            request.max_content_length = 8192
        # Bearer token auth is CSRF-safe (requires preflight)
        auth = request.headers.get('Authorization', '')
        if auth.startswith('Bearer '):
            return None
        # Webhook endpoints have their own signature verification
        if request.path.startswith('/webhook/'):
            return None
        # Public endpoints (no auth, no state change)
        if request.path == '/api/public/privacy-info':
            return None
        # Validate CSRF token
        if not validate_csrf():
            # Logged loudly on purpose: a rejected write used to look exactly like a
            # silent no-op on the client. The anti-cheat event log went 403 on every
            # send for who knows how long and nothing surfaced it.
            app.logger.warning(
                "CSRF rejected: %s %s (accept=%r)",
                request.method, request.path, (request.headers.get("Accept") or "")[:40],
            )
            return jsonify({"error": "CSRF token invalid"}), 403
        return None

    @app.after_request
    def ensure_session_cookie(response):
        """Persist session cookie on every response so the CSRF token is available."""
        if _session.modified:
            response = app.make_response(response)
            app.session_interface.save_session(app, _session, response)
        return response


def _register_performance_middleware(app):
    @app.after_request
    def add_performance_headers(response):
        if hasattr(g, "start"):
            duration_ms = int((time.time() - g.start) * 1000)
            response.headers["X-Response-Time-ms"] = str(duration_ms)
        # What this render cost and where the cost came from. Response time is the
        # symptom a student feels; the three counts are the causes, and they are
        # three because one alone cannot be attributed: round-trips are *attempts*
        # (so the box's retries move them), queries are what the render *issued*
        # (so only a release moves them), and rows are how much *data* it read (so
        # only the school's size moves them). The load harness reads them per page
        # and deploy/perf_gate.py compares them with the last release that passed.
        for header, value in ((query_meter.HEADER, query_meter.header_value()),
                              (query_meter.QUERY_HEADER, query_meter.queries_header_value()),
                              (query_meter.ROW_HEADER, query_meter.rows_header_value())):
            if value is not None:
                response.headers[header] = value
        if request.path.startswith("/static/"):
            # 7 days for static assets (CSS/JS/images/fonts)
            response.cache_control.max_age = 604800
            response.cache_control.public = True
            response.cache_control.immutable = True
        elif request.path.startswith("/api/") or request.path.startswith("/health"):
            response.cache_control.no_cache = True
        else:
            response.cache_control.no_cache = True
            response.cache_control.no_store = True
            response.cache_control.must_revalidate = True
        # Add security headers (PSE Kominfo & UU PDP compliance)
        if not response.headers.get("Content-Security-Policy"):
            csp = (
                "frame-ancestors 'self';"
            )
            response.headers["Content-Security-Policy"] = csp
        if not response.headers.get("X-Content-Type-Options"):
            response.headers["X-Content-Type-Options"] = "nosniff"
        if not response.headers.get("X-Frame-Options"):
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response


def _register_request_logging(app):
    # Metrics counters
    _metrics = {"requests": 0, "errors": 0, "response_times": []}
    _max_times = 1000  # keep last 1000 for stats

    @app.before_request
    def init_request():
        g.start = time.time()
        g.user_id = None
        # Armed here, before every other hook, so the count a page reports covers
        # the whole render. See app/utils/query_meter.py.
        query_meter.begin()
        try:
            g.tz_offset = int(request.cookies.get("tz_offset", str(DEFAULT_TZ_OFFSET)))
        except (ValueError, TypeError):
            g.tz_offset = DEFAULT_TZ_OFFSET

    def _header_switcher() -> dict:
        """The header's school switcher payload, for the roles that can have one.

        Empty for everyone else, and computed behind the same role partition every
        other reader uses (`is_cross_school_role`), so a pupil's and a school admin's
        page pays nothing for a control they will never see. It never raises: the
        chrome is on every page, and a membership read that fails must not be the
        reason one of them does not render — the service behind it returns an empty
        list for the same reason.
        """
        empty = {"schools": [], "away": False}
        if not g.get("user_id"):
            return empty
        try:
            from app.services.school_membership import (is_cross_school_role,
                                                        switchable_schools)
            if not is_cross_school_role(g.get("user_role")):
                return empty
            return switchable_schools(g.get("user_id"), g.get("user_token"),
                                      active_school_id=g.get("user_school_id"))
        except Exception:
            app.logger.debug("header switcher unavailable", exc_info=True)
            return empty

    @app.context_processor
    def inject_globals():
        # `ui_prefs` is the theme/language/alert choice the user made on any device,
        # read with the session (see app/utils/auth.py::_fetch_session) so every page
        # can seed itself from it before it paints. Empty for anonymous pages and for
        # a database that has not run migration 036 yet.
        from app.services.school_navigation import for_request
        return {
            "tz_offset": g.get("tz_offset", DEFAULT_TZ_OFFSET),
            "ui_prefs": g.get("user_prefs") or {},
            # The schools a cross-school teacher may switch between, for the header
            # control. Empty (and free) for every other role — see `_header_switcher`.
            "school_switcher": _header_switcher(),
            "school_nav_visible": for_request,
        }

    @app.after_request
    def log_request(response):
        if hasattr(g, "start"):
            duration = time.time() - g.start
            extra = {"user_id": g.get("user_id"), "duration": f"{duration:.3f}s"}
            app.logger.info("%s %s %s", request.method, request.path, response.status_code, extra=extra)
            _metrics["requests"] += 1
            if response.status_code >= 500:
                _metrics["errors"] += 1
            _metrics["response_times"].append(duration * 1000)
            if len(_metrics["response_times"]) > _max_times:
                _metrics["response_times"] = _metrics["response_times"][-500:]
            # The platform's own traffic rollup, counted here rather than scraped
            # from a log: this is the one place a request already knows its route,
            # its status, its cost and *which school it was for* — the access log
            # has no school in it, which is why the live source is this hook and the
            # log is only the backfill. It costs a dict lookup and a few integer
            # adds, and it is wrapped so a statistics failure can never be the
            # reason a page does not answer. See app/services/traffic_rollup_service.py.
            try:
                from app.services import traffic_rollup_service as traffic
                school_id = g.get("user_school_id")
                traffic.note_request(request.path, response.status_code,
                                     duration * 1000.0,
                                     request.headers.get("User-Agent", ""),
                                     school_id)
                # Sessions are counted for signed-in sessions only, and by hash. An
                # anonymous visitor has no session token to count and is not given
                # one to make this number move: minting an identifier for somebody
                # who did not ask for one is the tracking this page deliberately
                # does not do.
                visitor = g.get("user_token") or request.cookies.get("access_token")
                if visitor:
                    traffic.note_session(visitor, school_id)
            except Exception:
                app.logger.debug("traffic rollup note failed", exc_info=True)
        # Do not renew cookies from a request rejected by the session timeout.
        if g.get("user_id") and not g.get("session_expired"):
            from app.utils.auth import set_auth_cookie
            if g.get("_new_access_token"):
                set_auth_cookie(response, "access_token", g._new_access_token, max_age=86400)
            if g.get("_new_refresh_token"):
                set_auth_cookie(response, "refresh_token", g._new_refresh_token, max_age=86400 * 7)
            set_auth_cookie(response, "last_activity", str(time.time()), max_age=86400)
        return response

    @app.route("/metrics")
    @super_admin_required
    def metrics():
        # The box's own CPU, memory and disk. A process inventory (`/metrics/processes`)
        # already answers only to a super admin; this reads the same kind of thing and
        # a signed-in pupil has no reason to hold either. `/health` stays open on
        # purpose — the deploy runner curls it with no session.
        import psutil
        _metrics["active_users"] = len(_metrics.get("response_times", [])) or 0
        rt = _metrics["response_times"]
        p50 = sorted(rt)[len(rt)//2] if rt else 0
        p95 = sorted(rt)[int(len(rt)*0.95)] if rt else 0
        cpu = psutil.cpu_percent(interval=0.1)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        return f"""# HELP scangrade_requests_total Total requests
# TYPE scangrade_requests_total counter
scangrade_requests_total {_metrics["requests"]}
# HELP scangrade_errors_total Total errors (5xx)
# TYPE scangrade_errors_total counter
scangrade_errors_total {_metrics["errors"]}
# HELP scangrade_response_time_ms Response time in ms
# TYPE scangrade_response_time_ms gauge
scangrade_response_time_p50_ms {p50}
scangrade_response_time_p95_ms {p95}
# HELP scangrade_cpu_percent CPU usage percent
# TYPE scangrade_cpu_percent gauge
scangrade_cpu_percent {cpu}
# HELP scangrade_memory_usage_bytes Memory usage
# TYPE scangrade_memory_usage_bytes gauge
scangrade_memory_used_bytes {mem.used}
scangrade_memory_total_bytes {mem.total}
scangrade_memory_percent {mem.percent}
# HELP scangrade_disk_usage_bytes Disk usage
# TYPE scangrade_disk_usage_bytes gauge
scangrade_disk_free_bytes {disk.free}
scangrade_disk_total_bytes {disk.total}
""", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/metrics/processes")
    @super_admin_required
    def metrics_processes():
        """Cumulative per-process CPU, so a box with no shell can still be attributed.

        `/metrics` answers the app's own questions; this answers the box's. It is a
        super-admin read rather than one every signed-in user may make, because a
        process inventory is not something a student needs.
        """
        from app.services.process_sampler import sample_text
        return sample_text(), 200, {"Content-Type": "text/plain; charset=utf-8"}

