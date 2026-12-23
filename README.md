# GymFlow — Gym Management Software

**Manage your gym. Track your members. Simplify bookings. Grow your business.**

GymFlow is a deterministic, commercial gym management platform built with Python, Flask, SQLite, APScheduler, Twilio WhatsApp, and official Google Wallet Generic Pass support.

> **No AI / No Chatbot / No Online Payment Gateway:** All operations run on deterministic backend logic, database records, and scheduled jobs. Members pay offline at reception (Cash, UPI, Other), and authorized staff confirm payments.

---

## Main Features

- **Role-Based Access Control:** Separate sessions for **Owner**, **Receptionist**, and optional **Member** portal accounts, with password hashing, login rate limiting, CSRF protection, and HTTP security headers.
- **Member Management:** Sequential IDs (`GF-000001`), duplicate phone prevention, full member profile history, search by name/phone/ID, and status/inactivity filters.
- **Configurable Membership Plans & Expiry:** Owner-managed plans and prices. Calendar-day status semantics: `>7 days` = ACTIVE, `1–7 days` = EXPIRING SOON, **`0` or negative days = EXPIRED**. Early renewals carry forward remaining days. Paid memberships never activate until payment is confirmed.
- **Offline Reception Payments & Partial-Payment Validation:** Cash / UPI / Other recording with authoritative DB plan pricing (never trusts browser values). **No membership becomes ACTIVE until total confirmed payments reach 100% of plan price.** Partial payments accumulate on a single `pending_payment` row without resetting duration, idempotency blocks duplicate submissions, QR attendance rejects pending-payment memberships, revenue counts confirmed collections only, and CSV export is included.
- **Multi-Category Bookings:** Gym Sessions, Personal Training (with trainer schedules & conflict checks), Group Fitness Classes (with capacity limits), and Trial Sessions — all toggleable. Phone-number booking requires no mandatory account. Configurable cancellation cutoff.
- **Google Wallet & Backup QR Attendance:**
  - **Local QR Pass (working out of the box):** Opaque, non-PII `gf_...` tokens rendered as crisp SVG QR codes via `segno`. Accessible in the member portal and staff member profile.
  - **Production Google Wallet Pass (requires credentials):** Official `GenericClass` / `GenericObject` RS256 Save-to-Google-Wallet JWT link (`https://pay.google.com/gp/v/save/...`) when Google Cloud Issuer ID, service-account JSON, and optional `cryptography` package are configured.
  - **Reception Scanner:** Browser camera (`BarcodeDetector` with bundled `jsQR` fallback for desktop Chrome), rear-camera preference, **torch toggle** (when device hardware supports it), haptic vibration feedback, plus manual/USB token entry and member-lookup fallback. Server-side validation rejects expired & pending-payment members by default (owner-enabled expired override audited), blocks duplicate scans during cooldown, and supports instant QR token rotation.
- **Retention & Scheduled Reminders:** Actual attendance-based inactivity tracking (`3+`, `7+`, `14+` days; newly registered never-visited members tracked separately), configurable expiry reminders (`7,3,1,0` days), unique `dedupe_key` ledger preventing duplicates, automatic stop on check-in/renewal, and retry queue.
- **Deterministic WhatsApp Integration (Twilio):** Outgoing payment/activation confirmations, expiry reminders (`7,3,1,0` days), attendance-based inactivity reminders (`3,7,14` days, never-visited excluded), booking confirmations/cancellations, TwiML incoming webhook (`/whatsapp-webhook`) with signature check & `MessageSid` dedupe, delivery status callbacks (`/whatsapp-status`), exponential-backoff retries, consent timestamps (`STOP`/`OPTIN`), and admin health/test-send panel.
- **Desktop + Mobile Responsive Experience (Athletic Precision):**
  - Unified responsive Flask app (`#111827` Ink, `#F5F5F0` Paper, `#C7F36B` Lime) with optimized local studio photography (`static/images/`).
  - **Staff / Owner mobile bottom nav:** `Home`, `Members`, `Scanner` (highlighted lime action), `Bookings`, and `More` slide-up bottom sheet.
  - **Member mobile bottom nav:** `Home`, `Book`, `Bookings`, `Plan`, and `Profile`, plus payment history, outstanding balance breakdown, next booking card, and QR pass.
  - Dense desktop tables switch cleanly to tappable mobile cards on phones (`<= 768px`) with safe-area padding, `>= 44px` tap targets, `16px` mobile inputs, appropriate `inputmode` keyboards, and `prefers-reduced-motion` support.
