import csv
import io
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from config import Config
from db.connection import get_db
from services.session_service import clear_session

logger = logging.getLogger(__name__)


def _today():
    return datetime.now(ZoneInfo(Config.TIMEZONE)).date()


def get_dashboard_stats():
    db = get_db()
    today_date = _today()
    today = today_date.strftime("%Y-%m-%d")
    tomorrow = (today_date + timedelta(days=1)).strftime("%Y-%m-%d")

    today_count = db.execute(
        "SELECT COUNT(*) as c FROM appointments WHERE appointment_date=? AND status='booked'", (today,)
    ).fetchone()["c"]
    tomorrow_count = db.execute(
        "SELECT COUNT(*) as c FROM appointments WHERE appointment_date=? AND status='booked'", (tomorrow,)
    ).fetchone()["c"]
    patient_count = db.execute("SELECT COUNT(*) as c FROM patients").fetchone()["c"]
    doctor_count = db.execute("SELECT COUNT(*) as c FROM doctors").fetchone()["c"]
    db.close()

    return {
        "today": today_count,
        "tomorrow": tomorrow_count,
        "patients": patient_count,
        "doctors": doctor_count,
    }


def get_appointments_for_date(date_str):
    db = get_db()
    rows = db.execute(
        """SELECT a.id, a.token_number, a.patient_name, a.patient_phone,
                  d.name as doctor_name, d.department, a.slot_time, a.status
           FROM appointments a JOIN doctors d ON a.doctor_id=d.id
           WHERE a.appointment_date=?
           ORDER BY a.token_number""",
        (date_str,),
    ).fetchall()
    db.close()
    return [dict(r) for r in rows]


def get_all_appointments(date=None, doctor_id=None, department=None, status=None):
    db = get_db()
    query = """SELECT a.id, a.token_number, a.patient_name, a.patient_phone,
                      d.name as doctor_name, d.department, d.id as doctor_id,
                      a.appointment_date, a.slot_time, a.status
               FROM appointments a JOIN doctors d ON a.doctor_id=d.id
               WHERE 1=1"""
    params = []
    if date:
        query += " AND a.appointment_date=?"
        params.append(date)
    if doctor_id:
        query += " AND a.doctor_id=?"
        params.append(doctor_id)
    if department:
        query += " AND d.department=?"
        params.append(department)
    if status:
        query += " AND a.status=?"
        params.append(status)
    query += " ORDER BY a.appointment_date DESC, a.token_number"
    rows = db.execute(query, params).fetchall()
    db.close()
    return [dict(r) for r in rows]


def cancel_appointment(appt_id):
    db = get_db()
    appt = db.execute(
        """SELECT a.patient_phone, a.appointment_date, a.slot_time, d.name as doctor_name
           FROM appointments a JOIN doctors d ON a.doctor_id = d.id
           WHERE a.id=?""",
        (appt_id,),
    ).fetchone()

    db.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (appt_id,))
    db.commit()
    db.close()

    if appt:
        # Preserved V2.0 bugfix: reset patient's chatbot session
        clear_session(appt["patient_phone"])
        try:
            from services.whatsapp_service import send_whatsapp
            date_str = datetime.strptime(appt["appointment_date"], "%Y-%m-%d").strftime("%a, %d %b")
            msg = (
                f"*Appointment Cancelled*\n\n"
                f"We apologize, but your appointment with *{appt['doctor_name']}* on "
                f"*{date_str}* at *{appt['slot_time']}* has been cancelled by the hospital.\n\n"
                "Type *hi* to start booking a new appointment."
            )
            send_whatsapp(appt["patient_phone"], msg)
        except Exception as exc:
            logger.error("Admin cancel notification error: %s", exc)


def complete_appointment(appt_id):
    db = get_db()
    db.execute("UPDATE appointments SET status='completed' WHERE id=?", (appt_id,))
    db.commit()
    db.close()


def get_all_doctors():
    db = get_db()
    doctors = db.execute("SELECT * FROM doctors ORDER BY department, name").fetchall()
    result = []
    for d in doctors:
        doc = dict(d)
        leaves = db.execute(
            "SELECT id, leave_date, reason FROM doctor_leaves WHERE doctor_id=? ORDER BY leave_date",
            (d["id"],),
        ).fetchall()
        doc["leaves"] = [dict(l) for l in leaves]
        result.append(doc)
    db.close()
    return result


