"""
Deterministic Interactive WhatsApp Bot for GymFlow.
NO AI, NO LLM, NO chatbot APIs — strictly rule-based & DB-backed.

Supports:
  1. REAL WhatsApp Quick Reply interactive buttons via Twilio Content API
     (stable uppercase IDs received via ButtonPayload / ButtonText).
  2. Full backward compatibility with typed text commands:
     HI / MENU / STATUS / BOOKINGS / CANCEL <BK-ID> / STOP / OPTIN

Conversation state (`whatsapp_bot_states`):
  - Expires safely after STATE_TTL_MINUTES (default 15 minutes).
  - Stores ZERO personal data — only booking codes & selected code/step.
  - Every lookup and cancellation ALWAYS re-verifies ownership from the DB
    using the verified WhatsApp sender phone number.
"""

import json
import re
from datetime import datetime, timedelta
from config import Config
from db.connection import get_db, gym_now, gym_today, normalize_phone
from services.booking_service import cancel_booking, list_bookings
from services.member_service import get_member_by_phone
from services.settings_service import get_gym

# ── Stable Quick Reply Button Payload IDs ────────────────────
BTN_MAIN_MENU = "GF_MAIN_MENU"
BTN_MEMBERSHIP = "GF_MENU_MEMBERSHIP"
BTN_BOOKINGS = "GF_MENU_BOOKINGS"
BTN_MORE = "GF_MENU_MORE"
BTN_CANCEL_START = "GF_CANCEL_START"
BTN_CANCEL_CONFIRM = "GF_CANCEL_CONFIRM"
BTN_CANCEL_ABORT = "GF_CANCEL_ABORT"
BTN_NOTIFICATIONS = "GF_NOTIFICATIONS"
BTN_OPT_OUT = "GF_OPT_OUT"
BTN_OPT_IN = "GF_OPT_IN"
BTN_CONTACT = "GF_CONTACT_RECEPTION"

STATE_TTL_MINUTES = 15

# Button metadata per template (titles strictly <= 20 chars for WhatsApp)
TEMPLATE_BUTTONS: dict[str, list[dict]] = {
    "main_menu": [
        {"title": "My Membership", "id": BTN_MEMBERSHIP},
        {"title": "My Bookings", "id": BTN_BOOKINGS},
        {"title": "More Options", "id": BTN_MORE},
    ],
    "membership_result": [
        {"title": "Main Menu", "id": BTN_MAIN_MENU},
        {"title": "My Bookings", "id": BTN_BOOKINGS},
        {"title": "Contact Reception", "id": BTN_CONTACT},
    ],
    "bookings_result": [
        {"title": "Cancel Booking", "id": BTN_CANCEL_START},
        {"title": "Main Menu", "id": BTN_MAIN_MENU},
        {"title": "Contact Reception", "id": BTN_CONTACT},
    ],
    "more_options": [
        {"title": "Cancel Booking", "id": BTN_CANCEL_START},
        {"title": "Notifications", "id": BTN_NOTIFICATIONS},
        {"title": "Contact Reception", "id": BTN_CONTACT},
    ],
    "notifications": [
        {"title": "Stop Notifications", "id": BTN_OPT_OUT},
        {"title": "Enable Alerts", "id": BTN_OPT_IN},
        {"title": "Main Menu", "id": BTN_MAIN_MENU},
    ],
    "cancel_confirm": [
        {"title": "Confirm Cancel", "id": BTN_CANCEL_CONFIRM},
        {"title": "Keep Booking", "id": BTN_CANCEL_ABORT},
        {"title": "Main Menu", "id": BTN_MAIN_MENU},
    ],
}

# Fallback text label -> payload ID mapping (when ButtonText arrives without ButtonPayload)
_LABEL_TO_PAYLOAD = {
    "main menu": BTN_MAIN_MENU,
    "menu": BTN_MAIN_MENU,
    "my membership": BTN_MEMBERSHIP,
    "my bookings": BTN_BOOKINGS,
    "more options": BTN_MORE,
    "cancel booking": BTN_CANCEL_START,
    "confirm cancel": BTN_CANCEL_CONFIRM,
    "keep booking": BTN_CANCEL_ABORT,
    "notifications": BTN_NOTIFICATIONS,
    "stop notifications": BTN_OPT_OUT,
    "enable alerts": BTN_OPT_IN,
    "enable notifications": BTN_OPT_IN,
    "contact reception": BTN_CONTACT,
}


