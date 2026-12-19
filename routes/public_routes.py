import logging
from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, Response, session, url_for
from db.connection import get_default_gym_id, gym_today
from services.auth_service import (
    authenticate_member,
    clear_attempts,
    current_member_id,
    get_csrf_token,
    is_rate_limited,
    login_member_session,
    member_required,
    record_failed_attempt,
    verify_csrf_token,
)
from services.booking_service import cancel_booking, create_booking, get_available_slots, list_bookings, list_categories, list_classes, list_trainers
from services.member_service import get_full_member_profile, register_member
from services.membership_service import list_plans
from services.settings_service import get_gym, get_settings
from services.wallet_service import ensure_wallet_pass, render_qr_svg, sync_member_pass

logger = logging.getLogger(__name__)
public_bp = Blueprint("public", __name__)


@public_bp.before_request
def _csrf_guard():
    if request.method == "POST" and not request.path.startswith("/api/"):
        verify_csrf_token()


@public_bp.route("/health")
def health():
    return jsonify({"status": "ok", "service": "GymFlow"})


@public_bp.route("/")
def home():
    gym_id = get_default_gym_id()
    gym = get_gym(gym_id)
    categories = list_categories(gym_id, enabled_only=True)
    plans = list_plans(gym_id, include_inactive=False)
    return render_template("public/home.html", gym=gym, categories=categories, plans=plans)


# ── Customer Booking (No Mandatory Account) ──────────────────

@public_bp.route("/book", methods=["GET"])
def book():
    gym_id = get_default_gym_id()
    gym = get_gym(gym_id)
    categories = list_categories(gym_id, enabled_only=True)
    trainers = list_trainers(gym_id, active_only=True)
    classes = list_classes(gym_id, active_only=True)
    member = None
    mid = current_member_id()
    if mid:
        member = get_full_member_profile(gym_id, mid)
    return render_template(
        "public/book.html",
        gym=gym,
        categories=categories,
        trainers=trainers,
        classes=classes,
        member=member,
        today=gym_today().isoformat(),
    )


@public_bp.route("/api/book/availability", methods=["GET"])
def book_availability():
    gym_id = get_default_gym_id()
    cat_id = request.args.get("category_id", "")
    date_str = request.args.get("date", "")
    trainer_id = request.args.get("trainer_id", "")
    class_id = request.args.get("class_id", "")
    if not cat_id.isdigit() or not date_str:
        return jsonify({"slots": []})
    slots = get_available_slots(
        gym_id,
        int(cat_id),
        date_str,
        trainer_id=int(trainer_id) if trainer_id.isdigit() else None,
        class_id=int(class_id) if class_id.isdigit() else None,
    )
    return jsonify({"slots": slots})


@public_bp.route("/book/create", methods=["POST"])
def book_create():
    gym_id = get_default_gym_id()
    cat_id = request.form.get("category_id", "")
    trainer_id = request.form.get("trainer_id", "")
    class_id = request.form.get("class_id", "")
    booking_date = request.form.get("booking_date", "")
    start_time = request.form.get("start_time", "")
    customer_name = request.form.get("customer_name", "")
    phone = request.form.get("phone", "")
    notes = request.form.get("notes", "")

    if not cat_id.isdigit():
        flash("Please choose a valid booking category.", "error")
        return redirect(url_for("public.book"))

    res = create_booking(
        gym_id=gym_id,
        customer_name=customer_name,
        phone=phone,
        category_id=int(cat_id),
        booking_date=booking_date,
        start_time=start_time,
        trainer_id=int(trainer_id) if trainer_id.isdigit() else None,
        class_id=int(class_id) if class_id.isdigit() else None,
        member_id=current_member_id(),
        notes=notes,
    )
    if res["success"]:
        flash(
            f"Booking confirmed! ID: {res['booking_code']} — {res['category_name']} on {res['booking_date']} at {res['start_time']} ({res['status'].upper()}).",
            "success",
        )
        if current_member_id():
            return redirect(url_for("public.member_portal"))
        return render_template("public/book_success.html", gym=get_gym(gym_id), booking=res)

    flash(res["message"], "error")
    return redirect(url_for("public.book"))