def mark_doctor_leave(doctor_id, leave_date, reason=""):
    db = get_db()
    phones_to_clear = []
    notifications = []
    try:
        db.execute(
            "INSERT OR IGNORE INTO doctor_leaves (doctor_id, leave_date, reason) VALUES (?,?,?)",
            (doctor_id, leave_date, reason),
        )
        appts = db.execute(
            """SELECT a.id, a.patient_phone, a.slot_time, d.name as doctor_name
               FROM appointments a JOIN doctors d ON a.doctor_id = d.id
               WHERE a.doctor_id=? AND a.appointment_date=? AND a.status='booked'""",
            (doctor_id, leave_date),
        ).fetchall()

        date_str = datetime.strptime(leave_date, "%Y-%m-%d").strftime("%a, %d %b")
        for appt in appts:
            db.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (appt["id"],))
            phones_to_clear.append(appt["patient_phone"])
            notifications.append((
                appt["patient_phone"],
                (
                    f"*Emergency Appointment Cancellation*\n\n"
                    f"We apologize, but your appointment with *{appt['doctor_name']}* on "
                    f"*{date_str}* at *{appt['slot_time']}* has been cancelled because the doctor had to take an emergency leave.\n\n"
                    "Type *hi* to start booking a new appointment."
                ),
            ))

        db.commit()
        success = True
    except Exception as exc:
        db.rollback()
        logger.error("mark_doctor_leave error: %s", exc)
        success = False
    finally:
        db.close()

    # Preserved V2.0 bugfix: clear sessions AFTER committing leave + cancellation
    for phone in phones_to_clear:
        clear_session(phone)

    if notifications:
        from services.whatsapp_service import send_whatsapp
        for phone, msg in notifications:
            try:
                send_whatsapp(phone, msg)
            except Exception as exc:
                logger.error("Leave auto-cancel notification error for %s: %s", phone, exc)

    return success


def remove_doctor_leave(leave_id):
    db = get_db()
    db.execute("DELETE FROM doctor_leaves WHERE id=?", (leave_id,))
    db.commit()
    db.close()


def get_all_patients(search=None):
    db = get_db()
    if search:
        rows = db.execute(
            """SELECT p.id, p.name, p.phone, p.created_at,
                      COUNT(a.id) as total_appts,
                      MAX(a.appointment_date) as last_appt
               FROM patients p LEFT JOIN appointments a ON p.phone=a.patient_phone
               WHERE p.name LIKE ? OR p.phone LIKE ?
               GROUP BY p.id ORDER BY p.created_at DESC""",
            (f"%{search}%", f"%{search}%"),
        ).fetchall()
    else:
        rows = db.execute(
            """SELECT p.id, p.name, p.phone, p.created_at,
                      COUNT(a.id) as total_appts,
                      MAX(a.appointment_date) as last_appt
               FROM patients p LEFT JOIN appointments a ON p.phone=a.patient_phone
               GROUP BY p.id ORDER BY p.created_at DESC"""
        ).fetchall()
    db.close()
    return [dict(r) for r in rows]


def get_analytics_data():
    db = get_db()
    today = _today()
    thirty_days_ago = (today - timedelta(days=30)).strftime("%Y-%m-%d")
    today_str = today.strftime("%Y-%m-%d")

    daily = db.execute(
        """SELECT appointment_date, COUNT(*) as count
           FROM appointments
           WHERE appointment_date >= ? AND appointment_date <= ? AND status != 'cancelled'
           GROUP BY appointment_date ORDER BY appointment_date""",
        (thirty_days_ago, today_str),
    ).fetchall()

    by_dept = db.execute(
        """SELECT d.department, COUNT(*) as count
           FROM appointments a JOIN doctors d ON a.doctor_id=d.id
           WHERE a.status != 'cancelled'
           GROUP BY d.department ORDER BY count DESC"""
    ).fetchall()

    by_doctor = db.execute(
        """SELECT d.name, COUNT(*) as count
           FROM appointments a JOIN doctors d ON a.doctor_id=d.id
           WHERE a.status != 'cancelled'
           GROUP BY d.name ORDER BY count DESC"""
    ).fetchall()

    this_month = today.strftime("%Y-%m")
    month_total = db.execute(
        "SELECT COUNT(*) as c FROM appointments WHERE appointment_date LIKE ? AND status != 'cancelled'",
        (f"{this_month}%",),
    ).fetchone()["c"]

    busiest_day_row = db.execute(
        """SELECT appointment_date, COUNT(*) as count
           FROM appointments WHERE status != 'cancelled'
           GROUP BY appointment_date ORDER BY count DESC LIMIT 1"""
    ).fetchone()

    busiest_doctor_row = db.execute(
        """SELECT d.name, COUNT(*) as count
           FROM appointments a JOIN doctors d ON a.doctor_id=d.id
           WHERE a.status != 'cancelled'
           GROUP BY d.name ORDER BY count DESC LIMIT 1"""
    ).fetchone()

    db.close()
    return {
        "daily": [dict(r) for r in daily],
        "by_dept": [dict(r) for r in by_dept],
        "by_doctor": [dict(r) for r in by_doctor],
        "month_total": month_total,
        "busiest_day": dict(busiest_day_row) if busiest_day_row else None,
        "busiest_doctor": dict(busiest_doctor_row) if busiest_doctor_row else None,
    }


def export_csv(appointments):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Token", "Patient Name", "Phone", "Doctor", "Department", "Date", "Time", "Status"])
    for a in appointments:
        writer.writerow([
            a["token_number"],
            a["patient_name"],
            a["patient_phone"],
            a["doctor_name"],
            a["department"],
            a["appointment_date"],
            a["slot_time"],
            a["status"],
        ])
    output.seek(0)
    return output.getvalue()
