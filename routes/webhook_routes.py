import hmac
import logging
import os
from flask import Blueprint, Response, abort, jsonify, request
from twilio.twiml.messaging_response import MessagingResponse
from config import Config
from db.connection import get_default_gym_id, normalize_phone
from jobs.tasks import job_expiry_reminders, job_inactivity_reminders, job_retry_whatsapp
from services.member_service import get_member_by_phone
from services.whatsapp_bot_service import handle_whatsapp_event
from services.whatsapp_service import (
    has_recent_inbound_session,
    is_whatsapp_configured,
    log_inbound_whatsapp,
    log_twiml_reply,
    send_and_log_whatsapp,
    update_delivery_status,
)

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
    Supports BOTH real Quick Reply ButtonPayload/ButtonText taps AND typed commands.
    Verifies Twilio signature, deduplicates via MessageSid, and dispatches Content API
    Quick Reply buttons when configured (falling back cleanly to plain-text TwiML).
    """
    expected_url = Config.TWILIO_WEBHOOK_URL or request.url
    if not _verify_twilio_signature(expected_url):
        abort(403)

    from_number = request.form.get("From", "").strip()
    body = request.form.get("Body", "")
    button_payload = request.form.get("ButtonPayload", "").strip()
    button_text = request.form.get("ButtonText", "").strip()
    message_sid = request.form.get("MessageSid", "").strip()

    if not from_number:
        return _twiml_xml("We could not identify your WhatsApp phone number.")

    gym_id = get_default_gym_id()
    phone = normalize_phone(from_number)
    if not phone:
        return _twiml_xml("We could not verify your WhatsApp phone number.")

    member = get_member_by_phone(gym_id, phone)
    member_id = member["id"] if member else None
    _, is_duplicate = log_inbound_whatsapp(
        gym_id,
        phone,
        (button_text or body).strip(),
        member_id=member_id,
        webhook_message_sid=message_sid,
        button_payload=button_payload,
    )
    if is_duplicate:
        return _twiml_xml()

    resp = handle_whatsapp_event(
        gym_id,
        phone,
        body_text=body,
        button_payload=button_payload,
        button_text=button_text,
    )

    # Dispatch real interactive Quick Reply buttons via Twilio Content API if configured
    template_sid = resp.get("template_sid") or ""
    if template_sid and is_whatsapp_configured() and has_recent_inbound_session(gym_id, phone):
        send_res = send_and_log_whatsapp(
            gym_id,
            phone,
            resp["text"],
            member_id=member_id,
            message_type="interactive_reply",
            bypass_opt_out=True,  # Direct reply to user-initiated message
            template_sid=template_sid,
            content_variables=resp.get("content_variables") or {},
        )
        if send_res["status"] == "sent":
            return _twiml_xml()  # Sent interactively; return empty 200 TwiML
        logger.warning(
            "Interactive template send failed (key=%s, status=%s); falling back to TwiML text.",
            resp.get("template_key"),
            send_res["status"],
        )
    elif resp.get("template_key") and not template_sid:
        logger.info(
            "Content Template SID not configured for '%s'; replying with plain-text TwiML fallback.",
            resp.get("template_key"),
        )

    log_twiml_reply(gym_id, phone, resp["text"], member_id=member_id)
    return _twiml_xml(resp["text"])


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


@webhook_bp.route("/api/jobs/daily", methods=["GET", "POST"])
def trigger_daily_jobs():
    """
    Secret-protected daily reminder trigger for external free schedulers (e.g. cron-job.org).
    Requires CRON_SECRET env var and matching X-Cron-Secret header or ?key= query param.
    """
    expected = os.getenv("CRON_SECRET", "").strip()
    if not expected:
        return jsonify({"error": "not_configured", "message": "CRON_SECRET is not set."}), 503

    provided = (request.headers.get("X-Cron-Secret") or request.args.get("key") or "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        return jsonify({"error": "forbidden", "message": "Invalid cron secret."}), 403

    job_expiry_reminders()
    job_inactivity_reminders()
    job_retry_whatsapp()
    return jsonify({"status": "ok", "jobs": ["expiry_reminders", "inactivity_reminders", "whatsapp_retries"]}), 200
