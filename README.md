# GymFlow — Gym Management Software

**Manage your gym. Track your members. Simplify bookings. Grow your business.**

GymFlow is a deterministic, commercial gym management platform built with Python, Flask, SQLite, APScheduler, Twilio WhatsApp, and official Google Wallet Generic Pass support.

> **No AI / No Chatbot / No Online Payment Gateway:** All workflows use deterministic backend logic, database records, and scheduled jobs. Customers pay at reception (Cash / UPI / Other), and authorized staff confirm payments.

## Core Features
- **Role-Based Access Control:** Owner, Receptionist, and optional Member account portal.
- **Member Management:** Unique IDs (`GF-000001`), duplicate phone prevention, full profile history, search & status/inactivity filters.
- **Configurable Membership Plans & Status:** Calendar-day expiry rules (`0 days = EXPIRED`), early renewal carries forward remaining days, payment-gated activation.
- **Offline Reception Payments:** Cash / UPI / Other recording, transactional activation/renewal, idempotency protection, CSV export.
- **Multi-Category Booking System:** Gym Sessions, Personal Training (with trainer availability), Group Fitness Classes (with capacity), and Trial Sessions — all toggleable. No mandatory account required for booking.
- **Google Wallet & Backup QR Attendance:** Official Google Wallet `GenericClass`/`GenericObject` RS256 Save link when credentials are configured, plus `segno`-generated SVG QR fallback. Reception scanner validates tokens server-side, blocks expired members by default (audited override option), and prevents duplicate scans via cooldown window.
- **Retention & Reminders:** Attendance-based inactivity tracking (`3+`, `7+`, `14+` days, with never-visited tracked separately), configurable expiry reminders (`7,3,1,0` days), deduplication ledger, automatic stop on visit/renewal, and retry queue.
- **Deterministic WhatsApp Bot:** `STATUS`, `BOOKINGS`, `CANCEL <BK-XXXXXX>`, `STOP` / `OPTIN`.
- **Owner Dashboard & Analytics:** 16 real DB-backed KPI cards, Chart.js analytics with date-range presets/custom ranges, confirmed revenue only, immutable audit logs, and scheduled job history.

## Quick Start
```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with SECRET_KEY, OWNER_EMAIL, OWNER_PASSWORD (and optional Twilio / Google Wallet creds)
python app.py
```

### Key URLs
- Public Home: `/`
- Customer Booking: `/book`
- Member Portal & QR Pass: `/member/login`
- Staff Login (Owner / Receptionist): `/admin/login`
- Health Check: `/health`

## Run Tests
```bash
python -m unittest tests/test_gymflow.py -v
```

## Documentation Index
- [V2_TO_V3_UPGRADE_REPORT.md](V2_TO_V3_UPGRADE_REPORT.md)
- [V2_TO_V3_TEST_REPORT.md](V2_TO_V3_TEST_REPORT.md)
- [GYMFLOW_PRODUCT_REQUIREMENTS.md](GYMFLOW_PRODUCT_REQUIREMENTS.md)
- [GYMFLOW_ARCHITECTURE.md](GYMFLOW_ARCHITECTURE.md)
- [GYMFLOW_DATABASE_SCHEMA.md](GYMFLOW_DATABASE_SCHEMA.md)
- [GYMFLOW_SETUP_GUIDE.md](GYMFLOW_SETUP_GUIDE.md)
- [GYMFLOW_WHATSAPP_SETUP.md](GYMFLOW_WHATSAPP_SETUP.md)
- [GYMFLOW_GOOGLE_WALLET_SETUP.md](GYMFLOW_GOOGLE_WALLET_SETUP.md)
- [GYMFLOW_TEST_REPORT.md](GYMFLOW_TEST_REPORT.md)

## Recoverable Git Checkpoints
- `clinicflow-ai-v2` branch (`7c8ada5`): Original ClinicFlow AI V2.0
- `clinicflow-v3-upgraded` tag (`eb2201e`): Upgraded & tested ClinicFlow V3.0 checkpoint
- `gymflow` branch: Active GymFlow application
