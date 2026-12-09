"""Private ScanMeet entry point and administrator-only packages."""
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, abort, jsonify, redirect, render_template, request, url_for

from app.routes.scanmeet_rooms import class_rooms_enabled, resolve_short_invite, rooms_bp
from app.routes.scanmeet_archives import archives_bp, enabled as archives_enabled, pending_notice
from app.services import scanmeet_packages as packages
from app.services.audit_service import log_activity
from app.services.live_policy import setting
from app.utils.auth import get_supabase, login_required

scanmeet_bp = Blueprint("scanmeet", __name__, url_prefix="/scanmeet")
scanmeet_bp.register_blueprint(rooms_bp)
scanmeet_bp.register_blueprint(archives_bp)
REQUEST_ROLES = {"admin_sekolah", "super_admin"}


@scanmeet_bp.get("")
@login_required
def home():
    role = g.get("user_role")
    school_id = g.get("user_school_id")
    unavailable = False
    if role != "super_admin" and class_rooms_enabled() and school_id:
        try:
            from app.routes.scanmeet_rooms import _enabled_school
            if _enabled_school(get_supabase(), school_id):
                return redirect(url_for("scanmeet.rooms.index"))
        except Exception:
            current_app.logger.warning("ScanMeet home unavailable", exc_info=True)
            unavailable = True
    return render_template("scanmeet/home.html", plans_visible=role in REQUEST_ROLES,
                           unavailable=unavailable, workspace_role=role,
                           archive_notice=pending_notice())


@scanmeet_bp.get("/j/<token>")
@login_required
def short_invite(token):
    room_id = resolve_short_invite(token, g.user_id)
    return redirect(url_for("scanmeet.rooms.detail", room_id=room_id), code=303)


@scanmeet_bp.get("/packages")
@login_required
def offers():
    if g.get("user_role") not in REQUEST_ROLES:
        abort(403)
    school = license_row = pending = None
    meetings_active = False
    error = ""
    if g.get("user_school_id"):
        try:
            db = get_supabase()
            rows = db.table("schools").select("id,npsn,name").eq("id", g.user_school_id).limit(1).execute().data or []
            school = rows[0] if rows else None
            rows = db.table("scanmeet_school_entitlements").select("*").eq("school_id", g.user_school_id).limit(1).execute().data or []
            license_row = packages.describe(rows[0] if rows else None)
            rows = db.table("scanmeet_plan_requests").select("id,plan_code,status,created_at").eq("school_id", g.user_school_id).eq("status", "pending").limit(1).execute().data or []
            pending = rows[0] if rows else None
            if class_rooms_enabled() and packages.class_access(license_row):
                scoped = packages.pilot_scope(db, setting(current_app.config, "SCANMEET_ORDINARY_PILOT_NPSN"))
                meetings_active = scoped is None or scoped == g.user_school_id
        except Exception:
            error = "Status sekolah belum dapat dimuat. Penawaran tetap dapat dilihat; coba lagi sebelum mengajukan."
    return render_template("scanmeet/offers.html", plans=packages.PLANS, school=school,
                           license=license_row, pending=pending, error=error, archives_on=archives_enabled(),
                           archive_notice=pending_notice(),
                           meetings_active=meetings_active,
                           meeting_pilot=meetings_active and packages.class_pilot_active(license_row),
                           can_request=g.get("user_role") in REQUEST_ROLES and bool(school) and not error)


@scanmeet_bp.get("/panduan")
@login_required
def meeting_guide():
    return render_template("scanmeet/meeting_guide.html")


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
    if g.get("user_role") not in REQUEST_ROLES or not g.get("user_school_id"):
        return jsonify({"error": "Pengajuan paket hanya untuk pengelola sekolah."}), 403
    payload = (request.get_json(silent=True) if request.is_json else request.form) or {}
    package = packages.plan(payload.get("plan_code"))
    note = str(payload.get("note") or "").strip()
    if not package or len(note) > 500:
        return jsonify({"error": "Pilih paket yang tersedia dan gunakan catatan maksimal 500 karakter."}), 400
    try:
        db = get_supabase()
        rows = db.table("scanmeet_plan_requests").select("id").eq("school_id", g.user_school_id).eq("status", "pending").limit(1).execute().data or []
        if rows:
            return jsonify({"error": "Sekolah sudah memiliki pengajuan yang menunggu tinjauan."}), 409
        if package["code"] == "trial":
            rows = db.table("scanmeet_school_entitlements").select("trial_started_at").eq("school_id", g.user_school_id).limit(1).execute().data or []
            if rows and rows[0].get("trial_started_at"):
                return jsonify({"error": "Sekolah sudah memakai trial. Pilih paket lanjutan."}), 409
        row = db.table("scanmeet_plan_requests").insert({
            "school_id": g.user_school_id, "requester_id": g.user_id,
            "plan_code": package["code"], "note": note, "status": "pending",
        }).execute().data or []
        log_activity("create", "scanmeet_plan_requests", row[0]["id"] if row else None,
                     new_data={"school_id": g.user_school_id, "plan_code": package["code"]})
        return jsonify({"ok": True, "message": "Pengajuan tersimpan. Pengelola akan meninjau kapasitas dan mengonfirmasi aktivasi; belum ada biaya yang ditarik."}), 201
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
