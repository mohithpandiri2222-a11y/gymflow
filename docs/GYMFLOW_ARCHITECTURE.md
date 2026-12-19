# GymFlow — Architecture Overview

## 1. High-Level Stack
- **Backend:** Python 3.14+, Flask 3.0.3 (application factory pattern in `app.py`)
- **Database:** SQLite (`gymflow.db`) with `PRAGMA foreign_keys = ON`, transactional writes, and `gym_id` tenant scoping on all domain tables (ready for PostgreSQL migration)
- **Scheduling:** APScheduler 3.10.4 (`BackgroundScheduler`) with persistent `job_runs` audit history and idempotent dedupe keys
- **Messaging:** Twilio WhatsApp API (lazy-initialized, E.164 normalized, optional `X-Twilio-Signature` validation, retry queue)
- **Membership Pass:** Official Google Wallet REST API & RS256 Save-to-Google-Wallet JWT (`GenericClass` / `GenericObject`) + secure local SVG QR fallback
- **Frontend:** Server-rendered Jinja2 templates, modern SaaS CSS (`static/css/gymflow.css`), Chart.js 4.4.0 for analytics, camera QR scanning (`static/js/scanner.js`)
- **No AI/LLM:** Zero Groq/OpenAI/Gemini imports or API calls anywhere.

## 2. Layered Structure
```text
app.py                  → App factory, blueprint registration, CSRF global, error handlers, scheduler guard
routes/                 → Thin HTTP/webhook controllers (public_routes, staff_routes, webhook_routes)
services/               → Pure business logic, validation, transactions, DB scoping by gym_id
jobs/                   → Background scheduler + idempotent reminder/retry tasks
db/                     → Connection helper, schema.sql, idempotent seed.py
templates/ & static/    → Responsive SaaS UI for Owner, Receptionist, and Member/Public flows
tests/                  → Automated unittest suite covering every core workflow
```

## 3. Multi-Gym Migration Path (Future SaaS)
Every domain table includes `gym_id INTEGER NOT NULL REFERENCES gyms(id)`. In the initial single-gym release, `get_default_gym_id()` resolves the active gym (ID `1`), and authenticated staff sessions carry `gym_id`. To scale to full multi-gym SaaS later:
1. Migrate SQLite to PostgreSQL (replacing `?` placeholders with SQLAlchemy or a lightweight adapter).
2. Add public gym signup/onboarding and per-gym subdomain or slug routing (`/g/<slug>/book`).
3. Store per-gym encrypted Twilio/Google Wallet credentials in a tenant secrets table.
4. Enforce `gym_id` predicates via request context / row-level security (PostgreSQL RLS).

## 4. Security Controls
- Password hashing via `werkzeug.security` (scrypt/PBKDF2)
- Role-based decorators (`@staff_required`, `@owner_required`, `@member_required`)
- Session CSRF token verification on all state-changing POST requests
- Login rate limiting (per IP, sliding window)
- `HttpOnly`, `SameSite=Lax` session cookies (optional `Secure` in HTTPS production)
- Non-guessable URL-safe QR tokens (`secrets.token_urlsafe(32)`) — zero PII or DB IDs inside QR codes
- Immutable `audit_logs` for payments, membership activations/renewals, expired overrides, cancellations, staff/settings changes
- HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, `Cache-Control: no-store` on `/admin/*` and `/member/*`)
- CSV formula injection neutralization on all exported reports (`payments`, `bookings`, `attendance`)
- Allowlist validation on `next_code()` table/column identifiers
- Optional Twilio webhook signature validation (`TWILIO_VALIDATE_SIGNATURE=true`)
