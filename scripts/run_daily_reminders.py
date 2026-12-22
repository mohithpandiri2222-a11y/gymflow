"""
Daily reminder runner for PythonAnywhere Free Scheduled Tasks (or system cron).

Usage on PythonAnywhere (Tasks tab -> Daily scheduled task):
    /home/<username>/.virtualenvs/gymflow/bin/python /home/<username>/gymflow/scripts/run_daily_reminders.py
"""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.connection import init_db
from jobs.tasks import job_expiry_reminders, job_inactivity_reminders, job_retry_whatsapp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


def main() -> None:
    init_db(seed=False)
    job_expiry_reminders()
    job_inactivity_reminders()
    job_retry_whatsapp()


if __name__ == "__main__":
    main()
