# ClinicFlow V3.0 (Upgraded Checkpoint)

Upgraded from ClinicFlow AI V2.0 (`clinicflow-ai-v2`, commit `7c8ada5`) to match the ClinicFlow V3.0 non-AI reference architecture (`ClinicFlow_v3.0`, commit `970ea38`), with security, database, and runtime fixes applied.

## Key Changes from V2.0
- Flattened application from `bot/` to repository root.
- Removed Groq AI fallback (`services/ai_service.py`, `groq` dependency, `GROQ_*` env vars).
- Preserved V2.0 bugfixes: `clear_session()` on admin cancel and doctor emergency leave.
- Added CSRF protection across all admin POST forms.
- Replaced plaintext password comparison with `werkzeug.security` hashing and added login rate limiting.
- Disabled `/admin/secret-<token>` passwordless login by default (`ENABLE_SECRET_LOGIN=false`).
- Enabled SQLite `PRAGMA foreign_keys = ON` and absolute `schema.sql` path resolution.
- Normalized E.164 phone numbers across DB/services to prevent `whatsapp:whatsapp:` double prefixing.
- Added lazy Twilio client initialization, optional `X-Twilio-Signature` validation, and structured logging.
- Added guarded scheduler startup and error handlers (`400`, `404`, `500`).

## Run Locally
```bash
pip install -r requirements.txt
cp .env.example .env
python app.py
```

## Run Verification Tests
```bash
python -m unittest tests/test_clinicflow_v3.py -v
```
