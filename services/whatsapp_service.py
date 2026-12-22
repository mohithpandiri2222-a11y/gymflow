import json
import logging
import os
import re
import sqlite3
from datetime import timedelta
from config import Config
from db.connection import get_db, gym_now, normalize_phone
from services.audit_service import log_audit
from services.settings_service import get_settings

logger = logging.getLogger(__name__)
_client = None

# Twilio error codes considered permanent (do not retry indefinitely)
PERMANENT_ERROR_CODES = {
    "20003",  # Authentication error
    "20404",  # Resource not found
    "21211",  # Invalid 'To' phone number
    "21408",  # Permission not enabled for region
    "21606",  # From number not valid
    "21610",  # Recipient unsubscribed / opted out
    "21614",  # Not a valid mobile/WhatsApp number
    "63003",  # Channel could not find To address
    "63016",  # Outside 24h window without approved template
    "63018",  # Template parameter mismatch
    "63024",  # Invalid message recipient
}

# Status ranking prevents older callbacks from overwriting newer delivery states
_STATUS_RANK = {
    "skipped": 0,
    "queued": 1,
    "sent": 2,
    "delivered": 3,
    "read": 4,
    "failed": 5,
}


def is_whatsapp_configured() -> bool:
    return Config.whatsapp_config_status()["configured"]


def reset_twilio_client() -> None:
    """Reset cached Twilio client (useful after config changes or in tests)."""
    global _client
    _client = None


def _get_client():
    global _client
    if _client is not None:
        return _client
    if not is_whatsapp_configured():
        return None
    from twilio.rest import Client
    proxy_https = os.getenv("https_proxy") or os.getenv("HTTPS_PROXY")
    proxy_http = os.getenv("http_proxy") or os.getenv("HTTP_PROXY")
    if proxy_https or proxy_http:
        from twilio.http.http_client import TwilioHttpClient
        proxies = {}
        if proxy_http:
            proxies["http"] = proxy_http
        if proxy_https:
            proxies["https"] = proxy_https
        _client = Client(Config.TWILIO_SID, Config.TWILIO_TOKEN, http_client=TwilioHttpClient(proxy=proxies))
    else:
        _client = Client(Config.TWILIO_SID, Config.TWILIO_TOKEN)
    return _client


def format_whatsapp_address(phone: str) -> str:
    clean = normalize_phone(phone)
    return f"whatsapp:{clean}" if clean else ""


def _scrub_error(err: str | Exception) -> str:
    """Remove potential credentials/tokens/SIDs from error strings before logging or storing."""
    text = str(err or "")
    if Config.TWILIO_TOKEN:
        text = text.replace(Config.TWILIO_TOKEN, "[REDACTED]")
    if Config.TWILIO_SID:
        text = text.replace(Config.TWILIO_SID, "[REDACTED]")
    text = re.sub(r"\bAC[0-9a-fA-F]{32}\b", "[REDACTED_SID]", text)
    text = re.sub(r"Basic\s+[A-Za-z0-9+/=]+", "Basic [REDACTED]", text)
    return text[:500]


