# GymFlow — Test Report

**Date:** 2026-12-19  
**Python Runtime:** `3.14.5` (`C:\Users\hp\AppData\Local\Python\bin\python.exe`)  
**Branch:** `gymflow` (branched from tag `clinicflow-v3-upgraded`, commit `eb2201e`)

---

## Automated Test Suite Results

Command: `python -m unittest tests/test_gymflow.py -v`

| # | Test | Coverage | Result |
|---|---|---|---|
| 1 | `test_01_calendar_day_membership_status_rules` | Active (>7d), Expiring Soon (1–7d), **0 days = EXPIRED**, negative days = EXPIRED | **PASS** |
| 2 | `test_02_members_and_duplicate_prevention` | Sequential `GF-000001` ID, duplicate phone blocked, edit, search by ID/name/phone | **PASS** |
| 3 | `test_03_payments_activation_renewal_and_idempotency` | Pending plan doesn't activate/count revenue, Cash confirms & activates, duplicate `idempotency_key` blocked, early UPI renewal extends expiry & updates confirmed revenue | **PASS** |
| 4 | `test_04_bookings_capacity_trainer_conflict_and_cancel` | All 4 categories seeded, trainer double-booking prevented, class booking, unpaid booking excluded from revenue, member cancel w/ cutoff frees slot | **PASS** |
| 5 | `test_05_qr_wallet_attendance_cooldown_expired_and_override` | Opaque non-PII `qr_token`, `segno` SVG render, honest `local_fallback`, no-plan & 0-day expired rejected by default, cooldown blocks duplicate scan, invalid QR rejected, owner-enabled override audited, QR rotation revokes old pass | **PASS** |
| 6 | `test_06_inactivity_and_expiry_reminders_deduped` | Inactive >3d receives reminder once, **never-visited excluded**, expiry 3d receives reminder once, duplicates blocked on rerun, visit stops inactivity category | **PASS** |
| 7 | `test_07_whatsapp_deterministic_commands` | `STATUS` (active), unverified phone blocked from leaking data, `BOOKINGS`, `CANCEL <BK-ID>`, `STOP`/`OPTIN` | **PASS** |
| 8 | `test_08_rbac_routes_csrf_and_analytics` | Receptionist allowed operational routes & denied owner routes (`/analytics`, `/settings`, `/staff`, `/booking-config`), Owner accesses all routes + 3 CSV exports, public pages HTTP 200, missing CSRF returns 400, analytics returns real DB values | **PASS** |

**Summary:** 8 / 8 passed in `2.519s`.

## Static Verification
- **Zero AI / LLM imports:** Verified no occurrences of `groq`, `openai`, or `gemini` in `app.py`, `config.py`, `routes/`, `services/`, `jobs/`, `templates/`.
- **Zero hospital remnants:** Verified no occurrences of `hospital`, `patient`, `doctor`, `cardiology`, or `pediatrics` in active GymFlow code/templates.

## Unverified External Integrations (Credentials Not Available)
- **Google Wallet production JWT signing & REST API:** Architecture & official claim payload implemented (`services/wallet_service.py`); requires real `GOOGLE_WALLET_ISSUER_ID`, service-account JSON, and `cryptography` package to verify on a live Android Google Wallet device. Currently operating honestly in `local_fallback` SVG QR mode.
- **Live Twilio WhatsApp delivery & signature check:** Delivery logic, logging, retry queue, and opt-out tested via mocks; live sandbox/production message sending requires running with public HTTPS webhook URL + real Twilio account confirmation.
- **Live camera QR decoding in real mobile browser:** Implemented via `BarcodeDetector` + manual/USB token fallback (`static/js/scanner.js`); requires real webcam/mobile HTTPS context for hardware test.
