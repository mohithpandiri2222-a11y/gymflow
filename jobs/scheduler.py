import atexit
import logging
import os
import requests
from apscheduler.schedulers.background import BackgroundScheduler
from jobs.tasks import job_expiry_reminders, job_inactivity_reminders, job_retry_whatsapp

logger = logging.getLogger(__name__)


def keep_alive():
    url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if url:
        try:
            requests.get(url, timeout=10)
            logger.info("Keep-alive ping sent")
        except Exception as exc:
            logger.warning("Keep-alive ping failed: %s", exc)


def start_scheduler(app) -> BackgroundScheduler:
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        func=job_expiry_reminders,
        trigger="cron",
        hour=9,
        minute=0,
        id="gymflow_expiry_reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        func=job_inactivity_reminders,
        trigger="cron",
        hour=10,
        minute=0,
        id="gymflow_inactivity_reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        func=job_retry_whatsapp,
        trigger="interval",
        minutes=20,
        id="gymflow_whatsapp_retries",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        func=keep_alive,
        trigger="interval",
        minutes=14,
        id="gymflow_keep_alive",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.start()
    app.extensions["scheduler"] = scheduler
    atexit.register(lambda: scheduler.shutdown(wait=False) if scheduler.running else None)
    logger.info("GymFlow scheduler started (4 jobs registered)")
    return scheduler
