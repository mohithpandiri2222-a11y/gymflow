# GymFlow — Product Requirements Document

**Tagline:** Manage your gym. Track your members. Simplify bookings. Grow your business.

## 1. Product Vision & Scope
GymFlow is a deterministic, commercial gym management platform for gym owners, receptionists, and members. It handles member records, configurable plans, offline (reception) payments, multi-category bookings, Google Wallet / QR attendance, inactivity tracking, WhatsApp communication, expiry reminders, and real-time database-backed analytics.

### Explicit Non-Goals
- **No AI assistant or chatbot:** Zero dependency on Groq, OpenAI, Gemini, or any LLM. Every workflow uses deterministic backend logic, database queries, and scheduled jobs.
- **No online payment gateway:** Members pay at reception (Cash, UPI, Other). Staff record and confirm payments.
- **No fake analytics or mocked Wallet claims:** Dashboard metrics come strictly from confirmed database records. Google Wallet uses official Generic Pass API/JWT signing when configured, with a clearly labeled local signed-QR fallback.

## 2. Confirmed Product Decisions
- **Tenancy:** Single-gym first, with `gym_id` scoping across all tables and service queries to keep future multi-gym SaaS migration straightforward.
- **Booking categories (all 4 enabled by default, owner-toggleable):**
  1. Gym sessions (open floor/slots)
  2. Personal training (with trainers)
  3. Group fitness classes (with class capacity)
  4. Trial sessions
- **Customer booking flow:** Phone-number booking without requiring a mandatory account, plus optional member login for booking history, membership status, and backup QR pass.
- **Booking confirmation & cancellation:** Auto-confirm when slot/capacity is available; members can cancel (and reschedule via cancel + rebook) up to a configurable cutoff before start time.
- **Google Wallet:** Real official Google Wallet API (`GenericClass` / `GenericObject` + RS256 JWT Save link) backend + setup guide + local signed QR fallback when credentials are not yet configured.

## 3. Roles & Permissions
- **Owner / Administrator:** Full access — dashboard, analytics, members, plans, payments, bookings, booking config (categories, trainers, classes), QR scanner, attendance, inactive/expiring tracking, WhatsApp & gym settings, staff accounts, audit logs, job history, CSV exports.
- **Receptionist / Staff:** Operational access — dashboard overview, member registration/lookup, recording payments & activating/renewing memberships, QR scanning & attendance, creating/updating bookings, viewing expiry status. Cannot manage staff accounts, change gym/integration settings, deactivate plans, or view full financial/audit admin controls unless permitted.
- **Gym Member / Customer:** Public booking flow (by phone number) + optional member account login to view membership status, expiry, days remaining, upcoming/past bookings, cancel eligible bookings, and view/save their Google Wallet or backup QR pass.

## 4. Core Business Rules
1. **Calendar-day membership status** (gym timezone): `days_remaining = (expiry_date - today).days`.
   - `> expiring_soon_days` (default 7): `ACTIVE`
   - `1..expiring_soon_days`: `EXPIRING SOON`
   - `<= 0` (including exact expiry day `0`): `EXPIRED`
2. **Payment gates activation:** Registrations and bookings never activate paid memberships. Only confirmed payments recorded by authorized staff activate/renew memberships.
3. **Revenue accuracy:** Only `confirmed` payments count toward revenue. Unpaid memberships and cancelled/pending bookings are excluded.
4. **QR attendance:** Active and Expiring Soon members are checked in automatically. Expired members are denied by default (optional owner-enabled override recorded in `audit_logs`). Repeated scans within `qr_scan_cooldown_mins` (default 30 min) do not create duplicate entries.
5. **Inactivity tracking:** Computed from actual attendance records (not bookings). Never-visited members are categorized separately from members who attended before and stopped for >3, >7, or >14 days. Reminders stop automatically on next attendance and never duplicate.
6. **Expiry reminders:** Configurable days before/on expiry (default `7,3,1,0`). Deduplicated via unique `dedupe_key` and stopped upon renewal.
7. **Deterministic WhatsApp:** Supports membership status, expiry, days remaining, booking lookup, booking cancellation (verified phone), and automated notifications/reminders with retry logging.
