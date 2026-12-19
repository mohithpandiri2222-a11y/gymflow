import hmac
import secrets
import time
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (
    Blueprint,
    abort,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from admin_dashboard import services as svc
from config import Config
from db.connection import get_db

admin_bp = Blueprint(
    "admin",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/admin/static",
)

# Simple in-memory rate limiter for login attempts (per IP)
_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_LOGIN_WINDOW_SECS = 300
_LOGIN_MAX_ATTEMPTS = 10


def _is_rate_limited(ip: str) -> bool:
    now = time.time()
    attempts = [t for t in _LOGIN_ATTEMPTS.get(ip, []) if now - t < _LOGIN_WINDOW_SECS]
    _LOGIN_ATTEMPTS[ip] = attempts
    return len(attempts) >= _LOGIN_MAX_ATTEMPTS


def _record_failed_login(ip: str) -> None:
    _LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())


def _clear_login_attempts(ip: str) -> None:
    _LOGIN_ATTEMPTS.pop(ip, None)


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


def verify_csrf() -> None:
    expected = session.get("_csrf_token", "")
    submitted = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        abort(400, description="Invalid CSRF token.")


@admin_bp.before_request
def _protect_posts():
    if request.method == "POST":
        verify_csrf()


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin.login"))
        return f(*args, **kwargs)

    return decorated


def _today():
    return datetime.now(ZoneInfo(Config.TIMEZONE)).date()


@admin_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("admin_logged_in"):
        return redirect(url_for("admin.dashboard"))
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        if _is_rate_limited(ip):
            return render_template("admin/login.html", error="Too many failed attempts. Please try again later."), 429
        pwd = request.form.get("password", "")
        if Config.ADMIN_PASSWORD_HASH and check_password_hash(Config.ADMIN_PASSWORD_HASH, pwd):
            _clear_login_attempts(ip)
            session.clear()
            session["admin_logged_in"] = True
            session.permanent = True
            get_csrf_token()
            return redirect(url_for("admin.dashboard"))
        _record_failed_login(ip)
        error = "Invalid password. Please try again."
    return render_template("admin/login.html", error=error)


@admin_bp.route("/secret-<token>")
def secret_login(token):
    if not Config.ENABLE_SECRET_LOGIN or not Config.ADMIN_SECRET_URL:
        abort(404)
    if hmac.compare_digest(token, Config.ADMIN_SECRET_URL):
        session.clear()
        session["admin_logged_in"] = True
        session.permanent = True
        get_csrf_token()
        return redirect(url_for("admin.dashboard"))
    return redirect(url_for("admin.login"))


@admin_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


@admin_bp.route("/")
@login_required
def dashboard():
    stats = svc.get_dashboard_stats()
    today_date = _today()
    today_str = today_date.strftime("%Y-%m-%d")
    tomorrow_str = (today_date + timedelta(days=1)).strftime("%Y-%m-%d")
    today_appts = svc.get_appointments_for_date(today_str)
    tomorrow_appts = svc.get_appointments_for_date(tomorrow_str)
    return render_template(
        "admin/dashboard.html",
        stats=stats,
        today_appts=today_appts,
        tomorrow_appts=tomorrow_appts,
        today=today_str,
        tomorrow=tomorrow_str,
    )


@admin_bp.route("/appointments")
@login_required
def appointments():
    date = request.args.get("date", "")
    doctor_id = request.args.get("doctor_id", "")
    department = request.args.get("department", "")
    status = request.args.get("status", "")
    appts = svc.get_all_appointments(
        date=date or None,
        doctor_id=int(doctor_id) if doctor_id.isdigit() else None,
        department=department or None,
        status=status or None,
    )
    db = get_db()
    doctors = db.execute("SELECT id, name, department FROM doctors ORDER BY name").fetchall()
    departments = db.execute("SELECT DISTINCT department FROM doctors ORDER BY department").fetchall()
    db.close()
    return render_template(
        "admin/appointments.html",
        appts=appts,
        doctors=[dict(d) for d in doctors],
        departments=[r["department"] for r in departments],
        filters={"date": date, "doctor_id": doctor_id, "department": department, "status": status},
    )


@admin_bp.route("/cancel-appointment/<int:appt_id>", methods=["POST"])
@login_required
def cancel_appointment(appt_id):
    svc.cancel_appointment(appt_id)
    flash("Appointment cancelled.", "success")
    return redirect(request.referrer or url_for("admin.appointments"))


@admin_bp.route("/complete-appointment/<int:appt_id>", methods=["POST"])
@login_required
def complete_appointment(appt_id):
    svc.complete_appointment(appt_id)
    flash("Appointment marked as completed.", "success")
    return redirect(request.referrer or url_for("admin.appointments"))


@admin_bp.route("/export-csv")
@login_required
def export_csv():
    date = request.args.get("date", "")
    doctor_id = request.args.get("doctor_id", "")
    department = request.args.get("department", "")
    status = request.args.get("status", "")
    appts = svc.get_all_appointments(
        date=date or None,
        doctor_id=int(doctor_id) if doctor_id.isdigit() else None,
        department=department or None,
        status=status or None,
    )
    csv_data = svc.export_csv(appts)
    response = make_response(csv_data)
    response.headers["Content-Disposition"] = "attachment; filename=appointments.csv"
    response.headers["Content-Type"] = "text/csv"
    return response


@admin_bp.route("/doctors")
@login_required
def doctors():
    all_doctors = svc.get_all_doctors()
    today = _today().strftime("%Y-%m-%d")
    return render_template("admin/doctors.html", doctors=all_doctors, today=today)


@admin_bp.route("/mark-leave", methods=["POST"])
@login_required
def mark_leave():
    doctor_id = request.form.get("doctor_id", "")
    leave_date = request.form.get("leave_date", "")
    reason = request.form.get("reason", "")
    if doctor_id.isdigit() and leave_date:
        svc.mark_doctor_leave(int(doctor_id), leave_date, reason)
        flash("Leave marked successfully.", "success")
    return redirect(url_for("admin.doctors"))


@admin_bp.route("/remove-leave/<int:leave_id>", methods=["POST"])
@login_required
def remove_leave(leave_id):
    svc.remove_doctor_leave(leave_id)
    flash("Leave removed.", "success")
    return redirect(url_for("admin.doctors"))


@admin_bp.route("/analytics")
@login_required
def analytics():
    data = svc.get_analytics_data()
    return render_template("admin/analytics.html", data=data)


@admin_bp.route("/patients")
@login_required
def patients():
    search = request.args.get("search", "")
    all_patients = svc.get_all_patients(search=search or None)
    return render_template("admin/patients.html", patients=all_patients, search=search)
