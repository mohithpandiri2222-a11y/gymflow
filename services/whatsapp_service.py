import logging
from datetime import timedelta
from config import Config
from db.connection import get_db, gym_now, normalize_phone
from services.settings_service import get_settings

logger = logging.getLogger(__name__)
_client = None


def is_whatsapp_configured() -> bool:
    return bool(Config.TWILIO_SID and Config.TWILIO_TOKEN and Config.TWILIO_FROM)


def _get_client():
    global _client
    if _client is not None:
        return _client
    if not is_whatsapp_configured():
        return None
    from twilio.rest import Client
    _client = Client(Config.TWILIO_SID, Config.TWILIO_TOKEN)
    return _client


def format_whatsapp_address(phone: str) -> str:
    clean = normalize_phone(phone)
    return f"whatsapp:{clean}" if clean else ""


def send_whatsapp(to_phone: str, message: str) -> tuple[bool, str | None, str]:
    """Low-level Twilio send. Returns (ok, provider_sid, error_message)."""
    to_addr = format_whatsapp_address(to_phone)
    if not to_addr:
        return False, None, "Empty recipient phone"
    client = _get_client()
    if client is None:
        logger.info("Twilio not configured; message to %s skipped.", to_addr)
        return False, None, "Twilio not configured"
    try:
        from_addr = format_whatsapp_address(Config.TWILIO_FROM)
        msg = client.messages.create(from_=from_addr, to=to_addr, body=message)
        logger.info("WhatsApp sent to %s (sid=%s)", to_addr, msg.sid)
        return True, msg.sid, ""
    except Exception as exc:
        logger.error("WhatsApp send failed to %s: %s", to_addr, exc)
        return False, None, str(exc)


def send_and_log_whatsapp(
    gym_id: int,
    to_phone: str,
    body: str,
    member_id: int | None = None,
    message_type: str = "general",
) -> dict:
    """Persist outbound message and attempt Twilio delivery (honors gym whatsapp_enabled & opt-in)."""
    clean = normalize_phone(to_phone)
    settings = get_settings(gym_id)
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")

    if not settings.get("whatsapp_enabled", 1):
        conn = get_db()
        cur = conn.execute(
            """INSERT INTO whatsapp_messages (gym_id, phone, member_id, direction, message_type, body, status, error_message, attempts, created_at)
               VALUES (?, ?, ?, 'outbound', ?, ?, 'skipped', 'WhatsApp disabled in gym settings', 0, ?)""",
            (gym_id, clean, member_id, message_type, body, now_str),
        )
        msg_id = cur.lastrowid
        conn.commit()
        conn.close()
        return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "disabled"}

    if not is_whatsapp_configured():
        conn = get_db()
        cur = conn.execute(
            """INSERT INTO whatsapp_messages (gym_id, phone, member_id, direction, message_type, body, status, error_message, attempts, created_at)
               VALUES (?, ?, ?, 'outbound', ?, ?, 'skipped', 'Twilio credentials not configured', 0, ?)""",
            (gym_id, clean, member_id, message_type, body, now_str),
        )
        msg_id = cur.lastrowid
        conn.commit()
        conn.close()
        return {"message_id": msg_id, "status": "skipped", "sid": None, "error": "not_configured"}

    ok, sid, err = send_whatsapp(clean, body)
    status = "sent" if ok else "failed"
    next_retry = None if ok else (gym_now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    cur = conn.execute(
        """INSERT INTO whatsapp_messages
           (gym_id, phone, member_id, direction, message_type, body, provider_sid, status, error_message, attempts, next_retry_at, created_at)
           VALUES (?, ?, ?, 'outbound', ?, ?, ?, ?, ?, 1, ?, ?)""",
        (gym_id, clean, member_id, message_type, body, sid or "", status, err, next_retry, now_str),
    )
    msg_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"message_id": msg_id, "status": status, "sid": sid, "error": err}


def log_inbound_whatsapp(gym_id: int, phone: str, body: str, member_id: int | None = None) -> int:
    clean = normalize_phone(phone)
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO whatsapp_messages (gym_id, phone, member_id, direction, message_type, body, status)
           VALUES (?, ?, ?, 'inbound', 'command', ?, 'delivered')""",
        (gym_id, clean, member_id, body),
    )
    msg_id = cur.lastrowid
    conn.commit()
    conn.close()
    return msg_id


def retry_failed_messages(gym_id: int, max_attempts: int = 3) -> tuple[int, int]:
    """Safely retry failed outbound messages whose retry window has arrived."""
    if not is_whatsapp_configured():
        return 0, 0
    now_str = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM whatsapp_messages
           WHERE gym_id=? AND direction='outbound' AND status='failed'
             AND attempts < ? AND (next_retry_at IS NULL OR next_retry_at <= ?)
           ORDER BY id LIMIT 25""",
        (gym_id, max_attempts, now_str),
    ).fetchall()
    conn.close()

    sent_cnt = 0
    fail_cnt = 0
    for r in rows:
        ok, sid, err = send_whatsapp(r["phone"], r["body"])
        attempts = r["attempts"] + 1
        conn = get_db()
        if ok:
            conn.execute(
                "UPDATE whatsapp_messages SET status='sent', provider_sid=?, error_message='', attempts=?, next_retry_at=NULL WHERE id=?",
                (sid or "", attempts, r["id"]),
            )
            sent_cnt += 1
        else:
            next_retry = None if attempts >= max_attempts else (gym_now() + timedelta(minutes=30 * attempts)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "UPDATE whatsapp_messages SET error_message=?, attempts=?, next_retry_at=? WHERE id=?",
                (err, attempts, next_retry, r["id"]),
            )
            fail_cnt += 1
        conn.commit()
        conn.close()
    return sent_cnt, fail_cnt