# ── Member Account Portal (Optional Login for History & QR) ──

@public_bp.route("/member/login", methods=["GET", "POST"])
def member_login():
    if current_member_id():
        return redirect(url_for("public.member_portal"))
    gym = get_gym(get_default_gym_id())
    if request.method == "POST":
        key = f"member:{request.remote_addr or 'unknown'}"
        if is_rate_limited(key):
            flash("Too many failed attempts. Try again later.", "error")
            return render_template("public/member_login.html", gym=gym), 429
        identifier = request.form.get("identifier", "")
        password = request.form.get("password", "")
        member = authenticate_member(identifier, password)
        if member:
            clear_attempts(key)
            login_member_session(member)
            return redirect(url_for("public.member_portal"))
        record_failed_attempt(key)
        flash("Invalid phone/member ID or password.", "error")
    return render_template("public/member_login.html", gym=gym)


@public_bp.route("/member/register", methods=["POST"])
def member_register():
    gym_id = get_default_gym_id()
    full_name = request.form.get("full_name", "")
    phone = request.form.get("phone", "")
    email = request.form.get("email", "")
    password = request.form.get("password", "")
    if len(password) < 6:
        flash("Password must be at least 6 characters.", "error")
        return redirect(url_for("public.member_login"))

    res = register_member(
        gym_id=gym_id,
        full_name=full_name,
        phone=phone,
        email=email,
        password=password,
    )
    if res["success"]:
        member = get_full_member_profile(gym_id, res["member_id"])
        login_member_session(member)
        flash(
            f"Welcome! Your Member ID is {res['member_code']}. Visit reception to select a plan & activate your membership.",
            "success",
        )
        return redirect(url_for("public.member_portal"))
    flash(res["message"], "error")
    return redirect(url_for("public.member_login"))


@public_bp.route("/member/logout")
def member_logout():
    for k in ("member_id", "member_gym_id", "member_name", "member_code"):
        session.pop(k, None)
    return redirect(url_for("public.home"))


@public_bp.route("/member/")
@member_required
def member_portal():
    gym_id = get_default_gym_id()
    gym = get_gym(gym_id)
    settings = get_settings(gym_id)
    mid = current_member_id()
    member = get_full_member_profile(gym_id, mid)
    if not member:
        session.pop("member_id", None)
        return redirect(url_for("public.member_login"))
    pass_info = sync_member_pass(gym_id, mid)
    plans = list_plans(gym_id, include_inactive=False)
    return render_template(
        "public/member_portal.html",
        gym=gym,
        settings=settings,
        member=member,
        pass_info=pass_info,
        plans=plans,
        today=gym_today().isoformat(),
    )


@public_bp.route("/member/bookings/<int:booking_id>/cancel", methods=["POST"])
@member_required
def member_cancel_booking(booking_id):
    gym_id = get_default_gym_id()
    mid = current_member_id()
    member = get_full_member_profile(gym_id, mid)
    if not member:
        abort(404)
    allowed_ids = {b["id"] for b in list_bookings(gym_id, member_id=mid)} | {
        b["id"] for b in list_bookings(gym_id, phone=member["phone"])
    }
    if booking_id not in allowed_ids:
        abort(403)
    res = cancel_booking(gym_id, booking_id, cancelled_by=f"member:{member['member_code']}", enforce_cutoff=True)
    flash(res["message"], "success" if res["success"] else "error")
    return redirect(url_for("public.member_portal"))


@public_bp.route("/member/qr-svg")
@member_required
def member_qr_svg():
    gym_id = get_default_gym_id()
    mid = current_member_id()
    wp = ensure_wallet_pass(gym_id, mid)
    svg = render_qr_svg(wp["qr_token"])
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})
