import logging
import os
import re
import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import Config

logger = logging.getLogger(__name__)
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")

_ACTIVE_DB_PATH: str | None = None


def set_db_path(db_path: str | None) -> None:
    global _ACTIVE_DB_PATH
    _ACTIVE_DB_PATH = db_path


def get_db_path() -> str:
    return _ACTIVE_DB_PATH or Config.DB_PATH


def normalize_phone(phone: str | None) -> str:
    """Normalize phone number: strip 'whatsapp:' prefixes, spaces, dashes, parens."""
    if not phone:
        return ""
    cleaned = phone.strip()
    while cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned[len("whatsapp:"):].strip()
    keep_plus = cleaned.startswith("+")
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return ""
    if keep_plus:
        return f"+{digits}"
    if len(digits) == 10:
        return f"+91{digits}"
    return f"+{digits}"


def gym_now(tz_name: str | None = None) -> datetime:
    return datetime.now(ZoneInfo(tz_name or Config.TIMEZONE))


def gym_today(tz_name: str | None = None):
    return gym_now(tz_name).date()


def get_db(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or get_db_path(), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def get_default_gym_id(conn: sqlite3.Connection | None = None) -> int:
    owns = conn is None
    if owns:
        conn = get_db()
    row = conn.execute("SELECT id FROM gyms ORDER BY id LIMIT 1").fetchone()
    if owns:
        conn.close()
    if not row:
        raise RuntimeError("No gym found in database. Run init_db() first.")
    return row["id"]


_ALLOWED_CODE_TARGETS = {
    ("members", "member_code"),
    ("payments", "payment_code"),
    ("bookings", "booking_code"),
    ("attendance", "attendance_code"),
}


def next_code(conn: sqlite3.Connection, table: str, column: str, prefix: str, gym_id: int, pad: int = 6) -> str:
    """Generate sequential human-readable code like GF-000001 inside an existing transaction."""
    if (table, column) not in _ALLOWED_CODE_TARGETS:
        raise ValueError(f"Unsupported code target: {table}.{column}")
    row = conn.execute(
        f"SELECT COUNT(*) as c, COALESCE(MAX(id), 0) as m FROM {table} WHERE gym_id=?",
        (gym_id,),
    ).fetchone()
    seq = max(row["c"], row["m"]) + 1
    while True:
        code = f"{prefix}-{seq:0{pad}d}"
        exists = conn.execute(
            f"SELECT 1 FROM {table} WHERE gym_id=? AND {column}=?", (gym_id, code)
        ).fetchone()
        if not exists:
            return code
        seq += 1


def _migrate_whatsapp_schema(conn: sqlite3.Connection) -> None:
    """Safely add WhatsApp tracking, consent, and idempotency columns without losing data."""
    member_cols = {r[1] for r in conn.execute("PRAGMA table_info(members)").fetchall()}
    if "whatsapp_opt_in_at" not in member_cols:
        conn.execute("ALTER TABLE members ADD COLUMN whatsapp_opt_in_at DATETIME")
    if "whatsapp_opt_out_at" not in member_cols:
        conn.execute("ALTER TABLE members ADD COLUMN whatsapp_opt_out_at DATETIME")
    if "whatsapp_marketing_opt_in" not in member_cols:
        conn.execute("ALTER TABLE members ADD COLUMN whatsapp_marketing_opt_in INTEGER NOT NULL DEFAULT 0")

    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='whatsapp_messages'"
    ).fetchone()
    if not row:
        return
    table_sql = row[0] or ""
    wa_cols = {r[1] for r in conn.execute("PRAGMA table_info(whatsapp_messages)").fetchall()}
    needs_rebuild = "'read'" not in table_sql

    if needs_rebuild:
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN")
            conn.execute(
                """CREATE TABLE whatsapp_messages_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    gym_id INTEGER NOT NULL,
                    phone TEXT NOT NULL,
                    member_id INTEGER,
                    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
                    message_type TEXT NOT NULL DEFAULT 'general',
                    body TEXT NOT NULL,
                    provider_sid TEXT DEFAULT '',
                    webhook_message_sid TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'sent', 'delivered', 'read', 'failed', 'skipped')),
                    error_code TEXT DEFAULT '',
                    error_message TEXT DEFAULT '',
                    permanent_failure INTEGER NOT NULL DEFAULT 0,
                    is_promotional INTEGER NOT NULL DEFAULT 0,
                    template_sid TEXT DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at DATETIME,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (gym_id) REFERENCES gyms(id),
                    FOREIGN KEY (member_id) REFERENCES members(id)
                )"""
            )
            conn.execute(
                """INSERT INTO whatsapp_messages_new (
                       id, gym_id, phone, member_id, direction, message_type, body,
                       provider_sid, status, error_message, attempts, next_retry_at,
                       created_at, updated_at
                   )
                   SELECT id, gym_id, phone, member_id, direction, message_type, body,
                          provider_sid, status, error_message, attempts, next_retry_at,
                          created_at, created_at
                   FROM whatsapp_messages"""
            )
            conn.execute("DROP TABLE whatsapp_messages")
            conn.execute("ALTER TABLE whatsapp_messages_new RENAME TO whatsapp_messages")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_status ON whatsapp_messages(status, next_retry_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_provider_sid ON whatsapp_messages(provider_sid)")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_wa_webhook_sid ON whatsapp_messages(webhook_message_sid) WHERE webhook_message_sid != ''"
            )
            conn.commit()
            logger.info("Migrated whatsapp_messages table to support 'read', consent, and webhook idempotency")
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
    else:
        for col, ddl in (
            ("webhook_message_sid", "TEXT DEFAULT ''"),
            ("error_code", "TEXT DEFAULT ''"),
            ("permanent_failure", "INTEGER NOT NULL DEFAULT 0"),
            ("is_promotional", "INTEGER NOT NULL DEFAULT 0"),
            ("template_sid", "TEXT DEFAULT ''"),
            ("button_payload", "TEXT DEFAULT ''"),
            ("updated_at", "DATETIME"),
        ):
            if col not in wa_cols:
                conn.execute(f"ALTER TABLE whatsapp_messages ADD COLUMN {col} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_provider_sid ON whatsapp_messages(provider_sid)")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_wa_webhook_sid ON whatsapp_messages(webhook_message_sid) WHERE webhook_message_sid != ''"
        )
        conn.commit()

    # Ensure expiring bot state table exists on migrated DBs
    conn.execute(
        """CREATE TABLE IF NOT EXISTS whatsapp_bot_states (
            phone TEXT PRIMARY KEY,
            gym_id INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'idle',
            context_json TEXT NOT NULL DEFAULT '{}',
            expires_at DATETIME NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (gym_id) REFERENCES gyms(id)
        )"""
    )
    conn.commit()


