import csv
import io
from datetime import datetime, timedelta
from db.connection import get_db, gym_now, gym_today, next_code
from services.audit_service import log_audit
from services.membership_service import evaluate_membership_status
from services.settings_service import get_settings


def scan_qr_and_record_attendance(
    gym_id: int,
    qr_token: str,
    scan_source: str = "qr_camera",
    scanner_user: dict | None = None,
    override_expired: bool = False,
    override_reason: str = "",
) -> dict:
    """
    Validate opaque QR token server-side, compute calendar-day membership status,
    deny expired members by default (allow only if owner enabled override + audited),
    and prevent duplicate scans within the configurable cooldown window.
    """
    token = (qr_token or "").strip()
    if not token:
        return {"success": False, "result": "invalid_qr", "message": "QR token is empty."}

    settings = get_settings(gym_id)
    now = gym_now()
    today = now.date()
    today_s = today.isoformat()
    time_s = now.strftime("%H:%M:%S")
    checked_in_iso = now.strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pass_row = conn.execute(
            """SELECT wp.*, m.id as member_id, m.member_code, m.full_name, m.phone, m.last_attendance_date
               FROM wallet_passes wp
               JOIN members m ON wp.member_id = m.id
               WHERE wp.gym_id=? AND wp.qr_token=?""",
            (gym_id, token),
        ).fetchone()
        if not pass_row:
            conn.rollback()
            return {"success": False, "result": "invalid_qr", "message": "Invalid or unrecognized QR code."}
        if not pass_row["qr_token_active"]:
            conn.rollback()
            return {"success": False, "result": "revoked_qr", "message": "This QR pass has been revoked. Please issue a new pass."}

        member_id = pass_row["member_id"]
        ms = conn.execute(
            """SELECT ms.*, mp.name as plan_name,
                      COALESCE(NULLIF(ms.plan_price_snapshot, 0), mp.price_amount) as required_price
               FROM memberships ms JOIN membership_plans mp ON ms.plan_id = mp.id
               WHERE ms.gym_id=? AND ms.member_id=? AND ms.status='active'
               ORDER BY ms.expiry_date DESC, ms.id DESC LIMIT 1""",
            (gym_id, member_id),
        ).fetchone()

        # Check for unpaid / partially paid pending_payment membership
        pending_ms = conn.execute(
            """SELECT ms.*, mp.name as plan_name,
                      COALESCE(NULLIF(ms.plan_price_snapshot, 0), mp.price_amount) as required_price
               FROM memberships ms JOIN membership_plans mp ON ms.plan_id = mp.id
               WHERE ms.gym_id=? AND ms.member_id=? AND ms.status='pending_payment'
               ORDER BY ms.id DESC LIMIT 1""",
            (gym_id, member_id),
        ).fetchone()

        # Defense-in-depth: block attendance if active row is actually underpaid!
        if ms:
            paid_sum = round(float(conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND membership_id=? AND payment_status='confirmed'",
                (gym_id, ms["id"]),
            ).fetchone()[0]), 2)
            req_price = round(float(ms["required_price"] or 0), 2)
            if req_price > 0 and paid_sum < req_price:
                conn.rollback()
                bal = round(req_price - paid_sum, 2)
                return {
                    "member_id": member_id,
                    "member_code": pass_row["member_code"],
                    "member_name": pass_row["full_name"],
                    "plan_name": ms["plan_name"],
                    "expiry_date": ms["expiry_date"],
                    "days_remaining": 0,
                    "membership_status": "pending_payment",
                    "status_label": "PENDING PAYMENT",
                    "balance_due": bal,
                    "success": False,
                    "result": "pending_payment",
                    "attendance_recorded": False,
                    "can_override": False,
                    "message": f"Membership is PENDING PAYMENT (Paid ₹{paid_sum:,.2f} / ₹{req_price:,.2f}, Balance Due: ₹{bal:,.2f}). Attendance NOT recorded.",
                }

        if not ms and pending_ms:
            paid_sum = round(float(conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND membership_id=? AND payment_status='confirmed'",
                (gym_id, pending_ms["id"]),
            ).fetchone()[0]), 2)
            req_price = round(float(pending_ms["required_price"] or 0), 2)
            bal = round(max(0.0, req_price - paid_sum), 2)
            conn.rollback()
            return {
                "member_id": member_id,
                "member_code": pass_row["member_code"],
                "member_name": pass_row["full_name"],
                "plan_name": pending_ms["plan_name"],
                "expiry_date": "N/A",
                "days_remaining": 0,
                "membership_status": "pending_payment",
                "status_label": "PENDING PAYMENT",
                "balance_due": bal,
                "success": False,
                "result": "pending_payment",
                "attendance_recorded": False,
                "can_override": False,
                "message": f"Membership is PENDING PAYMENT (Paid ₹{paid_sum:,.2f} / ₹{req_price:,.2f}, Balance Due: ₹{bal:,.2f}). Attendance NOT recorded.",
            }

        expiry_date_str = ms["expiry_date"] if ms else None
        plan_name = ms["plan_name"] if ms else "No Active Plan"
        ev = evaluate_membership_status(expiry_date_str, today=today, expiring_soon_days=settings["expiring_soon_days"])

        base_info = {
            "member_id": member_id,
            "member_code": pass_row["member_code"],
            "member_name": pass_row["full_name"],
            "plan_name": plan_name,
            "expiry_date": expiry_date_str or "N/A",
            "days_remaining": ev["days_remaining"],
            "membership_status": ev["status"],
            "status_label": ev["label"],
        }

        # Expired / No membership rule: ZERO days remaining MUST be rejected by default!
        if not ev["is_allowed"]:
            allow_override_setting = bool(settings.get("allow_expired_override", 0))
            if not (override_expired and allow_override_setting):
                conn.rollback()
                return {
                    **base_info,
                    "success": False,
                    "result": "expired",
                    "attendance_recorded": False,
                    "can_override": allow_override_setting,
                    "message": "Membership EXPIRED. Attendance NOT recorded. Please renew at reception.",
                }
            validation_status = "expired_override"
            effective_source = "override"
        else:
            validation_status = "expiring_soon" if ev["status"] == "expiring_soon" else "active"
            effective_source = scan_source if scan_source in ("qr_camera", "manual_token") else "qr_camera"

        # Duplicate scan cooldown protection
        cooldown_mins = int(settings.get("qr_scan_cooldown_mins", 30))
        if cooldown_mins > 0:
            cutoff_ts = (now - timedelta(minutes=cooldown_mins)).strftime("%Y-%m-%d %H:%M:%S")
            recent = conn.execute(
                """SELECT attendance_code, check_in_time FROM attendance
                   WHERE gym_id=? AND member_id=? AND checked_in_at >= ?
                   ORDER BY checked_in_at DESC LIMIT 1""",
                (gym_id, member_id, cutoff_ts),
            ).fetchone()
            if recent:
                conn.rollback()
                return {
                    **base_info,
                    "success": True,
                    "result": "duplicate_scan",
                    "attendance_recorded": False,
                    "message": f"Already checked in at {recent['check_in_time']} ({recent['attendance_code']}). Duplicate scan ignored.",
                }

        att_code = next_code(conn, "attendance", "attendance_code", "ATT", gym_id, pad=6)
        conn.execute(
            """INSERT INTO attendance (
                   gym_id, attendance_code, member_id, check_in_date, check_in_time,
                   checked_in_at, scan_source, scanned_by, validation_status,
                   days_remaining_at_scan, notes
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gym_id, att_code, member_id, today_s, time_s, checked_in_iso,
                effective_source, scanner_user["id"] if scanner_user else None,
                validation_status, ev["days_remaining"], (override_reason or "").strip(),
            ),
        )
        conn.execute(
            "UPDATE members SET last_attendance_date=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (today_s, member_id),
        )

        if validation_status == "expired_override":
            log_audit(
                gym_id, "attendance.expired_override", "member", member_id,
                {"attendance_code": att_code, "days_remaining": ev["days_remaining"], "reason": override_reason},
                actor_user_id=scanner_user["id"] if scanner_user else None,
                actor_label=scanner_user["full_name"] if scanner_user else "staff",
                conn=conn,
            )

        conn.commit()
        return {
            **base_info,
            "success": True,
            "result": "recorded",
            "attendance_recorded": True,
            "attendance_code": att_code,
            "check_in_time": time_s,
            "validation_status": validation_status,
            "message": (
                f"Attendance recorded ({att_code}) via authorized expired override."
                if validation_status == "expired_override"
                else f"Attendance recorded successfully ({att_code})."
            ),
        }
    finally:
        conn.close()


def list_attendance(gym_id: int, start_date: str | None = None, end_date: str | None = None, search: str | None = None, limit: int = 200) -> list[dict]:
    conn = get_db()
    query = """SELECT a.*, m.member_code, m.full_name as member_name, m.phone as member_phone,
                      u.full_name as scanned_by_name
               FROM attendance a
               JOIN members m ON a.member_id = m.id
               LEFT JOIN users u ON a.scanned_by = u.id
               WHERE a.gym_id=?"""
    params: list = [gym_id]
    if start_date:
        query += " AND a.check_in_date>=?"
        params.append(start_date)
    if end_date:
        query += " AND a.check_in_date<=?"
        params.append(end_date)
    if search:
        s = f"%{search.strip()}%"
        query += " AND (m.member_code LIKE ? OR m.full_name LIKE ? OR a.attendance_code LIKE ?)"
        params.extend([s, s, s])
    query += " ORDER BY a.checked_in_at DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _csv_safe(val):
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ("=", "@", "\t", "\r"):
        return "'" + s
    if s and s[0] in ("+", "-") and not s[1:].replace(" ", "").isdigit():
        return "'" + s
    return s


def export_attendance_csv(records: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Attendance ID", "Member ID", "Member Name", "Date", "Time", "Source", "Validation", "Days Remaining", "Scanned By", "Notes"])
    for r in records:
        writer.writerow([
            _csv_safe(r["attendance_code"]), _csv_safe(r["member_code"]), _csv_safe(r["member_name"]), _csv_safe(r["check_in_date"]),
            _csv_safe(r["check_in_time"]), _csv_safe(r["scan_source"]), _csv_safe(r["validation_status"]), _csv_safe(r["days_remaining_at_scan"]),
            _csv_safe(r.get("scanned_by_name") or ""), _csv_safe(r.get("notes") or ""),
        ])
    return out.getvalue()
