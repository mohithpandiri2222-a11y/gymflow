import csv
import io
import logging
import sqlite3
from datetime import datetime
from db.connection import get_db, gym_today, next_code
from services.audit_service import log_audit
from services.membership_service import calculate_expiry

logger = logging.getLogger(__name__)


def get_member_payment_progress(gym_id: int, member_id: int, plan_id: int) -> dict | None:
    """
    Return authoritative payment progress for a (member, plan) pair directly from the DB.
    Never trusts browser-submitted prices.
    """
    conn = get_db()
    plan = conn.execute(
        "SELECT id, name, price_amount, duration_months, duration_days FROM membership_plans WHERE gym_id=? AND id=?",
        (gym_id, plan_id),
    ).fetchone()
    if not plan:
        conn.close()
        return None

    pending_ms = conn.execute(
        """SELECT id, plan_price_snapshot, amount_paid, start_date, expiry_date
           FROM memberships
           WHERE gym_id=? AND member_id=? AND plan_id=? AND status='pending_payment'
           ORDER BY id DESC LIMIT 1""",
        (gym_id, member_id, plan_id),
    ).fetchone()

    if pending_ms:
        plan_price = round(float(pending_ms["plan_price_snapshot"] or plan["price_amount"]), 2)
        prev_paid = round(float(conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND membership_id=? AND payment_status='confirmed'",
            (gym_id, pending_ms["id"]),
        ).fetchone()[0]), 2)
        ms_id = pending_ms["id"]
    else:
        plan_price = round(float(plan["price_amount"]), 2)
        prev_paid = 0.0
        ms_id = None

    conn.close()
    balance_due = round(max(0.0, plan_price - prev_paid), 2)
    return {
        "membership_id": ms_id,
        "plan_id": plan["id"],
        "plan_name": plan["name"],
        "plan_price": plan_price,
        "previously_paid": prev_paid,
        "balance_due": balance_due,
        "status": "PENDING PAYMENT" if (ms_id and balance_due > 0) else "NEW PURCHASE",
    }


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
    Atomically record an offline reception payment AND validate full payment against the
    authoritative database plan price.

    CRITICAL BUSINESS RULE:
      - A membership ONLY becomes ACTIVE when total confirmed payments >= full plan price.
      - Partial payments are recorded and accumulated against the SAME pending_payment
        membership (never creating duplicate memberships or restarting duration).
      - Revenue always reflects actual confirmed money received only.
    """
    if payment_method not in ("cash", "upi", "other"):
        return {"success": False, "message": "Payment method must be Cash, UPI, or Other."}
    try:
        amount_val = round(float(amount), 2)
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

        # ALWAYS fetch authoritative plan price from database (never trust browser!)
        plan = conn.execute(
            "SELECT * FROM membership_plans WHERE gym_id=? AND id=?", (gym_id, plan_id)
        ).fetchone()
        if not plan:
            conn.rollback()
            return {"success": False, "message": "Membership plan not found."}

        # Check for an existing pending_payment purchase for this SAME plan (partial-payment flow)
        pending_ms = conn.execute(
            """SELECT * FROM memberships
               WHERE gym_id=? AND member_id=? AND plan_id=? AND status='pending_payment'
               ORDER BY id DESC LIMIT 1""",
            (gym_id, member_id, plan_id),
        ).fetchone()

        # Check current active membership for renewal chaining (only superseded once FULLY paid!)
        current_active_ms = conn.execute(
            """SELECT id, expiry_date FROM memberships
               WHERE gym_id=? AND member_id=? AND status='active'
               ORDER BY expiry_date DESC, id DESC LIMIT 1""",
            (gym_id, member_id),
        ).fetchone()
        is_renewal = current_active_ms is not None

        if pending_ms:
            membership_id = pending_ms["id"]
            required_price = round(float(pending_ms["plan_price_snapshot"] or plan["price_amount"]), 2)
            prev_paid = round(float(conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND membership_id=? AND payment_status='confirmed'",
                (gym_id, membership_id),
            ).fetchone()[0]), 2)
            start = datetime.strptime(pending_ms["start_date"], "%Y-%m-%d").date()
            expiry = datetime.strptime(pending_ms["expiry_date"], "%Y-%m-%d").date()
        else:
            required_price = round(float(plan["price_amount"]), 2)
            prev_paid = 0.0
            if start_date_str:
                start = datetime.strptime(start_date_str.strip(), "%Y-%m-%d").date()
            elif current_active_ms:
                curr_expiry = datetime.strptime(current_active_ms["expiry_date"], "%Y-%m-%d").date()
                start = curr_expiry if curr_expiry > today else today
            else:
                start = today
            expiry = calculate_expiry(start, plan["duration_months"], plan["duration_days"])

            # Insert as PENDING_PAYMENT — NEVER activate before verifying full payment!
            ms_cur = conn.execute(
                """INSERT INTO memberships (
                       gym_id, member_id, plan_id, start_date, expiry_date,
                       plan_price_snapshot, amount_paid, status, notes
                   ) VALUES (?, ?, ?, ?, ?, ?, 0, 'pending_payment', ?)""",
                (gym_id, member_id, plan_id, start.isoformat(), expiry.isoformat(), required_price, notes.strip()),
            )
            membership_id = ms_cur.lastrowid

        # Record confirmed payment linked to this membership purchase
        pay_code = next_code(conn, "payments", "payment_code", "PAY", gym_id, pad=6)
        pay_cur = conn.execute(
            """INSERT INTO payments (
                   gym_id, payment_code, member_id, membership_id, plan_id,
                   amount, payment_method, payment_status, reference_no,
                   idempotency_key, notes, recorded_by, payment_date
               ) VALUES (?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?)""",
            (
                gym_id, pay_code, member_id, membership_id, plan_id,
                amount_val, payment_method, reference_no.strip(),
                idem_key, notes.strip(), recorded_by, pay_date,
            ),
        )
        payment_id = pay_cur.lastrowid

        # Authoritative recalculation from confirmed payments in DB
        total_paid = round(float(conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND membership_id=? AND payment_status='confirmed'",
            (gym_id, membership_id),
        ).fetchone()[0]), 2)
        balance_due = round(max(0.0, required_price - total_paid), 2)
        excess_amount = round(max(0.0, total_paid - required_price), 2)
        is_fully_paid = total_paid >= required_price

        if is_fully_paid:
            # Recalculate clean start/expiry on final activation so partial-payment wait days aren't lost
            if start_date_str:
                start = datetime.strptime(start_date_str.strip(), "%Y-%m-%d").date()
            elif current_active_ms:
                curr_expiry = datetime.strptime(current_active_ms["expiry_date"], "%Y-%m-%d").date()
                start = curr_expiry if curr_expiry > today else today
            else:
                start = today
            expiry = calculate_expiry(start, plan["duration_months"], plan["duration_days"])

            # Supersede previous active membership(s) ONLY when new one is fully paid
            if current_active_ms:
                conn.execute(
                    "UPDATE memberships SET status='superseded' WHERE gym_id=? AND member_id=? AND status='active' AND id!=?",
                    (gym_id, member_id, membership_id),
                )
            conn.execute(
                """UPDATE memberships
                   SET status='active', amount_paid=?, plan_price_snapshot=?,
                       start_date=?, expiry_date=?, activated_by=?, activated_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (total_paid, required_price, start.isoformat(), expiry.isoformat(), recorded_by, membership_id),
            )
            audit_action = "payment.confirmed_renewal" if is_renewal else "payment.confirmed_activation"
            membership_status = "active"
        else:
            # Keep PENDING_PAYMENT; do NOT activate or supersede any existing active plan
            conn.execute(
                "UPDATE memberships SET status='pending_payment', amount_paid=?, plan_price_snapshot=? WHERE id=?",
                (total_paid, required_price, membership_id),
            )
            audit_action = "payment.partial_recorded"
            membership_status = "pending_payment"

        log_audit(
            gym_id,
            audit_action,
            "payment",
            payment_id,
            {
                "payment_code": pay_code,
                "member_code": member["member_code"],
                "plan": plan["name"],
                "plan_price": required_price,
                "previously_paid": prev_paid,
                "new_payment": amount_val,
                "total_paid": total_paid,
                "balance_due": balance_due,
                "excess_amount": excess_amount,
                "method": payment_method,
                "membership_status": membership_status,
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

    # Sync Google Wallet pass metadata (non-fatal)
    try:
        from services.wallet_service import sync_member_pass
        sync_member_pass(gym_id, member_id)
    except Exception as exc:
        logger.warning("Wallet sync after payment failed for member %d: %s", member_id, exc)

    # Send WhatsApp notification (non-fatal, AFTER commit)
    if notify_whatsapp:
        try:
            from services.settings_service import get_gym
            from services.whatsapp_service import send_and_log_whatsapp
            gym = get_gym(gym_id)
            gym_name = gym.get("name", "GymFlow")
            curr = gym.get("currency_symbol", "₹")
            gym_contact = gym.get("phone") or gym.get("email") or "reception"
            first_name = (member["full_name"] or "Member").split()[0]

            if is_fully_paid:
                remaining_days = max(0, (expiry - today).days)
                event_label = "renewed" if is_renewal else "activated"
                pay_msg = (
                    f"Payment Confirmed — {gym_name}\n\n"
                    f"Hi {first_name}, thank you for your payment!\n"
                    f"Payment Ref: {pay_code}\n"
                    f"Amount Received: {curr}{amount_val:,.2f}\n"
                    f"Total Paid: {curr}{total_paid:,.2f} / {curr}{required_price:,.2f}\n"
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
            else:
                partial_msg = (
                    f"Partial Payment Received — {gym_name}\n\n"
                    f"Hi {first_name}, we recorded your payment.\n"
                    f"Payment Ref: {pay_code}\n"
                    f"Plan: {plan['name']} ({curr}{required_price:,.2f})\n"
                    f"Amount Received: {curr}{amount_val:,.2f} ({payment_method.upper()})\n"
                    f"Total Paid: {curr}{total_paid:,.2f}\n"
                    f"Balance Due: {curr}{balance_due:,.2f}\n"
                    f"Status: PENDING PAYMENT\n\n"
                    "Your membership will activate once the full plan price is paid at reception."
                )
                send_and_log_whatsapp(
                    gym_id, member["phone"], partial_msg,
                    member_id=member_id, message_type="partial_payment",
                )
        except Exception as exc:
            logger.warning("WhatsApp notification after payment failed: %s", exc)

    if is_fully_paid:
        excess_note = f" Excess paid: ₹{excess_amount:,.2f}." if excess_amount > 0 else ""
        msg = f"Payment {pay_code} confirmed (Total: ₹{total_paid:,.2f} / ₹{required_price:,.2f}). Membership ACTIVE until {expiry.isoformat()}.{excess_note}"
    else:
        msg = (
            f"Partial payment {pay_code} recorded (₹{amount_val:,.2f}). "
            f"Total paid: ₹{total_paid:,.2f} / ₹{required_price:,.2f}. "
            f"Balance due: ₹{balance_due:,.2f}. Membership remains PENDING PAYMENT."
        )

    return {
        "success": True,
        "payment_id": payment_id,
        "payment_code": pay_code,
        "membership_id": membership_id,
        "membership_status": membership_status,
        "is_fully_paid": is_fully_paid,
        "is_renewal": is_renewal,
        "plan_price": required_price,
        "previously_paid": prev_paid,
        "new_payment": amount_val,
        "total_paid": total_paid,
        "balance_due": balance_due,
        "excess_amount": excess_amount,
        "start_date": start.isoformat(),
        "expiry_date": expiry.isoformat(),
        "message": msg,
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
                      mp.name as plan_name, mp.price_amount as current_plan_price,
                      ms.status as membership_status, ms.plan_price_snapshot, ms.amount_paid as membership_total_paid,
                      u.full_name as recorded_by_name
               FROM payments p
               JOIN members m ON p.member_id = m.id
               LEFT JOIN membership_plans mp ON p.plan_id = mp.id
               LEFT JOIN memberships ms ON p.membership_id = ms.id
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
        "SELECT COUNT(*) FROM memberships WHERE gym_id=? AND status='pending_payment'", (gym_id,)
    ).fetchone()[0]
    outstanding = conn.execute(
        """SELECT COALESCE(SUM(MAX(0, plan_price_snapshot - amount_paid)), 0)
           FROM memberships WHERE gym_id=? AND status='pending_payment'""",
        (gym_id,),
    ).fetchone()[0]
    conn.close()
    return {
        "total": round(float(total), 2),
        "daily": round(float(daily), 2),
        "monthly": round(float(monthly), 2),
        "yearly": round(float(yearly), 2),
        "pending_count": int(pending),
        "outstanding_balance": round(float(outstanding), 2),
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
    writer.writerow(["Payment ID", "Member ID", "Member Name", "Plan", "Amount", "Method", "Status", "Membership Status", "Reference", "Date", "Recorded By", "Notes"])
    for p in payments:
        writer.writerow([
            _csv_safe(p["payment_code"]), _csv_safe(p["member_code"]), _csv_safe(p["member_name"]), _csv_safe(p.get("plan_name") or ""),
            f"{p['amount']:.2f}", _csv_safe(p["payment_method"]), _csv_safe(p["payment_status"]),
            _csv_safe(p.get("membership_status") or ""),
            _csv_safe(p.get("reference_no") or ""), _csv_safe(p["payment_date"]), _csv_safe(p.get("recorded_by_name") or ""), _csv_safe(p.get("notes") or ""),
        ])
    return out.getvalue()