def _fmt_date(d_str: str | None) -> str:
    if not d_str:
        return "N/A"
    try:
        return datetime.strptime(d_str, "%Y-%m-%d").strftime("%d %B %Y")
    except ValueError:
        return d_str


def _resolve_template_sid(template_key: str | None) -> str:
    if not template_key:
        return ""
    mapping = {
        "main_menu": Config.TWILIO_CONTENT_SID_MAIN_MENU,
        "membership_result": Config.TWILIO_CONTENT_SID_MEMBERSHIP,
        "bookings_result": Config.TWILIO_CONTENT_SID_BOOKINGS,
        "more_options": Config.TWILIO_CONTENT_SID_MORE_OPTIONS,
        "notifications": Config.TWILIO_CONTENT_SID_NOTIFICATIONS,
        "cancel_confirm": Config.TWILIO_CONTENT_SID_CANCEL_CONFIRM,
    }
    sid = (mapping.get(template_key) or "").strip()
    return sid if sid.startswith("HX") else ""


def _response(text: str, template_key: str | None = None, content_var1: str | None = None) -> dict:
    """Build structured interactive response (always includes clean plain-text fallback)."""
    sid = _resolve_template_sid(template_key)
    var_val = content_var1 if content_var1 is not None else text
    return {
        "text": text,
        "template_key": template_key,
        "template_sid": sid,
        "content_variables": {"1": var_val} if sid else {},
        "buttons": TEMPLATE_BUTTONS.get(template_key, []) if template_key else [],
    }


def _sanitize_twilio_var(val: str, limit: int = 900) -> str:
    """Twilio Content API rejects literal newlines inside variables; keep crisp compact text."""
    compact = re.sub(r"\n{3,}", "\n\n", (val or "").strip())
    return compact[:limit]


# ── Expiring Conversation State (ZERO PII stored) ────────────

def get_bot_state(gym_id: int, phone: str) -> dict:
    clean = normalize_phone(phone)
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    row = conn.execute(
        "SELECT state, context_json, expires_at FROM whatsapp_bot_states WHERE gym_id=? AND phone=?",
        (gym_id, clean),
    ).fetchone()
    if not row:
        conn.close()
        return {"state": "idle", "context": {}, "expired": False}
    if row["expires_at"] < now_str:
        conn.execute("DELETE FROM whatsapp_bot_states WHERE gym_id=? AND phone=?", (gym_id, clean))
        conn.commit()
        conn.close()
        return {"state": "idle", "context": {}, "expired": True}
    conn.close()
    try:
        ctx = json.loads(row["context_json"] or "{}")
    except json.JSONDecodeError:
        ctx = {}
    return {"state": row["state"], "context": ctx, "expired": False}


