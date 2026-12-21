"""
Deterministic WhatsApp command handler for GymFlow.
NO AI, NO LLM, NO chatbot APIs — strictly rule-based & DB-backed.

Supported commands:
  menu / hi / help / start   -> show options
  status / membership / plan -> membership plan, status, start/expiry date, days left
  bookings / my bookings     -> upcoming confirmed bookings (ID, date, time, category)
  cancel <BK-XXXXXX>         -> cancel eligible booking owned by verified sender phone
  stop / optout              -> opt out (records opt-out timestamp)
  optin                      -> opt back in (records opt-in timestamp)
"""

import re
from datetime import datetime
from db.connection import get_db, gym_now, gym_today, normalize_phone
from services.booking_service import cancel_booking, list_bookings
from services.member_service import get_member_by_phone
from services.settings_service import get_gym


def _fmt_date(d_str: str | None) -> str:
    if not d_str:
        return "N/A"
    try:
        return datetime.strptime(d_str, "%Y-%m-%d").strftime("%d %B %Y")
    except ValueError:
        return d_str


def _count_members_for_phone(gym_id: int, phone: str) -> int:
    conn = get_db()
    cnt = conn.execute("SELECT COUNT(*) FROM members WHERE gym_id=? AND phone=?", (gym_id, phone)).fetchone()[0]
    conn.close()
    return cnt


