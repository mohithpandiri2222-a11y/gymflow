from datetime import date, datetime, timedelta
from db.connection import get_db, gym_today
from services.member_service import list_members


def resolve_date_range(preset: str = "this_month", start_str: str = "", end_str: str = "") -> tuple[str, str, str]:
    today = gym_today()
    if preset == "today":
        return today.isoformat(), today.isoformat(), "today"
    if preset == "last_7":
        return (today - timedelta(days=6)).isoformat(), today.isoformat(), "last_7"
    if preset == "last_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        first_prev = last_prev.replace(day=1)
        return first_prev.isoformat(), last_prev.isoformat(), "last_month"
    if preset == "this_year":
        return date(today.year, 1, 1).isoformat(), today.isoformat(), "this_year"
    if preset == "custom" and start_str and end_str:
        try:
            s_d = datetime.strptime(start_str, "%Y-%m-%d").date()
            e_d = datetime.strptime(end_str, "%Y-%m-%d").date()
            if s_d > e_d:
                s_d, e_d = e_d, s_d
            return s_d.isoformat(), e_d.isoformat(), "custom"
        except ValueError:
            pass
    # default: this_month
    return today.replace(day=1).isoformat(), today.isoformat(), "this_month"


def get_dashboard_kpis(gym_id: int) -> dict:
    """Compute all 16 real DB-backed dashboard KPI cards."""
    today = gym_today()
    today_s = today.isoformat()
    month_prefix = today.strftime("%Y-%m")
    year_prefix = today.strftime("%Y")

    members = list_members(gym_id)
    total_members = len(members)
    active_members = sum(1 for m in members if m["membership_status"] in ("active", "expiring_soon"))
    expiring_soon = sum(1 for m in members if m["membership_status"] == "expiring_soon")
    expired_members = sum(1 for m in members if m["membership_status"] in ("expired", "none"))
    inactive_members = sum(1 for m in members if m["inactivity_category"] in ("inactive_3", "inactive_7", "inactive_14"))
    inactive_3 = sum(1 for m in members if m["inactivity_category"] == "inactive_3")
    inactive_7 = sum(1 for m in members if m["inactivity_category"] == "inactive_7")
    inactive_14 = sum(1 for m in members if m["inactivity_category"] == "inactive_14")
    never_visited = sum(1 for m in members if m["inactivity_category"] == "never_visited")
    new_registrations_month = sum(1 for m in members if (m.get("created_at") or "").startswith(month_prefix))

    conn = get_db()
    total_bookings = conn.execute("SELECT COUNT(*) FROM bookings WHERE gym_id=?", (gym_id,)).fetchone()[0]
    today_bookings = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND booking_date=? AND status IN ('pending','confirmed','completed')",
        (gym_id, today_s),
    ).fetchone()[0]
    monthly_bookings = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND booking_date LIKE ?", (gym_id, f"{month_prefix}%")
    ).fetchone()[0]
    yearly_bookings = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND booking_date LIKE ?", (gym_id, f"{year_prefix}%")
    ).fetchone()[0]
    cancelled_bookings = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND status='cancelled'", (gym_id,)
    ).fetchone()[0]

    # Confirmed payments ONLY count as revenue!
    total_revenue = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed'", (gym_id,)
    ).fetchone()[0]
    monthly_revenue = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date LIKE ?",
        (gym_id, f"{month_prefix}%"),
    ).fetchone()[0]
    yearly_revenue = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date LIKE ?",
        (gym_id, f"{year_prefix}%"),
    ).fetchone()[0]
    pending_payments = conn.execute(
        "SELECT COUNT(*) FROM memberships WHERE gym_id=? AND status='pending_payment'", (gym_id,)
    ).fetchone()[0]
    outstanding_balance = conn.execute(
        """SELECT COALESCE(SUM(MAX(0, plan_price_snapshot - amount_paid)), 0)
           FROM memberships WHERE gym_id=? AND status='pending_payment'""",
        (gym_id,),
    ).fetchone()[0]
    today_attendance = conn.execute(
        "SELECT COUNT(*) FROM attendance WHERE gym_id=? AND check_in_date=?", (gym_id, today_s)
    ).fetchone()[0]
    conn.close()

    return {
        "total_members": total_members,
        "active_members": active_members,
        "expired_members": expired_members,
        "new_registrations": new_registrations_month,
        "total_bookings": total_bookings,
        "today_bookings": today_bookings,
        "monthly_bookings": monthly_bookings,
        "yearly_bookings": yearly_bookings,
        "cancelled_bookings": cancelled_bookings,
        "total_revenue": round(float(total_revenue), 2),
        "monthly_revenue": round(float(monthly_revenue), 2),
        "yearly_revenue": round(float(yearly_revenue), 2),
        "today_attendance": today_attendance,
        "inactive_members": inactive_members,
        "inactive_3": inactive_3,
        "inactive_7": inactive_7,
        "inactive_14": inactive_14,
        "never_visited": never_visited,
        "expiring_soon": expiring_soon,
        "pending_payments": pending_payments,
        "outstanding_balance": round(float(outstanding_balance), 2),
    }


