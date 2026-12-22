from datetime import datetime
from db.connection import get_db, gym_today, next_code, normalize_phone
from services.audit_service import log_audit
from services.auth_service import hash_password
from services.membership_service import evaluate_membership_status
from services.settings_service import get_settings


def _enrich_member(row: dict, settings: dict, today) -> dict:
    # Compute pending payment info (if member has an unpaid/partial membership)
    pend_price = round(float(row.get("pending_plan_price") or 0), 2)
    pend_paid = round(float(row.get("pending_amount_paid") or 0), 2)
    pend_balance = round(max(0.0, pend_price - pend_paid), 2) if row.get("pending_membership_id") else 0.0
    row["pending_balance_due"] = pend_balance

    ev = evaluate_membership_status(row.get("expiry_date"), today=today, expiring_soon_days=settings["expiring_soon_days"])
    # Defense-in-depth: an active membership row without full payment MUST appear as PENDING PAYMENT!
    if row.get("membership_id") and row.get("active_plan_price") is not None:
        act_price = round(float(row.get("active_plan_price") or 0), 2)
        act_paid = round(float(row.get("active_amount_paid") or 0), 2)
        if act_price > 0 and act_paid < act_price:
            ev = {
                "status": "pending_payment",
                "label": "PENDING PAYMENT",
                "days_remaining": 0,
                "is_allowed": False,
            }
            row["pending_balance_due"] = round(act_price - act_paid, 2)
            row["pending_plan_name"] = row.get("plan_name")
            row["pending_plan_price"] = act_price
            row["pending_amount_paid"] = act_paid

    if ev["status"] == "none" and row.get("pending_membership_id"):
        ev = {
            "status": "pending_payment",
            "label": "PENDING PAYMENT",
            "days_remaining": 0,
            "is_allowed": False,
        }
        row["plan_name"] = row.get("pending_plan_name") or row.get("plan_name")

    row["membership_status"] = ev["status"]
    row["membership_label"] = ev["label"]
    row["days_remaining"] = ev["days_remaining"]
    row["is_allowed"] = ev["is_allowed"]

    last_att = row.get("last_attendance_date")
    if not last_att:
        row["inactivity_category"] = "never_visited"
        row["days_since_visit"] = None
    else:
        last_d = datetime.strptime(last_att, "%Y-%m-%d").date()
        delta = (today - last_d).days
        row["days_since_visit"] = max(0, delta)
        if delta > settings["inactivity_days_tier3"]:
            row["inactivity_category"] = "inactive_14"
        elif delta > settings["inactivity_days_tier2"]:
            row["inactivity_category"] = "inactive_7"
        elif delta > settings["inactivity_days_tier1"]:
            row["inactivity_category"] = "inactive_3"
        else:
            row["inactivity_category"] = "active_visitor"
    return row