def set_bot_state(gym_id: int, phone: str, state: str, context: dict | None = None) -> None:
    clean = normalize_phone(phone)
    now = gym_now()
    expires = (now + timedelta(minutes=STATE_TTL_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    conn.execute(
        """INSERT INTO whatsapp_bot_states (phone, gym_id, state, context_json, expires_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(phone) DO UPDATE SET
             gym_id=excluded.gym_id,
             state=excluded.state,
             context_json=excluded.context_json,
             expires_at=excluded.expires_at,
             updated_at=excluded.updated_at""",
        (clean, gym_id, state, json.dumps(context or {}), expires, now.strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    conn.close()


def clear_bot_state(gym_id: int, phone: str) -> None:
    clean = normalize_phone(phone)
    conn = get_db()
    conn.execute("DELETE FROM whatsapp_bot_states WHERE gym_id=? AND phone=?", (gym_id, clean))
    conn.commit()
    conn.close()


# ── Helpers ──────────────────────────────────────────────────

def _count_members_for_phone(gym_id: int, phone: str) -> int:
    conn = get_db()
    cnt = conn.execute("SELECT COUNT(*) FROM members WHERE gym_id=? AND phone=?", (gym_id, phone)).fetchone()[0]
    conn.close()
    return cnt


def _upcoming_confirmed_bookings(gym_id: int, phone: str) -> list[dict]:
    today_s = gym_today().isoformat()
    return sorted(
        [b for b in list_bookings(gym_id, phone=phone) if b["status"] == "confirmed" and b["booking_date"] >= today_s],
        key=lambda x: (x["booking_date"], x["start_time"]),
    )


def _main_menu_response(gym_name: str, prefix: str = "") -> dict:
    body = f"Welcome to {gym_name}!\n\nHow can we help you today?"
    if prefix:
        body = f"{prefix}\n\n{body}"
    fallback = (
        f"{body}\n\n"
        "Options:\n"
        "- STATUS : My Membership\n"
        "- BOOKINGS : My Bookings\n"
        "- CANCEL <ID> : Cancel a booking (e.g. CANCEL BK-000001)\n"
        "- STOP / OPTIN : Manage notification consent"
    )
    return _response(fallback, template_key="main_menu", content_var1=_sanitize_twilio_var(gym_name))


def _membership_response(gym_id: int, gym_name: str, member: dict | None) -> dict:
    if not member:
        text = (
            f"We could not find a verified {gym_name} member account linked to this WhatsApp number.\n\n"
            "Please visit the gym reception to register or verify your phone number."
        )
        return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))
    status = member["membership_status"]
    if status == "pending_payment":
        text = (
            f"Your Membership Details\n\n"
            f"Name: {member['full_name']}\n"
            f"Member ID: {member['member_code']}\n"
            f"Plan: {member.get('pending_plan_name') or member.get('plan_name') or 'N/A'}\n"
            f"Status: PENDING PAYMENT\n"
            f"Paid: ₹{float(member.get('pending_amount_paid') or 0):,.2f} / ₹{float(member.get('pending_plan_price') or 0):,.2f}\n"
            f"Balance Due: ₹{float(member.get('pending_balance_due') or 0):,.2f}\n\n"
            "Please visit reception to complete payment and activate your membership."
        )
        return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))
    if status == "none":
        text = (
            f"Your Membership Details\n\n"
            f"Name: {member['full_name']}\n"
            f"Member ID: {member['member_code']}\n"
            f"Status: NO ACTIVE PLAN\n\n"
            "Please visit the gym reception to choose a plan and activate your membership."
        )
        return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))
    if status == "expired":
        text = (
            f"Your Membership Details\n\n"
            f"Name: {member['full_name']}\n"
            f"Member ID: {member['member_code']}\n"
            f"Plan: {member.get('plan_name') or 'N/A'}\n"
            f"Status: EXPIRED\n"
            f"Start Date: {_fmt_date(member.get('start_date'))}\n"
            f"Expiry Date: {_fmt_date(member.get('expiry_date'))}\n"
            f"Days Remaining: 0\n\n"
            "Please visit the gym reception to renew your membership."
        )
        return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))
    label = "EXPIRING SOON" if status == "expiring_soon" else "ACTIVE"
    text = (
        f"Your Membership Details\n\n"
        f"Name: {member['full_name']}\n"
        f"Member ID: {member['member_code']}\n"
        f"Plan: {member.get('plan_name') or 'N/A'}\n"
        f"Status: {label}\n"
        f"Start Date: {_fmt_date(member.get('start_date'))}\n"
        f"Expiry Date: {_fmt_date(member.get('expiry_date'))}\n"
        f"Days Remaining: {member['days_remaining']} day(s)"
    )
    return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))


def _bookings_response(gym_id: int, gym_name: str, phone: str) -> dict:
    upcoming = _upcoming_confirmed_bookings(gym_id, phone)
    if not upcoming:
        text = (
            f"No upcoming confirmed bookings found for your number at {gym_name}.\n\n"
            "Visit our booking page to reserve a gym session, personal training, class, or trial."
        )
        return _response(text, template_key="bookings_result", content_var1=_sanitize_twilio_var(text))
    lines = [f"Your Upcoming Confirmed Bookings ({len(upcoming)}):"]
    for b in upcoming[:5]:
        extra = f" ({b['class_title']})" if b.get("class_title") else (f" w/ {b['trainer_name']}" if b.get("trainer_name") else "")
        lines.append(
            f"- {b['booking_code']}: {b['category_name']}{extra} | {_fmt_date(b['booking_date'])} {b['start_time']} [{b['status'].upper()}]"
        )
    if len(upcoming) > 5:
        lines.append(f"...and {len(upcoming) - 5} more upcoming booking(s).")
    lines.append("\nTap Cancel Booking or reply CANCEL <Booking ID>.")
    text = "\n".join(lines)
    return _response(text, template_key="bookings_result", content_var1=_sanitize_twilio_var(text))


