# GymFlow — Database Schema

All domain tables include `gym_id` referencing `gyms(id)` with `PRAGMA foreign_keys = ON`.

| Table | Purpose | Key Constraints / Indexes |
|---|---|---|
| `gyms` | Gym identity, timezone, currency | `slug` UNIQUE |
| `users` | Staff accounts (`owner`, `receptionist`) | UNIQUE(`gym_id`, `email`), hashed password |
| `gym_settings` | Configurable thresholds, reminder schedules, Wallet & WhatsApp toggles | `gym_id` PK |
| `members` | Member directory (`GF-000001`), optional password hash, last attendance | UNIQUE(`gym_id`, `member_code`), UNIQUE(`gym_id`, `phone`) |
| `membership_plans` | Owner-configurable plans (duration in months/days, price, active flag) | Indexed by `gym_id`, `is_active` |
| `memberships` | Subscription records linking member → plan with `start_date`/`expiry_date` | Status in `pending_payment\|active\|superseded\|cancelled` |
| `payments` | Reception payments (`PAY-000001`, cash/upi/other) | UNIQUE(`gym_id`, `payment_code`), UNIQUE(`idempotency_key`) |
| `booking_categories` | Toggleable categories (`gym_session`, `personal_training`, `group_class`, `trial_session`) | UNIQUE(`gym_id`, `slug`) |
| `trainers` | Trainer availability, days, slot duration | Indexed by `gym_id`, `is_active` |
| `classes` | Group fitness classes with capacity & weekly schedule | FK `trainer_id` → `trainers(id)` |
| `bookings` | Customer/member bookings (`BK-000001`) | UNIQUE(`gym_id`, `booking_code`), indexed by date/category/phone |
| `wallet_passes` | Non-guessable `qr_token`, Google Wallet IDs/save URL, fallback mode | UNIQUE(`qr_token`), UNIQUE(`member_id`) |
| `attendance` | Check-in records (`ATT-000001`) from QR/manual/override | Indexed by (`gym_id`, `check_in_date`), (`member_id`, `checked_in_at`) |
| `whatsapp_messages` | Inbound/outbound message log + retry state | Indexed by `status`, `phone` |
| `notification_logs` | Deduplication ledger for reminders & transactional alerts | UNIQUE(`dedupe_key`) |
| `whatsapp_sessions` | Deterministic WhatsApp conversation state | `phone` PK |
| `job_runs` | Scheduled background job execution history | Indexed by `job_name`, `started_at` |
| `audit_logs` | Immutable audit trail of sensitive actions | Indexed by (`gym_id`, `created_at`), `action` |

## Transactional Integrity
- **Payment + Membership Activation/Renewal:** Executed in a single SQLite transaction. Duplicate submission blocked by `idempotency_key`. Only confirmed payments count as revenue.
- **QR Attendance Creation:** Executes in a transaction checking cooldown window (`qr_scan_cooldown_mins`), updating `members.last_attendance_date`, and writing `audit_logs` if an owner-authorized expired override is used.
- **Safe Database Initialization:** `schema.sql` uses `CREATE TABLE IF NOT EXISTS`. `db/seed.py` is idempotent. Existing V2.0 `hospital.db` remains untouched in `backups/hospital_v2_backup.db`.
