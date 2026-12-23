import secrets
from flask import Blueprint, abort, flash, jsonify, make_response, redirect, render_template, request, Response, session, url_for
from db.connection import get_default_gym_id, gym_today
from jobs.tasks import job_expiry_reminders, job_inactivity_reminders, job_retry_whatsapp, list_job_runs
from services.analytics_service import get_dashboard_kpis, get_full_analytics, resolve_date_range
from services.attendance_service import export_attendance_csv, list_attendance, scan_qr_and_record_attendance
from services.audit_service import get_audit_logs
from services.auth_service import (
    authenticate_staff,
    clear_attempts,
    current_staff,
    is_rate_limited,
    login_staff_session,
    owner_required,
    record_failed_attempt,
    staff_required,
    verify_csrf_token,
)
from services.booking_service import (
    create_booking,
    create_class,
    create_trainer,
    export_bookings_csv,
    list_bookings,
    list_categories,
    list_classes,
    list_trainers,
    toggle_class,
    toggle_trainer,
    update_booking_status,
    update_category,
)
from services.member_service import get_full_member_profile, list_members, register_member, update_member
from services.membership_service import assign_pending_membership, create_plan, list_plans, toggle_plan_active, update_plan
from services.payment_service import export_payments_csv, get_member_payment_progress, get_payment_summary, list_payments, record_payment_and_activate
from services.reminder_service import list_recent_notifications, list_whatsapp_messages
from services.settings_service import create_staff, get_gym, get_settings, list_staff, toggle_staff_active, update_gym_details, update_settings
from services.wallet_service import ensure_wallet_pass, is_google_wallet_configured, render_qr_svg, rotate_qr_token, sync_member_pass
from services.whatsapp_service import get_recent_button_interactions, get_whatsapp_health, is_whatsapp_configured, retry_message_by_id, send_test_whatsapp

staff_bp = Blueprint("staff", __name__, url_prefix="/admin")


@staff_bp.before_request
def _csrf_guard():
    if request.method == "POST":
        verify_csrf_token()


def _ctx(active: str, **extra):
    staff = current_staff()
    gid = staff["gym_id"] if staff else get_default_gym_id()
    return {"active": active, "staff": staff, "gym": get_gym(gid), "settings": get_settings(gid), **extra}


# ── Auth ─────────────────────────────────────────────────────

@staff_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_staff():
        return redirect(url_for("staff.dashboard"))
    gym = get_gym(get_default_gym_id())
    error = None
    if request.method == "POST":
        key = f"staff:{request.remote_addr or 'unknown'}"
        if is_rate_limited(key):
            return render_template("auth/login.html", gym=gym, error="Too many failed attempts. Please wait a few minutes."), 429
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user = authenticate_staff(email, password)
        if user:
            clear_attempts(key)
            login_staff_session(user)
            return redirect(url_for("staff.dashboard"))
        record_failed_attempt(key)
        error = "Invalid email or password."
    return render_template("auth/login.html", gym=gym, error=error)


@staff_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("staff.login"))


# ── Dashboard ────────────────────────────────────────────────

@staff_bp.route("/")
@staff_required
def dashboard():
    staff = current_staff()
    gid = staff["gym_id"]
    today_s = gym_today().isoformat()
    kpis = get_dashboard_kpis(gid)
    today_bookings = list_bookings(gid, date_str=today_s)[:10]
    recent_bookings = list_bookings(gid)[:6]
    recent_payments = list_payments(gid)[:6]
    pending_members = list_members(gid, filter_status="pending_payment")[:6]
    today_attendance = list_attendance(gid, start_date=today_s, end_date=today_s, limit=10)
    expiring = list_members(gid, filter_status="expiring_soon")[:8]
    return render_template(
        "admin/dashboard.html",
        **_ctx(
            "dashboard",
            kpis=kpis,
            today_bookings=today_bookings,
            recent_bookings=recent_bookings,
            recent_payments=recent_payments,
            pending_members=pending_members,
            today_attendance=today_attendance,
            expiring=expiring,
            today=today_s,
        ),
    )


# ── Members ──────────────────────────────────────────────────

@staff_bp.route("/members")
@staff_required
def members():
    staff = current_staff()
    gid = staff["gym_id"]
    search = request.args.get("search", "").strip()
    flt = request.args.get("filter", "all").strip()
    rows = list_members(gid, search=search, filter_status=flt)
    return render_template("admin/members.html", **_ctx("members", members=rows, search=search, filter=flt))


