import os
import re
import shutil
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ["DISABLE_APP_SCHEDULER"] = "true"
os.environ["SECRET_KEY"] = "btn-test-secret"
os.environ["OWNER_EMAIL"] = "owner@gymflow.test"
os.environ["OWNER_PASSWORD"] = "OwnerPass!123"
os.environ["WHATSAPP_ENABLED"] = "true"
os.environ["TWILIO_WEBHOOK_URL"] = "https://example.ngrok-free.app/whatsapp-webhook"
os.environ["TWILIO_VALIDATE_SIGNATURE"] = "true"

import app as app_module
from config import Config
from db.connection import get_db, get_default_gym_id, gym_now, gym_today
from services.booking_service import create_booking, list_categories
from services.member_service import get_full_member_profile, register_member
from services.membership_service import list_plans
from services.payment_service import record_payment_and_activate
from services.whatsapp_bot_service import (
    BTN_BOOKINGS,
    BTN_CANCEL_ABORT,
    BTN_CANCEL_CONFIRM,
    BTN_CANCEL_START,
    BTN_CONTACT,
    BTN_MAIN_MENU,
    BTN_MEMBERSHIP,
    BTN_MORE,
    BTN_NOTIFICATIONS,
    BTN_OPT_IN,
    BTN_OPT_OUT,
    TEMPLATE_BUTTONS,
    get_bot_state,
    handle_whatsapp_command,
    handle_whatsapp_event,
    set_bot_state,
)
from services.whatsapp_service import get_recent_button_interactions, has_recent_inbound_session, reset_twilio_client


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


class WhatsAppInteractiveButtonTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="gf_btn_")
        self.db_path = os.path.join(self.tmpdir, "gymflow.db")
        Config.WHATSAPP_ENABLED = True
        Config.TWILIO_SID = "AC" + "1" * 32
        Config.TWILIO_TOKEN = "fake-token"
        Config.TWILIO_FROM = "whatsapp:+14155238886"
        Config.TWILIO_WEBHOOK_URL = "https://example.ngrok-free.app/whatsapp-webhook"
        Config.TWILIO_VALIDATE_SIGNATURE = True
        Config.TWILIO_CONTENT_SID_MAIN_MENU = "HX" + "a" * 32
        Config.TWILIO_CONTENT_SID_MEMBERSHIP = "HX" + "b" * 32
        Config.TWILIO_CONTENT_SID_BOOKINGS = "HX" + "c" * 32
        Config.TWILIO_CONTENT_SID_MORE_OPTIONS = "HX" + "d" * 32
        Config.TWILIO_CONTENT_SID_NOTIFICATIONS = "HX" + "e" * 32
        Config.TWILIO_CONTENT_SID_CANCEL_CONFIRM = "HX" + "f" * 32
        reset_twilio_client()

        self.app = app_module.create_app(start_bg_scheduler=False, db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.gid = get_default_gym_id()

    def tearDown(self):
        reset_twilio_client()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # 1. Main menu generation & WhatsApp button constraints (<= 3 buttons, title <= 20 chars)
    def test_01_main_menu_and_button_limits(self):
        for key, btns in TEMPLATE_BUTTONS.items():
            self.assertLessEqual(len(btns), 3, f"{key} exceeds 3 buttons")
            for b in btns:
                self.assertLessEqual(len(b["title"]), 20, f"{key} button '{b['title']}' exceeds 20 chars")
                self.assertTrue(b["id"].startswith("GF_"))

        res = handle_whatsapp_event(self.gid, "+919876500001", body_text="hi")
        self.assertEqual(res["template_key"], "main_menu")
        self.assertEqual(res["template_sid"], Config.TWILIO_CONTENT_SID_MAIN_MENU)
        self.assertEqual(len(res["buttons"]), 3)

    # 2, 15, 19. My Membership button (active, expired, missing member)
    def test_02_15_19_membership_button_states(self):
        # Missing member
        miss = handle_whatsapp_event(self.gid, "+919876599999", button_payload=BTN_MEMBERSHIP)
        self.assertEqual(miss["template_key"], "membership_result")
        self.assertIn("could not find", miss["text"].lower())

        # Active member
        m = register_member(self.gid, "Mohith Pandiri", "+919876500002")
        monthly = list_plans(self.gid)[0]
        record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        act = handle_whatsapp_event(self.gid, "+919876500002", button_payload=BTN_MEMBERSHIP)
        self.assertIn("Mohith Pandiri", act["text"])
        self.assertIn(m["member_code"], act["text"])
        self.assertIn("ACTIVE", act["text"])

        # Expired member (0 days remaining)
        conn = get_db()
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=?", (gym_today().isoformat(), m["member_id"]))
        conn.commit()
        conn.close()
        exp = handle_whatsapp_event(self.gid, "+919876500002", button_payload=BTN_MEMBERSHIP)
        self.assertIn("EXPIRED", exp["text"])
        self.assertIn("Days Remaining: 0", exp["text"])

    # 3, 4, 5, 6, 14. My Bookings, More Options, Cancel selection, Confirm cancel, Unauthorized cancel
    def test_03_04_05_06_14_bookings_cancel_and_ownership(self):
        cats = {c["slug"]: c for c in list_categories(self.gid)}
        d = (gym_today() + timedelta(days=3)).isoformat()
        b1 = create_booking(self.gid, "Asha", "+919876500010", cats["gym_session"]["id"], d, "09:00", notify_whatsapp=False)
        b_other = create_booking(self.gid, "Other", "+919876500099", cats["gym_session"]["id"], d, "10:00", notify_whatsapp=False)

        bk = handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_BOOKINGS)
        self.assertEqual(bk["template_key"], "bookings_result")
        self.assertIn(b1["booking_code"], bk["text"])
        self.assertNotIn(b_other["booking_code"], bk["text"])

        more = handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_MORE)
        self.assertEqual(more["template_key"], "more_options")

        # Cancel start with 1 booking asks confirmation
        cs = handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_CANCEL_START)
        self.assertEqual(cs["template_key"], "cancel_confirm")
        self.assertIn(b1["booking_code"], cs["text"])

        # Abort keeps booking
        ab = handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_CANCEL_ABORT)
        self.assertEqual(ab["template_key"], "main_menu")
        self.assertIn("kept", ab["text"].lower())

        # Unauthorized attempt to cancel another member's booking via spoofed state or text
        unauth = handle_whatsapp_event(self.gid, "+919876500010", body_text=f"CANCEL {b_other['booking_code']}")
        self.assertIn("not found", unauth["text"].lower())

        # Re-start & confirm cancels real owned booking
        handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_CANCEL_START)
        cf = handle_whatsapp_event(self.gid, "+919876500010", button_payload=BTN_CANCEL_CONFIRM)
        self.assertIn("cancelled", cf["text"].lower())
        self.assertIn(b1["booking_code"], cf["text"])

    # 7, 8, 9. Notifications opt-out, opt-in (keeps marketing off), Main Menu & Contact
    def test_07_08_09_notifications_and_navigation(self):
        m = register_member(self.gid, "Kiran", "+919876500020")
        n_screen = handle_whatsapp_event(self.gid, "+919876500020", button_payload=BTN_NOTIFICATIONS)
        self.assertEqual(n_screen["template_key"], "notifications")

        stop = handle_whatsapp_event(self.gid, "+919876500020", button_payload=BTN_OPT_OUT)
        self.assertIn("opted out", stop["text"].lower())
        p1 = get_full_member_profile(self.gid, m["member_id"])
        self.assertEqual(p1["whatsapp_opt_in"], 0)
        self.assertIsNotNone(p1["whatsapp_opt_out_at"])

        optin = handle_whatsapp_event(self.gid, "+919876500020", button_payload=BTN_OPT_IN)
        self.assertIn("enabled", optin["text"].lower())
        p2 = get_full_member_profile(self.gid, m["member_id"])
        self.assertEqual(p2["whatsapp_opt_in"], 1)
        self.assertEqual(p2["whatsapp_marketing_opt_in"], 0)  # preserved separately!
        self.assertIsNotNone(p2["whatsapp_opt_in_at"])

        menu = handle_whatsapp_event(self.gid, "+919876500020", button_payload=BTN_MAIN_MENU)
        self.assertEqual(menu["template_key"], "main_menu")
        contact = handle_whatsapp_event(self.gid, "+919876500020", button_payload=BTN_CONTACT)
        self.assertIn("Reception", contact["text"])

    # 10 & 20. Unknown button payload & conversation-state expiration
    def test_10_20_unknown_payload_and_state_expiry(self):
        unk = handle_whatsapp_event(self.gid, "+919876500030", button_payload="GF_BOGUS_999")
        self.assertEqual(unk["template_key"], "main_menu")
        self.assertIn("no longer valid", unk["text"].lower())

        # Expired confirm state
        set_bot_state(self.gid, "+919876500030", "confirm_cancel", {"booking_code": "BK-000001"})
        past = (gym_now() - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        conn = get_db()
        conn.execute("UPDATE whatsapp_bot_states SET expires_at=? WHERE phone='+919876500030'", (past,))
        conn.commit()
        conn.close()
        st = get_bot_state(self.gid, "+919876500030")
        self.assertTrue(st["expired"])
        self.assertEqual(st["state"], "idle")

        exp_tap = handle_whatsapp_event(self.gid, "+919876500030", button_payload=BTN_CANCEL_CONFIRM)
        self.assertIn("expired", exp_tap["text"].lower())

    # 11, 12, 13, 17, 18. Webhook ButtonPayload parsing, Content API dispatch, duplicate, missing template, API failure, session window
    def test_11_12_13_17_18_webhook_content_api_and_fallbacks(self):
        fake = MagicMock()
        fake.messages.create.return_value = SimpleNamespace(sid="SM_BTN_OK")

        # Valid ButtonPayload inside 24h session dispatches Content API template & logs masked button tap
        with patch("routes.webhook_routes._verify_twilio_signature", return_value=True), \
             patch("services.whatsapp_service._get_client", return_value=fake):
            r = self.client.post(
                "/whatsapp-webhook",
                data={
                    "From": "whatsapp:+919876500040",
                    "Body": "More Options",
                    "ButtonText": "More Options",
                    "ButtonPayload": BTN_MORE,
                    "MessageSid": "SM_BTN_IN_1",
                },
            )
            self.assertEqual(r.status_code, 200)
            self.assertTrue(fake.messages.create.called)
            self.assertEqual(fake.messages.create.call_args.kwargs["content_sid"], Config.TWILIO_CONTENT_SID_MORE_OPTIONS)
            self.assertTrue(has_recent_inbound_session(self.gid, "+919876500040"))

            # Duplicate webhook delivery ignored
            r_dup = self.client.post(
                "/whatsapp-webhook",
                data={
                    "From": "whatsapp:+919876500040",
                    "Body": "More Options",
                    "ButtonPayload": BTN_MORE,
                    "MessageSid": "SM_BTN_IN_1",
                },
            )
            self.assertEqual(r_dup.status_code, 200)
            self.assertEqual(fake.messages.create.call_count, 1)

        # Verify masked button interaction log (no full phone exposed)
        logs = get_recent_button_interactions(self.gid)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["phone_masked"], "***0040")
        self.assertEqual(logs[0]["button_payload"], BTN_MORE)

        # Missing template SID falls back cleanly to plain-text TwiML
        Config.TWILIO_CONTENT_SID_MAIN_MENU = ""
        with patch("routes.webhook_routes._verify_twilio_signature", return_value=True):
            r_fb = self.client.post(
                "/whatsapp-webhook",
                data={"From": "whatsapp:+919876500041", "Body": "hi", "MessageSid": "SM_FB_1"},
            )
            self.assertEqual(r_fb.status_code, 200)
            self.assertIn(b"<Message>", r_fb.data)

        # Twilio API failure falls back cleanly to TwiML text reply
        Config.TWILIO_CONTENT_SID_MAIN_MENU = "HX" + "a" * 32
        fake.messages.create.side_effect = RuntimeError("Twilio 503")
        with patch("routes.webhook_routes._verify_twilio_signature", return_value=True), \
             patch("services.whatsapp_service._get_client", return_value=fake):
            r_err = self.client.post(
                "/whatsapp-webhook",
                data={"From": "whatsapp:+919876500042", "Body": "menu", "MessageSid": "SM_ERR_1"},
            )
            self.assertEqual(r_err.status_code, 200)
            self.assertIn(b"<Message>", r_err.data)

        # ButtonText-only fallback parsing (no ButtonPayload)
        bt = handle_whatsapp_event(self.gid, "+919876500042", button_text="More Options")
        self.assertEqual(bt["template_key"], "more_options")

        # Admin Settings renders Interactive Quick Reply Templates panel
        lr = self.client.get("/admin/login")
        csrf = _extract_csrf(lr.get_data(as_text=True))
        self.client.post("/admin/login", data={"email": "owner@gymflow.test", "password": "OwnerPass!123", "csrf_token": csrf})
        sr = self.client.get("/admin/settings?view=diagnostics")
        self.assertEqual(sr.status_code, 200)
        html = sr.get_data(as_text=True)
        self.assertIn("Interactive Quick Reply Templates", html)
        self.assertIn("Recent Button Interactions", html)
        self.assertNotIn("+919876500040", html.split("Recent Button Interactions")[1].split("Scheduled Job Runs")[0])

    # 16. Backward compatibility with typed commands
    def test_16_typed_command_backward_compatibility(self):
        m = register_member(self.gid, "Suresh", "+919876500050")
        monthly = list_plans(self.gid)[0]
        record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        self.assertIn("ACTIVE", handle_whatsapp_command(self.gid, "+919876500050", "STATUS"))
        self.assertIn("booking", handle_whatsapp_command(self.gid, "+919876500050", "BOOKINGS").lower())
        self.assertIn("opted out", handle_whatsapp_command(self.gid, "+919876500050", "STOP").lower())
        self.assertIn("enabled", handle_whatsapp_command(self.gid, "+919876500050", "OPTIN").lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
