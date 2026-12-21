import logging
from flask import Blueprint, Response, abort, request
from twilio.twiml.messaging_response import MessagingResponse
from config import Config
from db.connection import get_default_gym_id, normalize_phone
from services.member_service import get_member_by_phone
from services.whatsapp_bot_service import handle_whatsapp_command
from services.whatsapp_service import log_inbound_whatsapp, log_twiml_reply, update_delivery_status

logger = logging.getLogger(__name__)
webhook_bp = Blueprint("webhook", __name__)


def _verify_twilio_signature(expected_url: str | None = None) -> bool:
    if not Config.TWILIO_VALIDATE_SIGNATURE:
        return True
    if not Config.TWILIO_TOKEN:
        logger.warning("TWILIO_VALIDATE_SIGNATURE enabled but TWILIO_AUTH_TOKEN missing")
        return False
    try:
        from twilio.request_validator import RequestValidator
        validator = RequestValidator(Config.TWILIO_TOKEN)
        sig = request.headers.get("X-Twilio-Signature", "")
        target_url = expected_url or request.url
        return bool(validator.validate(target_url, request.form, sig))
    except Exception as exc:
        logger.error("Twilio signature verification error: %s", exc)
        return False


def _twiml_xml(message: str = "") -> Response:
    twiml = MessagingResponse()
    if message:
        twiml.message(message)
    return Response(str(twiml), status=200, mimetype="text/xml")


@webhook_bp.route("/whatsapp-webhook", methods=["POST"])
def whatsapp_webhook():
    """
    Deterministic Twilio WhatsApp incoming webhook — NO AI / NO LLM.
    Verifies Twilio signature, deduplicates via MessageSid, and returns valid TwiML.
    """
    expected_url = Config.TWILIO_WEBHOOK_URL or request.url
    if not _verify_twilio_signature(expected_url):
        abort(403)

    from_number = request.form.get("From", "").strip()
    body = request.form.get("Body", "")
    message_sid = request.form.get("MessageSid", "").strip()

    if not from_number:
        return _twiml_xml("We could not identify your WhatsApp phone number.")

    gym_id = get_default_gym_id()
    phone = normalize_phone(from_number)
    if not phone:
        return _twiml_xml("We could not verify your WhatsApp phone number.")

    member = get_member_by_phone(gym_id, phone)
    _, is_duplicate = log_inbound_whatsapp(
        gym_id, phone, body.strip(), member_id=member["id"] if member else None, webhook_message_sid=message_sid
    )
    if is_duplicate:
        # Idempotent: return empty 200 TwiML without re-running the command
        return _twiml_xml()

    reply = handle_whatsapp_command(gym_id, phone, body)
    log_twiml_reply(gym_id, phone, reply, member_id=member["id"] if member else None)
    return _twiml_xml(reply)


@webhook_bp.route("/whatsapp-status", methods=["POST"])
def whatsapp_status_callback():
    """Twilio delivery status callback endpoint (queued/sent/delivered/read/failed)."""
    status_url = Config.whatsapp_config_status().get("status_callback_url") or request.url
    if not _verify_twilio_signature(status_url):
        abort(403)

    sid = request.form.get("MessageSid", "").strip()
    status = request.form.get("MessageStatus", "").strip()
    error_code = request.form.get("ErrorCode", "").strip()
    error_msg = request.form.get("ErrorMessage", "").strip()
    if sid and status:
        update_delivery_status(sid, status, error_code=error_code, error_message=error_msg)
    return "", 204
