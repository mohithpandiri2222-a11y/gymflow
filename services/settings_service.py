from db.connection import get_db, normalize_phone
from services.audit_service import log_audit
from services.auth_service import hash_password


def get_gym(gym_id: int) -> dict:
    conn = get_db()
    row = conn.execute("SELECT * FROM gyms WHERE id=?", (gym_id,)).fetchone()
    conn.close()
    return dict(row) if row else {}


def get_settings(gym_id: int) -> dict:
    conn = get_db()
    row = conn.execute("SELECT * FROM gym_settings WHERE gym_id=?", (gym_id,)).fetchone()
    conn.close()
    return dict(row) if row else {
        "gym_id": gym_id,
        "expiring_soon_days": 7,
        "inactivity_days_tier1": 3,
        "inactivity_days_tier2": 7,
        "inactivity_days_tier3": 14,
        "inactivity_repeat_days": 4,
        "expiry_reminder_days": "7,3,1,0",
        "qr_scan_cooldown_mins": 30,
        "booking_cancel_cutoff_hours": 2,
        "allow_expired_override": 0,
        "auto_confirm_bookings": 1,
        "whatsapp_enabled": 1,
        "wallet_enabled": 1,
        "wallet_issuer_id": "",
        "wallet_class_suffix": "gymflow_membership_v1",
    }


def update_gym_details(gym_id: int, data: dict, actor: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        return {"success": False, "message": "Gym name is required."}
    phone = normalize_phone(data.get("phone"))
    email = (data.get("email") or "").strip()
    address = (data.get("address") or "").strip()
    currency_symbol = (data.get("currency_symbol") or "₹").strip()[:4] or "₹"
    timezone = (data.get("timezone") or "Asia/Kolkata").strip()
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(timezone)
    except Exception:
        return {"success": False, "message": "Invalid timezone name."}

    conn = get_db()
    conn.execute(
        """UPDATE gyms SET name=?, phone=?, email=?, address=?, timezone=?, currency_symbol=?
           WHERE id=?""",
        (name, phone, email, address, timezone, currency_symbol, gym_id),
    )
    log_audit(gym_id, "gym.update", "gym", gym_id, {"name": name, "timezone": timezone},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "message": "Gym details updated."}


def update_settings(gym_id: int, data: dict, actor: dict) -> dict:
    def _pos_int(val, default, lo=0, hi=365):
        try:
            n = int(val)
            return max(lo, min(hi, n))
        except (TypeError, ValueError):
            return default

    expiring_soon_days = _pos_int(data.get("expiring_soon_days"), 7, 1, 60)
    tier1 = _pos_int(data.get("inactivity_days_tier1"), 3, 1, 60)
    tier2 = _pos_int(data.get("inactivity_days_tier2"), 7, tier1, 90)
    tier3 = _pos_int(data.get("inactivity_days_tier3"), 14, tier2, 180)
    repeat_days = _pos_int(data.get("inactivity_repeat_days"), 4, 1, 60)
    cooldown = _pos_int(data.get("qr_scan_cooldown_mins"), 30, 0, 720)
    cutoff = _pos_int(data.get("booking_cancel_cutoff_hours"), 2, 0, 72)

    raw_schedule = (data.get("expiry_reminder_days") or "7,3,1,0").strip()
    valid_days = []
    for part in raw_schedule.split(","):
        p = part.strip()
        if p.isdigit():
            valid_days.append(str(int(p)))
    expiry_reminder_days = ",".join(sorted(set(valid_days), key=lambda x: -int(x))) or "7,3,1,0"

    allow_override = 1 if data.get("allow_expired_override") in ("1", "on", "true", True) else 0
    auto_confirm = 1 if data.get("auto_confirm_bookings") in ("1", "on", "true", True) else 0
    wa_enabled = 1 if data.get("whatsapp_enabled") in ("1", "on", "true", True) else 0
    wallet_enabled = 1 if data.get("wallet_enabled") in ("1", "on", "true", True) else 0
    issuer_id = (data.get("wallet_issuer_id") or "").strip()
    class_suffix = (data.get("wallet_class_suffix") or "gymflow_membership_v1").strip()

    conn = get_db()
    conn.execute(
        """UPDATE gym_settings SET
           expiring_soon_days=?, inactivity_days_tier1=?, inactivity_days_tier2=?,
           inactivity_days_tier3=?, inactivity_repeat_days=?, expiry_reminder_days=?,
           qr_scan_cooldown_mins=?, booking_cancel_cutoff_hours=?,
           allow_expired_override=?, auto_confirm_bookings=?,
           whatsapp_enabled=?, wallet_enabled=?, wallet_issuer_id=?, wallet_class_suffix=?,
           updated_at=CURRENT_TIMESTAMP
           WHERE gym_id=?""",
        (
            expiring_soon_days, tier1, tier2, tier3, repeat_days, expiry_reminder_days,
            cooldown, cutoff, allow_override, auto_confirm,
            wa_enabled, wallet_enabled, issuer_id, class_suffix, gym_id,
        ),
    )
    log_audit(
        gym_id, "settings.update", "gym_settings", gym_id,
        {"expiring_soon_days": expiring_soon_days, "inactivity_days_tier1": tier1, "allow_expired_override": allow_override},
        actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn,
    )
    conn.commit()
    conn.close()
    return {"success": True, "message": "Settings saved."}


def list_staff(gym_id: int) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        "SELECT id, full_name, email, phone, role, is_active, created_at FROM users WHERE gym_id=? ORDER BY role, full_name",
        (gym_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_staff(gym_id: int, full_name: str, email: str, password: str, role: str = "receptionist", phone: str = "", actor: dict | None = None) -> dict:
    full_name = full_name.strip()
    email = email.strip().lower()
    if not full_name or not email or len(password) < 8:
        return {"success": False, "message": "Name, valid email, and password (min 8 chars) are required."}
    if role not in ("owner", "receptionist"):
        return {"success": False, "message": "Invalid role."}

    conn = get_db()
    exists = conn.execute("SELECT 1 FROM users WHERE gym_id=? AND LOWER(email)=?", (gym_id, email)).fetchone()
    if exists:
        conn.close()
        return {"success": False, "message": "A staff account with that email already exists."}

    cur = conn.execute(
        """INSERT INTO users (gym_id, full_name, email, phone, password_hash, role, is_active)
           VALUES (?, ?, ?, ?, ?, ?, 1)""",
        (gym_id, full_name, email, normalize_phone(phone), hash_password(password), role),
    )
    uid = cur.lastrowid
    if actor:
        log_audit(gym_id, "staff.create", "user", uid, {"email": email, "role": role},
                  actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "user_id": uid, "message": f"{role.title()} account created."}


def toggle_staff_active(gym_id: int, user_id: int, actor: dict) -> dict:
    if user_id == actor["id"]:
        return {"success": False, "message": "You cannot deactivate your own account."}
    conn = get_db()
    row = conn.execute("SELECT id, email, is_active FROM users WHERE gym_id=? AND id=?", (gym_id, user_id)).fetchone()
    if not row:
        conn.close()
        return {"success": False, "message": "Staff account not found."}
    new_state = 0 if row["is_active"] else 1
    conn.execute("UPDATE users SET is_active=? WHERE id=?", (new_state, user_id))
    log_audit(gym_id, "staff.toggle_active", "user", user_id, {"is_active": new_state, "email": row["email"]},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "is_active": new_state}
