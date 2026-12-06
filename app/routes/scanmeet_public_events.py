"""Invitation-link scheduling and lobby for authenticated public events.

Deliberately separate from ordinary room routes. This release-dark foundation
does not issue media tokens or provide parent-account signup.
"""
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from uuid import UUID, uuid4

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for
from werkzeug.exceptions import NotFound

from app.routes.scanmeet_rooms import WIB, _actor, _one, _rows, _time_label
from app.services.live_policy import setting
from app.services import scanmeet_event_invitation as invites
from app.services.scanmeet_parent_event_policy import (
    Account, Event, EVENT_KIND, HOST_ROLES, Lobby, NPSN, admission, event_access_enabled, sponsoring_school,
)
from app.utils.auth import get_supabase, login_required
from app.utils.csrf import csrf_required

events_bp = Blueprint("events", __name__, url_prefix="/events")
ROOMS = "scanmeet_class_rooms"
LOBBY = "scanmeet_class_lobby"
ADMISSION = "scanmeet_public_event_admission"
ACCESS = "scanmeet_public_event_access"
DETAIL_ERROR = ("Lengkapi nama, asal, dan setujui ketentuan rapat.", "Enter your name and organization and accept the meeting terms.")
PIN_ERROR = ("Periksa kembali passcode empat angka.", "Check the four-digit passcode.")
LIMIT_ERROR = ("Percobaan terlalu banyak. Coba lagi dalam 15 menit.", "Too many attempts. Try again in 15 minutes.")


def _allowlist():
    if setting(current_app.config, "SCANMEET_PUBLIC_EVENTS_ENABLED").lower() not in {"true", "1", "on"}:
        return frozenset()
    return frozenset(item.strip() for item in
                     setting(current_app.config, "SCANMEET_PUBLIC_EVENT_NPSNS").split(",") if item.strip())


def _pin_key():
    return invites.invitation_key(setting(current_app.config, "SCANMEET_PUBLIC_EVENT_PIN_KEY"))


def menu_available(db, actor):
    targets = _allowlist()
    if not targets or not _pin_key() or any(not NPSN.fullmatch(target) for target in targets):
        return False
    if actor.role == "super_admin":
        return True
    return bool(actor.role == "admin_sekolah" and actor.school_id
                and _in_scope(db, _school_by_id(db, actor.school_id)))


@events_bp.before_request
def _feature_gate():
    targets = _allowlist()
    if not targets or any(not NPSN.fullmatch(target) for target in targets):
        abort(404)
    if not _pin_key():
        abort(503)


@events_bp.after_request
def _private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


def _identity(db, user_id):
    actor = _actor(db, user_id)
    return Account(actor.id, actor.role, actor.school_id, True)


def _school_by_id(db, school_id):
    return _one(db.table("schools").select("id,npsn,status").eq("id", school_id))


def _in_scope(db, school):
    if not school or school.get("status") != "active" or school.get("npsn") not in _allowlist():
        return False
    row = _one(db.table("scanmeet_school_entitlements").select(
        "enabled,status,archived_at,valid_until,class_mode_enabled,class_pilot_until"
    ).eq("school_id", school["id"]))
    return event_access_enabled(enabled=True, npsn=school["npsn"], allowed_npsns=_allowlist(),
                                entitlement=row, now=datetime.now(timezone.utc))


def _sponsor(db, actor):
    if actor.role == "admin_sekolah":
        school_id = sponsoring_school(actor, request.form.get("school_id"))
        if not school_id:
            abort(403)
        school = _school_by_id(db, school_id)
        supplied_npsn = request.form.get("npsn", "").strip()
        if supplied_npsn and (not school or supplied_npsn != school["npsn"]):
            abort(403)
    elif actor.role == "super_admin":
        npsn = request.form.get("npsn", "").strip()
        if not NPSN.fullmatch(npsn):
            abort(400)
        if npsn not in _allowlist():
            abort(404)
        targets = _rows(db.table("schools").select("id,npsn,status").eq("npsn", npsn).limit(2))
        if len(targets) != 1:
            abort(404)
        school = targets[0]
    else:
        abort(403)
    if not _in_scope(db, school):
        abort(404)
    return school


