import logging
from datetime import datetime, timedelta
from db.connection import get_db, gym_today
from services.member_service import list_members
from services.settings_service import get_gym, get_settings
from services.whatsapp_service import send_and_log_whatsapp

logger = logging.getLogger(__name__)


def _parse_schedule_days(raw: str) -> list[int]:
    days = []
    for p in (raw or "7,3,1,0").split(","):
        p = p.strip()
        if p.isdigit():
            days.append(int(p))
    return sorted(set(days), reverse=True) or [7, 3, 1, 0]


def _already_sent(conn, dedupe_key: str) -> bool:
    row = conn.execute("SELECT 1 FROM notification_logs WHERE dedupe_key=?", (dedupe_key,)).fetchone()
    return row is not None


def _record_notification_log(conn, gym_id: int, member_id: int, ntype: str, dedupe_key: str, target_date: str, status: str, message_id: int | None):
    conn.execute(
        """INSERT OR IGNORE INTO notification_logs
           (gym_id, member_id, notification_type, dedupe_key, target_date, channel, status, message_id)
           VALUES (?, ?, ?, ?, ?, 'whatsapp', ?, ?)""",
        (gym_id, member_id, ntype, dedupe_key, target_date, status, message_id),
    )


def run_expiry_reminders(gym_id: int) -> dict:
    """
    Send deduplicated WhatsApp reminders for active memberships approaching or on expiry.
    Default schedule: 7, 3, 1, 0 days remaining.
    Stops automatically upon renewal because membership_id/expiry_date changes.
    """
    gym = get_gym(gym_id)
    settings = get_settings(gym_id)
    schedule_days = set(_parse_schedule_days(settings.get("expiry_reminder_days", "7,3,1,0")))
    today = gym_today()
    today_s = today.isoformat()

    conn = get_db()
    rows = conn.execute(
        """SELECT m.id as member_id, m.member_code, m.full_name, m.phone, m.whatsapp_opt_in,
                  ms.id as membership_id, ms.expiry_date, mp.name as plan_name
           FROM members m
           JOIN memberships ms ON ms.id = (
               SELECT id FROM memberships
               WHERE member_id = m.id AND status = 'active'
               ORDER BY expiry_date DESC, id DESC LIMIT 1
           )
           JOIN membership_plans mp ON ms.plan_id = mp.id
           WHERE m.gym_id=? AND m.whatsapp_opt_in=1""",
        (gym_id,),
    ).fetchall()
    conn.close()

    sent = 0
    skipped = 0
    failed = 0

    for r in rows:
        expiry_d = datetime.strptime(r["expiry_date"], "%Y-%m-%d").date()
        days_left = (expiry_d - today).days
        if days_left not in schedule_days:
            continue

        dedupe_key = f"expiry:{gym_id}:{r['member_id']}:{r['membership_id']}:{r['expiry_date']}:{days_left}"
        conn = get_db()
        if _already_sent(conn, dedupe_key):
            conn.close()
            skipped += 1
            continue
        conn.close()

        pretty_expiry = expiry_d.strftime("%d %B %Y")
        if days_left == 0:
            body = (
                f"Hi {r['full_name']}! Your {gym.get('name', 'GymFlow')} {r['plan_name']} membership "
                f"expires TODAY ({pretty_expiry}). Please visit our reception to renew and keep your access active."
            )
        else:
            body = (
                f"Hi {r['full_name']}! Your {gym.get('name', 'GymFlow')} {r['plan_name']} membership "
                f"expires in {days_left} day(s), on {pretty_expiry}. Visit our reception to renew and continue your fitness journey."
            )

        res = send_and_log_whatsapp(
            gym_id, r["phone"], body, member_id=r["member_id"], message_type="expiry_reminder"
        )
        conn = get_db()
        _record_notification_log(
            conn, gym_id, r["member_id"], "expiry_reminder", dedupe_key, today_s, res["status"], res.get("message_id")
        )
        conn.commit()
        conn.close()

        if res["status"] == "sent":
            sent += 1
        elif res["status"] == "failed":
            failed += 1
        else:
            skipped += 1

    return {"sent": sent, "skipped": skipped, "failed": failed}


