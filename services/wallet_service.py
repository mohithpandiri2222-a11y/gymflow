"""
Google Wallet Generic Pass integration + secure QR fallback.

Uses official Google Wallet endpoints & RS256 Save-to-Google-Wallet JWT claims:
  - Issuer endpoint: https://pay.google.com/gp/v/save/{signed_jwt}
  - REST API base:   https://walletobjects.googleapis.com/walletobjects/v1
  - Claims: iss, aud="google", typ="savetowallet", iat, origins, payload.{genericClasses, genericObjects}

When Google Wallet service-account credentials (or cryptography library) are NOT
configured, this service transparently operates in `local_fallback` mode and
renders a real SVG QR code via `segno` containing ONLY a non-guessable secret token.
"""

import io
import json
import logging
import os
import secrets
import time
import jwt
import segno
from config import Config
from db.connection import get_db
from services.membership_service import get_current_membership
from services.settings_service import get_gym, get_settings

logger = logging.getLogger(__name__)
WALLET_SAVE_BASE = "https://pay.google.com/gp/v/save/"


def _load_service_account_info() -> dict | None:
    if Config.GOOGLE_WALLET_CREDENTIALS_JSON:
        try:
            return json.loads(Config.GOOGLE_WALLET_CREDENTIALS_JSON)
        except json.JSONDecodeError as exc:
            logger.error("Invalid GOOGLE_WALLET_CREDENTIALS_JSON: %s", exc)
            return None
    if Config.GOOGLE_APPLICATION_CREDENTIALS and os.path.exists(Config.GOOGLE_APPLICATION_CREDENTIALS):
        try:
            with open(Config.GOOGLE_APPLICATION_CREDENTIALS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.error("Failed to read GOOGLE_APPLICATION_CREDENTIALS: %s", exc)
            return None
    return None


def is_google_wallet_configured(gym_id: int | None = None) -> tuple[bool, str]:
    issuer_id = Config.GOOGLE_WALLET_ISSUER_ID
    if gym_id is not None:
        settings = get_settings(gym_id)
        if settings.get("wallet_issuer_id"):
            issuer_id = settings["wallet_issuer_id"]
    if not issuer_id or issuer_id == "your_issuer_id_here":
        return False, "GOOGLE_WALLET_ISSUER_ID is not configured."
    sa = _load_service_account_info()
    if not sa or not sa.get("client_email") or not sa.get("private_key"):
        return False, "Google Cloud service-account JSON credentials are not configured."
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False, "Optional dependency 'cryptography' is not installed (needed for RS256 signing)."
    return True, "Google Wallet API ready."


def ensure_wallet_pass(gym_id: int, member_id: int, conn=None) -> dict:
    """Guarantee a unique, non-guessable QR token exists for this member."""
    owns = conn is None
    if owns:
        conn = get_db()
    row = conn.execute("SELECT * FROM wallet_passes WHERE gym_id=? AND member_id=?", (gym_id, member_id)).fetchone()
    if row:
        res = dict(row)
        if owns:
            conn.close()
        return res

    qr_token = f"gf_{secrets.token_urlsafe(24)}"
    conn.execute(
        """INSERT INTO wallet_passes (gym_id, member_id, qr_token, qr_token_active, mode)
           VALUES (?, ?, ?, 1, 'local_fallback')""",
        (gym_id, member_id, qr_token),
    )
    if owns:
        conn.commit()
    row = conn.execute("SELECT * FROM wallet_passes WHERE gym_id=? AND member_id=?", (gym_id, member_id)).fetchone()
    res = dict(row)
    if owns:
        conn.close()
    return res


def rotate_qr_token(gym_id: int, member_id: int) -> dict:
    """Revoke old QR token and issue a fresh non-guessable token."""
    new_token = f"gf_{secrets.token_urlsafe(24)}"
    conn = get_db()
    conn.execute(
        """UPDATE wallet_passes
           SET qr_token=?, qr_token_active=1, last_synced_at=CURRENT_TIMESTAMP
           WHERE gym_id=? AND member_id=?""",
        (new_token, gym_id, member_id),
    )
    conn.commit()
    conn.close()
    return sync_member_pass(gym_id, member_id)


def build_generic_pass_payload(gym_id: int, member: dict, pass_row: dict, membership: dict | None) -> tuple[str, str, dict]:
    """Build official Google Wallet GenericClass + GenericObject payload (zero sensitive payment data)."""
    gym = get_gym(gym_id)
    settings = get_settings(gym_id)
    issuer_id = settings.get("wallet_issuer_id") or Config.GOOGLE_WALLET_ISSUER_ID
    class_suffix = settings.get("wallet_class_suffix") or Config.GOOGLE_WALLET_CLASS_SUFFIX or "gymflow_membership_v1"
    class_id = f"{issuer_id}.{class_suffix}"
    object_id = f"{issuer_id}.{member['member_code'].replace('-', '_')}_{pass_row['id']}"

    plan_name = membership["plan_name"] if membership else "No Active Plan"
    expiry_text = membership["expiry_date"] if membership else "N/A"
    status_label = membership["status_label"] if membership else "PENDING PAYMENT"

    generic_class = {
        "id": class_id,
        "classTemplateInfo": {
            "cardTemplateOverride": {
                "cardRowTemplateInfos": [
                    {
                        "twoItems": {
                            "startItem": {"firstValue": {"fields": [{"fieldPath": "object.textModulesData['plan']"}]}},
                            "endItem": {"firstValue": {"fields": [{"fieldPath": "object.textModulesData['expiry']"}]}},
                        }
                    }
                ]
            }
        },
    }
    generic_object = {
        "id": object_id,
        "classId": class_id,
        "state": "ACTIVE" if membership and membership.get("is_allowed") else "EXPIRED",
        "cardTitle": {"defaultValue": {"language": "en", "value": gym.get("name", "GymFlow")}},
        "header": {"defaultValue": {"language": "en", "value": member["full_name"]}},
        "subheader": {"defaultValue": {"language": "en", "value": f"ID: {member['member_code']} • {status_label}"}},
        "hexBackgroundColor": "#0F172A",
        "barcode": {
            "type": "QR_CODE",
            "value": pass_row["qr_token"],
            "alternateText": member["member_code"],
        },
        "textModulesData": [
            {"id": "plan", "header": "PLAN", "body": plan_name},
            {"id": "expiry", "header": "VALID UNTIL", "body": expiry_text},
        ],
    }
    return class_id, object_id, {"genericClasses": [generic_class], "genericObjects": [generic_object]}


def sync_member_pass(gym_id: int, member_id: int) -> dict:
    """
    Generate a signed Google Wallet Save URL if credentials & cryptography are available.
    Otherwise persist local_fallback mode honestly without faking a Google Wallet pass.
    """
    pass_row = ensure_wallet_pass(gym_id, member_id)
    conn = get_db()
    member_row = conn.execute("SELECT * FROM members WHERE gym_id=? AND id=?", (gym_id, member_id)).fetchone()
    conn.close()
    if not member_row:
        return {"success": False, "message": "Member not found."}
    member = dict(member_row)
    membership = get_current_membership(gym_id, member_id)

    configured, reason = is_google_wallet_configured(gym_id)
    if not configured:
        conn = get_db()
        conn.execute(
            """UPDATE wallet_passes SET mode='local_fallback', save_url='', last_synced_at=CURRENT_TIMESTAMP
               WHERE gym_id=? AND member_id=?""",
            (gym_id, member_id),
        )
        conn.commit()
        conn.close()
        return {
            "success": True,
            "mode": "local_fallback",
            "qr_token": pass_row["qr_token"],
            "save_url": "",
            "message": f"Using secure local QR pass fallback ({reason})",
        }

    sa = _load_service_account_info()
    class_id, object_id, payload = build_generic_pass_payload(gym_id, member, pass_row, membership)
    claims = {
        "iss": sa["client_email"],
        "aud": "google",
        "typ": "savetowallet",
        "iat": int(time.time()),
        "origins": Config.GOOGLE_WALLET_ALLOWED_ORIGINS or [],
        "payload": payload,
    }
    try:
        signed_jwt = jwt.encode(claims, sa["private_key"], algorithm="RS256")
        save_url = f"{WALLET_SAVE_BASE}{signed_jwt}"
        conn = get_db()
        conn.execute(
            """UPDATE wallet_passes
               SET google_class_id=?, google_object_id=?, save_url=?, mode='google_wallet', last_synced_at=CURRENT_TIMESTAMP
               WHERE gym_id=? AND member_id=?""",
            (class_id, object_id, save_url, gym_id, member_id),
        )
        conn.commit()
        conn.close()
        return {
            "success": True,
            "mode": "google_wallet",
            "qr_token": pass_row["qr_token"],
            "google_class_id": class_id,
            "google_object_id": object_id,
            "save_url": save_url,
            "message": "Google Wallet pass link generated.",
        }
    except Exception as exc:
        logger.error("Google Wallet JWT signing failed: %s", exc)
        return {
            "success": False,
            "mode": "local_fallback",
            "qr_token": pass_row["qr_token"],
            "save_url": "",
            "message": f"Google Wallet signing failed; fallback QR remains active: {exc}",
        }


def render_qr_svg(token: str) -> bytes:
    """Render a crisp, scannable SVG QR code containing ONLY the opaque token string."""
    qr = segno.make(token, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#0F172A", light="#FFFFFF", xmldecl=False)
    return buf.getvalue()