def _cancel_start_response(gym_id: int, phone: str) -> dict:
    upcoming = _upcoming_confirmed_bookings(gym_id, phone)
    if not upcoming:
        clear_bot_state(gym_id, phone)
        text = "You have no upcoming confirmed bookings eligible to cancel."
        return _response(text, template_key="more_options", content_var1=_sanitize_twilio_var(text))
    if len(upcoming) == 1:
        b = upcoming[0]
        set_bot_state(gym_id, phone, "confirm_cancel", {"booking_code": b["booking_code"]})
        text = (
            f"Confirm cancellation?\n\n"
            f"Booking ID: {b['booking_code']}\n"
            f"Category: {b['category_name']}\n"
            f"Date: {_fmt_date(b['booking_date'])} at {b['start_time']}"
        )
        return _response(text, template_key="cancel_confirm", content_var1=_sanitize_twilio_var(text))

    codes = [b["booking_code"] for b in upcoming[:5]]
    set_bot_state(gym_id, phone, "select_cancel_booking", {"booking_codes": codes})
    lines = ["Select the booking to cancel by replying with its number (or CANCEL <ID>):"]
    for i, b in enumerate(upcoming[:5], start=1):
        lines.append(f"{i}. {b['booking_code']} — {b['category_name']} ({_fmt_date(b['booking_date'])} {b['start_time']})")
    text = "\n".join(lines)
    return _response(text, template_key="bookings_result", content_var1=_sanitize_twilio_var(text))


def _execute_cancel_by_code(gym_id: int, phone: str, code: str) -> dict:
    bookings = list_bookings(gym_id, phone=phone)
    target = next((b for b in bookings if b["booking_code"].upper() == code.upper()), None)
    clear_bot_state(gym_id, phone)
    if not target:
        text = f"Booking {code} was not found under your verified WhatsApp number."
        return _response(text, template_key="bookings_result", content_var1=_sanitize_twilio_var(text))
    res = cancel_booking(
        gym_id, target["id"], cancelled_by="member_whatsapp", reason="Cancelled via WhatsApp",
        enforce_cutoff=True, notify_whatsapp=False,
    )
    if res["success"]:
        text = (
            f"Booking {code.upper()} cancelled.\n"
            f"Category: {target['category_name']}\n"
            f"Date: {_fmt_date(target['booking_date'])} at {target['start_time']}"
        )
        return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))
    return _response(res["message"], template_key="bookings_result", content_var1=_sanitize_twilio_var(res["message"]))


def _notifications_response(gym_name: str, member: dict | None) -> dict:
    if not member:
        text = (
            f"Notification preferences are linked to registered {gym_name} members.\n"
            "Visit reception to link your WhatsApp number."
        )
    else:
        tx = "ENABLED" if member.get("whatsapp_opt_in") else "PAUSED (Opted Out)"
        mkt = "ENABLED" if member.get("whatsapp_marketing_opt_in") else "DISABLED"
        text = (
            f"Notification Preferences\n\n"
            f"Reminders & Alerts: {tx}\n"
            f"Promotional Messages: {mkt}\n\n"
            "Choose Stop Notifications or Enable Alerts below."
        )
    return _response(text, template_key="notifications", content_var1=_sanitize_twilio_var(text))


def _apply_opt_out(gym_name: str, member: dict | None) -> dict:
    if member:
        now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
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
    text = f"You have opted out of automated WhatsApp notifications from {gym_name}. Reply OPTIN anytime to resume."
    return _response(text, template_key="notifications", content_var1=_sanitize_twilio_var(text))


