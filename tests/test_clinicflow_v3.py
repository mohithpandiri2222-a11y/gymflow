import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ["DISABLE_APP_SCHEDULER"] = "true"
os.environ["ADMIN_PASSWORD"] = "TestStrongPass!123"
os.environ["SECRET_KEY"] = "test-secret-key-for-v3-tests"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["TWILIO_WHATSAPP_FROM"] = ""
os.environ["ADMIN_PHONE"] = "+919999999999"

from config import Config
from db.connection import get_db, init_db, normalize_phone
from services.chatbot_service import handle_message
from services.session_service import get_session, set_session
from services.whatsapp_service import format_whatsapp_address, is_whatsapp_configured
from admin_dashboard import services as admin_svc
from jobs.appointment_reminder import send_appointment_reminders
import app as app_module


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token missing from HTML form"
    return m.group(1)


class ClinicFlowV3Tests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cf_v3_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.app = app_module.create_app(start_scheduler=False, db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _login(self):
        r = self.client.get("/admin/login")
        self.assertEqual(r.status_code, 200)
        csrf = _extract_csrf(r.get_data(as_text=True))
        return self.client.post(
            "/admin/login",
            data={"password": "TestStrongPass!123", "csrf_token": csrf},
            follow_redirects=False,
        )

    def test_health_check(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")

    def test_clean_db_and_foreign_keys(self):
        conn = get_db(self.db_path)
        fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(fk_on, 1)
        doc_count = conn.execute("SELECT COUNT(*) FROM doctors").fetchone()[0]
        self.assertEqual(doc_count, 6)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO appointments (patient_phone, doctor_id, appointment_date, slot_time) VALUES ('+91123', 9999, '2026-12-20', '09:00')"
            )
        conn.close()

    def test_existing_v2_db_migration(self):
        backup = os.path.join(os.path.dirname(os.path.dirname(__file__)), "backups", "hospital_v2_backup.db")
        if not os.path.exists(backup):
            self.skipTest("V2 backup DB not present")
        migrated_path = os.path.join(self.tmpdir, "migrated.db")
        shutil.copy2(backup, migrated_path)

        before = sqlite3.connect(migrated_path)
        before_patients = before.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
        before_appts = before.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
        before_doctors = before.execute("SELECT COUNT(*) FROM doctors").fetchone()[0]
        before.close()

        init_db(migrated_path)

        after = sqlite3.connect(migrated_path)
        self.assertEqual(after.execute("SELECT COUNT(*) FROM doctors").fetchone()[0], before_doctors)
        self.assertEqual(after.execute("SELECT COUNT(*) FROM appointments").fetchone()[0], before_appts)
        self.assertGreaterEqual(after.execute("SELECT COUNT(*) FROM patients").fetchone()[0], 1)
        prefixed = after.execute(
            "SELECT COUNT(*) FROM appointments WHERE LOWER(patient_phone) LIKE 'whatsapp:%'"
        ).fetchone()[0]
        self.assertEqual(prefixed, 0)
        prefixed_sessions = after.execute(
            "SELECT COUNT(*) FROM sessions WHERE LOWER(phone) LIKE 'whatsapp:%'"
        ).fetchone()[0]
        self.assertEqual(prefixed_sessions, 0)
        after.close()

    def test_phone_normalization_and_lazy_whatsapp(self):
        self.assertEqual(normalize_phone("whatsapp:+919876543210"), "+919876543210")
        self.assertEqual(normalize_phone("whatsapp:whatsapp:+919876543210"), "+919876543210")
        self.assertEqual(format_whatsapp_address("whatsapp:+919876543210"), "whatsapp:+919876543210")
        self.assertFalse(is_whatsapp_configured())

    def test_auth_csrf_and_secret_login_disabled(self):
        # Unauthenticated redirects to login
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        # Secret login disabled by default
        self.assertEqual(self.client.get("/admin/secret-secret-abc123").status_code, 404)
        # Missing CSRF rejected
        r = self.client.post("/admin/login", data={"password": "TestStrongPass!123"})
        self.assertEqual(r.status_code, 400)
        # Wrong password rejected
        r = self.client.get("/admin/login")
        csrf = _extract_csrf(r.get_data(as_text=True))
        r = self.client.post("/admin/login", data={"password": "wrong", "csrf_token": csrf})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Invalid password", r.get_data(as_text=True))
        # Valid login succeeds
        r = self._login()
        self.assertEqual(r.status_code, 302)
        # All admin views load
        for path in ("/admin/", "/admin/appointments", "/admin/doctors", "/admin/analytics", "/admin/patients", "/admin/export-csv"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, f"Failed GET {path}")

    def test_deterministic_chatbot_booking_and_cancel(self):
        phone = "whatsapp:+919876500001"
        # Unknown message in start state goes to deterministic welcome (NO AI)
        r = handle_message(phone, "I have a mild headache")
        self.assertIn("Select Department", r)
        # Pick dept 1 -> doctor 1 -> date 1 -> slot 1 -> name
        r = handle_message(phone, "1")
        self.assertIn("Choose your doctor", r)
        r = handle_message(phone, "1")
        self.assertIn("Choose appointment date", r)
        r = handle_message(phone, "1")
        self.assertIn("Available time slots", r)
        r = handle_message(phone, "1")
        self.assertIn("full name", r.lower())
        r = handle_message(phone, "Rahul Kumar")
        self.assertIn("Appointment Confirmed", r)
        # Status check
        r = handle_message(phone, "status")
        self.assertIn("Your Upcoming Appointment", r)
        # Cancel check
        r = handle_message(phone, "cancel")
        self.assertIn("cancelled", r.lower())

    def test_preserved_v2_clear_session_bugfixes(self):
        phone = "+919876500002"
        handle_message(phone, "hi")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "Anita Rao")

        conn = get_db(self.db_path)
        appt = conn.execute("SELECT id, doctor_id, appointment_date FROM appointments WHERE patient_phone=?", (phone,)).fetchone()
        conn.close()
        self.assertIsNotNone(appt)

        # Simulate stale session before admin cancel
        set_session(phone, "choose_date", {"stale": True})
        with patch("services.whatsapp_service.send_whatsapp") as mock_send:
            admin_svc.cancel_appointment(appt["id"])
            self.assertEqual(get_session(phone)["step"], "start")
            self.assertTrue(mock_send.called)

        # Now book another and verify mark_doctor_leave also clears session
        handle_message(phone, "hi")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "1")
        handle_message(phone, "Vikram Nair")
        conn = get_db(self.db_path)
        appt2 = conn.execute(
            "SELECT doctor_id, appointment_date FROM appointments WHERE patient_phone=? AND status='booked'", (phone,)
        ).fetchone()
        conn.close()
        set_session(phone, "choose_slot", {"stale": True})
        with patch("services.whatsapp_service.send_whatsapp") as mock_send:
            ok = admin_svc.mark_doctor_leave(appt2["doctor_id"], appt2["appointment_date"], "Emergency")
            self.assertTrue(ok)
            self.assertEqual(get_session(phone)["step"], "start")
            self.assertTrue(mock_send.called)

    def test_reminder_job_and_webhook(self):
        tomorrow = (datetime.now(ZoneInfo(Config.TIMEZONE)).date() + timedelta(days=1)).strftime("%Y-%m-%d")
        conn = get_db(self.db_path)
        conn.execute(
            "INSERT INTO appointments (patient_phone, patient_name, doctor_id, appointment_date, slot_time, token_number, status) VALUES (?, ?, 1, ?, '09:00', 1, 'booked')",
            ("+919876500003", "Suresh", tomorrow),
        )
        conn.commit()
        conn.close()

        with patch("jobs.appointment_reminder.send_whatsapp") as mock_send:
            send_appointment_reminders()
            self.assertGreaterEqual(mock_send.call_count, 1)
            # First call phone must NOT start with double whatsapp:
            first_phone = mock_send.call_args_list[0][0][0]
            self.assertFalse(first_phone.startswith("whatsapp:whatsapp:"))

        with patch("routes.webhook_routes.send_whatsapp") as mock_send:
            res = self.client.post("/whatsapp-webhook", data={"From": "whatsapp:+919876500004", "Body": "hi"})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(mock_send.called)

    def test_apscheduler_python314_compatibility(self):
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler()
        sched.add_job(lambda: None, "interval", hours=1, id="smoke")
        sched.start()
        self.assertTrue(sched.running)
        sched.shutdown(wait=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
