import atexit
import logging
import os
import requests
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, jsonify

from admin_dashboard.routes import admin_bp, get_csrf_token
from config import Config
from db.connection import init_db
from jobs.appointment_reminder import send_appointment_reminders
from routes.webhook_routes import webhook_bp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def keep_alive():
    url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if url:
        try:
            requests.get(url, timeout=10)
            logger.info("Keep-alive ping sent")
        except Exception as exc:
            logger.warning("Keep-alive ping failed: %s", exc)


def create_app(start_scheduler: bool | None = None, db_path: str | None = None) -> Flask:
    application = Flask(__name__)
    application.config.from_object(Config)
    application.secret_key = Config.SECRET_KEY

    if db_path:
        application.config["DB_PATH"] = db_path
        Config.DB_PATH = db_path

    # Initialize DB (runs on both gunicorn and direct python)
    init_db(db_path)

    # Expose CSRF helper to all Jinja templates
    application.jinja_env.globals["csrf_token"] = get_csrf_token

    # Register Blueprints
    application.register_blueprint(webhook_bp)
    application.register_blueprint(admin_bp, url_prefix="/admin")

    # Health check
    @application.route("/")
    def health():
        return jsonify({"status": "ok", "service": "ClinicFlow V3.0"})

    # Error handlers
    @application.errorhandler(400)
    def bad_request(err):
        return jsonify({"error": "bad_request", "message": str(getattr(err, "description", "Bad request"))}), 400

    @application.errorhandler(404)
    def not_found(_err):
        return jsonify({"error": "not_found"}), 404

    @application.errorhandler(500)
    def internal_error(_err):
        logger.exception("Internal server error")
        return jsonify({"error": "internal_server_error"}), 500

    # Guarded scheduler startup
    should_start = Config.ENABLE_SCHEDULER if start_scheduler is None else start_scheduler
    if should_start:
        scheduler = BackgroundScheduler()
        scheduler.add_job(
            func=send_appointment_reminders,
            trigger="cron",
            hour=9,
            minute=0,
            id="daily_reminders",
            replace_existing=True,
        )
        scheduler.add_job(
            func=keep_alive,
            trigger="interval",
            minutes=14,
            id="keep_alive",
            replace_existing=True,
        )
        scheduler.start()
        application.extensions["scheduler"] = scheduler
        atexit.register(lambda: scheduler.shutdown(wait=False) if scheduler.running else None)

    return application


app = create_app(start_scheduler=os.getenv("DISABLE_APP_SCHEDULER", "").lower() != "true" and Config.ENABLE_SCHEDULER)

if __name__ == "__main__":
    logger.info("ClinicFlow V3.0 starting on port 5000")
    logger.info("Webhook: POST /whatsapp-webhook")
    app.run(debug=Config.FLASK_ENV == "development", port=5000, use_reloader=False)
