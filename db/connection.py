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


def init_db(db_path: str | None = None, seed: bool = True) -> None:
    target = db_path or get_db_path()
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        sql = f.read()
    conn = get_db(target)
    conn.executescript(sql)
    conn.commit()
    conn.close()

    if seed:
        from db.seed import seed_defaults
        seed_defaults(target)
    logger.info("GymFlow database ready: %s", target)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