def _migrate_membership_payment_columns(conn: sqlite3.Connection) -> None:
    """Safely add plan_price_snapshot and amount_paid to memberships and backfill accurately."""
    ms_cols = {r[1] for r in conn.execute("PRAGMA table_info(memberships)").fetchall()}
    added = False
    if "plan_price_snapshot" not in ms_cols:
        conn.execute("ALTER TABLE memberships ADD COLUMN plan_price_snapshot REAL NOT NULL DEFAULT 0")
        added = True
    if "amount_paid" not in ms_cols:
        conn.execute("ALTER TABLE memberships ADD COLUMN amount_paid REAL NOT NULL DEFAULT 0")
        added = True
    if added:
        # Backfill authoritative plan price snapshot & exact confirmed payments sum
        conn.execute(
            """UPDATE memberships
               SET plan_price_snapshot = COALESCE(
                   (SELECT mp.price_amount FROM membership_plans mp WHERE mp.id = memberships.plan_id),
                   0
               )
               WHERE plan_price_snapshot = 0"""
        )
        conn.execute(
            """UPDATE memberships
               SET amount_paid = COALESCE(
                   (SELECT ROUND(SUM(p.amount), 2) FROM payments p
                    WHERE p.membership_id = memberships.id AND p.payment_status = 'confirmed'),
                   0
               )"""
        )
        conn.commit()
        logger.info("Migrated memberships table with plan_price_snapshot and amount_paid")


def init_db(db_path: str | None = None, seed: bool = True) -> None:
    target = db_path or get_db_path()
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        sql = f.read()
    conn = get_db(target)
    conn.executescript(sql)
    _migrate_whatsapp_schema(conn)
    _migrate_membership_payment_columns(conn)
    conn.commit()
    conn.close()

    if seed:
        from db.seed import seed_defaults
        seed_defaults(target)
    logger.info("GymFlow database ready: %s", target)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