def _event(db, event_id, actor):
    row = _one(db.table(ROOMS).select(
        "id,school_id,host_id,status,room_kind,title,scheduled_at"
    ).eq("id", str(event_id)).eq("room_kind", EVENT_KIND))
    if not row or not _in_scope(db, _school_by_id(db, row["school_id"])):
        abort(404)
    access = _one(db.table(ACCESS).select("terms_version,pin_digest").eq("room_id", str(event_id)))
    if not access or access["terms_version"] != invites.TERMS_VERSION:
        abort(404)
    key = _pin_key()
    pin = invites.issue_passcode(key, str(event_id))
    if not compare_digest(access["pin_digest"], invites.verify_digest(key, str(event_id), pin)):
        abort(409)
    event = Event(row["id"], row["school_id"], row["host_id"], row["status"], row["room_kind"])
    seat = _role(db, event, actor)
    if seat is None:
        abort(404)
    return row, event, seat


def _accepted(db, event, user_id):
    return _one(db.table(ADMISSION).select("room_id,user_id,display_name,origin")
                .eq("room_id", event.id).eq("user_id", user_id).eq("terms_version", invites.TERMS_VERSION))


def _role(db, event, actor):
    record = _one(db.table(LOBBY).select("room_id,user_id,status").eq("room_id", event.id).eq("user_id", actor.id))
    if record and record["status"] in {"admitted", "waiting"} and not _accepted(db, event, actor.id):
        record = None  # Pre-migration lobby rows never grant access.
    lobby = Lobby(record["room_id"], record["user_id"], record["status"]) if record else None
    return admission(actor, event, lobby, enabled_for_school=True, opened_event_link=True)


@events_bp.get("")
@login_required
def schedule():
    db = get_supabase()
    actor = _identity(db, g.user_id)
    if actor.role not in HOST_ROLES:
        abort(403)
    if actor.role == "admin_sekolah" and not _in_scope(db, _school_by_id(db, actor.school_id)):
        abort(404)
    drafts = _rows(db.table(ROOMS).select("id,title,scheduled_at").eq("room_kind", EVENT_KIND)
                  .eq("host_id", actor.id).eq("status", "scheduled").order("scheduled_at").limit(40))
    # A school transfer or removal from the allowlist never resurfaces older drafts.
    visible = []
    for row in drafts:
        try:
            _event(db, row["id"], actor)
        except NotFound:
            continue
        visible.append(row)
    return render_template("scanmeet/public_event_schedule.html", super_admin=actor.role == "super_admin",
                           events=visible)


@events_bp.post("")
@login_required
@csrf_required
def create():
    db = get_supabase()
    actor = _identity(db, g.user_id)
    school = _sponsor(db, actor)
    title = request.form.get("title", "").strip()
    value = request.form.get("scheduled_at", "").strip()
    if not 1 <= len(title) <= 120 or len(value) != 16:
        abort(400)
    try:
        scheduled = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=WIB)
    except ValueError:
        abort(400)
    now = datetime.now(timezone.utc)
    if not now - timedelta(minutes=1) <= scheduled <= now + timedelta(days=180):
        abort(400)
    room_id = str(uuid4())
    key = _pin_key()
    pin = invites.issue_passcode(key, room_id)
    created = db.rpc("scanmeet_create_public_event", {
        "p_room_id": room_id, "p_school_id": school["id"], "p_host_id": actor.id,
        "p_title": title, "p_scheduled_at": scheduled.isoformat(),
        "p_pin_digest": invites.verify_digest(key, room_id, pin), "p_terms_version": invites.TERMS_VERSION,
    }).execute().data
    if created != room_id:
        abort(409)
    return redirect(url_for("scanmeet.events.detail", event_id=room_id), code=303)


def _page(row, event, seat, *, waiting=(), pending=False, display_name="", origin="",
          terms_lang="id", error=()):
    return render_template("scanmeet/public_event.html", event=row, role=seat, waiting=waiting,
                           pending=pending, display_name=display_name, origin=origin,
                           terms_lang=terms_lang, terms_version=invites.TERMS_VERSION,
                           join_error=error[0] if error else "", join_error_en=error[1] if error else "",
                           join_path=url_for("scanmeet.events.detail", event_id=event.id) if seat == "host" else None,
                           passcode=invites.issue_passcode(_pin_key(), event.id) if seat == "host" else None,
                           time_label=_time_label(row["scheduled_at"]))


