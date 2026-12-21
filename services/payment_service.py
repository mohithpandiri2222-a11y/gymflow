import csv
import io
import logging
import sqlite3
from datetime import datetime
from db.connection import get_db, gym_today, next_code
from services.audit_service import log_audit
from services.membership_service import calculate_expiry

logger = logging.getLogger(__name__)


def record_payment_and_activate(
    gym_id: int,
    member_id: int,
    plan_id: int,
    amount: float,
    payment_method: str,
    recorded_by: int | None,
    actor_label: str = "staff",
    payment_date_str: str | None = None,
    start_date_str: str | None = None,
    reference_no: str = "",
    notes: str = "",
    idempotency_key: str | None = None,
    notify_whatsapp: bool = True,
) -> dict:
    """
    Atomically record an offline reception payment AND activate/renew the member's plan.
    Prevents duplicate submissions via idempotency_key.
    Only confirmed payments count toward revenue.
    """
    if payment_method not in ("cash", "upi", "other"):
        return {"success": False, "message": "Payment method must be Cash, UPI, or Other."}
    try:
        amount_val = float(amount)
    except (TypeError, ValueError):
        return {"success": False, "message": "Invalid payment amount."}
    if amount_val <= 0:
        return {"success": False, "message": "Payment amount must be greater than zero."}

    today = gym_today()
    pay_date = (payment_date_str or "").strip() or today.isoformat()
    try:
        datetime.strptime(pay_date, "%Y-%m-%d")
    except ValueError:
        return {"success": False, "message": "Invalid payment date format (use YYYY-MM-DD)."}
    if start_date_str:
        try:
            datetime.strptime(start_date_str.strip(), "%Y-%m-%d")
        except ValueError:
            return {"success": False, "message": "Invalid start date format (use YYYY-MM-DD)."}
    idem_key = (idempotency_key or "").strip() or None

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")

        if idem_key:
            existing_pay = conn.execute(
                "SELECT payment_code FROM payments WHERE idempotency_key=?", (idem_key,)
            ).fetchone()
            if existing_pay:
                conn.rollback()
                return {
                    "success": False,
                    "duplicate": True,
                    "message": f"Duplicate payment prevented (already recorded as {existing_pay['payment_code']}).",
                }

        member = conn.execute(
            "SELECT id, member_code, full_name, phone, whatsapp_opt_in FROM members WHERE gym_id=? AND id=?",
            (gym_id, member_id),
        ).fetchone()
        if not member:
            conn.rollback()
            return {"success": False, "message": "Member not found."}

        plan = conn.execute(
            "SELECT * FROM membership_plans WHERE gym_id=? AND id=?", (gym_id, plan_id)
        ).fetchone()
        if not plan:
            conn.rollback()
            return {"success": False, "message": "Membership plan not found."}

        # Check current active membership for renewal chaining
        current_ms = conn.execute(
            """SELECT id, expiry_date FROM memberships
               WHERE gym_id=? AND member_id=? AND status='active'
               ORDER BY expiry_date DESC, id DESC LIMIT 1""",
            (gym_id, member_id),
        ).fetchone()

        is_renewal = current_ms is not None
        if start_date_str:
            start = datetime.strptime(start_date_str, "%Y-%m-%d").date()
        elif current_ms:
            curr_expiry = datetime.strptime(current_ms["expiry_date"], "%Y-%m-%d").date()
            # Carry forward remaining days if renewing early; otherwise start today
            start = curr_expiry if curr_expiry > today else today
        else:
            start = today

        expiry = calculate_expiry(start, plan["duration_months"], plan["duration_days"])

        # Mark previous active membership(s) as superseded
        if current_ms:
            conn.execute(
                "UPDATE memberships SET status='superseded' WHERE gym_id=? AND member_id=? AND status='active'",
                (gym_id, member_id),
            )

        # Insert newly activated membership
        ms_cur = conn.execute(
            """INSERT INTO memberships (
                   gym_id, member_id, plan_id, start_date, expiry_date,
                   status, activated_by, activated_at, notes
               ) VALUES (?, ?, ?, ?, ?, 'active', ?, CURRENT_TIMESTAMP, ?)""",
            (gym_id, member_id, plan_id, start.isoformat(), expiry.isoformat(), recorded_by, notes.strip()),
        )
        membership_id = ms_cur.lastrowid

        # Record confirmed payment
        pay_code = next_code(conn, "payments", "payment_code", "PAY", gym_id, pad=6)
        pay_cur = conn.execute(
            """INSERT INTO payments (
                   gym_id, payment_code, member_id, membership_id, plan_id,
                   amount, payment_method, payment_status, reference_no,
                   idempotency_key, notes, recorded_by, payment_date
               ) VALUES (?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?)""",
            (
                gym_id,
                pay_code,
                member_id,
                membership_id,
                plan_id,
                amount_val,
                payment_method,
                reference_no.strip(),
                idem_key,
                notes.strip(),
                recorded_by,
                pay_date,
            ),
        )
        payment_id = pay_cur.lastrowid

        log_audit(
            gym_id,
            "payment.confirmed_renewal" if is_renewal else "payment.confirmed_activation",
            "payment",
            payment_id,
            {
                "payment_code": pay_code,
                "member_code": member["member_code"],
                "plan": plan["name"],
                "amount": amount_val,
                "method": payment_method,
                "start_date": start.isoformat(),
                "expiry_date": expiry.isoformat(),
            },
            actor_user_id=recorded_by,
            actor_label=actor_label,
            conn=conn,
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        return {"success": False, "duplicate": True, "message": f"Duplicate or invalid payment record: {exc}"}
    except Exception as exc:
        conn.rollback()
        logger.exception("Payment recording failed")
        return {"success": False, "message": f"Failed to record payment: {exc}"}
    finally:
        conn.close()

    # Sync Google Wallet pass metadata if enabled (non-fatal)
    try:
        from services.wallet_service import sync_member_pass
        sync_member_pass(gym_id, member_id)
    except Exception as exc:
        logger.warning("Wallet sync after payment failed for member %d: %s", member_id, exc)

    # Send WhatsApp payment confirmation + activation/renewal details (non-fatal, AFTER commit)
    if notify_whatsapp and member["whatsapp_opt_in"]:
        try:
            from services.settings_service import get_gym
            from services.whatsapp_service import send_and_log_whatsapp
            gym = get_gym(gym_id)
            gym_name = gym.get("name", "GymFlow")
            gym_contact = gym.get("phone") or gym.get("email") or "reception"
            first_name = (member["full_name"] or "Member").split()[0]
            remaining_days = max(0, (expiry - today).days)
            event_label = "renewed" if is_renewal else "activated"

            pay_msg = (
                f"Payment Confirmed — {gym_name}\n\n"
                f"Hi {first_name}, thank you for your payment!\n"
                f"Payment Ref: {pay_code}\n"
                f"Amount: {gym.get('currency_symbol', '₹')}{amount_val:,.2f}\n"
                f"Method: {payment_method.upper()}\n"
                f"Plan: {plan['name']}\n"
                f"Valid Until: {expiry.strftime('%d %b %Y')}"
            )
            send_and_log_whatsapp(
                gym_id, member["phone"], pay_msg,
                member_id=member_id, message_type="payment_confirmation",
            )

            act_msg = (
                f"Hi {first_name}! Your {gym_name} membership has been {event_label}.\n\n"
                f"Member ID: {member['member_code']}\n"
                f"Plan: {plan['name']}\n"
                f"Activation Date: {start.strftime('%d %b %Y')}\n"
                f"Expiry Date: {expiry.strftime('%d %b %Y')}\n"
                f"Duration Remaining: {remaining_days} day(s)\n"
                f"Need help? Contact us: {gym_contact}\n\n"
                "Reply STATUS anytime to check your membership."
            )
            send_and_log_whatsapp(
                gym_id, member["phone"], act_msg,
                member_id=member_id,
                message_type="membership_renew" if is_renewal else "membership_active",
            )
        except Exception as exc:
            logger.warning("WhatsApp notification after payment failed: %s", exc)

    return {
        "success": True,
        "payment_id": payment_id,
        "payment_code": pay_code,
        "membership_id": membership_id,
        "is_renewal": is_renewal,
        "start_date": start.isoformat(),
        "expiry_date": expiry.isoformat(),
        "message": f"Payment {pay_code} confirmed. Membership active until {expiry.isoformat()}.",
    }


def list_payments(
    gym_id: int,
    start_date: str | None = None,
    end_date: str | None = None,
    payment_method: str | None = None,
    payment_status: str | None = None,
    search: str | None = None,
) -> list[dict]:
    conn = get_db()
    query = """SELECT p.*, m.full_name as member_name, m.member_code, m.phone as member_phone,
                      mp.name as plan_name, u.full_name as recorded_by_name
               FROM payments p
               JOIN members m ON p.member_id = m.id
               LEFT JOIN membership_plans mp ON p.plan_id = mp.id
               LEFT JOIN users u ON p.recorded_by = u.id
               WHERE p.gym_id=?"""
    params: list = [gym_id]
    if start_date:
        query += " AND p.payment_date >= ?"
        params.append(start_date)
    if end_date:
        query += " AND p.payment_date <= ?"
        params.append(end_date)
    if payment_method in ("cash", "upi", "other"):
        query += " AND p.payment_method = ?"
        params.append(payment_method)
    if payment_status in ("confirmed", "pending", "voided"):
        query += " AND p.payment_status = ?"
        params.append(payment_status)
    if search:
        s = f"%{search.strip()}%"
        query += " AND (p.payment_code LIKE ? OR m.full_name LIKE ? OR m.member_code LIKE ? OR p.reference_no LIKE ?)"
        params.extend([s, s, s, s])
    query += " ORDER BY p.payment_date DESC, p.id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_payment_summary(gym_id: int) -> dict:
    today = gym_today()
    today_s = today.isoformat()
    month_prefix = today.strftime("%Y-%m")
    year_prefix = today.strftime("%Y")

    conn = get_db()
    total = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed'", (gym_id,)
    ).fetchone()[0]
    daily = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date=?",
        (gym_id, today_s),
    ).fetchone()[0]
    monthly = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date LIKE ?",
        (gym_id, f"{month_prefix}%"),
    ).fetchone()[0]
    yearly = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date LIKE ?",
        (gym_id, f"{year_prefix}%"),
    ).fetchone()[0]
    pending = conn.execute(
        "SELECT COUNT(*) FROM payments WHERE gym_id=? AND payment_status='pending'", (gym_id,)
    ).fetchone()[0]
    conn.close()
    return {
        "total": round(float(total), 2),
        "daily": round(float(daily), 2),
        "monthly": round(float(monthly), 2),
        "yearly": round(float(yearly), 2),
        "pending_count": int(pending),
    }


def _csv_safe(val):
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ("=", "@", "\t", "\r"):
        return "'" + s
    if s and s[0] in ("+", "-") and not s[1:].replace(" ", "").isdigit():
        return "'" + s
    return s


def export_payments_csv(payments: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Payment ID", "Member ID", "Member Name", "Plan", "Amount", "Method", "Status", "Reference", "Date", "Recorded By", "Notes"])
    for p in payments:
        writer.writerow([
            _csv_safe(p["payment_code"]), _csv_safe(p["member_code"]), _csv_safe(p["member_name"]), _csv_safe(p.get("plan_name") or ""),
            f"{p['amount']:.2f}", _csv_safe(p["payment_method"]), _csv_safe(p["payment_status"]),
            _csv_safe(p.get("reference_no") or ""), _csv_safe(p["payment_date"]), _csv_safe(p.get("recorded_by_name") or ""), _csv_safe(p.get("notes") or ""),
        ])
    return out.getvalue()
