import logging
import secrets
from werkzeug.security import generate_password_hash
from config import Config
from db.connection import get_db

logger = logging.getLogger(__name__)


def seed_defaults(db_path: str | None = None) -> None:
    """Idempotently seed initial gym, settings, owner user, plans, categories, trainers, and classes."""
    conn = get_db(db_path)
    try:
        # 1. Gym
        gym = conn.execute("SELECT id FROM gyms ORDER BY id LIMIT 1").fetchone()
        if not gym:
            cur = conn.execute(
                """INSERT INTO gyms (name, slug, phone, email, address, timezone, currency_symbol)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    Config.GYM_NAME,
                    "gymflow-main",
                    Config.GYM_PHONE,
                    Config.GYM_EMAIL,
                    Config.GYM_ADDRESS,
                    Config.TIMEZONE,
                    Config.GYM_CURRENCY,
                ),
            )
            gym_id = cur.lastrowid
            logger.info("Seeded default gym: %s (id=%d)", Config.GYM_NAME, gym_id)
        else:
            gym_id = gym["id"]

        # 2. Settings
        existing_settings = conn.execute("SELECT gym_id FROM gym_settings WHERE gym_id=?", (gym_id,)).fetchone()
        if not existing_settings:
            conn.execute(
                """INSERT INTO gym_settings (
                       gym_id, wallet_issuer_id, wallet_class_suffix
                   ) VALUES (?, ?, ?)""",
                (gym_id, Config.GOOGLE_WALLET_ISSUER_ID, Config.GOOGLE_WALLET_CLASS_SUFFIX),
            )

        # 3. Initial Owner User (only if no owner exists yet)
        existing_owner = conn.execute(
            "SELECT id FROM users WHERE gym_id=? AND role='owner' LIMIT 1", (gym_id,)
        ).fetchone()
        if not existing_owner:
            if Config.OWNER_PASSWORD:
                raw_pwd = Config.OWNER_PASSWORD
            else:
                raw_pwd = secrets.token_urlsafe(12)
                logger.warning(
                    "OWNER_PASSWORD not set! Generated one-time owner password for %s: %s (Change it immediately / set OWNER_PASSWORD in .env)",
                    Config.OWNER_EMAIL,
                    raw_pwd,
                )
            conn.execute(
                """INSERT INTO users (gym_id, full_name, email, phone, password_hash, role, is_active)
                   VALUES (?, ?, ?, ?, ?, 'owner', 1)""",
                (
                    gym_id,
                    Config.OWNER_NAME,
                    Config.OWNER_EMAIL,
                    Config.GYM_PHONE,
                    generate_password_hash(raw_pwd),
                ),
            )

        # 4. Membership Plans (example configurable plans)
        plan_count = conn.execute("SELECT COUNT(*) FROM membership_plans WHERE gym_id=?", (gym_id,)).fetchone()[0]
        if plan_count == 0:
            plans = [
                (gym_id, "Monthly", 1, 30, 1000.0, "Full gym floor access for 1 month"),
                (gym_id, "Quarterly", 3, 90, 2500.0, "Full gym access for 3 months — save ₹500"),
                (gym_id, "Half-Yearly", 6, 180, 4500.0, "Full gym access for 6 months — save ₹1,500"),
                (gym_id, "Yearly", 12, 365, 8000.0, "Best value annual membership — save ₹4,000"),
            ]
            conn.executemany(
                """INSERT INTO membership_plans
                   (gym_id, name, duration_months, duration_days, price_amount, description)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                plans,
            )

        # 5. Booking Categories (all 4 enabled by default, owner-toggleable)
        cat_count = conn.execute("SELECT COUNT(*) FROM booking_categories WHERE gym_id=?", (gym_id,)).fetchone()[0]
        if cat_count == 0:
            categories = [
                (gym_id, "gym_session", "Gym Session", "Open gym floor workout slot", 0, 0, 60, 25, "06:00", "21:00", "Mon,Tue,Wed,Thu,Fri,Sat", 1, 1),
                (gym_id, "personal_training", "Personal Training", "1-on-1 coaching with a certified trainer", 1, 0, 60, 1, "06:00", "20:00", "Mon,Tue,Wed,Thu,Fri,Sat", 1, 2),
                (gym_id, "group_class", "Group Fitness Class", "Instructor-led group class with limited spots", 0, 1, 60, 15, "07:00", "20:00", "Mon,Tue,Wed,Thu,Fri,Sat", 1, 3),
                (gym_id, "trial_session", "Trial Session", "First-time visitor gym tour & trial workout", 0, 0, 45, 5, "09:00", "19:00", "Mon,Tue,Wed,Thu,Fri,Sat", 1, 4),
            ]
            conn.executemany(
                """INSERT INTO booking_categories
                   (gym_id, slug, name, description, requires_trainer, is_class,
                    slot_duration_mins, capacity, start_time, end_time, available_days, is_enabled, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                categories,
            )

        # 6. Trainers (starter schedule, editable/manageable by owner)
        trainer_count = conn.execute("SELECT COUNT(*) FROM trainers WHERE gym_id=?", (gym_id,)).fetchone()[0]
        if trainer_count == 0:
            trainers = [
                (gym_id, "Arjun Mehta", "Strength & Conditioning", "+919000000001", "Mon,Tue,Wed,Thu,Fri,Sat", "06:00", "14:00", 60),
                (gym_id, "Sneha Reddy", "Fat Loss & Mobility", "+919000000002", "Mon,Tue,Wed,Thu,Fri", "07:00", "19:00", 60),
                (gym_id, "Rohan Kapoor", "HIIT & Functional Training", "+919000000003", "Mon,Wed,Fri,Sat", "16:00", "20:00", 60),
            ]
            conn.executemany(
                """INSERT INTO trainers
                   (gym_id, full_name, specialty, phone, available_days, start_time, end_time, slot_duration_mins)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                trainers,
            )

        # 7. Group Classes (starter schedule, editable/manageable by owner)
        class_count = conn.execute("SELECT COUNT(*) FROM classes WHERE gym_id=?", (gym_id,)).fetchone()[0]
        if class_count == 0:
            t_rows = conn.execute("SELECT id, full_name FROM trainers WHERE gym_id=? ORDER BY id", (gym_id,)).fetchall()
            t_ids = [r["id"] for r in t_rows]
            t1 = t_ids[0] if len(t_ids) > 0 else None
            t2 = t_ids[1] if len(t_ids) > 1 else t1
            t3 = t_ids[2] if len(t_ids) > 2 else t1
            classes = [
                (gym_id, "Morning Strength Circuit", "Full-body barbell and dumbbell conditioning", t1, "Mon,Wed,Fri", "07:00", "08:00", 15),
                (gym_id, "Core & Mobility Flow", "Flexibility, posture, and core endurance", t2, "Tue,Thu", "08:00", "09:00", 18),
                (gym_id, "Evening HIIT Burn", "High-intensity interval cardio session", t3, "Mon,Wed,Fri", "18:00", "19:00", 12),
                (gym_id, "Weekend Functional Bootcamp", "Partner drills, sleds, and kettlebells", t3, "Sat", "09:00", "10:00", 20),
            ]
            conn.executemany(
                """INSERT INTO classes
                   (gym_id, title, description, trainer_id, day_of_week, start_time, end_time, capacity)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                classes,
            )

        conn.commit()
    finally:
        conn.close()
