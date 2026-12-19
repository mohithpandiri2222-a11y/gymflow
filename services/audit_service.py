import json
import logging
from db.connection import get_db

logger = logging.getLogger(__name__)


def log_audit(
    gym_id: int,
    action: str,
    entity_type: str,
    entity_id: str | int = "",
    details: dict | None = None,
    actor_user_id: int | None = None,
    actor_label: str = "system",
    ip_address: str = "",
    conn=None,
) -> None:
    """Write an immutable audit log entry (reuses caller transaction if conn provided)."""
    owns = conn is None
    if owns:
        conn = get_db()
    try:
        conn.execute(
            """INSERT INTO audit_logs
               (gym_id, actor_user_id, actor_label, action, entity_type, entity_id, details_json, ip_address)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gym_id,
                actor_user_id,
                actor_label,
                action,
                entity_type,
                str(entity_id) if entity_id is not None else "",
                json.dumps(details or {}, default=str),
                ip_address or "",
            ),
        )
        if owns:
            conn.commit()
    except Exception as exc:
        logger.error("Failed to write audit log (%s): %s", action, exc)
    finally:
        if owns:
            conn.close()


def get_audit_logs(gym_id: int, limit: int = 100) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM audit_logs WHERE gym_id=? ORDER BY created_at DESC, id DESC LIMIT ?""",
        (gym_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
