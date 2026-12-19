import logging
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import Config

logger = logging.getLogger(__name__)
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


def normalize_phone(phone: str | None) -> str:
    """Strip any 'whatsapp:' prefix and trim whitespace."""
    if not phone:
        return ""
    cleaned = phone.strip()
    while cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned[len("whatsapp:"):].strip()
    return cleaned


def get_db(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or Config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate_phone_prefixes(conn: sqlite3.Connection) -> None:
    """Safely strip accidental 'whatsapp:' prefixes stored in DB records."""
    cur = conn.cursor()

    # appointments
    rows = cur.execute("SELECT id, patient_phone FROM appointments WHERE LOWER(patient_phone) LIKE 'whatsapp:%'").fetchall()
    for row in rows:
        cur.execute("UPDATE appointments SET patient_phone=? WHERE id=?", (normalize_phone(row["patient_phone"]), row["id"]))

    # logs
    rows = cur.execute("SELECT id, phone FROM logs WHERE phone IS NOT NULL AND LOWER(phone) LIKE 'whatsapp:%'").fetchall()
    for row in rows:
        cur.execute("UPDATE logs SET phone=? WHERE id=?", (normalize_phone(row["phone"]), row["id"]))

    # patients (handle potential unique collision cleanly)
    rows = cur.execute("SELECT id, phone FROM patients WHERE LOWER(phone) LIKE 'whatsapp:%'").fetchall()
    for row in rows:
        clean = normalize_phone(row["phone"])
        existing = cur.execute("SELECT id FROM patients WHERE phone=?", (clean,)).fetchone()
        if existing:
            cur.execute("DELETE FROM patients WHERE id=?", (row["id"],))
        else:
            cur.execute("UPDATE patients SET phone=? WHERE id=?", (clean, row["id"]))

    # sessions (primary key phone)
    rows = cur.execute("SELECT phone, step, temp_data, updated_at FROM sessions WHERE LOWER(phone) LIKE 'whatsapp:%'").fetchall()
    for row in rows:
        clean = normalize_phone(row["phone"])
        existing = cur.execute("SELECT phone FROM sessions WHERE phone=?", (clean,)).fetchone()
        if not existing:
            cur.execute(
                "INSERT INTO sessions (phone, step, temp_data, updated_at) VALUES (?,?,?,?)",
                (clean, row["step"], row["temp_data"], row["updated_at"]),
            )
        cur.execute("DELETE FROM sessions WHERE phone=?", (row["phone"],))

    conn.commit()


def init_db(db_path: str | None = None) -> None:
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        sql = f.read()
    conn = get_db(db_path)
    conn.executescript(sql)
    conn.commit()

    # Migrate any legacy prefixed phone numbers
    _migrate_phone_prefixes(conn)

    # Seed doctors (only if table is empty)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM doctors")
    if cur.fetchone()[0] == 0:
        doctors = [
            ("Dr. Ramesh Kumar",  "General OPD",  "Mon,Tue,Wed,Thu,Fri", 15, "09:00", "13:00"),
            ("Dr. Priya Sharma",  "General OPD",  "Mon,Wed,Fri",         15, "10:00", "14:00"),
            ("Dr. Anil Verma",    "Orthopedics",  "Tue,Thu,Sat",         20, "09:00", "12:00"),
            ("Dr. Sunita Rao",    "Gynecology",   "Mon,Tue,Wed,Thu",     20, "10:00", "13:00"),
            ("Dr. Kiran Mehta",   "Cardiology",   "Mon,Wed,Fri",         30, "09:00", "12:00"),
            ("Dr. Deepak Singh",  "Pediatrics",   "Mon,Tue,Wed,Thu,Fri", 15, "09:00", "13:00"),
        ]
        cur.executemany(
            "INSERT INTO doctors (name, department, available_days, slot_duration_mins, start_time, end_time) VALUES (?,?,?,?,?,?)",
            doctors,
        )
        conn.commit()
        logger.info("Seeded default doctors")

    conn.close()
    logger.info("Database ready: %s", db_path or Config.DB_PATH)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