def get_full_analytics(gym_id: int, start_date: str, end_date: str) -> dict:
    """Detailed range-scoped analytics using real DB records only."""
    conn = get_db()
    # Bookings trend & breakdown
    booking_trend = [dict(r) for r in conn.execute(
        """SELECT booking_date as label, COUNT(*) as count
           FROM bookings WHERE gym_id=? AND booking_date BETWEEN ? AND ?
           GROUP BY booking_date ORDER BY booking_date""",
        (gym_id, start_date, end_date),
    ).fetchall()]
    booking_by_status = [dict(r) for r in conn.execute(
        """SELECT status, COUNT(*) as count
           FROM bookings WHERE gym_id=? AND booking_date BETWEEN ? AND ?
           GROUP BY status ORDER BY count DESC""",
        (gym_id, start_date, end_date),
    ).fetchall()]
    booking_by_category = [dict(r) for r in conn.execute(
        """SELECT bc.name as label, COUNT(*) as count
           FROM bookings b JOIN booking_categories bc ON b.category_id=bc.id
           WHERE b.gym_id=? AND b.booking_date BETWEEN ? AND ?
           GROUP BY bc.name ORDER BY count DESC""",
        (gym_id, start_date, end_date),
    ).fetchall()]
    booking_by_trainer = [dict(r) for r in conn.execute(
        """SELECT t.full_name as label, COUNT(*) as count
           FROM bookings b JOIN trainers t ON b.trainer_id=t.id
           WHERE b.gym_id=? AND b.booking_date BETWEEN ? AND ? AND b.status!='cancelled'
           GROUP BY t.full_name ORDER BY count DESC""",
        (gym_id, start_date, end_date),
    ).fetchall()]

    # Revenue trend & breakdown (CONFIRMED ONLY)
    revenue_trend = [dict(r) for r in conn.execute(
        """SELECT payment_date as label, ROUND(SUM(amount), 2) as total
           FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date BETWEEN ? AND ?
           GROUP BY payment_date ORDER BY payment_date""",
        (gym_id, start_date, end_date),
    ).fetchall()]
    revenue_by_plan = [dict(r) for r in conn.execute(
        """SELECT COALESCE(mp.name, 'Unassigned') as label, ROUND(SUM(p.amount), 2) as total
           FROM payments p LEFT JOIN membership_plans mp ON p.plan_id=mp.id
           WHERE p.gym_id=? AND p.payment_status='confirmed' AND p.payment_date BETWEEN ? AND ?
           GROUP BY label ORDER BY total DESC""",
        (gym_id, start_date, end_date),
    ).fetchall()]
    revenue_by_method = [dict(r) for r in conn.execute(
        """SELECT UPPER(payment_method) as label, ROUND(SUM(amount), 2) as total
           FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date BETWEEN ? AND ?
           GROUP BY payment_method ORDER BY total DESC""",
        (gym_id, start_date, end_date),
    ).fetchall()]

    range_revenue = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date BETWEEN ? AND ?",
        (gym_id, start_date, end_date),
    ).fetchone()[0]
    range_bookings = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE gym_id=? AND booking_date BETWEEN ? AND ?",
        (gym_id, start_date, end_date),
    ).fetchone()[0]
    range_attendance = conn.execute(
        "SELECT COUNT(*) FROM attendance WHERE gym_id=? AND check_in_date BETWEEN ? AND ?",
        (gym_id, start_date, end_date),
    ).fetchone()[0]
    renewals_count = conn.execute(
        """SELECT COUNT(*) FROM audit_logs
           WHERE gym_id=? AND action='payment.confirmed_renewal' AND substr(created_at, 1, 10) BETWEEN ? AND ?""",
        (gym_id, start_date, end_date),
    ).fetchone()[0]

    # Attendance trend
    attendance_trend = [dict(r) for r in conn.execute(
        """SELECT check_in_date as label, COUNT(*) as count
           FROM attendance WHERE gym_id=? AND check_in_date BETWEEN ? AND ?
           GROUP BY check_in_date ORDER BY check_in_date""",
        (gym_id, start_date, end_date),
    ).fetchall()]

    # Membership distribution by plan
    membership_by_plan = [dict(r) for r in conn.execute(
        """SELECT mp.name as label, COUNT(*) as count
           FROM memberships ms JOIN membership_plans mp ON ms.plan_id=mp.id
           WHERE ms.gym_id=? AND ms.status='active'
           GROUP BY mp.name ORDER BY count DESC""",
        (gym_id,),
    ).fetchall()]
    conn.close()

    # Previous period comparison (same length right before start_date)
    s_d = datetime.strptime(start_date, "%Y-%m-%d").date()
    e_d = datetime.strptime(end_date, "%Y-%m-%d").date()
    span = max(1, (e_d - s_d).days + 1)
    prev_end = s_d - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    conn = get_db()
    prev_revenue = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE gym_id=? AND payment_status='confirmed' AND payment_date BETWEEN ? AND ?",
        (gym_id, prev_start.isoformat(), prev_end.isoformat()),
    ).fetchone()[0]
    conn.close()

    kpis = get_dashboard_kpis(gym_id)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "range_revenue": round(float(range_revenue), 2),
        "prev_revenue": round(float(prev_revenue), 2),
        "range_bookings": range_bookings,
        "range_attendance": range_attendance,
        "renewals_count": renewals_count,
        "booking_trend": booking_trend,
        "booking_by_status": booking_by_status,
        "booking_by_category": booking_by_category,
        "booking_by_trainer": booking_by_trainer,
        "revenue_trend": revenue_trend,
        "revenue_by_plan": revenue_by_plan,
        "revenue_by_method": revenue_by_method,
        "attendance_trend": attendance_trend,
        "membership_by_plan": membership_by_plan,
        "kpis": kpis,
    }
