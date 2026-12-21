import os
import re
import shutil
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ["DISABLE_APP_SCHEDULER"] = "true"
os.environ["SECRET_KEY"] = "wa-test-secret"
os.environ["OWNER_EMAIL"] = "owner@gymflow.test"
os.environ["OWNER_PASSWORD"] = "OwnerPass!123"
os.environ["WHATSAPP_ENABLED"] = "true"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["TWILIO_WHATSAPP_FROM"] = ""
os.environ["TWILIO_WEBHOOK_URL"] = "https://example.ngrok-free.app/whatsapp-webhook"
os.environ["TWILIO_VALIDATE_SIGNATURE"] = "true"

import app as app_module
from config import Config
from db.connection import get_db, get_default_gym_id, gym_today
from services.booking_service import cancel_booking, create_booking, list_categories, list_classes, list_trainers
from services.member_service import get_full_member_profile, register_member
from services.membership_service import list_plans
from services.payment_service import record_payment_and_activate
from services.reminder_service import run_expiry_reminders, run_inactivity_reminders
from services.whatsapp_bot_service import handle_whatsapp_command
from services.whatsapp_service import (
    get_whatsapp_health,
    reset_twilio_client,
    retry_failed_messages,
    retry_message_by_id,
    send_and_log_whatsapp,
    send_test_whatsapp,
    update_delivery_status,
)


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token missing"
    return m.group(1)


class WhatsAppIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="gf_wa_test_")
        self.db_path = os.path.join(self.tmpdir, "gymflow.db")
        # Default to unconfigured cleanly for each test
        Config.WHATSAPP_ENABLED = True
        Config.TWILIO_SID = ""
        Config.TWILIO_TOKEN = ""
        Config.TWILIO_FROM = ""
        Config.TWILIO_WEBHOOK_URL = "https://example.ngrok-free.app/whatsapp-webhook"
        Config.TWILIO_VALIDATE_SIGNATURE = True
        reset_twilio_client()
        self.app = app_module.create_app(start_bg_scheduler=False, db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.gid = get_default_gym_id()
        self.owner = {"id": 1, "full_name": "Owner", "role": "owner", "gym_id": self.gid}

    def tearDown(self):
        reset_twilio_client()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _enable_fake_twilio(self, mock_client=None):
        Config.TWILIO_SID = "AC" + "0" * 32
        Config.TWILIO_TOKEN = "fake-token-for-unit-tests"
        Config.TWILIO_FROM = "whatsapp:+14155238886"
        reset_twilio_client()
        return mock_client or MagicMock()

    # 1. Missing config
    def test_01_missing_configuration_skips_honestly(self):
        health = get_whatsapp_health(self.gid)
        self.assertFalse(health["configured"])
        self.assertEqual(health["label"], "NOT CONFIGURED")
        self.assertIn("TWILIO_ACCOUNT_SID", health["missing_vars"])

        res = send_and_log_whatsapp(self.gid, "+919876500001", "Hello", message_type="general")
        self.assertEqual(res["status"], "skipped")
        self.assertIsNone(res["sid"])

        test_res = send_test_whatsapp(self.gid, "+919876500001", actor=self.owner)
        self.assertFalse(test_res["success"])
        self.assertIn("NOT CONFIGURED", test_res["message"])

    # 2. Successful mocked outgoing message
    def test_02_successful_mocked_outgoing_message(self):
        fake = self._enable_fake_twilio()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_MOCK_001")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            res = send_and_log_whatsapp(self.gid, "+919876500002", "Test body", message_type="general")
        self.assertEqual(res["status"], "sent")
        self.assertEqual(res["sid"], "SM_MOCK_001")
        # Ensure status_callback attached automatically
        kwargs = fake.messages.create.call_args.kwargs
        self.assertEqual(kwargs["status_callback"], "https://example.ngrok-free.app/whatsapp-status")
        # Must NOT be marked delivered before Twilio callback
        h = get_whatsapp_health(self.gid)
        self.assertEqual(h["total_sent"], 1)
        self.assertEqual(h["delivered"], 0)

    # 3. Failed outgoing message (temporary vs permanent + credential scrubbing)
    def test_03_failed_outgoing_message_and_scrubbing(self):
        fake = self._enable_fake_twilio()
        class PermErr(Exception):
            code = 21211
        fake.messages.create.side_effect = PermErr(f"Invalid To using {Config.TWILIO_TOKEN}")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            res = send_and_log_whatsapp(self.gid, "+919876500003", "Bad", message_type="general")
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["permanent_failure"])
        conn = get_db()
        row = conn.execute("SELECT error_code, error_message, permanent_failure FROM whatsapp_messages WHERE id=?", (res["message_id"],)).fetchone()
        conn.close()
        self.assertEqual(row["error_code"], "21211")
        self.assertEqual(row["permanent_failure"], 1)
        self.assertNotIn(Config.TWILIO_TOKEN, row["error_message"])
        self.assertIn("[REDACTED]", row["error_message"])

    # 4. Membership activation & payment confirmation notifications
    def test_04_payment_and_membership_activation_notifications(self):
        fake = self._enable_fake_twilio()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_ACT_001")
        m = register_member(self.gid, "Rahul Sharma", "+919876500004")
        monthly = list_plans(self.gid)[0]
        with patch("services.whatsapp_service._get_client", return_value=fake):
            res = record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "upi", 1, notify_whatsapp=True)
        self.assertTrue(res["success"])
        self.assertEqual(fake.messages.create.call_count, 2)  # Payment confirmation + activation
        bodies = [c.kwargs["body"] for c in fake.messages.create.call_args_list]
        self.assertTrue(any("Payment Confirmed" in b and res["payment_code"] in b and "UPI" in b for b in bodies))
        self.assertTrue(any("activated" in b and "Rahul" in b and "Activation Date" in b and "Expiry Date" in b for b in bodies))

    # 5, 6, 7. Expiry reminders, inactivity reminders (3/7/14, never-visited excluded), dedupe
    def test_05_06_07_expiry_and_inactivity_reminders_and_dedupe(self):
        fake = self._enable_fake_twilio()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_REM_001")
        today = gym_today()
        monthly = list_plans(self.gid)[0]

        m_exp = register_member(self.gid, "Expiring One", "+919876500010")
        m_in3 = register_member(self.gid, "Inactive Three", "+919876500011")
        m_in14 = register_member(self.gid, "Inactive Fourteen", "+919876500012")
        m_never = register_member(self.gid, "Never Visited", "+919876500013")

        for m in (m_exp, m_in3, m_in14, m_never):
            record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)

        conn = get_db()
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=? AND status='active'", ((today + timedelta(days=7)).isoformat(), m_exp["member_id"]))
        conn.execute("UPDATE members SET last_attendance_date=? WHERE id=?", ((today - timedelta(days=4)).isoformat(), m_in3["member_id"]))
        conn.execute("UPDATE members SET last_attendance_date=? WHERE id=?", ((today - timedelta(days=15)).isoformat(), m_in14["member_id"]))
        conn.commit()
        conn.close()

        with patch("services.whatsapp_service._get_client", return_value=fake):
            exp1 = run_expiry_reminders(self.gid)
            self.assertEqual(exp1["sent"], 1)
            exp2 = run_expiry_reminders(self.gid)
            self.assertEqual(exp2["sent"], 0)

            inact1 = run_inactivity_reminders(self.gid)
            self.assertEqual(inact1["sent"], 2)  # m_in3 and m_in14, NOT m_never!
            inact2 = run_inactivity_reminders(self.gid)
            self.assertEqual(inact2["sent"], 0)  # deduped!

    # 8 & 9. Booking confirmation (with trainer/class & cancel info) + cancellation
    def test_08_09_booking_confirmation_and_cancellation(self):
        fake = self._enable_fake_twilio()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_BK_001")
        cats = {c["slug"]: c for c in list_categories(self.gid)}
        trainers = list_trainers(self.gid)
        d = gym_today() + timedelta(days=1)
        while d.weekday() != 0:
            d += timedelta(days=1)
        with patch("services.whatsapp_service._get_client", return_value=fake):
            b = create_booking(
                self.gid, "Priya", "+919876500020", cats["personal_training"]["id"],
                d.isoformat(), "08:00", trainer_id=trainers[0]["id"], notify_whatsapp=True,
            )
            self.assertTrue(b["success"])
            confirm_body = fake.messages.create.call_args.kwargs["body"]
            self.assertIn(b["booking_code"], confirm_body)
            self.assertIn(trainers[0]["full_name"], confirm_body)
            self.assertIn(f"CANCEL {b['booking_code']}", confirm_body)

            c = cancel_booking(self.gid, b["booking_id"], cancelled_by="staff", notify_whatsapp=True)
            self.assertTrue(c["success"])
            cancel_body = fake.messages.create.call_args.kwargs["body"]
            self.assertIn("Cancelled", cancel_body)
            self.assertIn(b["booking_code"], cancel_body)

    # 10–15. STATUS, BOOKINGS, CANCEL, STOP, OPTIN, invalid/empty commands
    def test_10_to_15_deterministic_commands(self):
        m = register_member(self.gid, "Ankit Verma", "+919876500030")
        monthly = list_plans(self.gid)[0]
        record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)

        # STATUS (active with start/expiry/days)
        st = handle_whatsapp_command(self.gid, "+919876500030", "STATUS")
        self.assertIn("ACTIVE", st)
        self.assertIn("Start Date", st)
        self.assertIn("Expiry Date", st)

        # EXPIRED status
        conn = get_db()
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=?", (gym_today().isoformat(), m["member_id"]))
        conn.commit()
        conn.close()
        st_exp = handle_whatsapp_command(self.gid, "+919876500030", "STATUS")
        self.assertIn("EXPIRED", st_exp)

        # BOOKINGS + CANCEL
        cats = {c["slug"]: c for c in list_categories(self.gid)}
        tmrw = (gym_today() + timedelta(days=2)).isoformat()
        b = create_booking(self.gid, "Ankit Verma", "+919876500030", cats["gym_session"]["id"], tmrw, "09:00", notify_whatsapp=False)
        bk_txt = handle_whatsapp_command(self.gid, "+919876500030", "BOOKINGS")
        self.assertIn(b["booking_code"], bk_txt)
        bad_cancel = handle_whatsapp_command(self.gid, "+919876500030", "CANCEL NOTVALID")
        self.assertIn("Invalid booking ID", bad_cancel)
        ok_cancel = handle_whatsapp_command(self.gid, "+919876500030", f"CANCEL {b['booking_code']}")
        self.assertIn("cancelled", ok_cancel.lower())

        # STOP + OPTIN record timestamps
        stop_txt = handle_whatsapp_command(self.gid, "+919876500030", "STOP")
        self.assertIn("opted out", stop_txt.lower())
        prof1 = get_full_member_profile(self.gid, m["member_id"])
        self.assertEqual(prof1["whatsapp_opt_in"], 0)
        self.assertIsNotNone(prof1["whatsapp_opt_out_at"])

        optin_txt = handle_whatsapp_command(self.gid, "+919876500030", "OPTIN")
        self.assertIn("enabled", optin_txt.lower())
        prof2 = get_full_member_profile(self.gid, m["member_id"])
        self.assertEqual(prof2["whatsapp_opt_in"], 1)
        self.assertIsNotNone(prof2["whatsapp_opt_in_at"])

        # Empty & unknown commands
        self.assertIn("STATUS", handle_whatsapp_command(self.gid, "+919876500030", ""))
        self.assertIn("STATUS", handle_whatsapp_command(self.gid, "+919876500030", "random gibberish"))

    # 16 & 17. Invalid Twilio signature + Duplicate webhook delivery (TwiML)
    def test_16_17_webhook_signature_and_idempotency(self):
        self._enable_fake_twilio()
        # Missing/invalid signature rejected with 403
        bad = self.client.post(
            "/whatsapp-webhook",
            data={"From": "whatsapp:+919876500040", "Body": "STATUS", "MessageSid": "SM_IN_001"},
            headers={"X-Twilio-Signature": "invalid-sig"},
        )
        self.assertEqual(bad.status_code, 403)

        # Valid signature returns TwiML XML; duplicate MessageSid returns empty TwiML without re-logging
        with patch("routes.webhook_routes._verify_twilio_signature", return_value=True):
            r1 = self.client.post(
                "/whatsapp-webhook",
                data={"From": "whatsapp:+919876500040", "Body": "HELP", "MessageSid": "SM_IN_001"},
            )
            self.assertEqual(r1.status_code, 200)
            self.assertIn("text/xml", r1.content_type)
            self.assertIn(b"<Message>", r1.data)

            r2 = self.client.post(
                "/whatsapp-webhook",
                data={"From": "whatsapp:+919876500040", "Body": "HELP", "MessageSid": "SM_IN_001"},
            )
            self.assertEqual(r2.status_code, 200)
            self.assertNotIn(b"<Message>", r2.data)

        conn = get_db()
        cnt = conn.execute("SELECT COUNT(*) FROM whatsapp_messages WHERE direction='inbound' AND webhook_message_sid='SM_IN_001'").fetchone()[0]
        conn.close()
        self.assertEqual(cnt, 1)

    # 18. Status callback updates + no downgrade
    def test_18_status_callback_updates(self):
        fake = self._enable_fake_twilio()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_CB_001")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            send_and_log_whatsapp(self.gid, "+919876500050", "Hi", message_type="general")

        with patch("routes.webhook_routes._verify_twilio_signature", return_value=True):
            r1 = self.client.post("/whatsapp-status", data={"MessageSid": "SM_CB_001", "MessageStatus": "delivered"})
            self.assertEqual(r1.status_code, 204)
            r2 = self.client.post("/whatsapp-status", data={"MessageSid": "SM_CB_001", "MessageStatus": "read"})
            self.assertEqual(r2.status_code, 204)
            # Older out-of-order 'sent' must NOT downgrade 'read'
            self.client.post("/whatsapp-status", data={"MessageSid": "SM_CB_001", "MessageStatus": "sent"})

        h = get_whatsapp_health(self.gid)
        self.assertEqual(h["delivered"], 1)
        self.assertEqual(h["read"], 1)
        self.assertIsNotNone(h["last_delivered_at"])

    # 19 & 20. Retry behavior (temp vs permanent) + Opted-out & promotional suppression
    def test_19_20_retry_and_optout_suppression(self):
        fake = self._enable_fake_twilio()
        m = register_member(self.gid, "Opt Out User", "+919876500060")
        handle_whatsapp_command(self.gid, "+919876500060", "STOP")

        # Opted-out member suppressed automatically
        with patch("services.whatsapp_service._get_client", return_value=fake):
            sup = send_and_log_whatsapp(self.gid, "+919876500060", "Reminder", member_id=m["member_id"], message_type="expiry_reminder")
        self.assertEqual(sup["status"], "skipped")
        self.assertEqual(sup["error"], "opted_out")
        self.assertEqual(fake.messages.create.call_count, 0)

        # Opt back in -> marketing STILL suppressed without marketing consent!
        handle_whatsapp_command(self.gid, "+919876500060", "OPTIN")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            promo = send_and_log_whatsapp(
                self.gid, "+919876500060", "Offer!", member_id=m["member_id"],
                message_type="promo", is_promotional=True,
            )
        self.assertEqual(promo["status"], "skipped")
        self.assertEqual(promo["error"], "no_marketing_consent")

        # Temporary failure -> retry succeeds; permanent failure -> blocked from retry
        fake.messages.create.side_effect = RuntimeError("Temporary network timeout")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            f_temp = send_and_log_whatsapp(self.gid, "+919876500060", "Temp fail", member_id=m["member_id"])
        self.assertEqual(f_temp["status"], "failed")
        self.assertFalse(f_temp["permanent_failure"])

        # Force retry window due & succeed
        conn = get_db()
        conn.execute("UPDATE whatsapp_messages SET next_retry_at='2020-01-01 00:00:00' WHERE id=?", (f_temp["message_id"],))
        conn.commit()
        conn.close()
        fake.messages.create.side_effect = None
        fake.messages.create.return_value = SimpleNamespace(sid="SM_RETRY_OK")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            sent, failed = retry_failed_messages(self.gid)
        self.assertEqual((sent, failed), (1, 0))

        # Manual retry on permanent failure refused
        class PermErr(Exception):
            code = 21211
        fake.messages.create.side_effect = PermErr("Invalid number")
        with patch("services.whatsapp_service._get_client", return_value=fake):
            f_perm = send_and_log_whatsapp(self.gid, "+919876500060", "Perm fail", member_id=m["member_id"])
        mr = retry_message_by_id(self.gid, f_perm["message_id"], actor=self.owner)
        self.assertFalse(mr["success"])
        self.assertIn("Permanent", mr["message"])

        # Verify Admin Settings page renders with new WhatsApp health section
        lr = self.client.get("/admin/login")
        csrf = _extract_csrf(lr.get_data(as_text=True))
        self.client.post("/admin/login", data={"email": "owner@gymflow.test", "password": "OwnerPass!123", "csrf_token": csrf})
        sr = self.client.get("/admin/settings")
        self.assertEqual(sr.status_code, 200)
        self.assertIn("WhatsApp Delivery Overview", sr.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
