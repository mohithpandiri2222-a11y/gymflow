import os
import re
import shutil
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

os.environ["DISABLE_APP_SCHEDULER"] = "true"
os.environ["SECRET_KEY"] = "pay-val-test-secret"
os.environ["OWNER_EMAIL"] = "owner@gymflow.test"
os.environ["OWNER_PASSWORD"] = "OwnerPass!123"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["TWILIO_WHATSAPP_FROM"] = ""

import app as app_module
from db.connection import get_db, get_default_gym_id, gym_today
from services.analytics_service import get_dashboard_kpis
from services.attendance_service import scan_qr_and_record_attendance
from services.member_service import get_member_by_id, register_member
from services.membership_service import list_plans
from services.payment_service import get_member_payment_progress, get_payment_summary, record_payment_and_activate
from services.wallet_service import ensure_wallet_pass


class PaymentValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="gf_payval_")
        self.db_path = os.path.join(self.tmpdir, "gymflow.db")
        self.app = app_module.create_app(start_bg_scheduler=False, db_path=self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.gid = get_default_gym_id()
        self.owner = {"id": 1, "full_name": "Owner", "role": "owner", "gym_id": self.gid}
        self.monthly = next(p for p in list_plans(self.gid) if p["name"] == "Monthly")  # ₹1,000

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # 1. ₹1 against ₹1,000 -> PENDING
    def test_01_one_rupee_remains_pending(self):
        m = register_member(self.gid, "User One", "+919876600001")
        r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 1, "cash", 1, notify_whatsapp=False)
        self.assertTrue(r["success"])
        self.assertFalse(r["is_fully_paid"])
        self.assertEqual(r["membership_status"], "pending_payment")
        self.assertEqual(r["balance_due"], 999.0)
        self.assertEqual(get_member_by_id(self.gid, m["member_id"])["membership_label"], "PENDING PAYMENT")

    # 2. ₹50 against ₹1,000 -> PENDING (Abhinav scenario)
    def test_02_fifty_rupees_remains_pending(self):
        m = register_member(self.gid, "Abhinav Test", "+919876600002")
        r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 50, "cash", 1, notify_whatsapp=False)
        self.assertTrue(r["success"])
        self.assertFalse(r["is_fully_paid"])
        self.assertEqual(r["total_paid"], 50.0)
        self.assertEqual(r["balance_due"], 950.0)
        prof = get_member_by_id(self.gid, m["member_id"])
        self.assertEqual(prof["membership_status"], "pending_payment")
        self.assertFalse(prof["is_allowed"])

    # 3. ₹999 against ₹1,000 -> PENDING
    def test_03_nine_ninety_nine_remains_pending(self):
        m = register_member(self.gid, "User 999", "+919876600003")
        r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 999, "upi", 1, notify_whatsapp=False)
        self.assertTrue(r["success"])
        self.assertFalse(r["is_fully_paid"])
        self.assertEqual(r["balance_due"], 1.0)
        self.assertEqual(r["membership_status"], "pending_payment")

    # 4. ₹1,000 against ₹1,000 -> ACTIVE
    def test_04_full_payment_activates(self):
        m = register_member(self.gid, "Full Payer", "+919876600004")
        r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 1000, "upi", 1, notify_whatsapp=False)
        self.assertTrue(r["success"])
        self.assertTrue(r["is_fully_paid"])
        self.assertEqual(r["balance_due"], 0.0)
        self.assertEqual(r["membership_status"], "active")
        self.assertTrue(get_member_by_id(self.gid, m["member_id"])["is_allowed"])

    # 5. Multiple partial payments (50 + 200 + 500 + 250 = 1000) -> ACTIVE only after final payment, ONE membership row
    def test_05_partial_payments_accumulate_single_membership(self):
        m = register_member(self.gid, "Installment User", "+919876600005")
        steps = [
            (50, 50.0, 950.0, "pending_payment", False),
            (200, 250.0, 750.0, "pending_payment", False),
            (500, 750.0, 250.0, "pending_payment", False),
            (250, 1000.0, 0.0, "active", True),
        ]
        ms_ids = set()
        for idx, (amt, exp_total, exp_bal, exp_status, exp_full) in enumerate(steps):
            r = record_payment_and_activate(
                self.gid, m["member_id"], self.monthly["id"], amt, "cash", 1,
                idempotency_key=f"inst-{idx}", notify_whatsapp=False,
            )
            self.assertTrue(r["success"])
            self.assertEqual(r["total_paid"], exp_total)
            self.assertEqual(r["balance_due"], exp_bal)
            self.assertEqual(r["membership_status"], exp_status)
            self.assertEqual(r["is_fully_paid"], exp_full)
            ms_ids.add(r["membership_id"])

        # MUST reuse the exact same membership row!
        self.assertEqual(len(ms_ids), 1)
        conn = get_db()
        pay_cnt = conn.execute("SELECT COUNT(*) FROM payments WHERE member_id=?", (m["member_id"],)).fetchone()[0]
        ms_cnt = conn.execute("SELECT COUNT(*) FROM memberships WHERE member_id=?", (m["member_id"],)).fetchone()[0]
        conn.close()
        self.assertEqual(pay_cnt, 4)
        self.assertEqual(ms_cnt, 1)

    # 6. Overpayment -> ACTIVE with correct excess amount
    def test_06_overpayment_activates_with_excess(self):
        m = register_member(self.gid, "Overpayer", "+919876600006")
        r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 1200, "upi", 1, notify_whatsapp=False)
        self.assertTrue(r["success"])
        self.assertTrue(r["is_fully_paid"])
        self.assertEqual(r["membership_status"], "active")
        self.assertEqual(r["balance_due"], 0.0)
        self.assertEqual(r["excess_amount"], 200.0)

    # 7. Duplicate payment request -> no duplicate collection
    def test_07_duplicate_payment_blocked(self):
        m = register_member(self.gid, "Dup User", "+919876600007")
        r1 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 500, "cash", 1, idempotency_key="dup-key-1", notify_whatsapp=False)
        r2 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 500, "cash", 1, idempotency_key="dup-key-1", notify_whatsapp=False)
        self.assertTrue(r1["success"])
        self.assertFalse(r2["success"])
        self.assertTrue(r2.get("duplicate"))
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 500.0)

    # 8. Failed payment transaction -> no accidental activation
    def test_08_failed_transaction_rolls_back(self):
        m = register_member(self.gid, "Rollback User", "+919876600008")
        with patch("services.payment_service.next_code", side_effect=RuntimeError("Simulated DB failure")):
            r = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        self.assertFalse(r["success"])
        conn = get_db()
        ms_cnt = conn.execute("SELECT COUNT(*) FROM memberships WHERE member_id=?", (m["member_id"],)).fetchone()[0]
        pay_cnt = conn.execute("SELECT COUNT(*) FROM payments WHERE member_id=?", (m["member_id"],)).fetchone()[0]
        conn.close()
        self.assertEqual((ms_cnt, pay_cnt), (0, 0))

    # 9 & 10. Expired membership & partially paid membership -> QR attendance rejected (plus defense-in-depth!)
    def test_09_10_qr_blocks_expired_and_partial_membership(self):
        m_part = register_member(self.gid, "Partial QR", "+919876600009")
        wp_part = ensure_wallet_pass(self.gid, m_part["member_id"])
        record_payment_and_activate(self.gid, m_part["member_id"], self.monthly["id"], 50, "cash", 1, notify_whatsapp=False)

        scan_p = scan_qr_and_record_attendance(self.gid, wp_part["qr_token"], scanner_user=self.owner)
        self.assertFalse(scan_p["success"])
        self.assertEqual(scan_p["result"], "pending_payment")
        self.assertFalse(scan_p["attendance_recorded"])
        self.assertEqual(scan_p["balance_due"], 950.0)

        # Defense-in-depth: even if DB row corrupted to 'active' with only ₹50 paid, QR MUST block!
        conn = get_db()
        conn.execute("UPDATE memberships SET status='active' WHERE member_id=?", (m_part["member_id"],))
        conn.commit()
        conn.close()
        scan_corrupt = scan_qr_and_record_attendance(self.gid, wp_part["qr_token"], scanner_user=self.owner)
        self.assertFalse(scan_corrupt["success"])
        self.assertEqual(scan_corrupt["result"], "pending_payment")

        # Expired membership rejected
        m_exp = register_member(self.gid, "Expired QR", "+919876600010")
        wp_exp = ensure_wallet_pass(self.gid, m_exp["member_id"])
        record_payment_and_activate(self.gid, m_exp["member_id"], self.monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        conn = get_db()
        conn.execute("UPDATE memberships SET expiry_date=? WHERE member_id=?", ((gym_today() - timedelta(days=1)).isoformat(), m_exp["member_id"]))
        conn.commit()
        conn.close()
        scan_e = scan_qr_and_record_attendance(self.gid, wp_exp["qr_token"], scanner_user=self.owner)
        self.assertFalse(scan_e["success"])
        self.assertEqual(scan_e["result"], "expired")

    # 11. Dashboard revenue counts ONLY actual confirmed collections + accurate outstanding balance
    def test_11_revenue_and_outstanding_balance(self):
        m = register_member(self.gid, "Rev User", "+919876600011")
        record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 50, "cash", 1, notify_whatsapp=False)
        kpis = get_dashboard_kpis(self.gid)
        summary = get_payment_summary(self.gid)
        self.assertEqual(kpis["total_revenue"], 50.0)
        self.assertEqual(kpis["monthly_revenue"], 50.0)
        self.assertEqual(kpis["pending_payments"], 1)
        self.assertEqual(kpis["outstanding_balance"], 950.0)
        self.assertEqual(summary["outstanding_balance"], 950.0)

        # Progress API endpoint returns authoritative DB values
        lr = self.client.get("/admin/login")
        csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', lr.get_data(as_text=True)).group(1)
        self.client.post("/admin/login", data={"email": "owner@gymflow.test", "password": "OwnerPass!123", "csrf_token": csrf})
        api_p = self.client.get(f"/admin/api/member-plan-progress?member_id={m['member_id']}&plan_id={self.monthly['id']}")
        self.assertEqual(api_p.status_code, 200)
        data = api_p.get_json()
        self.assertEqual((data["plan_price"], data["previously_paid"], data["balance_due"]), (1000.0, 50.0, 950.0))

    # 12. Membership renewal with partial payment keeps current active plan until renewal is fully paid
    def test_12_partial_renewal_preserves_active_plan_until_paid_in_full(self):
        m = register_member(self.gid, "Renew User", "+919876600012")
        r1 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 1000, "cash", 1, notify_whatsapp=False)
        self.assertEqual(r1["membership_status"], "active")
        first_expiry = r1["expiry_date"]

        # Partial renewal (₹300 of ₹1,000) -> old plan stays active; renewal stays pending_payment!
        r2 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 300, "upi", 1, notify_whatsapp=False)
        self.assertFalse(r2["is_fully_paid"])
        self.assertEqual(r2["membership_status"], "pending_payment")
        self.assertEqual(r2["balance_due"], 700.0)
        prof_mid = get_member_by_id(self.gid, m["member_id"])
        self.assertEqual(prof_mid["expiry_date"], first_expiry)
        self.assertEqual(prof_mid["pending_balance_due"], 700.0)

        # Complete renewal (₹700) -> old plan superseded, new expiry carries forward!
        r3 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 700, "cash", 1, notify_whatsapp=False)
        self.assertTrue(r3["is_fully_paid"])
        self.assertEqual(r3["membership_status"], "active")
        self.assertGreater(r3["expiry_date"], first_expiry)
        self.assertEqual(get_dashboard_kpis(self.gid)["total_revenue"], 2000.0)

    # 13. Exact Master Prompt sequence: ₹50 -> Pending ₹950 -> +₹450 -> Pending ₹500 -> +₹500 -> Active
    def test_13_exact_50_450_500_regression_and_whatsapp_page(self):
        from services.wallet_service import ensure_wallet_pass
        m = register_member(self.gid, "Step User", "+919876600013")
        qr = ensure_wallet_pass(self.gid, m["member_id"])["qr_token"]

        # Payment 1: ₹50
        p1 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 50, "cash", 1, notify_whatsapp=False)
        self.assertEqual((p1["membership_status"], p1["balance_due"]), ("pending_payment", 950.0))
        self.assertEqual(scan_qr_and_record_attendance(self.gid, qr)["result"], "pending_payment")

        # Payment 2: ₹450 (Total ₹500)
        p2 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 450, "upi", 1, notify_whatsapp=False)
        self.assertEqual((p2["membership_status"], p2["total_paid"], p2["balance_due"]), ("pending_payment", 500.0, 500.0))
        self.assertEqual(scan_qr_and_record_attendance(self.gid, qr)["result"], "pending_payment")

        # Verify single membership row (no duplicates created)
        conn = get_db()
        ms_count = conn.execute("SELECT COUNT(*) FROM memberships WHERE member_id=?", (m["member_id"],)).fetchone()[0]
        conn.close()
        self.assertEqual(ms_count, 1)

        # Final Payment 3: ₹500 (Total ₹1,000) -> ACTIVE & attendance allowed
        p3 = record_payment_and_activate(self.gid, m["member_id"], self.monthly["id"], 500, "cash", 1, notify_whatsapp=False)
        self.assertEqual((p3["membership_status"], p3["total_paid"], p3["balance_due"]), ("active", 1000.0, 0.0))
        self.assertTrue(scan_qr_and_record_attendance(self.gid, qr)["attendance_recorded"])

        # Verify /admin/whatsapp requires owner login and renders real DB data
        self.assertEqual(self.client.get("/admin/whatsapp").status_code, 302)
        lr = self.client.get("/admin/login")
        csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', lr.get_data(as_text=True)).group(1)
        self.client.post("/admin/login", data={"email": "owner@gymflow.test", "password": "OwnerPass!123", "csrf_token": csrf})
        wr = self.client.get("/admin/whatsapp")
        self.assertEqual(wr.status_code, 200)
        self.assertIn("WhatsApp Notifications", wr.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
