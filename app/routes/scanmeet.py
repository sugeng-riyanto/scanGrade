"""Separate meeting navigation from administrator-only package management."""
from datetime import datetime, timezone

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, url_for

from werkzeug.exceptions import HTTPException

from app.routes.scanmeet_rooms import HUB_ROLES, _actor, _enabled_school, class_rooms_enabled, rooms_bp
from app.services.scanmeet_class_policy import PLATFORM_ADMIN
from app.routes.scanmeet_archives import archives_bp
from app.routes.scanmeet_public_events import events_bp
from app.services import scanmeet_packages as packages
from app.services.audit_service import log_activity
from app.utils.auth import get_supabase, login_required

scanmeet_bp = Blueprint("scanmeet", __name__, url_prefix="/scanmeet")
scanmeet_bp.register_blueprint(rooms_bp)
scanmeet_bp.register_blueprint(archives_bp)
scanmeet_bp.register_blueprint(events_bp)
PACKAGE_ROLES = {"admin_sekolah", PLATFORM_ADMIN}


@scanmeet_bp.get("")
@login_required
def home():
    # The meeting entry point never falls back to a plan catalog.
    if not class_rooms_enabled():
        if g.get("user_role") not in HUB_ROLES:
            abort(403)
        return render_template("scanmeet/unavailable.html", reason="disabled")
    db = get_supabase()
    actor = _actor(db, g.user_id)
    if actor.role not in HUB_ROLES:
        abort(403)
    if actor.role == PLATFORM_ADMIN or _enabled_school(db, actor.school_id):
        return redirect(url_for("scanmeet.rooms.index"))
    return render_template("scanmeet/unavailable.html", reason="school")


@scanmeet_bp.get("/packages")
@login_required
def offers():
    if g.get("user_role") not in PACKAGE_ROLES:
        abort(403)
    db = get_supabase()
    actor = _actor(db, g.user_id)
    if actor.role == PLATFORM_ADMIN:
        return redirect(url_for("super_admin.scanmeet_school_licenses"))
    if actor.role != "admin_sekolah" or not actor.school_id:
        abort(403)
    school = license_row = pending = None
    error = ""
    try:
        rows = db.table("schools").select("id,npsn,name").eq("id", actor.school_id).limit(1).execute().data or []
        school = rows[0] if rows else None
        if not school:
            abort(404)
        rows = db.table("scanmeet_school_entitlements").select("*").eq("school_id", actor.school_id).limit(1).execute().data or []
        license_row = packages.describe(rows[0] if rows else None)
        rows = db.table("scanmeet_plan_requests").select("id,plan_code,status,created_at").eq("school_id", actor.school_id).eq("status", "pending").limit(1).execute().data or []
        pending = rows[0] if rows else None
    except HTTPException:
        raise
    except Exception:
        error = "Status sekolah belum dapat dimuat. Coba lagi sebelum mengajukan."
    return render_template("scanmeet/offers.html", plans=packages.PLANS, school=school,
                           license=license_row, pending=pending, error=error, can_request=bool(school) and not error)


@scanmeet_bp.get("/panduan")
@login_required
def guide():
    role = g.get("user_role")
    if role not in HUB_ROLES:
        abort(403)
    return render_template("scanmeet/guide.html",
                           audience="teacher" if role in {"guru", "principal", "vice_principal", "admin_sekolah"} else "viewer")


@scanmeet_bp.get("/panduan/siaran")
@login_required
def broadcast_guide():
    # Documentation access never confers a room role or accesses a school record.
    role = g.get("user_role")
    if role == "guru":
        audience = "teacher"
    elif role in {"admin_sekolah", "principal", "vice_principal", "super_admin"}:
        audience = "admin"
    else:
        audience = "viewer"
    return render_template("scanmeet/broadcast_guide.html", audience=audience)


@scanmeet_bp.route("/requests", methods=["POST"])
@login_required
def request_package():
    if g.get("user_role") != "admin_sekolah":
        return jsonify({"error": "Pengajuan paket hanya untuk admin sekolah."}), 403
    payload = (request.get_json(silent=True) if request.is_json else request.form) or {}
    package = packages.plan(payload.get("plan_code"))
    note = str(payload.get("note") or "").strip()
    if not package or len(note) > 500:
        return jsonify({"error": "Pilih paket yang tersedia dan gunakan catatan maksimal 500 karakter."}), 400
    try:
        db = get_supabase()
        actor = _actor(db, g.user_id)
        if actor.role != "admin_sekolah" or not actor.school_id:
            return jsonify({"error": "Pengajuan paket hanya untuk admin sekolah."}), 403
        rows = db.table("scanmeet_plan_requests").select("id").eq("school_id", actor.school_id).eq("status", "pending").limit(1).execute().data or []
        if rows:
            return jsonify({"error": "Sekolah sudah memiliki pengajuan yang menunggu tinjauan."}), 409
        if package["code"] == "trial":
            rows = db.table("scanmeet_school_entitlements").select("trial_started_at").eq("school_id", actor.school_id).limit(1).execute().data or []
            if rows and rows[0].get("trial_started_at"):
                return jsonify({"error": "Sekolah sudah memakai trial. Pilih paket lanjutan."}), 409
        row = db.table("scanmeet_plan_requests").insert({
            "school_id": actor.school_id, "requester_id": actor.id,
            "plan_code": package["code"], "note": note, "status": "pending",
        }).execute().data or []
        log_activity("create", "scanmeet_plan_requests", row[0]["id"] if row else None,
                     new_data={"school_id": actor.school_id, "plan_code": package["code"]})
        return jsonify({"ok": True, "message": "Pengajuan tersimpan. Pengelola akan meninjau kapasitas dan mengonfirmasi aktivasi; belum ada biaya yang ditarik."}), 201
    except HTTPException:
        raise
    except Exception:
        current_app.logger.warning("ScanMeet package request unavailable", exc_info=True)
        return jsonify({"error": "Pengajuan belum dapat dikonfirmasi. Muat ulang untuk memeriksa status sebelum mencoba lagi."}), 503


def reject_request(db, request_id, actor_id):
    rows = db.table("scanmeet_plan_requests").update({
        "status": "rejected", "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", request_id).eq("status", "pending").execute().data or []
    if not rows:
        return {"error": "Pengajuan tidak ditemukan atau sudah ditinjau."}, 409
    log_activity("reject", "scanmeet_plan_requests", request_id, user_id=actor_id,
                 new_data={"school_id": rows[0]["school_id"]})
    return {"ok": True, "message": "Pengajuan ditolak. Lisensi tidak berubah."}, 200