def _apply_opt_in(gym_name: str, member: dict | None) -> dict:
    if member:
        now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db()
        # Note: preserves promotional marketing consent separately (does NOT auto-enable marketing!)
        conn.execute(
            """UPDATE members
               SET whatsapp_opt_in=1, whatsapp_opt_in_at=?, updated_at=?
               WHERE id=?""",
            (now_str, now_str, member["id"]),
        )
        conn.commit()
        conn.close()
    text = f"Welcome back! WhatsApp reminders from {gym_name} are now enabled (consent recorded)."
    return _response(text, template_key="notifications", content_var1=_sanitize_twilio_var(text))


def _contact_reception_response(gym: dict) -> dict:
    gym_name = gym.get("name", "GymFlow")
    phone = gym.get("phone") or "front desk"
    email = gym.get("email") or ""
    addr = gym.get("address") or ""
    lines = [f"Contact {gym_name} Reception", f"Phone: {phone}"]
    if email:
        lines.append(f"Email: {email}")
    if addr:
        lines.append(f"Address: {addr}")
    lines.append("\nFor membership payments and renewals, please visit reception.")
    text = "\n".join(lines)
    return _response(text, template_key="membership_result", content_var1=_sanitize_twilio_var(text))


def _normalize_button_payload(button_payload: str, button_text: str) -> str:
    payload = (button_payload or "").strip().upper()
    if payload:
        return payload
    label = (button_text or "").strip().lower()
    return _LABEL_TO_PAYLOAD.get(label, "")


# ── Main Event Handler (Buttons + Backward-Compatible Text) ──

