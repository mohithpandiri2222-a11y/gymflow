import logging
from flask import Blueprint, request, abort
from config import Config
from db.connection import get_db, normalize_phone
from services.chatbot_service import handle_message
from services.whatsapp_service import send_whatsapp

logger = logging.getLogger(__name__)
webhook_bp = Blueprint("webhook", __name__)


def _verify_twilio_signature() -> bool:
    if not Config.TWILIO_VALIDATE_SIGNATURE:
        return True
    if not Config.TWILIO_TOKEN:
        logger.warning("TWILIO_VALIDATE_SIGNATURE enabled but TWILIO_AUTH_TOKEN missing")
        return False
    try:
        from twilio.request_validator import RequestValidator
        validator = RequestValidator(Config.TWILIO_TOKEN)
        sig = request.headers.get("X-Twilio-Signature", "")
        return validator.validate(request.url, request.form, sig)
    except Exception as exc:
        logger.error("Twilio signature verification error: %s", exc)
        return False


@webhook_bp.route("/whatsapp-webhook", methods=["POST"])
def whatsapp_webhook():
    """Handle incoming Twilio WhatsApp webhook POST requests."""
    if not _verify_twilio_signature():
        abort(403)

    from_number = request.form.get("From", "")
    body = request.form.get("Body", "").strip()

    if not from_number or not body:
        return "OK", 200

    phone = normalize_phone(from_number)
    db = get_db()
    db.execute(
        "INSERT INTO logs (phone, event, details) VALUES (?, 'incoming', ?)",
        (phone, body),
    )
    db.commit()
    db.close()

    reply = handle_message(phone, body)
    send_whatsapp(phone, reply)
    return "OK", 200
