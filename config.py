import logging
import os
import secrets
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


class Config:
    APP_NAME = "GymFlow"
    FLASK_ENV = os.getenv("FLASK_ENV", "production").strip()
    DB_PATH = os.getenv("DATABASE_PATH", "gymflow.db").strip() or "gymflow.db"
    TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata"
    ENABLE_SCHEDULER = _parse_bool(os.getenv("ENABLE_SCHEDULER"), True)

    _raw_secret = os.getenv("SECRET_KEY", "").strip()
    if not _raw_secret:
        if FLASK_ENV == "production":
            logger.warning("SECRET_KEY is unset; generating ephemeral key. Configure SECRET_KEY in .env!")
        SECRET_KEY = secrets.token_hex(32)
    else:
        SECRET_KEY = _raw_secret

    # Initial seed defaults (only used when database has no gyms/users yet)
    GYM_NAME = os.getenv("GYM_NAME", "GymFlow Fitness Studio").strip()
    GYM_PHONE = os.getenv("GYM_PHONE", "").strip()
    GYM_EMAIL = os.getenv("GYM_EMAIL", "owner@gymflow.local").strip()
    GYM_ADDRESS = os.getenv("GYM_ADDRESS", "Main Street, Your City").strip()
    GYM_CURRENCY = os.getenv("GYM_CURRENCY", "₹").strip() or "₹"
    OWNER_NAME = os.getenv("OWNER_NAME", "Gym Owner").strip()
    OWNER_EMAIL = os.getenv("OWNER_EMAIL", "owner@gymflow.local").strip().lower()
    OWNER_PASSWORD = os.getenv("OWNER_PASSWORD", "").strip()

    # Twilio WhatsApp
    TWILIO_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    TWILIO_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    TWILIO_FROM = os.getenv("TWILIO_WHATSAPP_FROM", "").strip()
    TWILIO_VALIDATE_SIGNATURE = _parse_bool(os.getenv("TWILIO_VALIDATE_SIGNATURE"), False)
    ADMIN_PHONE = os.getenv("ADMIN_PHONE", "").strip()

    # Google Wallet API (official Generic Pass)
    GOOGLE_WALLET_ISSUER_ID = os.getenv("GOOGLE_WALLET_ISSUER_ID", "").strip()
    GOOGLE_WALLET_CLASS_SUFFIX = os.getenv("GOOGLE_WALLET_CLASS_SUFFIX", "gymflow_membership_v1").strip()
    GOOGLE_APPLICATION_CREDENTIALS = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    GOOGLE_WALLET_CREDENTIALS_JSON = os.getenv("GOOGLE_WALLET_CREDENTIALS_JSON", "").strip()
    GOOGLE_WALLET_ALLOWED_ORIGINS = [
        o.strip() for o in os.getenv("GOOGLE_WALLET_ALLOWED_ORIGINS", "").split(",") if o.strip()
    ]

    # Security cookies
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = FLASK_ENV == "production" and _parse_bool(os.getenv("FORCE_HTTPS_COOKIES"), False)
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 12  # 12 hours
