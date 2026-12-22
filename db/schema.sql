-- ============================================================
-- GYMFLOW DATABASE SCHEMA (SQLite, gym_id-scoped SaaS-ready)
-- ============================================================

CREATE TABLE IF NOT EXISTS gyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    slug TEXT UNIQUE NOT NULL,
    phone TEXT DEFAULT '',
    email TEXT DEFAULT '',
    address TEXT DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    currency_symbol TEXT NOT NULL DEFAULT '₹',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'receptionist')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    UNIQUE (gym_id, email)
);

CREATE TABLE IF NOT EXISTS gym_settings (
    gym_id INTEGER PRIMARY KEY,
    expiring_soon_days INTEGER NOT NULL DEFAULT 7,
    inactivity_days_tier1 INTEGER NOT NULL DEFAULT 3,
    inactivity_days_tier2 INTEGER NOT NULL DEFAULT 7,
    inactivity_days_tier3 INTEGER NOT NULL DEFAULT 14,
    inactivity_repeat_days INTEGER NOT NULL DEFAULT 4,
    expiry_reminder_days TEXT NOT NULL DEFAULT '7,3,1,0',
    qr_scan_cooldown_mins INTEGER NOT NULL DEFAULT 30,
    booking_cancel_cutoff_hours INTEGER NOT NULL DEFAULT 2,
    allow_expired_override INTEGER NOT NULL DEFAULT 0,
    auto_confirm_bookings INTEGER NOT NULL DEFAULT 1,
    whatsapp_enabled INTEGER NOT NULL DEFAULT 1,
    wallet_enabled INTEGER NOT NULL DEFAULT 1,
    wallet_issuer_id TEXT DEFAULT '',
    wallet_class_suffix TEXT DEFAULT 'gymflow_membership_v1',
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id)
);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    member_code TEXT NOT NULL,
    full_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT DEFAULT '',
    dob TEXT DEFAULT '',
    emergency_contact TEXT DEFAULT '',
    password_hash TEXT DEFAULT '',
    whatsapp_opt_in INTEGER NOT NULL DEFAULT 1,
    whatsapp_opt_in_at DATETIME,
    whatsapp_opt_out_at DATETIME,
    whatsapp_marketing_opt_in INTEGER NOT NULL DEFAULT 0,
    whatsapp_verified INTEGER NOT NULL DEFAULT 1,
    last_attendance_date TEXT,
    notes TEXT DEFAULT '',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    UNIQUE (gym_id, member_code),
    UNIQUE (gym_id, phone)
);
CREATE INDEX IF NOT EXISTS idx_members_gym_name ON members(gym_id, full_name);
CREATE INDEX IF NOT EXISTS idx_members_gym_last_att ON members(gym_id, last_attendance_date);

CREATE TABLE IF NOT EXISTS membership_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    duration_months INTEGER NOT NULL DEFAULT 1,
    duration_days INTEGER NOT NULL DEFAULT 30,
    price_amount REAL NOT NULL CHECK (price_amount >= 0),
    description TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id)
);
CREATE INDEX IF NOT EXISTS idx_plans_gym_active ON membership_plans(gym_id, is_active);

CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    member_id INTEGER NOT NULL,
    plan_id INTEGER NOT NULL,
    start_date TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    plan_price_snapshot REAL NOT NULL DEFAULT 0,
    amount_paid REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending_payment'
        CHECK (status IN ('pending_payment', 'active', 'superseded', 'cancelled')),
    activated_by INTEGER,
    activated_at DATETIME,
    notes TEXT DEFAULT '',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id),
    FOREIGN KEY (plan_id) REFERENCES membership_plans(id),
    FOREIGN KEY (activated_by) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_memberships_member_status ON memberships(member_id, status);
CREATE INDEX IF NOT EXISTS idx_memberships_gym_expiry ON memberships(gym_id, status, expiry_date);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    payment_code TEXT NOT NULL,
    member_id INTEGER NOT NULL,
    membership_id INTEGER,
    plan_id INTEGER,
    amount REAL NOT NULL CHECK (amount > 0),
    payment_method TEXT NOT NULL CHECK (payment_method IN ('cash', 'upi', 'other')),
    payment_status TEXT NOT NULL DEFAULT 'confirmed'
        CHECK (payment_status IN ('confirmed', 'pending', 'voided')),
    reference_no TEXT DEFAULT '',
    idempotency_key TEXT UNIQUE,
    notes TEXT DEFAULT '',
    recorded_by INTEGER,
    payment_date TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id),
    FOREIGN KEY (membership_id) REFERENCES memberships(id),
    FOREIGN KEY (plan_id) REFERENCES membership_plans(id),
    FOREIGN KEY (recorded_by) REFERENCES users(id),
    UNIQUE (gym_id, payment_code)
);
CREATE INDEX IF NOT EXISTS idx_payments_gym_date ON payments(gym_id, payment_date, payment_status);
CREATE INDEX IF NOT EXISTS idx_payments_member ON payments(member_id);

CREATE TABLE IF NOT EXISTS booking_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    requires_trainer INTEGER NOT NULL DEFAULT 0,
    is_class INTEGER NOT NULL DEFAULT 0,
    slot_duration_mins INTEGER NOT NULL DEFAULT 60,
    capacity INTEGER NOT NULL DEFAULT 10,
    start_time TEXT NOT NULL DEFAULT '06:00',
    end_time TEXT NOT NULL DEFAULT '21:00',
    available_days TEXT NOT NULL DEFAULT 'Mon,Tue,Wed,Thu,Fri,Sat',
    is_enabled INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    UNIQUE (gym_id, slug)
);