def register_member(
    gym_id: int,
    full_name: str,
    phone: str,
    email: str = "",
    dob: str = "",
    emergency_contact: str = "",
    password: str = "",
    whatsapp_opt_in: bool = True,
    notes: str = "",
    actor: dict | None = None,
) -> dict:
    full_name = (full_name or "").strip()
    clean_phone = normalize_phone(phone)
    if len(full_name) < 2:
        return {"success": False, "message": "Full name must be at least 2 characters."}
    if not clean_phone or len(clean_phone) < 8:
        return {"success": False, "message": "Valid phone number is required."}

    if dob:
        try:
            datetime.strptime(dob.strip(), "%Y-%m-%d")
        except ValueError:
            return {"success": False, "message": "Invalid date of birth format (use YYYY-MM-DD)."}

    conn = get_db()
    try:
        dup = conn.execute(
            "SELECT id, member_code, full_name FROM members WHERE gym_id=? AND phone=?",
            (gym_id, clean_phone),
        ).fetchone()
        if dup:
            return {
                "success": False,
                "message": f"A member with phone {clean_phone} already exists ({dup['member_code']} — {dup['full_name']}).",
                "existing_member_id": dup["id"],
            }

        member_code = next_code(conn, "members", "member_code", "GF", gym_id, pad=6)
        pwd_hash = hash_password(password) if password else ""
        cur = conn.execute(
            """INSERT INTO members (
                   gym_id, member_code, full_name, phone, email, dob,
                   emergency_contact, password_hash, whatsapp_opt_in, notes
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gym_id,
                member_code,
                full_name,
                clean_phone,
                (email or "").strip().lower(),
                (dob or "").strip(),
                normalize_phone(emergency_contact),
                pwd_hash,
                1 if whatsapp_opt_in else 0,
                (notes or "").strip(),
            ),
        )
        member_id = cur.lastrowid

        # Ensure a secure QR token / wallet pass stub exists immediately
        from services.wallet_service import ensure_wallet_pass
        ensure_wallet_pass(gym_id, member_id, conn=conn)

        log_audit(
            gym_id,
            "member.create",
            "member",
            member_id,
            {"member_code": member_code, "full_name": full_name, "phone": clean_phone},
            actor_user_id=actor["id"] if actor else None,
            actor_label=actor["full_name"] if actor else "self_registration",
            conn=conn,
        )
        conn.commit()
        return {"success": True, "member_id": member_id, "member_code": member_code, "phone": clean_phone}
    finally:
        conn.close()


def update_member(gym_id: int, member_id: int, data: dict, actor: dict | None = None) -> dict:
    full_name = (data.get("full_name") or "").strip()
    clean_phone = normalize_phone(data.get("phone"))
    if len(full_name) < 2 or not clean_phone:
        return {"success": False, "message": "Valid full name and phone are required."}

    dob_val = (data.get("dob") or "").strip()
    if dob_val:
        try:
            datetime.strptime(dob_val, "%Y-%m-%d")
        except ValueError:
            return {"success": False, "message": "Invalid date of birth format (use YYYY-MM-DD)."}

    conn = get_db()
    try:
        dup = conn.execute(
            "SELECT id FROM members WHERE gym_id=? AND phone=? AND id!=?",
            (gym_id, clean_phone, member_id),
        ).fetchone()
        if dup:
            return {"success": False, "message": f"Phone {clean_phone} is already assigned to another member."}

        cur = conn.execute(
            """UPDATE members SET
               full_name=?, phone=?, email=?, dob=?, emergency_contact=?,
               whatsapp_opt_in=?, notes=?, updated_at=CURRENT_TIMESTAMP
               WHERE gym_id=? AND id=?""",
            (
                full_name,
                clean_phone,
                (data.get("email") or "").strip().lower(),
                (data.get("dob") or "").strip(),
                normalize_phone(data.get("emergency_contact")),
                1 if data.get("whatsapp_opt_in") in ("1", "on", "true", True) else 0,
                (data.get("notes") or "").strip(),
                gym_id,
                member_id,
            ),
        )
        if cur.rowcount == 0:
            return {"success": False, "message": "Member not found."}
        if actor:
            log_audit(gym_id, "member.update", "member", member_id, {"full_name": full_name},
                      actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
        conn.commit()
        return {"success": True, "message": "Member profile updated."}
    finally:
        conn.close()


def get_member_by_id(gym_id: int, member_id: int) -> dict | None:
    conn = get_db()
    row = conn.execute(
        """SELECT m.*,
                  ms.id as membership_id, ms.plan_id, ms.start_date, ms.expiry_date,
                  COALESCE(NULLIF(ms.plan_price_snapshot, 0), mp.price_amount) as active_plan_price,
                  ms.amount_paid as active_amount_paid,
                  mp.name as plan_name, mp.price_amount as plan_price,
                  pms.id as pending_membership_id, pms.plan_id as pending_plan_id,
                  COALESCE(NULLIF(pms.plan_price_snapshot, 0), pmp.price_amount) as pending_plan_price,
                  pms.amount_paid as pending_amount_paid, pmp.name as pending_plan_name,
                  wp.qr_token, wp.mode as wallet_mode, wp.save_url as wallet_save_url,
                  wp.google_object_id, wp.qr_token_active
           FROM members m
           LEFT JOIN memberships ms ON ms.id = (
               SELECT id FROM memberships
               WHERE member_id = m.id AND status = 'active'
               ORDER BY expiry_date DESC, id DESC LIMIT 1
           )
           LEFT JOIN membership_plans mp ON ms.plan_id = mp.id
           LEFT JOIN memberships pms ON pms.id = (
               SELECT id FROM memberships
               WHERE member_id = m.id AND status = 'pending_payment'
               ORDER BY id DESC LIMIT 1
           )
           LEFT JOIN membership_plans pmp ON pms.plan_id = pmp.id
           LEFT JOIN wallet_passes wp ON wp.member_id = m.id
           WHERE m.gym_id=? AND m.id=?""",
        (gym_id, member_id),
    ).fetchone()
    conn.close()
    if not row:
        return None
    settings = get_settings(gym_id)
    return _enrich_member(dict(row), settings, gym_today())


def get_member_by_phone(gym_id: int, phone: str) -> dict | None:
    clean = normalize_phone(phone)
    conn = get_db()
    row = conn.execute("SELECT id FROM members WHERE gym_id=? AND phone=?", (gym_id, clean)).fetchone()
    conn.close()
    if not row:
        return None
    return get_member_by_id(gym_id, row["id"])


def list_members(gym_id: int, search: str = "", filter_status: str = "all") -> list[dict]:
    conn = get_db()
    query = """SELECT m.*,
                      ms.id as membership_id, ms.plan_id, ms.start_date, ms.expiry_date,
                      COALESCE(NULLIF(ms.plan_price_snapshot, 0), mp.price_amount) as active_plan_price,
                      ms.amount_paid as active_amount_paid,
                      mp.name as plan_name,
                      pms.id as pending_membership_id, pms.plan_id as pending_plan_id,
                      COALESCE(NULLIF(pms.plan_price_snapshot, 0), pmp.price_amount) as pending_plan_price,
                      pms.amount_paid as pending_amount_paid, pmp.name as pending_plan_name
               FROM members m
               LEFT JOIN memberships ms ON ms.id = (
                   SELECT id FROM memberships
                   WHERE member_id = m.id AND status = 'active'
                   ORDER BY expiry_date DESC, id DESC LIMIT 1
               )
               LEFT JOIN membership_plans mp ON ms.plan_id = mp.id
               LEFT JOIN memberships pms ON pms.id = (
                   SELECT id FROM memberships
                   WHERE member_id = m.id AND status = 'pending_payment'
                   ORDER BY id DESC LIMIT 1
               )
               LEFT JOIN membership_plans pmp ON pms.plan_id = pmp.id
               WHERE m.gym_id=?"""
    params: list = [gym_id]
    if search:
        s = f"%{search.strip()}%"
        query += " AND (m.full_name LIKE ? OR m.phone LIKE ? OR m.member_code LIKE ?)"
        params.extend([s, s, s])
    query += " ORDER BY m.created_at DESC, m.id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()

    settings = get_settings(gym_id)
    today = gym_today()
    members = [_enrich_member(dict(r), settings, today) for r in rows]

    if filter_status == "active":
        return [m for m in members if m["membership_status"] in ("active", "expiring_soon")]
    if filter_status == "strict_active":
        return [m for m in members if m["membership_status"] == "active"]
    if filter_status == "expiring_soon":
        return [m for m in members if m["membership_status"] == "expiring_soon"]
    if filter_status == "expired":
        return [m for m in members if m["membership_status"] in ("expired", "none")]
    if filter_status == "pending_payment":
        return [m for m in members if m["membership_status"] == "pending_payment" or m.get("pending_balance_due", 0) > 0]
    if filter_status == "inactive":
        return [m for m in members if m["inactivity_category"] in ("inactive_3", "inactive_7", "inactive_14")]
    if filter_status == "inactive_3":
        return [m for m in members if m["inactivity_category"] == "inactive_3"]
    if filter_status == "inactive_7":
        return [m for m in members if m["inactivity_category"] == "inactive_7"]
    if filter_status == "inactive_14":
        return [m for m in members if m["inactivity_category"] == "inactive_14"]
    if filter_status == "never_visited":
        return [m for m in members if m["inactivity_category"] == "never_visited"]
    return members


def get_full_member_profile(gym_id: int, member_id: int) -> dict | None:
    member = get_member_by_id(gym_id, member_id)
    if not member:
        return None
    conn = get_db()
    payments = conn.execute(
        """SELECT p.*, mp.name as plan_name, u.full_name as recorded_by_name
           FROM payments p
           LEFT JOIN membership_plans mp ON p.plan_id = mp.id
           LEFT JOIN users u ON p.recorded_by = u.id
           WHERE p.gym_id=? AND p.member_id=?
           ORDER BY p.payment_date DESC, p.id DESC""",
        (gym_id, member_id),
    ).fetchall()
    attendance = conn.execute(
        """SELECT a.*, u.full_name as scanned_by_name
           FROM attendance a
           LEFT JOIN users u ON a.scanned_by = u.id
           WHERE a.gym_id=? AND a.member_id=?
           ORDER BY a.checked_in_at DESC LIMIT 50""",
        (gym_id, member_id),
    ).fetchall()
    bookings = conn.execute(
        """SELECT b.*, bc.name as category_name, t.full_name as trainer_name, c.title as class_title
           FROM bookings b
           JOIN booking_categories bc ON b.category_id = bc.id
           LEFT JOIN trainers t ON b.trainer_id = t.id
           LEFT JOIN classes c ON b.class_id = c.id
           WHERE b.gym_id=? AND (b.member_id=? OR b.phone=?)
           ORDER BY b.booking_date DESC, b.start_time DESC LIMIT 50""",
        (gym_id, member_id, member["phone"]),
    ).fetchall()
    memberships = conn.execute(
        """SELECT ms.*, mp.name as plan_name, u.full_name as activated_by_name
           FROM memberships ms
           JOIN membership_plans mp ON ms.plan_id = mp.id
           LEFT JOIN users u ON ms.activated_by = u.id
           WHERE ms.gym_id=? AND ms.member_id=?
           ORDER BY ms.id DESC""",
        (gym_id, member_id),
    ).fetchall()
    conn.close()
    member["payments"] = [dict(r) for r in payments]
    member["attendance_history"] = [dict(r) for r in attendance]
    member["bookings"] = [dict(r) for r in bookings]
    member["membership_history"] = [dict(r) for r in memberships]
    return member
