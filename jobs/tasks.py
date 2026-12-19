import json
import logging
from db.connection import get_db, get_default_gym_id, gym_now
from services.reminder_service import run_expiry_reminders, run_inactivity_reminders
from services.whatsapp_service import retry_failed_messages

logger = logging.getLogger(__name__)


def _execute_logged_job(job_name: str, fn, gym_id: int | None = None) -> dict:
    gid = gym_id or get_default_gym_id()
    conn = get_db()
    started = gym_now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "INSERT INTO job_runs (gym_id, job_name, status, started_at) VALUES (?, ?, 'running', ?)",
        (gid, job_name, started),
    )
    run_id = cur.lastrowid
    conn.commit()
    conn.close()

    try:
        result = fn(gid)
        processed = int(result.get("sent", 0)) + int(result.get("skipped", 0))
        failed = int(result.get("failed", 0))
        conn = get_db()
        conn.execute(
            """UPDATE job_runs SET status='success', items_processed=?, items_failed=?,
               details=?, finished_at=? WHERE id=?""",
            (processed, failed, json.dumps(result), gym_now().strftime("%Y-%m-%d %H:%M:%S"), run_id),
        )
        conn.commit()
        conn.close()
        logger.info("Job %s completed: %s", job_name, result)
        return {"status": "success", **result}
    except Exception as exc:
        logger.exception("Job %s failed", job_name)
        conn = get_db()
        conn.execute(
            "UPDATE job_runs SET status='failed', details=?, finished_at=? WHERE id=?",
            (str(exc), gym_now().strftime("%Y-%m-%d %H:%M:%S"), run_id),
        )
        conn.commit()
        conn.close()
        return {"status": "failed", "error": str(exc)}


def job_expiry_reminders(gym_id: int | None = None) -> dict:
    return _execute_logged_job("expiry_reminders", run_expiry_reminders, gym_id)


def job_inactivity_reminders(gym_id: int | None = None) -> dict:
    return _execute_logged_job("inactivity_reminders", run_inactivity_reminders, gym_id)


def job_retry_whatsapp(gym_id: int | None = None) -> dict:
    def _runner(gid):
        sent, failed = retry_failed_messages(gid)
        return {"sent": sent, "skipped": 0, "failed": failed}
    return _execute_logged_job("whatsapp_retries", _runner, gym_id)


def list_job_runs(gym_id: int, limit: int = 40) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM job_runs WHERE gym_id=? ORDER BY id DESC LIMIT ?", (gym_id, limit)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
