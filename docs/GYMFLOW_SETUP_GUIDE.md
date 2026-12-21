# GymFlow — Setup & Deployment Guide

## 1. Prerequisites
- Python 3.11+ (verified on Python `3.14.5`)
- Git
- Optional: Twilio WhatsApp account/sandbox
- Optional: Google Cloud project + Google Wallet Issuer Account

## 2. Installation
```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

## 3. Environment Configuration
Copy `.env.example` to `.env` and fill in:
- `SECRET_KEY`: Random 32+ byte secret (`python -c "import secrets; print(secrets.token_hex(32))"`)
- `DATABASE_PATH`: `gymflow.db`
- `TIMEZONE`: e.g. `Asia/Kolkata`
- `OWNER_EMAIL`: Initial owner login email
- `OWNER_PASSWORD`: Strong initial owner password (if omitted on first run, a one-time random password is logged once at startup)
- `FLASK_ENV`: `development` or `production`
- `FORCE_HTTPS_COOKIES`: `true` when behind HTTPS in production

Never commit `.env` or service-account JSON files.

## 4. Database Initialization
Running `python app.py` (or `python db/connection.py`) automatically creates `gymflow.db` with `PRAGMA foreign_keys = ON` and seeds the initial gym, settings, owner account, 4 plans, 4 booking categories, 3 trainers, and 4 group classes idempotently.

## 5. Running Locally
```bash
python app.py
```
On Windows, use Flask's server (or `waitress` for production-like local serving). On Linux/Render/Railway, run:
```bash
gunicorn app:app --workers 1 --bind 0.0.0.0:$PORT
```
> Keep `--workers 1` when using in-process `APScheduler`, or disable `ENABLE_SCHEDULER=false` on web workers and trigger jobs via a dedicated cron process.

## 6. Scheduled Jobs
Four background jobs are registered in `jobs/scheduler.py`:
- `expiry_reminders` — daily at `09:00`
- `inactivity_reminders` — daily at `10:00`
- `whatsapp_retries` — every `20` minutes
- `keep_alive` — every `14` minutes (only when `RENDER_EXTERNAL_URL` is set)

Owners can also trigger jobs manually and inspect execution history in **Admin → Settings & Logs**.

## 7. Automated Tests
```bash
python -m unittest tests/test_gymflow.py -v
```

## 8. Database Backup & Security Checklist
- Regularly back up `gymflow.db` (outside git, encrypted if stored remotely).
- Rotate any credentials previously exposed before going live.
- Enable `TWILIO_VALIDATE_SIGNATURE=true`, set `TWILIO_WEBHOOK_URL=https://your-domain.com/whatsapp-webhook`, and enable `FORCE_HTTPS_COOKIES=true` in production.
- See [GYMFLOW_WHATSAPP_SETUP.md](GYMFLOW_WHATSAPP_SETUP.md) for Twilio Sandbox, `/whatsapp-status` callback, and approved template configuration.
- For multi-worker or multi-gym SaaS scale, migrate SQLite to PostgreSQL.