CREATE TABLE IF NOT EXISTS trainers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    full_name TEXT NOT NULL,
    specialty TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    available_days TEXT NOT NULL DEFAULT 'Mon,Tue,Wed,Thu,Fri,Sat',
    start_time TEXT NOT NULL DEFAULT '06:00',
    end_time TEXT NOT NULL DEFAULT '20:00',
    slot_duration_mins INTEGER NOT NULL DEFAULT 60,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id)
);

CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    trainer_id INTEGER,
    day_of_week TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 15,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (trainer_id) REFERENCES trainers(id)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    booking_code TEXT NOT NULL,
    member_id INTEGER,
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    category_id INTEGER NOT NULL,
    trainer_id INTEGER,
    class_id INTEGER,
    booking_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'confirmed'
        CHECK (status IN ('pending', 'confirmed', 'cancelled', 'completed', 'rejected')),
    notes TEXT DEFAULT '',
    cancelled_by TEXT DEFAULT '',
    cancellation_reason TEXT DEFAULT '',
    cancelled_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id),
    FOREIGN KEY (category_id) REFERENCES booking_categories(id),
    FOREIGN KEY (trainer_id) REFERENCES trainers(id),
    FOREIGN KEY (class_id) REFERENCES classes(id),
    UNIQUE (gym_id, booking_code)
);
CREATE INDEX IF NOT EXISTS idx_bookings_gym_date ON bookings(gym_id, booking_date, status);
CREATE INDEX IF NOT EXISTS idx_bookings_phone ON bookings(gym_id, phone);
CREATE INDEX IF NOT EXISTS idx_bookings_member ON bookings(member_id);

CREATE TABLE IF NOT EXISTS wallet_passes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    member_id INTEGER NOT NULL UNIQUE,
    qr_token TEXT NOT NULL UNIQUE,
    qr_token_active INTEGER NOT NULL DEFAULT 1,
    google_class_id TEXT DEFAULT '',
    google_object_id TEXT DEFAULT '',
    save_url TEXT DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'local_fallback'
        CHECK (mode IN ('google_wallet', 'local_fallback')),
    last_synced_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id)
);

CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    attendance_code TEXT NOT NULL,
    member_id INTEGER NOT NULL,
    check_in_date TEXT NOT NULL,
    check_in_time TEXT NOT NULL,
    checked_in_at DATETIME NOT NULL,
    scan_source TEXT NOT NULL CHECK (scan_source IN ('qr_camera', 'manual_token', 'override')),
    scanned_by INTEGER,
    validation_status TEXT NOT NULL CHECK (validation_status IN ('active', 'expiring_soon', 'expired_override')),
    days_remaining_at_scan INTEGER NOT NULL,
    notes TEXT DEFAULT '',
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id),
    FOREIGN KEY (scanned_by) REFERENCES users(id),
    UNIQUE (gym_id, attendance_code)
);
CREATE INDEX IF NOT EXISTS idx_attendance_gym_date ON attendance(gym_id, check_in_date);
CREATE INDEX IF NOT EXISTS idx_attendance_member_ts ON attendance(member_id, checked_in_at);

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    member_id INTEGER,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    message_type TEXT NOT NULL DEFAULT 'general',
    body TEXT NOT NULL,
    provider_sid TEXT DEFAULT '',
    webhook_message_sid TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'sent', 'delivered', 'read', 'failed', 'skipped')),
    error_code TEXT DEFAULT '',
    error_message TEXT DEFAULT '',
    permanent_failure INTEGER NOT NULL DEFAULT 0,
    is_promotional INTEGER NOT NULL DEFAULT 0,
    template_sid TEXT DEFAULT '',
    button_payload TEXT DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id)
);
CREATE INDEX IF NOT EXISTS idx_wa_status ON whatsapp_messages(status, next_retry_at);

CREATE TABLE IF NOT EXISTS whatsapp_bot_states (
    phone TEXT PRIMARY KEY,
    gym_id INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'idle',
    context_json TEXT NOT NULL DEFAULT '{}',
    expires_at DATETIME NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id)
);

CREATE TABLE IF NOT EXISTS notification_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    member_id INTEGER,
    notification_type TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    target_date TEXT,
    channel TEXT NOT NULL DEFAULT 'whatsapp',
    status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')),
    message_id INTEGER,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (member_id) REFERENCES members(id),
    FOREIGN KEY (message_id) REFERENCES whatsapp_messages(id)
);

CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    job_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    items_processed INTEGER NOT NULL DEFAULT 0,
    items_failed INTEGER NOT NULL DEFAULT 0,
    details TEXT DEFAULT '',
    started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    finished_at DATETIME,
    FOREIGN KEY (gym_id) REFERENCES gyms(id)
);
CREATE INDEX IF NOT EXISTS idx_job_runs_name ON job_runs(job_name, started_at);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gym_id INTEGER NOT NULL,
    actor_user_id INTEGER,
    actor_label TEXT NOT NULL DEFAULT 'system',
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT DEFAULT '',
    details_json TEXT DEFAULT '{}',
    ip_address TEXT DEFAULT '',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (gym_id) REFERENCES gyms(id),
    FOREIGN KEY (actor_user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_audit_gym_ts ON audit_logs(gym_id, created_at);