def handle_whatsapp_event(
    gym_id: int,
    from_phone: str,
    body_text: str = "",
    button_payload: str = "",
    button_text: str = "",
) -> dict:
    phone = normalize_phone(from_phone)
    gym = get_gym(gym_id)
    gym_name = gym.get("name", "GymFlow")

    if not phone:
        return _response("We could not verify your WhatsApp phone number.")

    # Privacy guard: never leak info if multiple records share one phone number
    if _count_members_for_phone(gym_id, phone) > 1:
        return _response(
            f"Multiple {gym_name} accounts are linked to this phone number. "
            "For your privacy, please visit the gym reception to verify your account."
        )

    member = get_member_by_phone(gym_id, phone)
    btn_id = _normalize_button_payload(button_payload, button_text)
    raw_msg = (body_text or "").strip()
    lower = raw_msg.lower()

    # ── 1. Handle explicit Quick Reply button payload ────────
    if btn_id:
        if btn_id == BTN_MAIN_MENU:
            clear_bot_state(gym_id, phone)
            return _main_menu_response(gym_name)
        if btn_id == BTN_MEMBERSHIP:
            clear_bot_state(gym_id, phone)
            return _membership_response(gym_id, gym_name, member)
        if btn_id == BTN_BOOKINGS:
            clear_bot_state(gym_id, phone)
            return _bookings_response(gym_id, gym_name, phone)
        if btn_id == BTN_MORE:
            clear_bot_state(gym_id, phone)
            txt = "More Options — choose what you'd like to manage:"
            return _response(txt, template_key="more_options", content_var1=txt)
        if btn_id == BTN_CANCEL_START:
            return _cancel_start_response(gym_id, phone)
        if btn_id == BTN_CANCEL_ABORT:
            clear_bot_state(gym_id, phone)
            return _main_menu_response(gym_name, prefix="Okay, your booking was kept.")
        if btn_id == BTN_CANCEL_CONFIRM:
            st = get_bot_state(gym_id, phone)
            if st["state"] != "confirm_cancel" or not st["context"].get("booking_code"):
                msg = "That cancellation request has expired. Please tap Cancel Booking to start again."
                return _response(msg, template_key="more_options", content_var1=msg)
            return _execute_cancel_by_code(gym_id, phone, st["context"]["booking_code"])
        if btn_id == BTN_NOTIFICATIONS:
            clear_bot_state(gym_id, phone)
            return _notifications_response(gym_name, member)
        if btn_id == BTN_OPT_OUT:
            clear_bot_state(gym_id, phone)
            return _apply_opt_out(gym_name, member)
        if btn_id == BTN_OPT_IN:
            clear_bot_state(gym_id, phone)
            return _apply_opt_in(gym_name, member)
        if btn_id == BTN_CONTACT:
            clear_bot_state(gym_id, phone)
            return _contact_reception_response(gym)

        # Unknown / stale button payload — graceful fallback to main menu
        clear_bot_state(gym_id, phone)
        return _main_menu_response(gym_name, prefix="Sorry, that button option is no longer valid.")

    # ── 2. Empty message ─────────────────────────────────────
    if not raw_msg:
        return _main_menu_response(gym_name)

    # ── 3. Backward-compatible explicit text commands ────────
    if lower in ("stop", "optout", "opt out", "unsubscribe"):
        clear_bot_state(gym_id, phone)
        return _apply_opt_out(gym_name, member)

    if lower in ("optin", "opt in", "subscribe"):
        clear_bot_state(gym_id, phone)
        return _apply_opt_in(gym_name, member)

    if lower.startswith("cancel "):
        m_code = re.match(r"^cancel\s+(bk-\d+)$", lower)
        if not m_code:
            text = "Invalid booking ID format. Please reply like: CANCEL BK-000001"
            return _response(text, template_key="bookings_result", content_var1=text)
        return _execute_cancel_by_code(gym_id, phone, m_code.group(1).upper())

    if lower in ("cancel", "cancel booking"):
        return _cancel_start_response(gym_id, phone)

    if lower in ("hi", "hello", "hey", "menu", "help", "start", "home", "0"):
        clear_bot_state(gym_id, phone)
        return _main_menu_response(gym_name)

    if lower in ("status", "my status", "membership", "my membership", "expiry", "expire", "plan", "my plan", "subscription") or (
        any(k in lower for k in ("membership", "expiry", "days left", "days remaining", "subscription"))
    ):
        clear_bot_state(gym_id, phone)
        return _membership_response(gym_id, gym_name, member)

    if lower in ("bookings", "my bookings", "booking", "schedule", "my class") or any(
        k in lower for k in ("upcoming booking", "my booking", "booking detail")
    ):
        clear_bot_state(gym_id, phone)
        return _bookings_response(gym_id, gym_name, phone)

    if lower in ("notifications", "alerts"):
        clear_bot_state(gym_id, phone)
        return _notifications_response(gym_name, member)

    if lower in ("contact", "reception", "support"):
        clear_bot_state(gym_id, phone)
        return _contact_reception_response(gym)

    # ── 4. Active multi-step state (numeric selection for cancel) ──
    st = get_bot_state(gym_id, phone)
    if st["state"] == "select_cancel_booking" and raw_msg.isdigit():
        codes = st["context"].get("booking_codes", [])
        idx = int(raw_msg) - 1
        if 0 <= idx < len(codes):
            selected_code = codes[idx]
            upcoming = _upcoming_confirmed_bookings(gym_id, phone)
            target = next((b for b in upcoming if b["booking_code"] == selected_code), None)
            if not target:
                clear_bot_state(gym_id, phone)
                msg = "That booking is no longer eligible for cancellation."
                return _response(msg, template_key="bookings_result", content_var1=msg)
            set_bot_state(gym_id, phone, "confirm_cancel", {"booking_code": selected_code})
            text = (
                f"Confirm cancellation?\n\n"
                f"Booking ID: {target['booking_code']}\n"
                f"Category: {target['category_name']}\n"
                f"Date: {_fmt_date(target['booking_date'])} at {target['start_time']}"
            )
            return _response(text, template_key="cancel_confirm", content_var1=_sanitize_twilio_var(text))
        msg = f"Please reply with a valid number (1–{len(codes)}) or tap Main Menu."
        return _response(msg, template_key="bookings_result", content_var1=msg)

    # Check if user tried confirming something after state expired
    prefix = "Your previous session expired." if st.get("expired") else ""
    return _main_menu_response(gym_name, prefix=prefix)


def handle_whatsapp_command(gym_id: int, from_phone: str, text: str) -> str:
    """Backward-compatible wrapper returning plain response text."""
    return handle_whatsapp_event(gym_id, from_phone, body_text=text)["text"]