def run_inactivity_reminders(gym_id: int) -> dict:
    """
    Send WhatsApp reminders to active members who have NOT visited for > tier1 days (default 3).
    Excludes newly registered members who have NEVER visited.
    Stops automatically when the member visits again (last_attendance_date updates).
    Prevents duplicates via dedupe_key anchored to last_attendance_date + reminder cycle number.
    """
    gym = get_gym(gym_id)
    settings = get_settings(gym_id)
    tier1 = int(settings.get("inactivity_days_tier1", 3))
    repeat_days = max(1, int(settings.get("inactivity_repeat_days", 4)))
    today = gym_today()
    today_s = today.isoformat()

    members = list_members(gym_id)
    sent = 0
    skipped = 0
    failed = 0

    for m in members:
        # Must have visited at least once (exclude never_visited!)
        last_att = m.get("last_attendance_date")
        if not last_att:
            continue
        # Only remind members with an active/expiring membership & opted in
        if not m.get("is_allowed") or not m.get("whatsapp_opt_in"):
            continue

        days_since = m.get("days_since_visit")
        if days_since is None or days_since <= tier1:
            continue

        # Cycle 0 = first reminder (> tier1 days); Cycle 1 = repeat_days later; etc.
        cycle = (days_since - (tier1 + 1)) // repeat_days
        dedupe_key = f"inactive:{gym_id}:{m['id']}:{last_att}:c{cycle}"

        conn = get_db()
        if _already_sent(conn, dedupe_key):
            conn.close()
            skipped += 1
            continue
        conn.close()

        tier1 = int(settings.get("inactivity_days_tier1", 3))
        tier2 = int(settings.get("inactivity_days_tier2", 7))
        tier3 = int(settings.get("inactivity_days_tier3", 14))
        first_name = (m["full_name"] or "Member").split()[0]
        if days_since >= tier3:
            body = (
                f"Hi {first_name}! It's been {days_since} days since your last workout at "
                f"{gym.get('name', 'GymFlow')}. Even a quick 20-minute session keeps the momentum alive. We'd love to see you back!"
            )
        elif days_since >= tier2:
            body = (
                f"Hi {first_name}! We've missed you at {gym.get('name', 'GymFlow')} this week "
                f"({days_since} days since your last visit). Your goals are waiting — drop in today!"
            )
        else:
            body = (
                f"Hi {first_name}! We noticed you haven't visited {gym.get('name', 'GymFlow')} "
                f"for {days_since} days. Your fitness journey is waiting for you. Visit us today!"
            )
        res = send_and_log_whatsapp(
            gym_id, m["phone"], body, member_id=m["id"], message_type="inactivity_reminder"
        )
        conn = get_db()
        _record_notification_log(
            conn, gym_id, m["id"], "inactivity_reminder", dedupe_key, today_s, res["status"], res.get("message_id")
        )
        conn.commit()
        conn.close()

        if res["status"] == "sent":
            sent += 1
        elif res["status"] == "failed":
            failed += 1
        else:
            skipped += 1

    return {"sent": sent, "skipped": skipped, "failed": failed}


def list_recent_notifications(gym_id: int, limit: int = 100) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        """SELECT nl.*, m.member_code, m.full_name as member_name, m.phone,
                  wm.body, wm.error_message
           FROM notification_logs nl
           LEFT JOIN members m ON nl.member_id = m.id
           LEFT JOIN whatsapp_messages wm ON nl.message_id = wm.id
           WHERE nl.gym_id=?
           ORDER BY nl.created_at DESC, nl.id DESC LIMIT ?""",
        (gym_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def list_whatsapp_messages(gym_id: int, limit: int = 100) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        """SELECT wm.*, m.member_code, m.full_name as member_name
           FROM whatsapp_messages wm
           LEFT JOIN members m ON wm.member_id = m.id
           WHERE wm.gym_id=?
           ORDER BY wm.created_at DESC, wm.id DESC LIMIT ?""",
        (gym_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
