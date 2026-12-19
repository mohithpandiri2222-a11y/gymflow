import logging
from flask import Blueprint, abort, request
from config import Config
from db.connection import get_default_gym_id, normalize_phone
from services.member_service import get_member_by_phone
from services.whatsapp_bot_service import handle_whatsapp_command
from services.whatsapp_service import log_inbound_whatsapp, send_and_log_whatsapp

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
    """Deterministic Twilio WhatsApp webhook — NO AI / NO LLM."""
    if not _verify_twilio_signature():
        abort(403)

    from_number = request.form.get("From", "")
    body = request.form.get("Body", "").strip()
    if not from_number or not body:
        return "OK", 200

    gym_id = get_default_gym_id()
    phone = normalize_phone(from_number)
    member = get_member_by_phone(gym_id, phone)
    log_inbound_whatsapp(gym_id, phone, body, member_id=member["id"] if member else None)

    reply = handle_whatsapp_command(gym_id, phone, body)
    send_and_log_whatsapp(gym_id, phone, reply, member_id=member["id"] if member else None, message_type="command_reply")
    return "OK", 200
