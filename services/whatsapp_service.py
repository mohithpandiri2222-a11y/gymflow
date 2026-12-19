import logging
from config import Config
from db.connection import normalize_phone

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
    if not clean:
        return ""
    return f"whatsapp:{clean}"


def send_whatsapp(to_phone: str, message: str):
    """Send a WhatsApp message via Twilio with lazy initialization and safe logging."""
    to_addr = format_whatsapp_address(to_phone)
    if not to_addr:
        logger.warning("Cannot send WhatsApp message: empty recipient")
        return None

    client = _get_client()
    if client is None:
        logger.info("Twilio not configured; message to %s skipped.", to_addr)
        return None

    try:
        from_addr = format_whatsapp_address(Config.TWILIO_FROM)
        msg = client.messages.create(
            from_=from_addr,
            to=to_addr,
            body=message,
        )
        logger.info("WhatsApp message sent to %s (sid=%s)", to_addr, msg.sid)
        return msg.sid
    except Exception as exc:
        logger.error("WhatsApp send failed to %s: %s", to_addr, exc)
        return None
