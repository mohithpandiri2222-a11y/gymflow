# GymFlow — Test Report

**Date:** 2026-12-19  
**Python Runtime:** `3.14.5` (clean virtual environment created from `requirements.txt`)  
**Branch:** `gymflow`

---

## Automated Test Suite Results

Command: `python -m unittest tests/test_gymflow.py -v`

| # | Test | Coverage | Result |
|---|---|---|---|
| 1 | `test_01_calendar_day_membership_status_rules` | Active (>7d), Expiring Soon (1–7d), **0 days = EXPIRED**, negative days = EXPIRED | **PASS** |
| 2 | `test_02_members_and_duplicate_prevention` | Sequential `GF-000001` ID, duplicate phone blocked, edit, search by ID/name/phone | **PASS** |
| 3 | `test_03_payments_activation_renewal_and_idempotency` | Pending plan doesn't activate/count revenue, Cash confirms & activates, duplicate `idempotency_key` blocked, early UPI renewal carries forward remaining days & updates confirmed revenue | **PASS** |
| 4 | `test_04_bookings_capacity_trainer_conflict_and_cancel` | All 4 categories seeded, trainer double-booking prevented, class booking, unpaid booking excluded from revenue, member cancel w/ cutoff frees slot | **PASS** |
| 5 | `test_05_qr_wallet_attendance_cooldown_expired_and_override` | Opaque non-PII `qr_token`, `segno` SVG render, honest `local_fallback`, no-plan & 0-day expired rejected by default, cooldown blocks duplicate scan, invalid QR rejected, owner-enabled override audited, QR rotation revokes old pass | **PASS** |
| 6 | `test_06_inactivity_and_expiry_reminders_deduped` | Inactive >3d receives reminder once, **never-visited excluded**, expiry 3d receives reminder once, duplicates blocked on rerun, visit stops inactivity category | **PASS** |
| 7 | `test_07_whatsapp_deterministic_commands` | `STATUS` (active), unverified phone blocked from leaking data, `BOOKINGS`, `CANCEL <BK-ID>`, `STOP`/`OPTIN` | **PASS** |
| 8 | `test_08_rbac_routes_csrf_and_analytics` | Receptionist allowed operational routes & denied owner routes (`/analytics`, `/settings`, `/staff`, `/booking-config`), Owner accesses all routes + 3 CSV exports, public pages HTTP 200, missing CSRF returns 400, analytics returns real DB values | **PASS** |
| 9 | `test_09_login_rate_limiting_and_member_portal_login` | Invalid staff password rejected, login rate limiting returns HTTP `429` after 12 failures, member portal login, `Cache-Control: no-store`, and SVG QR pass access | **PASS** |
| 10 | `test_10_other_payment_overbooking_cutoff_and_trial_session` | `other` payment method, CSV formula injection neutralization (`'=1+1`), trial session booking, open-floor overbooking blocked at capacity=1, cancellation cutoff rejects cancel inside 2-hour window | **PASS** |
| 11 | `test_11_scanner_api_security_headers_static_and_schema` | Static CSS/JS HTTP 200, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, exact 17-table schema (no `whatsapp_sessions`), idempotent re-init, manual `/admin/api/scan` returns `days_remaining` and `EXPIRED` at 0 days | **PASS** |

**Actual Result:** `Ran 11 tests in 4.292s — OK`

---

## Live HTTP Smoke Test (Fresh DB, Clean Venv)

- `GET /health` → `200` (`36 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /` → `200` (`6042 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /book` → `200` (`7327 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /member/login` → `200` (`2966 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /admin/login` → `200` (`1650 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /static/css/gymflow.css` → `200` (`15280 bytes`, `X-Content-Type-Options: nosniff`)
- `GET /static/js/scanner.js` → `200` (`6076 bytes`, `X-Content-Type-Options: nosniff`)

---

## Static & Security Checks
- Zero `clinicflow`, `hospital`, `patient`, `doctor`, `cardiology`, `pediatrics`, `groq`, `openai`, `gemini`, `stripe`, `razorpay`, or `paypal` references in active code/templates.
- Zero tracked `.env`, `*.db`, or credential files in Git (`git check-ignore -v .env gymflow.db` confirmed).
- Minor note: Flask test client emits harmless `ResourceWarning: unclosed file` for static file reads inside `test_11`.

---

## Unverified External Integrations (Credentials / Hardware Required)
- **Google Wallet production issuance:** Built to official API specs (`services/wallet_service.py`); requires real `GOOGLE_WALLET_ISSUER_ID`, service-account JSON, and `cryptography>=42.0.0` for live Android Google Wallet verification. Currently running honestly in `local_fallback` SVG QR mode.
- **Live Twilio WhatsApp delivery & signature verification:** Tested via mocks; live delivery requires public HTTPS webhook URL and real Twilio account sender verification.
- **Live browser camera QR decoding:** Uses native `BarcodeDetector` + manual/USB token fallback; test on a mobile/webcam browser over HTTPS.
