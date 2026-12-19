import json
from db.connection import get_db, normalize_phone


def get_session(phone: str) -> dict:
    """Get current session for a patient phone number."""
    clean_phone = normalize_phone(phone)
    db = get_db()
    row = db.execute("SELECT * FROM sessions WHERE phone=?", (clean_phone,)).fetchone()
    db.close()
    if row:
        return {"step": row["step"], "temp_data": json.loads(row["temp_data"])}
    return {"step": "start", "temp_data": {}}


def set_session(phone: str, step: str, temp_data: dict | None = None):
    """Create or update session for a patient."""
    clean_phone = normalize_phone(phone)
    payload = temp_data if temp_data is not None else {}
    db = get_db()
    db.execute(
        """INSERT INTO sessions (phone, step, temp_data, updated_at)
           VALUES (?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(phone) DO UPDATE SET
             step=excluded.step,
             temp_data=excluded.temp_data,
             updated_at=CURRENT_TIMESTAMP""",
        (clean_phone, step, json.dumps(payload)),
    )
    db.commit()
    db.close()


def clear_session(phone: str):
    """Reset session back to start."""
    set_session(phone, "start", {})