- **Dedicated WhatsApp Management (`/admin/whatsapp`):** Live outbound/delivered/queued/failed KPIs, `STOP`/`OPTIN` counts, interactive Content Template status (`6/6`), filterable activity table/cards, retry controls, and owner-only RBAC. Technical diagnostics & audit logs live cleanly at `/admin/settings?view=diagnostics`.
- **Running Tests (40 tests):**
  ```bash
  python -m unittest tests/test_payment_validation.py tests/test_whatsapp_buttons.py tests/test_whatsapp.py tests/test_gymflow.py -v
  ```
- **Owner Dashboard & Analytics:** 16 live DB-backed KPI cards, Chart.js analytics with date-range presets/custom dates, immutable audit logs, scheduled job history, and formula-safe CSV exports.

---

## Technology Stack

- **Backend:** Python 3.11+ (verified on Python `3.14.5`), Flask `3.0.3`
- **Database:** SQLite (18 `gym_id`-scoped tables incl. `whatsapp_bot_states`, `PRAGMA foreign_keys = ON`, SaaS-ready for future PostgreSQL migration)
- **QR & Wallet:** `segno==1.6.6` (SVG QR), `PyJWT==2.13.0` (Google Wallet JWT; `cryptography>=42.0.0` optional for live RS256 signing)
- **Messaging:** `twilio==9.3.2` (lazy-initialized WhatsApp integration)
- **Scheduling:** `APScheduler==3.10.4`
- **Frontend:** Jinja2 templates, responsive SaaS CSS (`static/css/gymflow.css`), Chart.js `4.4.0`
- **Production WSGI:** `gunicorn==22.0.0` (Linux/POSIX)

---

## Project Structure

```text
├── app.py                     # Flask app factory, security headers, error handlers, scheduler startup
├── config.py                  # Environment configuration & secure cookie defaults
├── requirements.txt           # Active GymFlow dependencies only
├── .env.example               # Placeholder-only config template
├── .gitignore                 # Protects .env, DB files, logs, and service-account keys
├── db/
│   ├── schema.sql             # 17 GymFlow tables (all gym_id-scoped)
│   ├── connection.py          # SQLite helper, FK enforcement, phone normalization, safe code gen
│   └── seed.py                # Idempotent gym, owner, plans, categories, trainers & classes seed
├── services/
│   ├── auth_service.py        # Hashing, RBAC decorators, rate limiting, CSRF
│   ├── member_service.py      # Member CRUD, GF-XXXXXX codes, search & filters
│   ├── membership_service.py  # Plans CRUD, calendar-day expiry & renewal logic
│   ├── payment_service.py     # Offline reception payments, idempotency, CSV export
│   ├── booking_service.py     # 4 categories, trainers, classes, availability, cancel cutoff
│   ├── wallet_service.py      # Official Google Wallet JWT + segno SVG QR fallback
│   ├── attendance_service.py  # QR scan validation, cooldown, audited override, CSV export
│   ├── whatsapp_service.py    # Lazy Twilio client, logging, retries, opt-out respect
│   ├── whatsapp_bot_service.py# Deterministic WhatsApp command handler (no AI)
│   ├── reminder_service.py    # Deduplicated expiry & inactivity reminders
│   ├── analytics_service.py   # Real DB-backed KPIs & range-filtered analytics
│   ├── audit_service.py       # Immutable audit log writer & reader
│   └── settings_service.py    # Gym details, rules, and staff account management
├── jobs/
│   ├── scheduler.py           # APScheduler registration (expiry, inactivity, retries, keep-alive)
│   └── tasks.py               # Logged background job runners (job_runs table)
├── routes/
│   ├── public_routes.py       # Landing, /book, /member/* portal & QR SVG
│   ├── staff_routes.py        # /admin/* owner & receptionist routes + scanner API
│   └── webhook_routes.py      # POST /whatsapp-webhook
├── static/
│   ├── css/gymflow.css        # Responsive commercial gym SaaS stylesheet
│   └── js/scanner.js          # Camera & manual/USB QR scanner client
├── templates/                 # Public, auth, member, receptionist & owner Jinja2 views
├── tests/
│   └── test_gymflow.py        # Automated unit & integration test suite (11 test methods)
└── docs/                      # Complete GymFlow technical & setup documentation
```

---