@staff_bp.route("/members/create", methods=["POST"])
@staff_required
def create_member():
    staff = current_staff()
    gid = staff["gym_id"]
    res = register_member(
        gym_id=gid,
        full_name=request.form.get("full_name", ""),
        phone=request.form.get("phone", ""),
        email=request.form.get("email", ""),
        dob=request.form.get("dob", ""),
        emergency_contact=request.form.get("emergency_contact", ""),
        password=request.form.get("password", ""),
        whatsapp_opt_in=request.form.get("whatsapp_opt_in") in ("1", "on", "true"),
        notes=request.form.get("notes", ""),
        actor=staff,
    )
    if res["success"]:
        flash(f"Member registered: {res['member_code']}", "success")
        return redirect(url_for("staff.member_profile", member_id=res["member_id"]))
    flash(res["message"], "error")
    return redirect(url_for("staff.members"))


@staff_bp.route("/members/<int:member_id>")
@staff_required
def member_profile(member_id):
    staff = current_staff()
    gid = staff["gym_id"]
    member = get_full_member_profile(gid, member_id)
    if not member:
        abort(404)
    pass_info = sync_member_pass(gid, member_id)
    plans = list_plans(gid, include_inactive=False)
    idem_token = secrets.token_hex(16)
    wallet_ready, wallet_reason = is_google_wallet_configured(gid)
    return render_template(
        "admin/member_profile.html",
        **_ctx(
            "members",
            member=member,
            pass_info=pass_info,
            plans=plans,
            idem_token=idem_token,
            wallet_ready=wallet_ready,
            wallet_reason=wallet_reason,
            today=gym_today().isoformat(),
        ),
    )


@staff_bp.route("/members/<int:member_id>/edit", methods=["POST"])
@staff_required
def edit_member(member_id):
    staff = current_staff()
    res = update_member(staff["gym_id"], member_id, request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.member_profile", member_id=member_id))


@staff_bp.route("/members/<int:member_id>/assign-pending", methods=["POST"])
@staff_required
def assign_pending(member_id):
    staff = current_staff()
    plan_id = request.form.get("plan_id", "")
    if not plan_id.isdigit():
        flash("Select a valid membership plan.", "error")
        return redirect(url_for("staff.member_profile", member_id=member_id))
    res = assign_pending_membership(
        staff["gym_id"], member_id, int(plan_id),
        start_date_str=request.form.get("start_date") or None,
        notes=request.form.get("notes", ""),
    )
    flash(
        "Plan assigned as PENDING PAYMENT. Record payment at reception to activate."
        if res["success"] else res["message"],
        "success" if res["success"] else "error",
    )
    return redirect(url_for("staff.member_profile", member_id=member_id))


@staff_bp.route("/members/<int:member_id>/qr-svg")
@staff_required
def member_qr_svg(member_id):
    staff = current_staff()
    wp = ensure_wallet_pass(staff["gym_id"], member_id)
    svg = render_qr_svg(wp["qr_token"])
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})


@staff_bp.route("/members/<int:member_id>/rotate-qr", methods=["POST"])
@staff_required
def member_rotate_qr(member_id):
    staff = current_staff()
    res = rotate_qr_token(staff["gym_id"], member_id)
    flash("QR token rotated. Previous pass revoked." if res.get("success") else res.get("message", "Rotation failed"), "success" if res.get("success") else "error")
    return redirect(url_for("staff.member_profile", member_id=member_id))


# ── Membership Plans (Owner Manages, Staff Views) ────────────

@staff_bp.route("/plans")
@staff_required
def plans():
    staff = current_staff()
    all_plans = list_plans(staff["gym_id"], include_inactive=True)
    return render_template("admin/plans.html", **_ctx("plans", plans=all_plans))


@staff_bp.route("/plans/create", methods=["POST"])
@owner_required
def plans_create():
    staff = current_staff()
    try:
        d_months = int(request.form.get("duration_months") or 0)
        d_days = int(request.form.get("duration_days") or 0)
        price = float(request.form.get("price_amount") or 0)
    except ValueError:
        flash("Duration and price must be valid numbers.", "error")
        return redirect(url_for("staff.plans"))
    res = create_plan(
        staff["gym_id"],
        request.form.get("name", ""),
        d_months,
        d_days,
        price,
        request.form.get("description", ""),
        actor=staff,
    )
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.plans"))


