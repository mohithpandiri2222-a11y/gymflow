import os
import re
import shutil
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

os.environ["DISABLE_APP_SCHEDULER"] = "true"
os.environ["SECRET_KEY"] = "gymflow-test-secret"
os.environ["OWNER_EMAIL"] = "owner@gymflow.test"
os.environ["OWNER_PASSWORD"] = "OwnerPass!123"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["TWILIO_WHATSAPP_FROM"] = ""
os.environ["GOOGLE_WALLET_ISSUER_ID"] = ""
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = ""
os.environ["GOOGLE_WALLET_CREDENTIALS_JSON"] = ""

import app as app_module
from db.connection import get_db, get_default_gym_id, gym_today
from services.analytics_service import get_dashboard_kpis, get_full_analytics
from services.attendance_service import scan_qr_and_record_attendance
from services.booking_service import cancel_booking, create_booking, get_available_slots, list_categories, list_classes, list_trainers
from services.member_service import get_full_member_profile, list_members, register_member, update_member
from services.membership_service import assign_pending_membership, create_plan, evaluate_membership_status, list_plans
from services.payment_service import record_payment_and_activate
from services.reminder_service import run_expiry_reminders, run_inactivity_reminders
from services.settings_service import create_staff, update_settings
from services.wallet_service import ensure_wallet_pass, render_qr_svg, rotate_qr_token, sync_member_pass
from services.whatsapp_bot_service import handle_whatsapp_command
from services.whatsapp_service import retry_failed_messages


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token missing from form"
    return m.group(1)


class GymFlowComprehensiveTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="gymflow_test_")
        self.db_path = os.path.join(self.tmpdir, "gymflow.db")
        self.app = app_module.create_app(start_bg_scheduler=False, db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.gid = get_default_gym_id()
        self.owner = {"id": 1, "full_name": "Test Owner", "role": "owner", "gym_id": self.gid}

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _staff_login(self, email: str, password: str):
        r = self.client.get("/admin/login")
        self.assertEqual(r.status_code, 200)
        csrf = _extract_csrf(r.get_data(as_text=True))
        return self.client.post(
            "/admin/login",
            data={"email": email, "password": password, "csrf_token": csrf},
            follow_redirects=False,
        )

    def test_01_calendar_day_membership_status_rules(self):
        today = gym_today()
        self.assertEqual(evaluate_membership_status((today + timedelta(days=10)).isoformat(), today)["status"], "active")
        self.assertEqual(evaluate_membership_status((today + timedelta(days=7)).isoformat(), today)["status"], "expiring_soon")
        self.assertEqual(evaluate_membership_status((today + timedelta(days=1)).isoformat(), today)["status"], "expiring_soon")
        # Zero-day rule: EXACT expiry date MUST be EXPIRED!
        zero = evaluate_membership_status(today.isoformat(), today)
        self.assertEqual(zero["status"], "expired")
        self.assertEqual(zero["days_remaining"], 0)
        self.assertFalse(zero["is_allowed"])
        # Negative days
        neg = evaluate_membership_status((today - timedelta(days=3)).isoformat(), today)
        self.assertEqual(neg["status"], "expired")
        self.assertFalse(neg["is_allowed"])

    def test_02_members_and_duplicate_prevention(self):
        r1 = register_member(self.gid, "Rahul Kumar", "+919876500001", email="rahul@example.com", password="Password123")
        self.assertTrue(r1["success"])
        self.assertEqual(r1["member_code"], "GF-000001")

        # Duplicate phone rejected
        r2 = register_member(self.gid, "Rahul Duplicate", "9876500001")
        self.assertFalse(r2["success"])
        self.assertIn("already exists", r2["message"])

        # Edit & search
        upd = update_member(self.gid, r1["member_id"], {"full_name": "Rahul K. Sharma", "phone": "+919876500001", "email": "rahul@example.com", "whatsapp_opt_in": True}, actor=self.owner)
        self.assertTrue(upd["success"])
        self.assertEqual(len(list_members(self.gid, search="GF-000001")), 1)
        self.assertEqual(len(list_members(self.gid, search="Sharma")), 1)
        self.assertEqual(len(list_members(self.gid, search="9876500001")), 1)

    def test_03_payments_activation_renewal_and_idempotency(self):
        m = register_member(self.gid, "Anita Desai", "+919876500002")
        plans = list_plans(self.gid)
        monthly = next(p for p in plans if p["name"] == "Monthly")

        # Pending assignment must NOT activate membership or add revenue
        pend = assign_pending_membership(self.gid, m["member_id"], monthly["id"])
        self.assertTrue(pend["success"])
        prof = get_full_member_profile(self.gid, m["member_id"])
        self.assertEqual(prof["membership_status"], "none")
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 0.0)

        # Record Cash payment -> activates membership
        p1 = record_payment_and_activate(
            self.gid, m["member_id"], monthly["id"], 1000, "cash",
            recorded_by=1, actor_label="Owner", idempotency_key="idem-001", notify_whatsapp=False,
        )
        self.assertTrue(p1["success"])
        self.assertFalse(p1["is_renewal"])
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 1000.0)

        # Duplicate idempotency key rejected
        p_dup = record_payment_and_activate(
            self.gid, m["member_id"], monthly["id"], 1000, "cash",
            recorded_by=1, actor_label="Owner", idempotency_key="idem-001", notify_whatsapp=False,
        )
        self.assertFalse(p_dup["success"])
        self.assertTrue(p_dup.get("duplicate"))
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 1000.0)

        # Early UPI renewal extends from existing expiry without losing remaining days
        first_expiry = p1["expiry_date"]
        p2 = record_payment_and_activate(
            self.gid, m["member_id"], monthly["id"], 1000, "upi",
            recorded_by=1, actor_label="Owner", idempotency_key="idem-002", notify_whatsapp=False,
        )
        self.assertTrue(p2["success"])
        self.assertTrue(p2["is_renewal"])
        self.assertGreater(p2["expiry_date"], first_expiry)
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 2000.0)

    def test_04_bookings_capacity_trainer_conflict_and_cancel(self):
        cats = {c["slug"]: c for c in list_categories(self.gid)}
        self.assertEqual(set(cats.keys()), {"gym_session", "personal_training", "group_class", "trial_session"})
        trainers = list_trainers(self.gid)
        classes = list_classes(self.gid)

        # Find next Monday
        d = gym_today() + timedelta(days=1)
        while d.weekday() != 0:
            d += timedelta(days=1)
        next_mon = d.isoformat()

        # PT booking + double-book prevention
        b1 = create_booking(self.gid, "Vikram", "+919876500010", cats["personal_training"]["id"], next_mon, "08:00", trainer_id=trainers[0]["id"], notify_whatsapp=False)
        self.assertTrue(b1["success"])
        b2 = create_booking(self.gid, "Kiran", "+919876500011", cats["personal_training"]["id"], next_mon, "08:00", trainer_id=trainers[0]["id"], notify_whatsapp=False)
        self.assertFalse(b2["success"])

        # Unpaid bookings must NOT count as revenue
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 0.0)

        # Group class booking + capacity check
        mon_cls = next(c for c in classes if "Mon" in c["day_of_week"])
        b_cls = create_booking(self.gid, "Maya", "+919876500012", cats["group_class"]["id"], next_mon, mon_cls["start_time"], class_id=mon_cls["id"], notify_whatsapp=False)
        self.assertTrue(b_cls["success"])

        # Member cancellation succeeds well ahead of cutoff
        c_res = cancel_booking(self.gid, b1["booking_id"], cancelled_by="member", enforce_cutoff=True, notify_whatsapp=False)
        self.assertTrue(c_res["success"])
        self.assertEqual(get_dashboard_kpis(self.gid)["cancelled_bookings"], 1)

        # Slot is free again after cancellation
        free_slots = get_available_slots(self.gid, cats["personal_training"]["id"], next_mon, trainer_id=trainers[0]["id"])
        self.assertTrue(any(s["start_time"] == "08:00" for s in free_slots))

    def test_05_qr_wallet_attendance_cooldown_expired_and_override(self):
        m = register_member(self.gid, "Rohan Verma", "+919876500020")
        wp = ensure_wallet_pass(self.gid, m["member_id"])
        self.assertTrue(wp["qr_token"].startswith("gf_"))
        self.assertNotIn("+91", wp["qr_token"])
        self.assertNotIn("Rohan", wp["qr_token"])

        # Local SVG QR renders cleanly
        svg = render_qr_svg(wp["qr_token"])
        self.assertIn(b"<svg", svg)

        # Honest fallback mode when Google Wallet creds unavailable
        synced = sync_member_pass(self.gid, m["member_id"])
        self.assertEqual(synced["mode"], "local_fallback")
        self.assertEqual(synced["save_url"], "")

        # No active membership -> rejected by default
        res_no_plan = scan_qr_and_record_attendance(self.gid, wp["qr_token"], scanner_user=self.owner)
        self.assertFalse(res_no_plan["success"])
        self.assertEqual(res_no_plan["result"], "expired")

        # Activate membership -> scan records attendance
        monthly = list_plans(self.gid)[0]
        record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        ok_scan = scan_qr_and_record_attendance(self.gid, wp["qr_token"], scanner_user=self.owner)
        self.assertTrue(ok_scan["success"])
        self.assertTrue(ok_scan["attendance_recorded"])

        # Repeated scan within cooldown ignored (no duplicate entry)
        dup_scan = scan_qr_and_record_attendance(self.gid, wp["qr_token"], scanner_user=self.owner)
        self.assertTrue(dup_scan["success"])
        self.assertEqual(dup_scan["result"], "duplicate_scan")
        self.assertFalse(dup_scan["attendance_recorded"])

        # Invalid QR rejected
        bad_scan = scan_qr_and_record_attendance(self.gid, "gf_invalid_token_xyz", scanner_user=self.owner)
        self.assertFalse(bad_scan["success"])
        self.assertEqual(bad_scan["result"], "invalid_qr")

        # Force expiry to TODAY (0 days remaining) -> MUST be rejected by default!
        today_s = gym_today().isoformat()
        conn = get_db()
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=? AND status='active'", (today_s, m["member_id"]))
        conn.commit()
        conn.close()
        zero_scan = scan_qr_and_record_attendance(self.gid, wp["qr_token"], scanner_user=self.owner)
        self.assertFalse(zero_scan["success"])
        self.assertEqual(zero_scan["result"], "expired")
        self.assertEqual(zero_scan["days_remaining"], 0)

        # Enable owner override + clear cooldown -> override records & logs audit!
        update_settings(self.gid, {"allow_expired_override": "1", "qr_scan_cooldown_mins": "0"}, actor=self.owner)
        ov_scan = scan_qr_and_record_attendance(self.gid, wp["qr_token"], scanner_user=self.owner, override_expired=True, override_reason="Renewing tomorrow")
        self.assertTrue(ov_scan["success"])
        self.assertEqual(ov_scan["validation_status"], "expired_override")
        conn = get_db()
        audit_cnt = conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='attendance.expired_override'").fetchone()[0]
        conn.close()
        self.assertEqual(audit_cnt, 1)

        # QR token rotation revokes old token
        old_token = wp["qr_token"]
        rotated = rotate_qr_token(self.gid, m["member_id"])
        self.assertNotEqual(rotated["qr_token"], old_token)
        self.assertFalse(scan_qr_and_record_attendance(self.gid, old_token)["success"])

    def test_06_inactivity_and_expiry_reminders_deduped(self):
        monthly = list_plans(self.gid)[0]
        today = gym_today()

        # Member A: visited 5 days ago (ACTIVE) -> MUST receive inactivity reminder once
        m_a = register_member(self.gid, "Inactive Member", "+919876500030")
        record_payment_and_activate(self.gid, m_a["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        # Member B: never visited -> MUST be excluded from inactivity reminder
        m_b = register_member(self.gid, "Never Visited", "+919876500031")
        record_payment_and_activate(self.gid, m_b["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        # Member C: expires in 3 days -> MUST receive expiry reminder once
        m_c = register_member(self.gid, "Expiring Member", "+919876500032")
        record_payment_and_activate(self.gid, m_c["member_id"], monthly["id"], 1000, "cash", 1, notify_whatsapp=False)

        conn = get_db()
        conn.execute("UPDATE members SET last_attendance_date=? WHERE id=?", ((today - timedelta(days=5)).isoformat(), m_a["member_id"]))
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=? AND status='active'", ((today + timedelta(days=3)).isoformat(), m_c["member_id"]))
        conn.commit()
        conn.close()

        with patch("services.whatsapp_service.is_whatsapp_configured", return_value=True), \
             patch("services.whatsapp_service.send_whatsapp", return_value=(True, "SM123", "")) as mock_send:
            inact1 = run_inactivity_reminders(self.gid)
            self.assertEqual(inact1["sent"], 1)  # Only Member A, NOT Member B!
            inact2 = run_inactivity_reminders(self.gid)
            self.assertEqual(inact2["sent"], 0)  # Duplicate prevented!

            exp1 = run_expiry_reminders(self.gid)
            self.assertEqual(exp1["sent"], 1)  # Member C (3 days left)
            exp2 = run_expiry_reminders(self.gid)
            self.assertEqual(exp2["sent"], 0)  # Duplicate prevented!
            self.assertEqual(mock_send.call_count, 2)

        # Member A visits again -> inactivity reminders stop!
        conn = get_db()
        conn.execute("UPDATE members SET last_attendance_date=? WHERE id=?", (today.isoformat(), m_a["member_id"]))
        conn.commit()
        conn.close()
        self.assertEqual(get_full_member_profile(self.gid, m_a["member_id"])["inactivity_category"], "active_visitor")

    def test_07_whatsapp_deterministic_commands(self):
        m = register_member(self.gid, "Priya Nair", "+919876500040")
        monthly = list_plans(self.gid)[0]
        record_payment_and_activate(self.gid, m["member_id"], monthly["id"], 1000, "upi", 1, notify_whatsapp=False)

        # Status command
        reply = handle_whatsapp_command(self.gid, "whatsapp:+919876500040", "My membership status")
        self.assertIn("ACTIVE", reply)
        self.assertIn("Monthly", reply)

        # Unknown number must NOT leak info
        unreg = handle_whatsapp_command(self.gid, "+919876599999", "status")
        self.assertIn("could not find", unreg.lower())

        # Booking command & cancellation
        cats = {c["slug"]: c for c in list_categories(self.gid)}
        tmrw = (gym_today() + timedelta(days=2)).isoformat()
        b = create_booking(self.gid, "Priya Nair", "+919876500040", cats["gym_session"]["id"], tmrw, "09:00", notify_whatsapp=False)
        b_reply = handle_whatsapp_command(self.gid, "+919876500040", "my bookings")
        self.assertIn(b["booking_code"], b_reply)
        c_reply = handle_whatsapp_command(self.gid, "+919876500040", f"cancel {b['booking_code']}")
        self.assertIn("cancelled", c_reply.lower())

        # Opt-out & opt-in
        handle_whatsapp_command(self.gid, "+919876500040", "STOP")
        self.assertEqual(get_full_member_profile(self.gid, m["member_id"])["whatsapp_opt_in"], 0)
        handle_whatsapp_command(self.gid, "+919876500040", "OPTIN")
        self.assertEqual(get_full_member_profile(self.gid, m["member_id"])["whatsapp_opt_in"], 1)

    def test_08_rbac_routes_csrf_and_analytics(self):
        # Create receptionist account
        r_staff = create_staff(self.gid, "Front Desk", "desk@gymflow.test", "DeskPass!123", role="receptionist", actor=self.owner)
        self.assertTrue(r_staff["success"])

        # Receptionist logs in: operational routes OK, owner-only routes redirected/blocked
        res = self._staff_login("desk@gymflow.test", "DeskPass!123")
        self.assertEqual(res.status_code, 302)
        for path in ("/admin/", "/admin/members", "/admin/scanner", "/admin/bookings", "/admin/payments", "/admin/plans", "/admin/attendance", "/admin/retention"):
            self.assertEqual(self.client.get(path).status_code, 200, f"Receptionist failed {path}")
        for owner_path in ("/admin/analytics", "/admin/settings", "/admin/staff", "/admin/booking-config"):
            self.assertEqual(self.client.get(owner_path).status_code, 302, f"Receptionist should NOT access {owner_path}")

        # Logout & login as Owner: ALL routes + CSV exports return 200
        self.client.get("/admin/logout")
        res = self._staff_login("owner@gymflow.test", "OwnerPass!123")
        self.assertEqual(res.status_code, 302)
        for path in (
            "/admin/", "/admin/members", "/admin/scanner", "/admin/bookings", "/admin/payments",
            "/admin/plans", "/admin/attendance", "/admin/retention", "/admin/analytics",
            "/admin/settings", "/admin/staff", "/admin/booking-config",
            "/admin/payments/export", "/admin/bookings/export", "/admin/attendance/export",
        ):
            self.assertEqual(self.client.get(path).status_code, 200, f"Owner failed {path}")

        # Public routes return 200
        for pub_path in ("/", "/health", "/book", "/member/login"):
            self.assertEqual(self.client.get(pub_path).status_code, 200, f"Public failed {pub_path}")

        # Missing CSRF rejected
        bad_post = self.client.post("/admin/members/create", data={"full_name": "NoCSRF", "phone": "+91999"})
        self.assertEqual(bad_post.status_code, 400)

        # Analytics query works accurately
        today_s = gym_today().isoformat()
        an = get_full_analytics(self.gid, today_s, today_s)
        self.assertEqual(an["range_revenue"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