@events_bp.get("/<uuid:event_id>")
@login_required
def detail(event_id: UUID):
    db = get_supabase()
    actor = _identity(db, g.user_id)
    row, event, seat = _event(db, event_id, actor)
    pending = bool(seat == "lobby" and _accepted(db, event, actor.id))
    waiting = []
    if seat == "host":
        requests = _rows(db.table(LOBBY).select("user_id").eq("room_id", event.id)
                         .eq("status", "waiting").not_.is_("requested_at", "null").order("requested_at").limit(40))
        if requests:
            ids = [item["user_id"] for item in requests]
            people = _rows(db.table(ADMISSION).select("user_id,display_name,origin")
                           .eq("room_id", event.id).eq("terms_version", invites.TERMS_VERSION).in_("user_id", ids))
            by_id = {person["user_id"]: person for person in people}
            waiting = [(user_id, by_id[user_id]["display_name"], by_id[user_id]["origin"])
                       for user_id in ids if user_id in by_id]
    return _page(row, event, seat, waiting=waiting, pending=pending)


def _valid_text(value):
    return bool(1 <= len(value) <= 80 and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value))


@events_bp.post("/<uuid:event_id>/lobby")
@login_required
@csrf_required
def request_admission(event_id: UUID):
    db = get_supabase()
    actor = _identity(db, g.user_id)
    row, event, seat = _event(db, event_id, actor)
    if seat != "lobby":
        abort(403)
    name = request.form.get("display_name", "").strip()
    origin = request.form.get("origin", "").strip()
    pin = request.form.get("passcode", "")
    language = request.form.get("terms_lang", "")
    accepted = request.form.get("accepted_terms", "") == "yes"
    version = request.form.get("terms_version", "")
    def show(error, status):
        return _page(row, event, "lobby", display_name=name[:80], origin=origin[:80],
                     terms_lang=language if language in invites.TERMS_LANGUAGES else "id", error=error), status
    if not (accepted and version == invites.TERMS_VERSION and language in invites.TERMS_LANGUAGES
            and _valid_text(name) and _valid_text(origin)):
        return show(DETAIL_ERROR, 400)
    try:
        digest = invites.verify_digest(_pin_key(), event.id, pin)
    except ValueError:
        return show(PIN_ERROR, 400)
    result = db.rpc("scanmeet_request_public_event", {
        "p_room_id": event.id, "p_user_id": actor.id, "p_pin_digest": digest,
        "p_display_name": name, "p_origin": origin, "p_terms_version": version,
        "p_terms_lang": language, "p_accepted": True,
    }).execute().data
    if result == "invalid_pin":
        return show(PIN_ERROR, 400)
    if result == "rate_limited":
        return show(LIMIT_ERROR, 429)
    if result not in {"requested", "already_requested"}:
        abort(409)
    return redirect(url_for("scanmeet.events.detail", event_id=event.id), code=303)


@events_bp.post("/<uuid:event_id>/lobby/<uuid:user_id>")
@login_required
@csrf_required
def review(event_id: UUID, user_id: UUID):
    db = get_supabase()
    actor = _identity(db, g.user_id)
    _, event, seat = _event(db, event_id, actor)
    if seat != "host" or str(user_id) == actor.id:
        abort(403)
    decision = request.form.get("decision")
    if decision not in {"admitted", "denied"}:
        abort(400)
    target = _identity(db, str(user_id))
    if not _accepted(db, event, target.id) or _role(db, event, target) != "lobby":
        abort(409)
    updated = _rows(db.table(LOBBY).update(dict(status=decision, decided_by=actor.id,
                                              decided_at=datetime.now(timezone.utc).isoformat()))
                    .eq("room_id", event.id).eq("user_id", target.id)
                    .eq("status", "waiting").not_.is_("requested_at", "null"))
    if not updated:
        abort(409)
    return redirect(url_for("scanmeet.events.detail", event_id=event.id), code=303)