@staff_bp.route("/plans/<int:plan_id>/update", methods=["POST"])
@owner_required
def plans_update(plan_id):
    staff = current_staff()
    try:
        d_months = int(request.form.get("duration_months") or 0)
        d_days = int(request.form.get("duration_days") or 0)
        price = float(request.form.get("price_amount") or 0)
    except ValueError:
        flash("Duration and price must be valid numbers.", "error")
        return redirect(url_for("staff.plans"))
    res = update_plan(
        staff["gym_id"], plan_id,
        request.form.get("name", ""),
        d_months,
        d_days,
        price,
        request.form.get("description", ""),
        actor=staff,
    )
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.plans"))


@staff_bp.route("/plans/<int:plan_id>/toggle", methods=["POST"])
@owner_required
def plans_toggle(plan_id):
    staff = current_staff()
    res = toggle_plan_active(staff["gym_id"], plan_id, actor=staff)
    flash("Plan status updated." if res["success"] else res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.plans"))


# ── Payments (Offline Reception Only) ────────────────────────

@staff_bp.route("/payments")
@staff_required
def payments():
    staff = current_staff()
    gid = staff["gym_id"]
    start_date = request.args.get("start_date", "")
    end_date = request.args.get("end_date", "")
    method = request.args.get("method", "")
    status = request.args.get("status", "")
    search = request.args.get("search", "")
    rows = list_payments(gid, start_date or None, end_date or None, method or None, status or None, search or None)
    summary = get_payment_summary(gid)
    members_list = list_members(gid)
    plans_list = list_plans(gid, include_inactive=False)
    idem_token = secrets.token_hex(16)
    return render_template(
        "admin/payments.html",
        **_ctx(
            "payments",
            payments=rows,
            summary=summary,
            members_list=members_list,
            plans_list=plans_list,
            idem_token=idem_token,
            today=gym_today().isoformat(),
            filters={"start_date": start_date, "end_date": end_date, "method": method, "status": status, "search": search},
        ),
    )


@staff_bp.route("/api/member-plan-progress")
@staff_required
def api_member_plan_progress():
    staff = current_staff()
    mid = request.args.get("member_id", "")
    pid = request.args.get("plan_id", "")
    if not mid.isdigit() or not pid.isdigit():
        return jsonify({"error": "invalid_params"}), 400
    prog = get_member_payment_progress(staff["gym_id"], int(mid), int(pid))
    if not prog:
        return jsonify({"error": "not_found"}), 404
    return jsonify(prog)


@staff_bp.route("/payments/record", methods=["POST"])
@staff_required
def record_payment():
    staff = current_staff()
    member_id = request.form.get("member_id", "")
    plan_id = request.form.get("plan_id", "")
    if not member_id.isdigit() or not plan_id.isdigit():
        flash("Valid member and membership plan are required.", "error")
        return redirect(request.referrer or url_for("staff.payments"))
    res = record_payment_and_activate(
        gym_id=staff["gym_id"],
        member_id=int(member_id),
        plan_id=int(plan_id),
        amount=request.form.get("amount", 0),
        payment_method=request.form.get("payment_method", "cash"),
        recorded_by=staff["id"],
        actor_label=staff["full_name"],
        payment_date_str=request.form.get("payment_date") or None,
        start_date_str=request.form.get("start_date") or None,
        reference_no=request.form.get("reference_no", ""),
        notes=request.form.get("notes", ""),
        idempotency_key=request.form.get("idempotency_key") or None,
    )
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(request.form.get("redirect_to") or url_for("staff.member_profile", member_id=int(member_id)))


@staff_bp.route("/payments/export")
@staff_required
def payments_export():
    staff = current_staff()
    rows = list_payments(
        staff["gym_id"],
        request.args.get("start_date") or None,
        request.args.get("end_date") or None,
        request.args.get("method") or None,
        request.args.get("status") or None,
        request.args.get("search") or None,
    )
    resp = make_response(export_payments_csv(rows))
    resp.headers["Content-Disposition"] = "attachment; filename=gymflow_payments.csv"
    resp.headers["Content-Type"] = "text/csv"
    return resp


# ── Bookings & Booking Config ────────────────────────────────

@staff_bp.route("/bookings")
@staff_required
def bookings():
    staff = current_staff()
    gid = staff["gym_id"]
    date_s = request.args.get("date", "")
    status = request.args.get("status", "")
    cat_id = request.args.get("category_id", "")
    trainer_id = request.args.get("trainer_id", "")
    search = request.args.get("search", "")
    rows = list_bookings(
        gid,
        date_str=date_s or None,
        category_id=int(cat_id) if cat_id.isdigit() else None,
        trainer_id=int(trainer_id) if trainer_id.isdigit() else None,
        status=status or None,
        search=search or None,
    )
    return render_template(
        "admin/bookings.html",
        **_ctx(
            "bookings",
            bookings=rows,
            categories=list_categories(gid),
            trainers=list_trainers(gid),
            classes=list_classes(gid, active_only=True),
            today=gym_today().isoformat(),
            filters={"date": date_s, "status": status, "category_id": cat_id, "trainer_id": trainer_id, "search": search},
        ),
    )


@staff_bp.route("/bookings/create", methods=["POST"])
@staff_required
def bookings_create():
    staff = current_staff()
    cat_id = request.form.get("category_id", "")
    trainer_id = request.form.get("trainer_id", "")
    class_id = request.form.get("class_id", "")
    res = create_booking(
        gym_id=staff["gym_id"],
        customer_name=request.form.get("customer_name", ""),
        phone=request.form.get("phone", ""),
        category_id=int(cat_id) if cat_id.isdigit() else 0,
        booking_date=request.form.get("booking_date", ""),
        start_time=request.form.get("start_time", ""),
        trainer_id=int(trainer_id) if trainer_id.isdigit() else None,
        class_id=int(class_id) if class_id.isdigit() else None,
        notes=request.form.get("notes", ""),
        actor=staff,
    )
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.bookings"))


@staff_bp.route("/bookings/<int:booking_id>/status", methods=["POST"])
@staff_required
def bookings_status(booking_id):
    staff = current_staff()
    new_status = request.form.get("status", "")
    res = update_booking_status(staff["gym_id"], booking_id, new_status, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(request.referrer or url_for("staff.bookings"))


@staff_bp.route("/bookings/export")
@staff_required
def bookings_export():
    staff = current_staff()
    rows = list_bookings(
        staff["gym_id"],
        date_str=request.args.get("date") or None,
        status=request.args.get("status") or None,
        search=request.args.get("search") or None,
    )
    resp = make_response(export_bookings_csv(rows))
    resp.headers["Content-Disposition"] = "attachment; filename=gymflow_bookings.csv"
    resp.headers["Content-Type"] = "text/csv"
    return resp


@staff_bp.route("/booking-config")
@owner_required
def booking_config():
    staff = current_staff()
    gid = staff["gym_id"]
    return render_template(
        "admin/booking_config.html",
        **_ctx("booking_config", categories=list_categories(gid), trainers=list_trainers(gid), classes=list_classes(gid)),
    )


@staff_bp.route("/booking-config/category/<int:cat_id>", methods=["POST"])
@owner_required
def booking_config_category(cat_id):
    staff = current_staff()
    res = update_category(staff["gym_id"], cat_id, request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.booking_config"))


@staff_bp.route("/booking-config/trainers/create", methods=["POST"])
@owner_required
def booking_config_trainer_create():
    staff = current_staff()
    res = create_trainer(staff["gym_id"], request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.booking_config"))


@staff_bp.route("/booking-config/trainers/<int:trainer_id>/toggle", methods=["POST"])
@owner_required
def booking_config_trainer_toggle(trainer_id):
    staff = current_staff()
    toggle_trainer(staff["gym_id"], trainer_id, actor=staff)
    flash("Trainer status updated.", "success")
    return redirect(url_for("staff.booking_config"))


@staff_bp.route("/booking-config/classes/create", methods=["POST"])
@owner_required
def booking_config_class_create():
    staff = current_staff()
    res = create_class(staff["gym_id"], request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.booking_config"))


@staff_bp.route("/booking-config/classes/<int:class_id>/toggle", methods=["POST"])
@owner_required
def booking_config_class_toggle(class_id):
    staff = current_staff()
    toggle_class(staff["gym_id"], class_id, actor=staff)
    flash("Class status updated.", "success")
    return redirect(url_for("staff.booking_config"))


# ── QR Scanner & Attendance ──────────────────────────────────

@staff_bp.route("/scanner")
@staff_required
def scanner():
    staff = current_staff()
    recent = list_attendance(staff["gym_id"], limit=10)
    return render_template("admin/scanner.html", **_ctx("scanner", recent_attendance=recent))


@staff_bp.route("/api/scan", methods=["POST"])
@staff_required
def api_scan():
    staff = current_staff()
    data = request.get_json(silent=True) or request.form
    token = data.get("qr_token", "")
    source = data.get("scan_source", "qr_camera")
    override = str(data.get("override_expired", "")).lower() in ("1", "true", "yes", "on")
    reason = data.get("override_reason", "")
    result = scan_qr_and_record_attendance(
        gym_id=staff["gym_id"],
        qr_token=token,
        scan_source=source,
        scanner_user=staff,
        override_expired=override,
        override_reason=reason,
    )
    status_code = 200 if result.get("success") or result.get("result") in ("expired", "pending_payment", "invalid_qr", "revoked_qr") else 400
    return jsonify(result), status_code


@staff_bp.route("/attendance")
@staff_required
def attendance():
    staff = current_staff()
    gid = staff["gym_id"]
    start_date = request.args.get("start_date", "")
    end_date = request.args.get("end_date", "")
    search = request.args.get("search", "")
    rows = list_attendance(gid, start_date or None, end_date or None, search or None)
    today_s = gym_today().isoformat()
    today_count = len(list_attendance(gid, start_date=today_s, end_date=today_s, limit=1000))
    return render_template(
        "admin/attendance.html",
        **_ctx("attendance", records=rows, today_count=today_count, filters={"start_date": start_date, "end_date": end_date, "search": search}),
    )


@staff_bp.route("/attendance/export")
@staff_required
def attendance_export():
    staff = current_staff()
    rows = list_attendance(
        staff["gym_id"],
        request.args.get("start_date") or None,
        request.args.get("end_date") or None,
        request.args.get("search") or None,
        limit=5000,
    )
    resp = make_response(export_attendance_csv(rows))
    resp.headers["Content-Disposition"] = "attachment; filename=gymflow_attendance.csv"
    resp.headers["Content-Type"] = "text/csv"
    return resp


# ── Retention: Inactive & Expiring Members ───────────────────

@staff_bp.route("/retention")
@staff_required
def retention():
    staff = current_staff()
    gid = staff["gym_id"]
    tab = request.args.get("tab", "expiring")
    expiring = list_members(gid, filter_status="expiring_soon")
    expired = list_members(gid, filter_status="expired")
    inactive_3 = list_members(gid, filter_status="inactive_3")
    inactive_7 = list_members(gid, filter_status="inactive_7")
    inactive_14 = list_members(gid, filter_status="inactive_14")
    never_visited = list_members(gid, filter_status="never_visited")
    notifications = list_recent_notifications(gid, limit=50)
    return render_template(
        "admin/retention.html",
        **_ctx(
            "retention",
            tab=tab,
            expiring=expiring,
            expired=expired,
            inactive_3=inactive_3,
            inactive_7=inactive_7,
            inactive_14=inactive_14,
            never_visited=never_visited,
            notifications=notifications,
        ),
    )


# ── Analytics (Owner) ────────────────────────────────────────

@staff_bp.route("/analytics")
@owner_required
def analytics():
    staff = current_staff()
    preset = request.args.get("preset", "this_month")
    start_s, end_s, active_preset = resolve_date_range(
        preset, request.args.get("start_date", ""), request.args.get("end_date", "")
    )
    data = get_full_analytics(staff["gym_id"], start_s, end_s)
    return render_template(
        "admin/analytics.html",
        **_ctx("analytics", data=data, preset=active_preset),
    )


# ── Staff Management (Owner) ─────────────────────────────────

@staff_bp.route("/staff")
@owner_required
def staff_page():
    staff = current_staff()
    return render_template("admin/staff.html", **_ctx("staff", users=list_staff(staff["gym_id"])))


@staff_bp.route("/staff/create", methods=["POST"])
@owner_required
def staff_create():
    staff = current_staff()
    res = create_staff(
        staff["gym_id"],
        request.form.get("full_name", ""),
        request.form.get("email", ""),
        request.form.get("password", ""),
        request.form.get("role", "receptionist"),
        request.form.get("phone", ""),
        actor=staff,
    )
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.staff_page"))


@staff_bp.route("/staff/<int:user_id>/toggle", methods=["POST"])
@owner_required
def staff_toggle(user_id):
    staff = current_staff()
    res = toggle_staff_active(staff["gym_id"], user_id, actor=staff)
    flash("Staff account updated." if res["success"] else res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.staff_page"))


# ── WhatsApp Management (Owner) ──────────────────────────────

@staff_bp.route("/whatsapp")
@owner_required
def whatsapp_page():
    staff = current_staff()
    gid = staff["gym_id"]
    wa_health = get_whatsapp_health(gid)
    msg_type = request.args.get("type", "").strip()
    msg_status = request.args.get("status", "").strip()
    all_msgs = list_whatsapp_messages(gid, 120)
    filtered = [
        m for m in all_msgs
        if (not msg_type or m.get("message_type") == msg_type)
        and (not msg_status or m.get("status") == msg_status)
    ]
    all_members = list_members(gid)
    opt_in_count = sum(1 for m in all_members if m.get("whatsapp_opt_in"))
    opt_out_count = len(all_members) - opt_in_count
    msg_types = sorted({m.get("message_type", "") for m in all_msgs if m.get("message_type")})
    return render_template(
        "admin/whatsapp.html",
        **_ctx(
            "whatsapp",
            wa_health=wa_health,
            wa_messages=filtered[:60],
            msg_types=msg_types,
            filters={"type": msg_type, "status": msg_status},
            opt_in_count=opt_in_count,
            opt_out_count=opt_out_count,
            button_interactions=get_recent_button_interactions(gid, 20),
        ),
    )


# ── Settings, Integrations, Job History & Audit Logs (Owner) ─

@staff_bp.route("/settings")
@owner_required
def settings():
    staff = current_staff()
    gid = staff["gym_id"]
    wallet_ready, wallet_reason = is_google_wallet_configured(gid)
    wa_health = get_whatsapp_health(gid)
    return render_template(
        "admin/settings.html",
        **_ctx(
            "settings",
            wa_configured=is_whatsapp_configured(),
            wa_health=wa_health,
            wallet_ready=wallet_ready,
            wallet_reason=wallet_reason,
            job_runs=list_job_runs(gid, 30),
            audit_logs=get_audit_logs(gid, 40),
            wa_messages=list_whatsapp_messages(gid, 50),
            button_interactions=get_recent_button_interactions(gid, 25),
        ),
    )


@staff_bp.route("/settings/whatsapp/test", methods=["POST"])
@owner_required
def settings_whatsapp_test():
    staff = current_staff()
    confirmed = request.form.get("confirm_send") in ("1", "on", "true")
    if not confirmed:
        flash("Please check the confirmation box before sending a test WhatsApp message.", "error")
        return redirect(url_for("staff.settings"))
    phone = request.form.get("test_phone", "")
    res = send_test_whatsapp(staff["gym_id"], phone, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.settings"))


@staff_bp.route("/settings/whatsapp/retry/<int:message_id>", methods=["POST"])
@owner_required
def settings_whatsapp_retry(message_id):
    staff = current_staff()
    res = retry_message_by_id(staff["gym_id"], message_id, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.settings"))


@staff_bp.route("/settings/gym", methods=["POST"])
@owner_required
def settings_gym():
    staff = current_staff()
    res = update_gym_details(staff["gym_id"], request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.settings"))


@staff_bp.route("/settings/rules", methods=["POST"])
@owner_required
def settings_rules():
    staff = current_staff()
    res = update_settings(staff["gym_id"], request.form, actor=staff)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("staff.settings"))


@staff_bp.route("/settings/run-job/<job_name>", methods=["POST"])
@owner_required
def settings_run_job(job_name):
    staff = current_staff()
    gid = staff["gym_id"]
    if job_name == "expiry_reminders":
        res = job_expiry_reminders(gid)
    elif job_name == "inactivity_reminders":
        res = job_inactivity_reminders(gid)
    elif job_name == "whatsapp_retries":
        res = job_retry_whatsapp(gid)
    else:
        abort(404)
    flash(f"Job '{job_name}' finished: {res}", "success" if res.get("status") == "success" else "error")
    return redirect(url_for("staff.settings"))