## Installation & Running Locally

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Edit .env with SECRET_KEY, OWNER_EMAIL, OWNER_PASSWORD (and optional Twilio / Google Wallet creds)
python app.py
```

### Database Initialization
Running `python app.py` (or `python db/connection.py`) automatically creates `gymflow.db` with `PRAGMA foreign_keys = ON` and runs the idempotent seed (`1` gym, `1` owner user, `4` plans, `4` booking categories, `3` trainers, `4` group classes). Re-running `init_db()` creates zero duplicates.

### Access URLs & Roles
| URL | Audience |
|---|---|
| `/` | Public GymFlow home |
| `/book` | Customer booking (no mandatory account) |
| `/member/login` & `/member/` | Optional member login, booking history & backup QR pass |
| `/admin/login` | **Owner** (`OWNER_EMAIL` / `OWNER_PASSWORD`) & **Receptionist** accounts created in Owner → Staff Accounts |
| `/admin/scanner` | Reception QR attendance scanner |
| `/health` | Health check JSON |

---

## Integrations

- **Local QR vs Production Google Wallet:** Local SVG QR pass generation and reception scanning work immediately with no external keys. Live Google Wallet issuance requires a Google Cloud service account, Wallet Issuer ID, and `cryptography>=42.0.0`. See [docs/GYMFLOW_GOOGLE_WALLET_SETUP.md](docs/GYMFLOW_GOOGLE_WALLET_SETUP.md).
- **WhatsApp (Twilio):** Works cleanly without credentials (messages logged as `skipped`). Configure Twilio keys and webhook HTTPS URL per [docs/GYMFLOW_WHATSAPP_SETUP.md](docs/GYMFLOW_WHATSAPP_SETUP.md). Do not consider live delivery verified until tested with your real Twilio sandbox/sender.

---

## Running Tests

```bash
python -m unittest tests/test_payment_validation.py tests/test_whatsapp_buttons.py tests/test_whatsapp.py tests/test_gymflow.py -v
```

---

## Mobile Testing & Known Limitations

- **Mobile viewports:** Test `360×800`, `375×812`, `390×844`, `430×932`, `768×1024`, `1024×768`, and `1440×900` in browser Device Toolbar or on a real HTTPS phone browser (camera access requires HTTPS or `localhost`).
- **Real-device camera & torch:** Torch/flashlight control (`#torchBtn`) renders automatically on rear cameras reporting `capabilities.torch === true`. Hardware verification on a physical Android/iOS browser should be performed after deploy.
- **Google Wallet:** Local SVG QR fallback works immediately. Live Google Wallet issuance requires a Google Cloud Issuer ID, service-account JSON, and `cryptography>=42.0.0`.
- **PythonAnywhere Free:** Outbound Twilio works automatically via `https_proxy` in `services/whatsapp_service.py`. Because PythonAnywhere Free disables Scheduled tasks for new accounts, use `POST /api/jobs/daily` with `X-Cron-Secret: <CRON_SECRET>` from a free external scheduler (e.g. `cron-job.org`) at `03:30 UTC` (`09:00 IST`).

---

## Deployment Considerations

- On Linux/Render/Railway, run `gunicorn app:app --workers 1 --bind 0.0.0.0:$PORT` (keep 1 worker when using in-process `APScheduler`, or set `ENABLE_SCHEDULER=false` on web workers and run scheduled jobs from a dedicated cron worker).
- Set `FLASK_ENV=production`, `FORCE_HTTPS_COOKIES=true`, `TWILIO_VALIDATE_SIGNATURE=true`, and strong unique `SECRET_KEY` / `OWNER_PASSWORD`.
- Back up `gymflow.db` regularly outside Git. For multi-gym SaaS production scale, migrate SQLite to PostgreSQL (all domain tables already carry `gym_id`).

---

## Documentation
- [Product Requirements](docs/GYMFLOW_PRODUCT_REQUIREMENTS.md)
- [Architecture](docs/GYMFLOW_ARCHITECTURE.md)
- [Database Schema](docs/GYMFLOW_DATABASE_SCHEMA.md)
- [Setup & Deployment Guide](docs/GYMFLOW_SETUP_GUIDE.md)
- [WhatsApp Setup](docs/GYMFLOW_WHATSAPP_SETUP.md)
- [Google Wallet Setup](docs/GYMFLOW_GOOGLE_WALLET_SETUP.md)
- [Test Report](docs/GYMFLOW_TEST_REPORT.md)
