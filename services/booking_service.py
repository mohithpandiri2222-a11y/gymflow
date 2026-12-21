import csv
import io
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from config import Config
from db.connection import get_db, gym_now, gym_today, next_code, normalize_phone
from services.audit_service import log_audit
from services.settings_service import get_settings

logger = logging.getLogger(__name__)
DAYS_MAP = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _generate_slots(start_time: str, end_time: str, duration_mins: int) -> list[tuple[str, str]]:
    sh, sm = map(int, start_time.split(":"))
    eh, em = map(int, end_time.split(":"))
    cur = datetime(2000, 1, 1, sh, sm)
    end = datetime(2000, 1, 1, eh, em)
    dur = max(15, int(duration_mins or 60))
    slots = []
    while cur + timedelta(minutes=dur) <= end:
        nxt = cur + timedelta(minutes=dur)
        slots.append((cur.strftime("%H:%M"), nxt.strftime("%H:%M")))
        cur = nxt
    return slots


# ── Categories, Trainers, Classes ────────────────────────────

def list_categories(gym_id: int, enabled_only: bool = False) -> list[dict]:
    conn = get_db()
    sql = "SELECT * FROM booking_categories WHERE gym_id=?"
    if enabled_only:
        sql += " AND is_enabled=1"
    sql += " ORDER BY sort_order, id"
    rows = conn.execute(sql, (gym_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_category(gym_id: int, category_id: int, data: dict, actor: dict) -> dict:
    is_enabled = 1 if data.get("is_enabled") in ("1", "on", "true", True) else 0
    try:
        capacity = max(1, int(data.get("capacity") or 1))
        slot_duration = max(15, int(data.get("slot_duration_mins") or 60))
    except ValueError:
        return {"success": False, "message": "Capacity and slot duration must be valid numbers."}
    start_time = (data.get("start_time") or "06:00").strip()
    end_time = (data.get("end_time") or "21:00").strip()
    try:
        if datetime.strptime(start_time, "%H:%M") >= datetime.strptime(end_time, "%H:%M"):
            return {"success": False, "message": "Start time must be before end time."}
    except ValueError:
        return {"success": False, "message": "Invalid start or end time format (use HH:MM)."}
    available_days = (data.get("available_days") or "Mon,Tue,Wed,Thu,Fri,Sat").strip()
    conn = get_db()
    conn.execute(
        """UPDATE booking_categories
           SET is_enabled=?, capacity=?, slot_duration_mins=?, start_time=?, end_time=?, available_days=?
           WHERE gym_id=? AND id=?""",
        (is_enabled, capacity, slot_duration, start_time, end_time, available_days, gym_id, category_id),
    )
    log_audit(gym_id, "booking_category.update", "booking_category", category_id,
              {"is_enabled": is_enabled, "capacity": capacity},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "message": "Booking category updated."}


def list_trainers(gym_id: int, active_only: bool = False) -> list[dict]:
    conn = get_db()
    sql = "SELECT * FROM trainers WHERE gym_id=?"
    if active_only:
        sql += " AND is_active=1"
    sql += " ORDER BY full_name"
    rows = conn.execute(sql, (gym_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_trainer(gym_id: int, data: dict, actor: dict) -> dict:
    name = (data.get("full_name") or "").strip()
    if len(name) < 2:
        return {"success": False, "message": "Trainer name is required."}
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO trainers (gym_id, full_name, specialty, phone, available_days, start_time, end_time, slot_duration_mins)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            gym_id, name, (data.get("specialty") or "").strip(),
            normalize_phone(data.get("phone")),
            (data.get("available_days") or "Mon,Tue,Wed,Thu,Fri,Sat").strip(),
            (data.get("start_time") or "06:00").strip(),
            (data.get("end_time") or "20:00").strip(),
            max(15, int(data.get("slot_duration_mins") or 60)),
        ),
    )
    tid = cur.lastrowid
    log_audit(gym_id, "trainer.create", "trainer", tid, {"full_name": name},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "trainer_id": tid, "message": f"Trainer {name} added."}


def toggle_trainer(gym_id: int, trainer_id: int, actor: dict) -> dict:
    conn = get_db()
    row = conn.execute("SELECT is_active, full_name FROM trainers WHERE gym_id=? AND id=?", (gym_id, trainer_id)).fetchone()
    if not row:
        conn.close()
        return {"success": False, "message": "Trainer not found."}
    nxt = 0 if row["is_active"] else 1
    conn.execute("UPDATE trainers SET is_active=? WHERE id=?", (nxt, trainer_id))
    log_audit(gym_id, "trainer.toggle", "trainer", trainer_id, {"is_active": nxt},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "is_active": nxt}


def list_classes(gym_id: int, active_only: bool = False) -> list[dict]:
    conn = get_db()
    sql = """SELECT c.*, t.full_name as trainer_name
             FROM classes c LEFT JOIN trainers t ON c.trainer_id = t.id
             WHERE c.gym_id=?"""
    if active_only:
        sql += " AND c.is_active=1"
    sql += " ORDER BY c.start_time, c.title"
    rows = conn.execute(sql, (gym_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_class(gym_id: int, data: dict, actor: dict) -> dict:
    title = (data.get("title") or "").strip()
    if len(title) < 2:
        return {"success": False, "message": "Class title is required."}
    trainer_id = int(data["trainer_id"]) if str(data.get("trainer_id", "")).isdigit() else None
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO classes (gym_id, title, description, trainer_id, day_of_week, start_time, end_time, capacity)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            gym_id, title, (data.get("description") or "").strip(), trainer_id,
            (data.get("day_of_week") or "Mon,Wed,Fri").strip(),
            (data.get("start_time") or "07:00").strip(),
            (data.get("end_time") or "08:00").strip(),
            max(1, int(data.get("capacity") or 15)),
        ),
    )
    cid = cur.lastrowid
    log_audit(gym_id, "class.create", "class", cid, {"title": title},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "class_id": cid, "message": f"Class '{title}' added."}


def toggle_class(gym_id: int, class_id: int, actor: dict) -> dict:
    conn = get_db()
    row = conn.execute("SELECT is_active FROM classes WHERE gym_id=? AND id=?", (gym_id, class_id)).fetchone()
    if not row:
        conn.close()
        return {"success": False, "message": "Class not found."}
    nxt = 0 if row["is_active"] else 1
    conn.execute("UPDATE classes SET is_active=? WHERE id=?", (nxt, class_id))
    log_audit(gym_id, "class.toggle", "class", class_id, {"is_active": nxt},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "is_active": nxt}


# ── Availability Calculation ─────────────────────────────────

def get_available_slots(gym_id: int, category_id: int, date_str: str, trainer_id: int | None = None, class_id: int | None = None) -> list[dict]:
    """Return available slots with remaining capacity for the given category/date/trainer/class."""
    try:
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return []
    today = gym_today()
    if target_date < today:
        return []
    day_name = DAY_NAMES[target_date.weekday()]
    now_hm = gym_now().strftime("%H:%M")

    conn = get_db()
    cat = conn.execute(
        "SELECT * FROM booking_categories WHERE gym_id=? AND id=? AND is_enabled=1",
        (gym_id, category_id),
    ).fetchone()
    if not cat:
        conn.close()
        return []

    results = []
    if cat["is_class"]:
        if class_id:
            classes = conn.execute(
                "SELECT c.*, t.full_name as trainer_name FROM classes c LEFT JOIN trainers t ON c.trainer_id=t.id WHERE c.gym_id=? AND c.id=? AND c.is_active=1",
                (gym_id, class_id),
            ).fetchall()
        else:
            classes = conn.execute(
                "SELECT c.*, t.full_name as trainer_name FROM classes c LEFT JOIN trainers t ON c.trainer_id=t.id WHERE c.gym_id=? AND c.is_active=1 ORDER BY c.start_time",
                (gym_id,),
            ).fetchall()
        for c in classes:
            allowed_days = {d.strip() for d in c["day_of_week"].split(",")}
            if day_name not in allowed_days:
                continue
            if target_date == today and c["start_time"] <= now_hm:
                continue
            booked = conn.execute(
                """SELECT COUNT(*) FROM bookings
                   WHERE gym_id=? AND class_id=? AND booking_date=? AND status IN ('pending','confirmed')""",
                (gym_id, c["id"], date_str),
            ).fetchone()[0]
            remaining = max(0, c["capacity"] - booked)
            if remaining > 0:
                results.append({
                    "start_time": c["start_time"],
                    "end_time": c["end_time"],
                    "capacity": c["capacity"],
                    "remaining": remaining,
                    "class_id": c["id"],
                    "class_title": c["title"],
                    "trainer_id": c["trainer_id"],
                    "trainer_name": c["trainer_name"] or "",
                })
    elif cat["requires_trainer"]:
        if not trainer_id:
            conn.close()
            return []
        trainer = conn.execute(
            "SELECT * FROM trainers WHERE gym_id=? AND id=? AND is_active=1", (gym_id, trainer_id)
        ).fetchone()
        if not trainer:
            conn.close()
            return []
        if day_name not in {d.strip() for d in trainer["available_days"].split(",")}:
            conn.close()
            return []
        for s_time, e_time in _generate_slots(trainer["start_time"], trainer["end_time"], trainer["slot_duration_mins"]):
            if target_date == today and s_time <= now_hm:
                continue
            booked = conn.execute(
                """SELECT COUNT(*) FROM bookings
                   WHERE gym_id=? AND trainer_id=? AND booking_date=? AND start_time=? AND status IN ('pending','confirmed')""",
                (gym_id, trainer_id, date_str, s_time),
            ).fetchone()[0]
            if booked == 0:
                results.append({
                    "start_time": s_time,
                    "end_time": e_time,
                    "capacity": 1,
                    "remaining": 1,
                    "trainer_id": trainer_id,
                    "trainer_name": trainer["full_name"],
                })
    else:
        if day_name not in {d.strip() for d in cat["available_days"].split(",")}:
            conn.close()
            return []
        for s_time, e_time in _generate_slots(cat["start_time"], cat["end_time"], cat["slot_duration_mins"]):
            if target_date == today and s_time <= now_hm:
                continue
            booked = conn.execute(
                """SELECT COUNT(*) FROM bookings
                   WHERE gym_id=? AND category_id=? AND booking_date=? AND start_time=? AND status IN ('pending','confirmed')""",
                (gym_id, category_id, date_str, s_time),
            ).fetchone()[0]
            remaining = max(0, cat["capacity"] - booked)
            if remaining > 0:
                results.append({
                    "start_time": s_time,
                    "end_time": e_time,
                    "capacity": cat["capacity"],
                    "remaining": remaining,
                })

    conn.close()
    return results


# ── Create / Update / Cancel Bookings ────────────────────────

def create_booking(
    gym_id: int,
    customer_name: str,
    phone: str,
    category_id: int,
    booking_date: str,
    start_time: str,
    trainer_id: int | None = None,
    class_id: int | None = None,
    member_id: int | None = None,
    notes: str = "",
    actor: dict | None = None,
    notify_whatsapp: bool = True,
) -> dict:
    customer_name = (customer_name or "").strip()
    clean_phone = normalize_phone(phone)
    if len(customer_name) < 2 or not clean_phone:
        return {"success": False, "message": "Valid name and phone number are required."}

    try:
        target_date = datetime.strptime(booking_date, "%Y-%m-%d").date()
    except ValueError:
        return {"success": False, "message": "Invalid booking date."}
    today = gym_today()
    if target_date < today:
        return {"success": False, "message": "Cannot book a date in the past."}
    if start_time:
        try:
            datetime.strptime(start_time.strip(), "%H:%M")
            start_time = start_time.strip()
        except ValueError:
            return {"success": False, "message": "Invalid start time format (use HH:MM)."}
        if target_date == today and start_time <= gym_now().strftime("%H:%M"):
            return {"success": False, "message": "Cannot book a time slot that has already passed today."}

    settings = get_settings(gym_id)
    status = "confirmed" if settings.get("auto_confirm_bookings", 1) else "pending"

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cat = conn.execute(
            "SELECT * FROM booking_categories WHERE gym_id=? AND id=? AND is_enabled=1",
            (gym_id, category_id),
        ).fetchone()
        if not cat:
            conn.rollback()
            return {"success": False, "message": "Selected booking category is not available."}

        day_name = DAY_NAMES[target_date.weekday()]
        end_time = ""
        resolved_trainer_id = trainer_id
        resolved_class_id = class_id

        if cat["is_class"]:
            if not class_id:
                conn.rollback()
                return {"success": False, "message": "Please select a group class."}
            cls = conn.execute(
                "SELECT * FROM classes WHERE gym_id=? AND id=? AND is_active=1", (gym_id, class_id)
            ).fetchone()
            if not cls or day_name not in {d.strip() for d in cls["day_of_week"].split(",")}:
                conn.rollback()
                return {"success": False, "message": "Selected class is not scheduled on this day."}
            start_time = cls["start_time"]
            end_time = cls["end_time"]
            resolved_trainer_id = cls["trainer_id"]
            booked_cnt = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND class_id=? AND booking_date=? AND status IN ('pending','confirmed')",
                (gym_id, class_id, booking_date),
            ).fetchone()[0]
            if booked_cnt >= cls["capacity"]:
                conn.rollback()
                return {"success": False, "message": "This class is full for the selected date."}
        elif cat["requires_trainer"]:
            if not trainer_id:
                conn.rollback()
                return {"success": False, "message": "Please select a trainer."}
            trainer = conn.execute(
                "SELECT * FROM trainers WHERE gym_id=? AND id=? AND is_active=1", (gym_id, trainer_id)
            ).fetchone()
            if not trainer or day_name not in {d.strip() for d in trainer["available_days"].split(",")}:
                conn.rollback()
                return {"success": False, "message": "Trainer is not available on this date."}
            conflict = conn.execute(
                "SELECT id FROM bookings WHERE gym_id=? AND trainer_id=? AND booking_date=? AND start_time=? AND status IN ('pending','confirmed')",
                (gym_id, trainer_id, booking_date, start_time),
            ).fetchone()
            if conflict:
                conn.rollback()
                return {"success": False, "message": "This trainer slot is already booked. Please choose another time."}
            dur = trainer["slot_duration_mins"]
            end_dt = datetime.strptime(start_time, "%H:%M") + timedelta(minutes=dur)
            end_time = end_dt.strftime("%H:%M")
        else:
            if day_name not in {d.strip() for d in cat["available_days"].split(",")}:
                conn.rollback()
                return {"success": False, "message": "This booking category is closed on the selected day."}
            booked_cnt = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND category_id=? AND booking_date=? AND start_time=? AND status IN ('pending','confirmed')",
                (gym_id, category_id, booking_date, start_time),
            ).fetchone()[0]
            if booked_cnt >= cat["capacity"]:
                conn.rollback()
                return {"success": False, "message": "This time slot has reached full capacity."}
            dur = cat["slot_duration_mins"]
            end_dt = datetime.strptime(start_time, "%H:%M") + timedelta(minutes=dur)
            end_time = end_dt.strftime("%H:%M")

        # Prevent duplicate same-phone same-date same-slot active booking
        dup_same = conn.execute(
            """SELECT id FROM bookings
               WHERE gym_id=? AND phone=? AND category_id=? AND booking_date=? AND start_time=? AND status IN ('pending','confirmed')""",
            (gym_id, clean_phone, category_id, booking_date, start_time),
        ).fetchone()
        if dup_same:
            conn.rollback()
            return {"success": False, "message": "You already have a booking for this exact slot."}

        # Link to existing member by phone if member_id not explicitly passed
        if member_id is None:
            m_row = conn.execute("SELECT id FROM members WHERE gym_id=? AND phone=?", (gym_id, clean_phone)).fetchone()
            if m_row:
                member_id = m_row["id"]

        booking_code = next_code(conn, "bookings", "booking_code", "BK", gym_id, pad=6)
        cur = conn.execute(
            """INSERT INTO bookings (
                   gym_id, booking_code, member_id, customer_name, phone, category_id,
                   trainer_id, class_id, booking_date, start_time, end_time, status, notes
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gym_id, booking_code, member_id, customer_name, clean_phone, category_id,
                resolved_trainer_id, resolved_class_id, booking_date, start_time, end_time, status, (notes or "").strip(),
            ),
        )
        bid = cur.lastrowid
        log_audit(
            gym_id, "booking.create", "booking", bid,
            {"booking_code": booking_code, "category": cat["name"], "date": booking_date, "time": start_time, "status": status},
            actor_user_id=actor["id"] if actor else None,
            actor_label=actor["full_name"] if actor else "customer",
            conn=conn,
        )
        conn.commit()
        cat_name = cat["name"]
        extra_line = ""
        if resolved_class_id:
            c_row = conn.execute("SELECT title FROM classes WHERE id=?", (resolved_class_id,)).fetchone()
            if c_row:
                extra_line = f"Class: {c_row['title']}\n"
        if resolved_trainer_id:
            t_row = conn.execute("SELECT full_name FROM trainers WHERE id=?", (resolved_trainer_id,)).fetchone()
            if t_row:
                extra_line += f"Trainer: {t_row['full_name']}\n"
    except Exception as exc:
        conn.rollback()
        logger.exception("create_booking failed")
        return {"success": False, "message": f"Booking failed: {exc}"}
    finally:
        conn.close()

    if notify_whatsapp:
        try:
            from services.settings_service import get_gym
            from services.whatsapp_service import send_and_log_whatsapp
            gym_name = get_gym(gym_id).get("name", "GymFlow")
            msg = (
                f"Booking {status.upper()} — {gym_name}\n\n"
                f"Booking ID: {booking_code}\n"
                f"Category: {cat_name}\n"
                f"{extra_line}"
                f"Date: {booking_date}\n"
                f"Time: {start_time} - {end_time}\n\n"
                f"To cancel (subject to cutoff), reply: CANCEL {booking_code}\n"
                "Note: Bookings do not activate paid memberships."
            )
            send_and_log_whatsapp(gym_id, clean_phone, msg, member_id=member_id, message_type="booking_confirm")
        except Exception as exc:
            logger.warning("Booking WhatsApp notification failed: %s", exc)

    return {
        "success": True,
        "booking_id": bid,
        "booking_code": booking_code,
        "status": status,
        "category_name": cat_name,
        "booking_date": booking_date,
        "start_time": start_time,
        "end_time": end_time,
        "message": f"Booking {booking_code} is {status}.",
    }


def can_member_cancel(gym_id: int, booking: dict) -> tuple[bool, str]:
    if booking["status"] not in ("pending", "confirmed"):
        return False, "Only pending or confirmed bookings can be cancelled."
    settings = get_settings(gym_id)
    cutoff_hrs = settings.get("booking_cancel_cutoff_hours", 2)
    tz = ZoneInfo(Config.TIMEZONE)
    start_dt = datetime.strptime(f"{booking['booking_date']} {booking['start_time']}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    now_dt = gym_now()
    if start_dt - now_dt < timedelta(hours=cutoff_hrs):
        return False, f"Cancellations must be made at least {cutoff_hrs} hour(s) before the start time."
    return True, ""


def cancel_booking(
    gym_id: int,
    booking_id: int,
    cancelled_by: str = "staff",
    reason: str = "",
    actor: dict | None = None,
    enforce_cutoff: bool = False,
    notify_whatsapp: bool = True,
) -> dict:
    conn = get_db()
    b = conn.execute(
        """SELECT b.*, bc.name as category_name
           FROM bookings b JOIN booking_categories bc ON b.category_id=bc.id
           WHERE b.gym_id=? AND b.id=?""",
        (gym_id, booking_id),
    ).fetchone()
    if not b:
        conn.close()
        return {"success": False, "message": "Booking not found."}
    b_dict = dict(b)
    if b_dict["status"] not in ("pending", "confirmed"):
        conn.close()
        return {"success": False, "message": f"Cannot cancel a {b_dict['status']} booking."}
    if enforce_cutoff:
        allowed, msg = can_member_cancel(gym_id, b_dict)
        if not allowed:
            conn.close()
            return {"success": False, "message": msg}

    conn.execute(
        """UPDATE bookings SET status='cancelled', cancelled_by=?, cancellation_reason=?, cancelled_at=CURRENT_TIMESTAMP
           WHERE id=?""",
        (cancelled_by, (reason or "").strip(), booking_id),
    )
    log_audit(
        gym_id, "booking.cancel", "booking", booking_id,
        {"booking_code": b_dict["booking_code"], "cancelled_by": cancelled_by, "reason": reason},
        actor_user_id=actor["id"] if actor else None,
        actor_label=actor["full_name"] if actor else cancelled_by,
        conn=conn,
    )
    conn.commit()
    conn.close()

    if notify_whatsapp:
        try:
            from services.settings_service import get_gym
            from services.whatsapp_service import send_and_log_whatsapp
            gym_name = get_gym(gym_id).get("name", "GymFlow")
            msg = (
                f"Booking Cancelled — {gym_name}\n\n"
                f"Booking ID: {b_dict['booking_code']}\n"
                f"Category: {b_dict['category_name']}\n"
                f"Date: {b_dict['booking_date']} @ {b_dict['start_time']}\n"
                f"Cancelled by: {cancelled_by}\n\n"
                "Reply BOOKINGS anytime to view remaining upcoming bookings."
            )
            send_and_log_whatsapp(gym_id, b_dict["phone"], msg, member_id=b_dict["member_id"], message_type="booking_cancel")
        except Exception as exc:
            logger.warning("Cancel notification failed: %s", exc)

    return {"success": True, "booking_code": b_dict["booking_code"], "message": "Booking cancelled."}


def update_booking_status(gym_id: int, booking_id: int, new_status: str, actor: dict) -> dict:
    if new_status not in ("confirmed", "completed", "rejected", "cancelled"):
        return {"success": False, "message": "Invalid booking status."}
    if new_status == "cancelled":
        return cancel_booking(gym_id, booking_id, cancelled_by=actor["full_name"], actor=actor)
    conn = get_db()
    cur = conn.execute(
        "UPDATE bookings SET status=? WHERE gym_id=? AND id=?", (new_status, gym_id, booking_id)
    )
    if cur.rowcount == 0:
        conn.close()
        return {"success": False, "message": "Booking not found."}
    log_audit(gym_id, f"booking.{new_status}", "booking", booking_id, {"status": new_status},
              actor_user_id=actor["id"], actor_label=actor["full_name"], conn=conn)
    conn.commit()
    conn.close()
    return {"success": True, "message": f"Booking marked as {new_status}."}


def list_bookings(
    gym_id: int,
    date_str: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    category_id: int | None = None,
    trainer_id: int | None = None,
    status: str | None = None,
    search: str | None = None,
    member_id: int | None = None,
    phone: str | None = None,
) -> list[dict]:
    conn = get_db()
    query = """SELECT b.*, bc.name as category_name, t.full_name as trainer_name,
                      c.title as class_title, m.member_code
               FROM bookings b
               JOIN booking_categories bc ON b.category_id = bc.id
               LEFT JOIN trainers t ON b.trainer_id = t.id
               LEFT JOIN classes c ON b.class_id = c.id
               LEFT JOIN members m ON b.member_id = m.id
               WHERE b.gym_id=?"""
    params: list = [gym_id]
    if date_str:
        query += " AND b.booking_date=?"
        params.append(date_str)
    if start_date:
        query += " AND b.booking_date>=?"
        params.append(start_date)
    if end_date:
        query += " AND b.booking_date<=?"
        params.append(end_date)
    if category_id:
        query += " AND b.category_id=?"
        params.append(category_id)
    if trainer_id:
        query += " AND b.trainer_id=?"
        params.append(trainer_id)
    if status:
        query += " AND b.status=?"
        params.append(status)
    if member_id:
        query += " AND b.member_id=?"
        params.append(member_id)
    if phone:
        query += " AND b.phone=?"
        params.append(normalize_phone(phone))
    if search:
        s = f"%{search.strip()}%"
        query += " AND (b.booking_code LIKE ? OR b.customer_name LIKE ? OR b.phone LIKE ?)"
        params.extend([s, s, s])
    query += " ORDER BY b.booking_date DESC, b.start_time DESC, b.id DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _csv_safe(val):
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ("=", "@", "\t", "\r"):
        return "'" + s
    if s and s[0] in ("+", "-") and not s[1:].replace(" ", "").isdigit():
        return "'" + s
    return s


def export_bookings_csv(bookings: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Booking ID", "Member ID", "Customer", "Phone", "Category", "Trainer", "Class", "Date", "Start", "End", "Status", "Notes"])
    for b in bookings:
        writer.writerow([
            _csv_safe(b["booking_code"]), _csv_safe(b.get("member_code") or ""), _csv_safe(b["customer_name"]), _csv_safe(b["phone"]),
            _csv_safe(b["category_name"]), _csv_safe(b.get("trainer_name") or ""), _csv_safe(b.get("class_title") or ""),
            _csv_safe(b["booking_date"]), _csv_safe(b["start_time"]), _csv_safe(b["end_time"]), _csv_safe(b["status"]), _csv_safe(b.get("notes") or ""),
        ])
    return out.getvalue()