def _extract_error_code(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if code is not None:
        return str(code)
    m = re.search(r"\b(2\d{4}|63\d{3})\b", str(exc))
    return m.group(1) if m else ""


def _is_permanent_error(error_code: str, error_text: str) -> bool:
    if error_code in PERMANENT_ERROR_CODES:
        return True
    low = error_text.lower()
    return any(tok in low for tok in ("not a valid phone", "invalid 'to'", "unsubscribed", "authenticate"))


def send_whatsapp(
    to_phone: str,
    message: str,
    content_sid: str = "",
    content_variables: dict | None = None,
) -> tuple[bool, str | None, str, str]:
    """
    Low-level Twilio send.
    Returns (ok, provider_sid, error_code, scrubbed_error_message).
    Supports approved WhatsApp templates via content_sid + content_variables.
    Attaches status_callback automatically when TWILIO_WEBHOOK_URL is configured.
    """
    to_addr = format_whatsapp_address(to_phone)
    if not to_addr:
        return False, None, "INVALID_TO", "Empty or invalid recipient phone"
    if not Config.WHATSAPP_ENABLED:
        return False, None, "DISABLED", "WHATSAPP_ENABLED is false"
    client = _get_client()
    if client is None:
        logger.info("Twilio not configured; message to %s skipped.", to_addr)
        return False, None, "NOT_CONFIGURED", "Twilio credentials not configured"

    try:
        from_addr = format_whatsapp_address(Config.TWILIO_FROM)
        kwargs: dict = {"from_": from_addr, "to": to_addr}
        if content_sid:
            kwargs["content_sid"] = content_sid
            if content_variables:
                kwargs["content_variables"] = json.dumps(content_variables)
        else:
            kwargs["body"] = message

        status_cb = Config.whatsapp_config_status().get("status_callback_url")
        if status_cb:
            kwargs["status_callback"] = status_cb

        msg = client.messages.create(**kwargs)
        logger.info("WhatsApp queued/sent to %s (sid=%s)", to_addr, msg.sid)
        return True, msg.sid, "", ""
    except Exception as exc:
        code = _extract_error_code(exc)
        safe_err = _scrub_error(exc)
        logger.error("WhatsApp send failed to %s (code=%s): %s", to_addr, code or "unknown", safe_err)
        return False, None, code, safe_err


def _insert_message_row(
    gym_id: int,
    phone: str,
    member_id: int | None,
    direction: str,
    message_type: str,
    body: str,
    status: str,
    provider_sid: str = "",
    webhook_message_sid: str = "",
    error_code: str = "",
    error_message: str = "",
    permanent_failure: int = 0,
    is_promotional: int = 0,
    template_sid: str = "",
    button_payload: str = "",
    attempts: int = 0,
    next_retry_at: str | None = None,
) -> int:
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    try:
        cur = conn.execute(
            """INSERT INTO whatsapp_messages (
                   gym_id, phone, member_id, direction, message_type, body,
                   provider_sid, webhook_message_sid, status, error_code, error_message,
                   permanent_failure, is_promotional, template_sid, button_payload, attempts,
                   next_retry_at, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gym_id, phone, member_id, direction, message_type, body,
                provider_sid, webhook_message_sid, status, error_code, error_message,
                permanent_failure, is_promotional, template_sid, button_payload, attempts,
                next_retry_at, now_str, now_str,
            ),
        )
        msg_id = cur.lastrowid
        conn.commit()
        return msg_id
    finally:
        conn.close()


def send_and_log_whatsapp(
    gym_id: int,
    to_phone: str,
    body: str,
    member_id: int | None = None,
    message_type: str = "general",
    is_promotional: bool = False,
    bypass_opt_out: bool = False,
    template_sid: str = "",
    content_variables: dict | None = None,
) -> dict:
    """
    Persist outbound WhatsApp message and attempt Twilio delivery.
    Enforces:
      - Global WHATSAPP_ENABLED and gym setting whatsapp_enabled
      - Transactional opt-in (whatsapp_opt_in) for proactive messages
      - Marketing opt-in (whatsapp_marketing_opt_in) for promotional messages
      - Honest NOT CONFIGURED / SKIPPED / FAILED tracking (never fakes delivery)
    """
    clean = normalize_phone(to_phone)
    if not clean:
        msg_id = _insert_message_row(
            gym_id, "", member_id, "outbound", message_type, body,
            status="failed", error_code="INVALID_TO", error_message="Empty or invalid recipient phone",
            permanent_failure=1, is_promotional=1 if is_promotional else 0, template_sid=template_sid,
        )
        return {"message_id": msg_id, "status": "failed", "sid": None, "error": "Invalid phone number"}

    settings = get_settings(gym_id)
    if not Config.WHATSAPP_ENABLED or not settings.get("whatsapp_enabled", 1):
        msg_id = _insert_message_row(
            gym_id, clean, member_id, "outbound", message_type, body,
            status="skipped", error_code="DISABLED", error_message="WhatsApp disabled in configuration/settings",
            is_promotional=1 if is_promotional else 0, template_sid=template_sid,
        )
        return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "disabled"}

    # Check consent flags for proactive messages
    if member_id and not bypass_opt_out:
        conn = get_db()
        m_row = conn.execute(
            "SELECT whatsapp_opt_in, whatsapp_marketing_opt_in FROM members WHERE gym_id=? AND id=?",
            (gym_id, member_id),
        ).fetchone()
        conn.close()
        if m_row:
            if is_promotional and not m_row["whatsapp_marketing_opt_in"]:
                msg_id = _insert_message_row(
                    gym_id, clean, member_id, "outbound", message_type, body,
                    status="skipped", error_code="NO_MARKETING_CONSENT",
                    error_message="Suppressed: member has not opted into promotional messages",
                    is_promotional=1, template_sid=template_sid,
                )
                return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "no_marketing_consent"}
            if not m_row["whatsapp_opt_in"]:
                msg_id = _insert_message_row(
                    gym_id, clean, member_id, "outbound", message_type, body,
                    status="skipped", error_code="OPTED_OUT",
                    error_message="Suppressed: member opted out of WhatsApp notifications",
                    is_promotional=1 if is_promotional else 0, template_sid=template_sid,
                )
                return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "opted_out"}

    if not is_whatsapp_configured():
        msg_id = _insert_message_row(
            gym_id, clean, member_id, "outbound", message_type, body,
            status="skipped", error_code="NOT_CONFIGURED",
            error_message="Twilio credentials not configured",
            is_promotional=1 if is_promotional else 0, template_sid=template_sid,
        )
        return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "not_configured"}

    ok, sid, err_code, err = send_whatsapp(clean, body, content_sid=template_sid, content_variables=content_variables)
    if ok:
        # HTTP acceptance from Twilio means QUEUED/SENT — NOT yet DELIVERED!
        msg_id = _insert_message_row(
            gym_id, clean, member_id, "outbound", message_type, body,
            status="sent", provider_sid=sid or "", is_promotional=1 if is_promotional else 0,
            template_sid=template_sid, attempts=1,
        )
        return {"message_id": msg_id, "status": "sent", "sid": sid, "error": ""}

    permanent = 1 if _is_permanent_error(err_code, err) else 0
    next_retry = None if permanent else (gym_now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    msg_id = _insert_message_row(
        gym_id, clean, member_id, "outbound", message_type, body,
        status="failed", error_code=err_code, error_message=err,
        permanent_failure=permanent, is_promotional=1 if is_promotional else 0,
        template_sid=template_sid, attempts=1, next_retry_at=next_retry,
    )
    return {"message_id": msg_id, "status": "failed", "sid": None, "error": err, "permanent_failure": bool(permanent)}


def log_inbound_whatsapp(
    gym_id: int,
    phone: str,
    body: str,
    member_id: int | None = None,
    webhook_message_sid: str = "",
    button_payload: str = "",
) -> tuple[int | None, bool]:
    """
    Persist inbound webhook message idempotently using Twilio MessageSid.
    Returns (message_id, is_duplicate).
    """
    clean = normalize_phone(phone)
    sid = (webhook_message_sid or "").strip()
    payload = (button_payload or "").strip()[:200]
    mtype = "button_tap" if payload else "command"
    try:
        msg_id = _insert_message_row(
            gym_id, clean, member_id, "inbound", mtype, body,
            status="delivered", provider_sid=sid, webhook_message_sid=sid,
            button_payload=payload,
        )
        return msg_id, False
    except sqlite3.IntegrityError:
        logger.info("Duplicate inbound webhook ignored (MessageSid=%s)", sid)
        return None, True


def has_recent_inbound_session(gym_id: int, phone: str, window_hours: int = 24) -> bool:
    """Return True if the user sent an inbound WhatsApp message within the last 24 hours."""
    clean = normalize_phone(phone)
    if not clean:
        return False
    cutoff = (gym_now() - timedelta(hours=window_hours)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    row = conn.execute(
        """SELECT 1 FROM whatsapp_messages
           WHERE gym_id=? AND phone=? AND direction='inbound' AND created_at >= ?
           LIMIT 1""",
        (gym_id, clean, cutoff),
    ).fetchone()
    conn.close()
    return row is not None


def get_recent_button_interactions(gym_id: int, limit: int = 25) -> list[dict]:
    """Return recent button taps with masked phone numbers (no full PII exposed)."""
    conn = get_db()
    rows = conn.execute(
        """SELECT id, phone, button_payload, body, status, created_at
           FROM whatsapp_messages
           WHERE gym_id=? AND direction='inbound' AND button_payload != ''
           ORDER BY id DESC LIMIT ?""",
        (gym_id, limit),
    ).fetchall()
    conn.close()
    results = []
    for r in rows:
        p = r["phone"] or ""
        masked = f"***{p[-4:]}" if len(p) >= 4 else "****"
        results.append({
            "id": r["id"],
            "phone_masked": masked,
            "button_payload": r["button_payload"],
            "button_text": r["body"],
            "status": r["status"],
            "created_at": r["created_at"],
        })
    return results


def log_twiml_reply(gym_id: int, phone: str, body: str, member_id: int | None = None) -> int:
    """Record deterministic TwiML command reply returned synchronously to Twilio."""
    clean = normalize_phone(phone)
    return _insert_message_row(
        gym_id, clean, member_id, "outbound", "command_reply", body,
        status="sent", attempts=1,
    )


def update_delivery_status(
    provider_sid: str,
    twilio_status: str,
    error_code: str = "",
    error_message: str = "",
) -> bool:
    """
    Update outbound message delivery status from Twilio StatusCallback.
    Prevents older callbacks (e.g. 'sent') from downgrading newer states ('delivered', 'read').
    """
    sid = (provider_sid or "").strip()
    if not sid:
        return False
    raw = (twilio_status or "").strip().lower()
    mapping = {
        "accepted": "queued",
        "queued": "queued",
        "sending": "queued",
        "sent": "sent",
        "delivered": "delivered",
        "read": "read",
        "undelivered": "failed",
        "failed": "failed",
    }
    mapped = mapping.get(raw)
    if not mapped:
        return False

    conn = get_db()
    row = conn.execute(
        "SELECT id, status FROM whatsapp_messages WHERE provider_sid=? AND direction='outbound' ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    if not row:
        conn.close()
        return False

    current_rank = _STATUS_RANK.get(row["status"], 0)
    new_rank = _STATUS_RANK.get(mapped, 0)
    if mapped != "failed" and new_rank < current_rank:
        conn.close()
        return True  # Ignore out-of-order regression

    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    safe_err = _scrub_error(error_message)
    permanent = 1 if (mapped == "failed" and _is_permanent_error(error_code, safe_err)) else 0
    conn.execute(
        """UPDATE whatsapp_messages
           SET status=?, error_code=?, error_message=?, permanent_failure=?, updated_at=?
           WHERE id=?""",
        (mapped, (error_code or "").strip(), safe_err, permanent, now_str, row["id"]),
    )
    conn.commit()
    conn.close()
    return True


def _is_member_opted_in(conn, gym_id: int, member_id: int | None, is_promotional: int) -> bool:
    if not member_id:
        return True
    row = conn.execute(
        "SELECT whatsapp_opt_in, whatsapp_marketing_opt_in FROM members WHERE gym_id=? AND id=?",
        (gym_id, member_id),
    ).fetchone()
    if not row:
        return True
    if is_promotional and not row["whatsapp_marketing_opt_in"]:
        return False
    return bool(row["whatsapp_opt_in"])


def retry_failed_messages(gym_id: int, max_attempts: int = 3) -> tuple[int, int]:
    """Safely retry eligible temporary failures with exponential backoff (respects opt-out)."""
    if not is_whatsapp_configured() or not Config.WHATSAPP_ENABLED:
        return 0, 0
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM whatsapp_messages
           WHERE gym_id=? AND direction='outbound' AND status='failed'
             AND permanent_failure=0 AND attempts < ?
             AND (next_retry_at IS NULL OR next_retry_at <= ?)
           ORDER BY id LIMIT 25""",
        (gym_id, max_attempts, now_str),
    ).fetchall()
    conn.close()

    sent_cnt = 0
    fail_cnt = 0
    for r in rows:
        conn = get_db()
        allowed = _is_member_opted_in(conn, gym_id, r["member_id"], r["is_promotional"])
        conn.close()
        if not allowed:
            conn = get_db()
            conn.execute(
                "UPDATE whatsapp_messages SET status='skipped', error_message='Skipped on retry: member opted out', next_retry_at=NULL, updated_at=? WHERE id=?",
                (now_str, r["id"]),
            )
            conn.commit()
            conn.close()
            continue

        ok, sid, err_code, err = send_whatsapp(r["phone"], r["body"], content_sid=r["template_sid"] or "")
        attempts = r["attempts"] + 1
        upd_now = gym_now().strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db()
        if ok:
            conn.execute(
                """UPDATE whatsapp_messages
                   SET status='sent', provider_sid=?, error_code='', error_message='',
                       attempts=?, next_retry_at=NULL, updated_at=?
                   WHERE id=?""",
                (sid or "", attempts, upd_now, r["id"]),
            )
            sent_cnt += 1
        else:
            permanent = 1 if _is_permanent_error(err_code, err) else 0
            # Exponential backoff: 15m -> 60m -> 240m
            backoff_mins = 15 * (4 ** max(0, attempts - 1))
            next_retry = None if (permanent or attempts >= max_attempts) else (gym_now() + timedelta(minutes=backoff_mins)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """UPDATE whatsapp_messages
                   SET error_code=?, error_message=?, permanent_failure=?,
                       attempts=?, next_retry_at=?, updated_at=?
                   WHERE id=?""",
                (err_code, err, permanent, attempts, next_retry, upd_now, r["id"]),
            )
            fail_cnt += 1
        conn.commit()
        conn.close()
    return sent_cnt, fail_cnt


def retry_message_by_id(gym_id: int, message_id: int, actor: dict | None = None) -> dict:
    """Manually retry a single eligible failed outbound message."""
    if not is_whatsapp_configured():
        return {"success": False, "message": "Twilio is not configured."}
    conn = get_db()
    r = conn.execute(
        "SELECT * FROM whatsapp_messages WHERE gym_id=? AND id=? AND direction='outbound'",
        (gym_id, message_id),
    ).fetchone()
    if not r:
        conn.close()
        return {"success": False, "message": "Message not found."}
    if r["status"] != "failed":
        conn.close()
        return {"success": False, "message": f"Only failed messages can be retried (current status: {r['status']})."}
    if r["permanent_failure"]:
        conn.close()
        return {"success": False, "message": "Permanent failures cannot be retried."}
    if not _is_member_opted_in(conn, gym_id, r["member_id"], r["is_promotional"]):
        conn.close()
        return {"success": False, "message": "Member has opted out of WhatsApp messages."}
    conn.close()

    ok, sid, err_code, err = send_whatsapp(r["phone"], r["body"], content_sid=r["template_sid"] or "")
    attempts = r["attempts"] + 1
    upd_now = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    if ok:
        conn.execute(
            """UPDATE whatsapp_messages
               SET status='sent', provider_sid=?, error_code='', error_message='',
                   attempts=?, next_retry_at=NULL, updated_at=?
               WHERE id=?""",
            (sid or "", attempts, upd_now, message_id),
        )
        res = {"success": True, "message": f"Message #{message_id} queued for delivery (SID: {sid})."}
    else:
        permanent = 1 if _is_permanent_error(err_code, err) else 0
        conn.execute(
            """UPDATE whatsapp_messages
               SET error_code=?, error_message=?, permanent_failure=?, attempts=?, updated_at=?
               WHERE id=?""",
            (err_code, err, permanent, attempts, upd_now, message_id),
        )
        res = {"success": False, "message": f"Retry failed: {err}"}
    if actor:
        log_audit(
            gym_id, "whatsapp.manual_retry", "whatsapp_message", message_id,
            {"success": ok, "error_code": err_code},
            actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn,
        )
    conn.commit()
    conn.close()
    return res


def send_test_whatsapp(gym_id: int, to_phone: str, actor: dict) -> dict:
    """Owner-triggered test message. Honest reporting; never fakes delivery."""
    clean = normalize_phone(to_phone)
    if not clean or len(clean) < 8:
        return {"success": False, "message": "Please enter a valid E.164 phone number (e.g. +919876543210)."}
    if not is_whatsapp_configured():
        return {"success": False, "message": "Twilio is NOT CONFIGURED. Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_WHATSAPP_FROM in .env."}

    body = (
        "[GymFlow TEST] This is a test WhatsApp message from your GymFlow admin dashboard. "
        "No member account or payment was modified."
    )
    res = send_and_log_whatsapp(
        gym_id, clean, body, member_id=None, message_type="admin_test", bypass_opt_out=True
    )
    log_audit(
        gym_id, "whatsapp.test_send", "whatsapp_message", res.get("message_id") or "",
        {"to_masked": f"***{clean[-4:]}", "status": res["status"]},
        actor_user_id=actor["id"], actor_label=actor["full_name"],
    )
    if res["status"] == "sent":
        return {"success": True, "message": f"Accepted by Twilio (status: SENT, SID: {res['sid']}). Delivery updates will arrive via status callback."}
    return {"success": False, "message": f"Test message {res['status'].upper()}: {res.get('error') or 'Unknown error'}"}


def get_whatsapp_health(gym_id: int) -> dict:
    cfg = Config.whatsapp_config_status()
    settings = get_settings(gym_id)
    conn = get_db()
    counts = dict(
        conn.execute(
            """SELECT status, COUNT(*) FROM whatsapp_messages
               WHERE gym_id=? AND direction='outbound' GROUP BY status""",
            (gym_id,),
        ).fetchall()
    )
    last_delivered = conn.execute(
        """SELECT COALESCE(updated_at, created_at) FROM whatsapp_messages
           WHERE gym_id=? AND direction='outbound' AND status IN ('delivered','read')
           ORDER BY id DESC LIMIT 1""",
        (gym_id,),
    ).fetchone()
    last_inbound = conn.execute(
        """SELECT created_at FROM whatsapp_messages
           WHERE gym_id=? AND direction='inbound'
           ORDER BY id DESC LIMIT 1""",
        (gym_id,),
    ).fetchone()
    conn.close()
    return {
        **cfg,
        "templates_status": Config.whatsapp_templates_status(),
        "gym_enabled": bool(settings.get("whatsapp_enabled", 1)),
        "total_sent": counts.get("sent", 0) + counts.get("delivered", 0) + counts.get("read", 0),
        "delivered": counts.get("delivered", 0) + counts.get("read", 0),
        "read": counts.get("read", 0),
        "failed": counts.get("failed", 0),
        "skipped": counts.get("skipped", 0),
        "pending": counts.get("queued", 0),
        "last_delivered_at": last_delivered[0] if last_delivered else None,
        "last_inbound_at": last_inbound[0] if last_inbound else None,
    }