def handle_whatsapp_command(gym_id: int, from_phone: str, text: str) -> str:
    phone = normalize_phone(from_phone)
    gym = get_gym(gym_id)
    gym_name = gym.get("name", "GymFlow")

    if not phone:
        return "We could not verify your WhatsApp phone number."

    msg = (text or "").strip()
    if not msg:
        return (
            f"Welcome to {gym_name}! Reply with STATUS, BOOKINGS, CANCEL <Booking ID>, STOP, or OPTIN."
        )

    lower = msg.lower()

    # Safety guard: if multiple accounts somehow share the same phone, never leak either account
    if _count_members_for_phone(gym_id, phone) > 1:
        return (
            f"Multiple {gym_name} accounts are linked to this phone number. "
            "For your privacy, please visit the gym reception to verify your account."
        )

    member = get_member_by_phone(gym_id, phone)
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")

    # Opt-out (records opt-out timestamp & suppresses marketing + proactive notifications)
    if lower in ("stop", "optout", "opt out", "unsubscribe"):
        if member:
            conn = get_db()
            conn.execute(
                """UPDATE members
                   SET whatsapp_opt_in=0, whatsapp_marketing_opt_in=0,
                       whatsapp_opt_out_at=?, updated_at=?
                   WHERE id=?""",
                (now_str, now_str, member["id"]),
            )
            conn.commit()
            conn.close()
        return (
            f"You have opted out of automated WhatsApp notifications from {gym_name}. "
            "Reply OPTIN anytime to resume."
        )

    # Opt-in (records explicit consent timestamp)
    if lower in ("optin", "opt in", "subscribe"):
        if member:
            conn = get_db()
            conn.execute(
                """UPDATE members
                   SET whatsapp_opt_in=1, whatsapp_opt_in_at=?, updated_at=?
                   WHERE id=?""",
                (now_str, now_str, member["id"]),
            )
            conn.commit()
            conn.close()
        return f"Welcome back! WhatsApp notifications from {gym_name} are now enabled (consent recorded)."

    # Membership status / expiry / days remaining
    if lower in ("status", "my status", "membership", "my membership", "expiry", "expire", "plan", "my plan", "subscription") or (
        any(k in lower for k in ("membership", "expiry", "days left", "days remaining", "subscription"))
    ):
        if not member:
            return (
                f"We could not find a verified {gym_name} member account linked to this WhatsApp number.\n\n"
                "Please visit the gym reception to register or verify your phone number."
            )
        status = member["membership_status"]
        if status == "none":
            return (
                f"Hi {member['full_name']} ({member['member_code']}),\n"
                "You do not have an active membership yet.\n\n"
                "Please visit the gym reception to choose a plan and activate your membership."
            )
        if status == "expired":
            return (
                f"Your {gym_name} membership has EXPIRED.\n\n"
                f"Member ID: {member['member_code']}\n"
                f"Plan: {member.get('plan_name') or 'N/A'}\n"
                f"Start Date: {_fmt_date(member.get('start_date'))}\n"
                f"Expiry Date: {_fmt_date(member.get('expiry_date'))}\n"
                f"Days Remaining: 0\n\n"
                "Please visit the gym reception to renew your membership."
            )
        label = "EXPIRING SOON" if status == "expiring_soon" else "ACTIVE"
        return (
            f"Your {gym_name} membership is {label}.\n\n"
            f"Member ID: {member['member_code']}\n"
            f"Plan: {member.get('plan_name') or 'N/A'}\n"
            f"Start Date: {_fmt_date(member.get('start_date'))}\n"
            f"Expiry Date: {_fmt_date(member.get('expiry_date'))}\n"
            f"Days Remaining: {member['days_remaining']} day(s)."
        )

    # Cancel specific booking: "CANCEL BK-000001"
    if lower.startswith("cancel "):
        m_code = re.match(r"^cancel\s+(bk-\d+)$", lower)
        if not m_code:
            return "Invalid booking ID format. Please reply like: CANCEL BK-000001"
        code = m_code.group(1).upper()
        bookings = list_bookings(gym_id, phone=phone)
        target = next((b for b in bookings if b["booking_code"].upper() == code), None)
        if not target:
            return f"Booking {code} was not found under your verified WhatsApp number."
        res = cancel_booking(
            gym_id, target["id"], cancelled_by="member_whatsapp", reason="Cancelled via WhatsApp",
            enforce_cutoff=True, notify_whatsapp=False,
        )
        if res["success"]:
            return (
                f"Booking {code} cancelled.\n"
                f"Category: {target['category_name']}\n"
                f"Date: {_fmt_date(target['booking_date'])} at {target['start_time']}"
            )
        return res["message"]

    # Generic cancel prompt
    if lower in ("cancel", "cancel booking"):
        today_s = gym_today().isoformat()
        upcoming = sorted(
            [b for b in list_bookings(gym_id, phone=phone) if b["status"] == "confirmed" and b["booking_date"] >= today_s],
            key=lambda x: (x["booking_date"], x["start_time"]),
        )
        if not upcoming:
            return "You have no upcoming confirmed bookings to cancel."
        target = upcoming[0]
        return (
            f"To cancel your next booking ({target['booking_code']} — {target['category_name']} on "
            f"{_fmt_date(target['booking_date'])} at {target['start_time']}), reply:\n"
            f"CANCEL {target['booking_code']}"
        )

    # Upcoming confirmed bookings lookup
    if lower in ("bookings", "my bookings", "booking", "schedule", "my class") or any(
        k in lower for k in ("upcoming booking", "my booking", "booking detail")
    ):
        today_s = gym_today().isoformat()
        all_b = list_bookings(gym_id, phone=phone)
        upcoming = sorted(
            [b for b in all_b if b["status"] == "confirmed" and b["booking_date"] >= today_s],
            key=lambda x: (x["booking_date"], x["start_time"]),
        )
        if upcoming:
            lines = [f"Your Upcoming Confirmed Bookings at {gym_name}:"]
            for b in upcoming[:5]:
                extra = f" ({b['class_title']})" if b.get("class_title") else (f" w/ {b['trainer_name']}" if b.get("trainer_name") else "")
                lines.append(
                    f"- {b['booking_code']}: {b['category_name']}{extra} | {_fmt_date(b['booking_date'])} {b['start_time']}"
                )
            lines.append("\nReply CANCEL <Booking ID> to cancel an eligible booking.")
            return "\n".join(lines)
        return (
            f"No upcoming confirmed bookings found for your number at {gym_name}.\n\n"
            "Visit our booking page to reserve a gym session, personal training, class, or trial."
        )

    # Deterministic help / unrecognized input
    return (
        f"Welcome to {gym_name}!\n\n"
        "Please reply with one of these commands:\n"
        "- STATUS : Check membership plan, dates & days left\n"
        "- BOOKINGS : View upcoming confirmed bookings\n"
        "- CANCEL <ID> : Cancel an eligible booking (e.g. CANCEL BK-000001)\n"
        "- STOP / OPTIN : Manage notification consent\n\n"
        "For payments or renewals, please visit the gym reception."
    )
