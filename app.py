import logging
import os
from flask import Flask, jsonify, request
from config import Config
from db.connection import init_db, set_db_path
from jobs.scheduler import start_scheduler
from routes.public_routes import public_bp
from routes.staff_routes import staff_bp
from routes.webhook_routes import webhook_bp
from services.auth_service import get_csrf_token

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(start_bg_scheduler: bool | None = None, db_path: str | None = None) -> Flask:
    application = Flask(__name__)
    application.config.from_object(Config)
    application.secret_key = Config.SECRET_KEY

    if db_path:
        set_db_path(db_path)
        application.config["DB_PATH"] = db_path

    init_db(db_path, seed=True)

    application.jinja_env.globals["csrf_token"] = get_csrf_token

    application.register_blueprint(public_bp)
    application.register_blueprint(staff_bp)
    application.register_blueprint(webhook_bp)

    @application.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.path.startswith("/admin") or request.path.startswith("/member"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.errorhandler(400)
    def bad_request(err):
        return jsonify({"error": "bad_request", "message": str(getattr(err, "description", "Bad request"))}), 400

    @application.errorhandler(403)
    def forbidden(_err):
        return jsonify({"error": "forbidden", "message": "Access denied."}), 403

    @application.errorhandler(404)
    def not_found(_err):
        return jsonify({"error": "not_found", "message": "Resource not found."}), 404

    @application.errorhandler(500)
    def internal_error(_err):
        logger.exception("Unhandled server error")
        return jsonify({"error": "internal_server_error"}), 500

    should_schedule = Config.ENABLE_SCHEDULER if start_bg_scheduler is None else start_bg_scheduler
    if should_schedule:
        start_scheduler(application)

    wa_status = Config.whatsapp_config_status()
    if wa_status["enabled"] and not wa_status["configured"]:
        logger.warning(
            "WhatsApp integration NOT CONFIGURED (missing: %s). Outbound messages will be skipped.",
            ", ".join(wa_status["missing_vars"]),
        )
    elif wa_status["configured"] and not wa_status["validate_signature"] and Config.FLASK_ENV == "production":
        logger.warning("TWILIO_VALIDATE_SIGNATURE is disabled in production. Enable it to protect webhooks.")

    return application


_disable_sched = os.getenv("DISABLE_APP_SCHEDULER", "").lower() in ("1", "true", "yes")
app = create_app(start_bg_scheduler=not _disable_sched and Config.ENABLE_SCHEDULER)

if __name__ == "__main__":
    logger.info("GymFlow starting at http://127.0.0.1:5000")
    logger.info("Public booking: /book | Member portal: /member/login | Staff: /admin/login")
    app.run(debug=Config.FLASK_ENV == "development", port=5000, use_reloader=False)
