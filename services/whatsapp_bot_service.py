"""
Deterministic WhatsApp command handler for GymFlow.
NO AI, NO LLM, NO chatbot hallucinations — strictly rule-based & DB-backed.

Supported commands:
  menu / hi / help / start   -> show options
  status / membership / plan -> membership status, plan, expiry, days remaining
  bookings / my bookings     -> upcoming & recent booking details
  cancel <BK-XXXXXX>         -> cancel eligible booking linked to this verified phone
  optout / stop              -> opt out of proactive reminders
  optin                      -> re-enable proactive reminders
"""

import re
from datetime import datetime
from db.connection import get_db, gym_today, normalize_phone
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


def handle_whatsapp_command(gym_id: int, from_phone: str, text: str) -> str:
    phone = normalize_phone(from_phone)
    msg = (text or "").strip()
    lower = msg.lower()
    gym = get_gym(gym_id)
    gym_name = gym.get("name", "GymFlow")

    member = get_member_by_phone(gym_id, phone)

    # Opt-out / Opt-in (WhatsApp compliance)
    if lower in ("stop", "optout", "opt out", "unsubscribe"):
        if member:
            conn = get_db()
            conn.execute("UPDATE members SET whatsapp_opt_in=0, updated_at=CURRENT_TIMESTAMP WHERE id=?", (member["id"],))
            conn.commit()
            conn.close()
        return f"You have been unsubscribed from automated reminders from {gym_name}. Reply OPTIN anytime to resume."

    if lower in ("optin", "opt in", "subscribe"):
        if member:
            conn = get_db()
            conn.execute("UPDATE members SET whatsapp_opt_in=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (member["id"],))
            conn.commit()
            conn.close()
        return f"Welcome back! Automated reminders from {gym_name} are now enabled."

    # Membership status / expiry / days remaining
    if any(k in lower for k in ("membership", "status", "expiry", "expire", "days left", "days remaining", "subscription", "my plan")):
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
                f"Expiry date: {_fmt_date(member.get('expiry_date'))}\n"
                f"Days remaining: 0\n\n"
                "Please visit the gym reception to renew your membership."
            )
        label = "EXPIRING SOON" if status == "expiring_soon" else "ACTIVE"
        return (
            f"Your {gym_name} membership is {label}.\n\n"
            f"Member ID: {member['member_code']}\n"
            f"Plan: {member.get('plan_name') or 'N/A'}\n"
            f"Expiry date: {_fmt_date(member.get('expiry_date'))}\n"
            f"Days remaining: {member['days_remaining']} day(s)."
        )

    # Cancel specific booking: "cancel BK-000001"
    cancel_match = re.match(r"^cancel\s+(bk-\d+)$", lower)
    if cancel_match:
        code = cancel_match.group(1).upper()
        bookings = list_bookings(gym_id, phone=phone)
        target = next((b for b in bookings if b["booking_code"].upper() == code), None)
        if not target:
            return f"Booking {code} was not found under your verified WhatsApp number."
        res = cancel_booking(
            gym_id, target["id"], cancelled_by="member_whatsapp", reason="Cancelled via WhatsApp",
            enforce_cutoff=True, notify_whatsapp=False,
        )
        if res["success"]:
            return f"Your booking {code} on {_fmt_date(target['booking_date'])} at {target['start_time']} has been cancelled."
        return res["message"]

    # Generic cancel shortcut
    if lower in ("cancel", "cancel booking"):
        today_s = gym_today().isoformat()
        upcoming = [
            b for b in list_bookings(gym_id, phone=phone)
            if b["status"] in ("pending", "confirmed") and b["booking_date"] >= today_s
        ]
        if not upcoming:
            return "You have no upcoming bookings to cancel."
        upcoming.sort(key=lambda x: (x["booking_date"], x["start_time"]))
        target = upcoming[0]
        return (
            f"To cancel your next booking ({target['booking_code']} — {target['category_name']} on "
            f"{_fmt_date(target['booking_date'])} at {target['start_time']}), reply:\n"
            f"CANCEL {target['booking_code']}"
        )

    # Booking lookup / history
    if any(k in lower for k in ("booking", "bookings", "schedule", "my class")):
        all_b = list_bookings(gym_id, phone=phone)
        if not all_b:
            return (
                f"No bookings found for your number at {gym_name}.\n\n"
                "Visit our booking page to reserve a gym session, personal training, class, or trial."
            )
        today_s = gym_today().isoformat()
        upcoming = sorted(
            [b for b in all_b if b["status"] in ("pending", "confirmed") and b["booking_date"] >= today_s],
            key=lambda x: (x["booking_date"], x["start_time"]),
        )
        if upcoming:
            lines = [f"Your Upcoming Bookings at {gym_name}:"]
            for b in upcoming[:5]:
                extra = f" ({b['class_title']})" if b.get("class_title") else (f" w/ {b['trainer_name']}" if b.get("trainer_name") else "")
                lines.append(f"- {b['booking_code']}: {b['category_name']}{extra} | {_fmt_date(b['booking_date'])} {b['start_time']} [{b['status'].upper()}]")
            lines.append("\nReply CANCEL <Booking ID> to cancel an eligible booking.")
            return "\n".join(lines)
        recent = all_b[:3]
        lines = ["No upcoming bookings. Your recent bookings:"]
        for b in recent:
            lines.append(f"- {b['booking_code']}: {b['category_name']} | {_fmt_date(b['booking_date'])} [{b['status'].upper()}]")
        return "\n".join(lines)

    # Deterministic help menu
    return (
        f"Welcome to {gym_name}!\n\n"
        "Reply with one of these commands:\n"
        "- STATUS : Check membership plan, expiry & days left\n"
        "- BOOKINGS : View your upcoming bookings\n"
        "- CANCEL <ID> : Cancel an eligible booking\n"
        "- STOP / OPTIN : Manage reminder preferences\n\n"
        "For payments or renewals, please visit the gym reception."
    )
