import calendar
from datetime import date, datetime, timedelta
from db.connection import get_db, gym_today
from services.audit_service import log_audit
from services.settings_service import get_settings


def add_months(start: date, months: int) -> date:
    month_idx = start.month - 1 + months
    year = start.year + month_idx // 12
    month = month_idx % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def calculate_expiry(start_date: date, duration_months: int = 0, duration_days: int = 0) -> date:
    """Compute expiry date cleanly from plan duration (calendar-day semantics)."""
    if duration_months and duration_months > 0:
        return add_months(start_date, duration_months)
    return start_date + timedelta(days=max(1, duration_days or 30))


def evaluate_membership_status(expiry_date_str: str | None, today: date | None = None, expiring_soon_days: int = 7) -> dict:
    """
    Deterministic calendar-day membership status rule:
      days_remaining = (expiry_date - today).days
      > expiring_soon_days  -> active
      1..expiring_soon_days -> expiring_soon
      <= 0                  -> expired   (zero days remaining MUST be EXPIRED!)
    """
    if not expiry_date_str:
        return {
            "status": "none",
            "label": "NO MEMBERSHIP",
            "days_remaining": 0,
            "is_allowed": False,
        }
    ref_today = today or gym_today()
    expiry = datetime.strptime(expiry_date_str, "%Y-%m-%d").date()
    days_remaining = (expiry - ref_today).days
    if days_remaining <= 0:
        return {
            "status": "expired",
            "label": "EXPIRED",
            "days_remaining": days_remaining,
            "is_allowed": False,
        }
    if days_remaining <= expiring_soon_days:
        return {
            "status": "expiring_soon",
            "label": "EXPIRING SOON",
            "days_remaining": days_remaining,
            "is_allowed": True,
        }
    return {
        "status": "active",
        "label": "ACTIVE",
        "days_remaining": days_remaining,
        "is_allowed": True,
    }


def list_plans(gym_id: int, include_inactive: bool = False) -> list[dict]:
    conn = get_db()
    if include_inactive:
        rows = conn.execute(
            "SELECT * FROM membership_plans WHERE gym_id=? ORDER BY is_active DESC, price_amount ASC",
            (gym_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM membership_plans WHERE gym_id=? AND is_active=1 ORDER BY price_amount ASC",
            (gym_id,),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_plan(gym_id: int, plan_id: int) -> dict | None:
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM membership_plans WHERE gym_id=? AND id=?", (gym_id, plan_id)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def create_plan(gym_id: int, name: str, duration_months: int, duration_days: int, price_amount: float, description: str = "", actor: dict | None = None) -> dict:
    name = name.strip()
    if not name or price_amount < 0:
        return {"success": False, "message": "Valid plan name and non-negative price are required."}
    if duration_months <= 0 and duration_days <= 0:
        return {"success": False, "message": "Duration must be positive."}

    days = duration_days if duration_days > 0 else duration_months * 30
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO membership_plans (gym_id, name, duration_months, duration_days, price_amount, description, is_active)
           VALUES (?, ?, ?, ?, ?, ?, 1)""",
        (gym_id, name, max(0, duration_months), days, float(price_amount), description.strip()),
    )
    pid = cur.lastrowid
    if actor:
        log_audit(gym_id, "plan.create", "membership_plan", pid, {"name": name, "price": price_amount},
                  actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "plan_id": pid, "message": f"Plan '{name}' created."}


def update_plan(gym_id: int, plan_id: int, name: str, duration_months: int, duration_days: int, price_amount: float, description: str = "", actor: dict | None = None) -> dict:
    name = name.strip()
    if not name or price_amount < 0:
        return {"success": False, "message": "Valid plan name and price are required."}
    days = duration_days if duration_days > 0 else max(1, duration_months * 30)
    conn = get_db()
    cur = conn.execute(
        """UPDATE membership_plans
           SET name=?, duration_months=?, duration_days=?, price_amount=?, description=?
           WHERE gym_id=? AND id=?""",
        (name, max(0, duration_months), days, float(price_amount), description.strip(), gym_id, plan_id),
    )
    if cur.rowcount == 0:
        conn.close()
        return {"success": False, "message": "Plan not found."}
    if actor:
        log_audit(gym_id, "plan.update", "membership_plan", plan_id, {"name": name, "price": price_amount},
                  actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "message": f"Plan '{name}' updated."}


def toggle_plan_active(gym_id: int, plan_id: int, actor: dict | None = None) -> dict:
    conn = get_db()
    row = conn.execute("SELECT id, name, is_active FROM membership_plans WHERE gym_id=? AND id=?", (gym_id, plan_id)).fetchone()
    if not row:
        conn.close()
        return {"success": False, "message": "Plan not found."}
    new_state = 0 if row["is_active"] else 1
    conn.execute("UPDATE membership_plans SET is_active=? WHERE id=?", (new_state, plan_id))
    if actor:
        log_audit(gym_id, "plan.toggle_active", "membership_plan", plan_id, {"is_active": new_state, "name": row["name"]},
                  actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "is_active": new_state}


def get_current_membership(gym_id: int, member_id: int, conn=None) -> dict | None:
    """Return latest activated membership (status='active') joined with plan info & computed status."""
    owns = conn is None
    if owns:
        conn = get_db()
    row = conn.execute(
        """SELECT ms.*, mp.name as plan_name, mp.price_amount, mp.duration_months, mp.duration_days
           FROM memberships ms
           JOIN membership_plans mp ON ms.plan_id = mp.id
           WHERE ms.gym_id=? AND ms.member_id=? AND ms.status='active'
           ORDER BY ms.expiry_date DESC, ms.id DESC LIMIT 1""",
        (gym_id, member_id),
    ).fetchone()
    if owns:
        conn.close()
    if not row:
        return None
    d = dict(row)
    settings = get_settings(gym_id)
    ev = evaluate_membership_status(d["expiry_date"], expiring_soon_days=settings["expiring_soon_days"])
    d["computed_status"] = ev["status"]
    d["status_label"] = ev["label"]
    d["days_remaining"] = ev["days_remaining"]
    d["is_allowed"] = ev["is_allowed"]
    return d


def get_member_membership_history(gym_id: int, member_id: int) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        """SELECT ms.*, mp.name as plan_name, mp.price_amount, u.full_name as activated_by_name
           FROM memberships ms
           JOIN membership_plans mp ON ms.plan_id = mp.id
           LEFT JOIN users u ON ms.activated_by = u.id
           WHERE ms.gym_id=? AND ms.member_id=?
           ORDER BY ms.created_at DESC, ms.id DESC""",
        (gym_id, member_id),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def assign_pending_membership(gym_id: int, member_id: int, plan_id: int, start_date_str: str | None = None, notes: str = "") -> dict:
    """Assign a plan as PENDING_PAYMENT — does NOT activate membership until payment is confirmed."""
    plan = get_plan(gym_id, plan_id)
    if not plan:
        return {"success": False, "message": "Selected membership plan not found."}
    start = datetime.strptime(start_date_str, "%Y-%m-%d").date() if start_date_str else gym_today()
    expiry = calculate_expiry(start, plan["duration_months"], plan["duration_days"])

    conn = get_db()
    cur = conn.execute(
        """INSERT INTO memberships (gym_id, member_id, plan_id, start_date, expiry_date, status, notes)
           VALUES (?, ?, ?, ?, ?, 'pending_payment', ?)""",
        (gym_id, member_id, plan_id, start.isoformat(), expiry.isoformat(), notes.strip()),
    )
    ms_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"success": True, "membership_id": ms_id, "start_date": start.isoformat(), "expiry_date": expiry.isoformat()}
