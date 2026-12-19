import hmac
import secrets
import time
from functools import wraps
from flask import abort, flash, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from db.connection import get_db, get_default_gym_id, normalize_phone

_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_WINDOW_SECS = 300
_MAX_ATTEMPTS = 12


def is_rate_limited(key: str) -> bool:
    now = time.time()
    recent = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < _WINDOW_SECS]
    _LOGIN_ATTEMPTS[key] = recent
    return len(recent) >= _MAX_ATTEMPTS


def record_failed_attempt(key: str) -> None:
    _LOGIN_ATTEMPTS.setdefault(key, []).append(time.time())


def clear_attempts(key: str) -> None:
    _LOGIN_ATTEMPTS.pop(key, None)


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


def verify_csrf_token() -> None:
    expected = session.get("_csrf_token", "")
    submitted = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        abort(400, description="Invalid or missing CSRF token.")


def authenticate_staff(email: str, password: str, gym_id: int | None = None) -> dict | None:
    conn = get_db()
    gid = gym_id or get_default_gym_id(conn)
    user = conn.execute(
        "SELECT * FROM users WHERE gym_id=? AND LOWER(email)=? AND is_active=1",
        (gid, email.strip().lower()),
    ).fetchone()
    conn.close()
    if user and check_password_hash(user["password_hash"], password):
        return dict(user)
    return None


def authenticate_member(identifier: str, password: str, gym_id: int | None = None) -> dict | None:
    conn = get_db()
    gid = gym_id or get_default_gym_id(conn)
    ident = identifier.strip()
    phone = normalize_phone(ident)
    member = conn.execute(
        """SELECT * FROM members
           WHERE gym_id=? AND (phone=? OR LOWER(email)=? OR UPPER(member_code)=?)""",
        (gid, phone, ident.lower(), ident.upper()),
    ).fetchone()
    conn.close()
    if member and member["password_hash"] and check_password_hash(member["password_hash"], password):
        return dict(member)
    return None


def hash_password(password: str) -> str:
    return generate_password_hash(password)


def login_staff_session(user: dict) -> None:
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["gym_id"] = user["gym_id"]
    session["role"] = user["role"]
    session["user_name"] = user["full_name"]
    session["user_email"] = user["email"]
    get_csrf_token()


def login_member_session(member: dict) -> None:
    # Preserve staff session if present? Better to isolate cleanly:
    session.pop("member_id", None)
    session.permanent = True
    session["member_id"] = member["id"]
    session["member_gym_id"] = member["gym_id"]
    session["member_name"] = member["full_name"]
    session["member_code"] = member["member_code"]
    get_csrf_token()


def current_staff() -> dict | None:
    if not session.get("user_id") or not session.get("role"):
        return None
    return {
        "id": session["user_id"],
        "gym_id": session["gym_id"],
        "role": session["role"],
        "full_name": session.get("user_name", ""),
        "email": session.get("user_email", ""),
    }


def current_member_id() -> int | None:
    return session.get("member_id")


def staff_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id") or session.get("role") not in ("owner", "receptionist"):
            if request.path.startswith("/admin/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("staff.login"))
        return f(*args, **kwargs)
    return decorated


def owner_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id") or session.get("role") not in ("owner", "receptionist"):
            if request.path.startswith("/admin/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("staff.login"))
        if session.get("role") != "owner":
            if request.path.startswith("/admin/api/"):
                return jsonify({"error": "forbidden", "message": "Owner permission required"}), 403
            flash("Owner permission is required to access that page.", "error")
            return redirect(url_for("staff.dashboard"))
        return f(*args, **kwargs)
    return decorated


def member_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("member_id"):
            return redirect(url_for("public.member_login"))
        return f(*args, **kwargs)
    return decorated
