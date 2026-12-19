import logging
import os
import secrets
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()

logger = logging.getLogger(__name__)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


class Config:
    TWILIO_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    TWILIO_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    TWILIO_FROM = os.getenv("TWILIO_WHATSAPP_FROM", "").strip()
    TWILIO_VALIDATE_SIGNATURE = _parse_bool(os.getenv("TWILIO_VALIDATE_SIGNATURE"), False)
    ADMIN_PHONE = os.getenv("ADMIN_PHONE", "").strip()

    DB_PATH = os.getenv("DATABASE_PATH", "hospital.db")
    FLASK_ENV = os.getenv("FLASK_ENV", "production")
    TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")
    ENABLE_SCHEDULER = _parse_bool(os.getenv("ENABLE_SCHEDULER"), True)

    _raw_secret_key = os.getenv("SECRET_KEY", "").strip()
    if not _raw_secret_key:
        if FLASK_ENV == "production":
            logger.warning("SECRET_KEY is not set; generating ephemeral key. Set SECRET_KEY in .env!")
        SECRET_KEY = secrets.token_hex(32)
    else:
        SECRET_KEY = _raw_secret_key

    _raw_admin_pwd = os.getenv("ADMIN_PASSWORD", "")
    _raw_admin_hash = os.getenv("ADMIN_PASSWORD_HASH", "").strip()
    if _raw_admin_hash:
        ADMIN_PASSWORD_HASH = _raw_admin_hash
    elif _raw_admin_pwd:
        if _raw_admin_pwd == "hospital@123" and FLASK_ENV == "production":
            logger.warning("Weak default ADMIN_PASSWORD detected. Change ADMIN_PASSWORD in .env!")
        ADMIN_PASSWORD_HASH = generate_password_hash(_raw_admin_pwd)
    else:
        ADMIN_PASSWORD_HASH = ""
        logger.warning("Neither ADMIN_PASSWORD_HASH nor ADMIN_PASSWORD is set; admin login disabled.")

    ENABLE_SECRET_LOGIN = _parse_bool(os.getenv("ENABLE_SECRET_LOGIN"), False)
    ADMIN_SECRET_URL = os.getenv("ADMIN_SECRET_URL", "").strip()

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = FLASK_ENV == "production" and _parse_bool(os.getenv("FORCE_HTTPS_COOKIES"), False)
