"""Dashboard analytics and reporting queries."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List

from backend.database.connection import db_session


def get_dashboard_summary(business_id: int) -> Dict[str, Any]:
    """Compute real-time business KPIs, charts, alerts, and recent activity."""
    today = date.today()
    today_str = today.isoformat()
    week_start = (today - timedelta(days=6)).isoformat()
    month_start = today.replace(day=1).isoformat()
    prev_month_end = today.replace(day=1) - timedelta(days=1)
    prev_month_start = prev_month_end.replace(day=1).isoformat()

    revenue_types = ("sale", "dairy_supply", "service_invoice")

    with db_session() as conn:
        # Total & period revenue
        total_rev = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id,),
        ).fetchone()[0]

        today_sales = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date = ?
              AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id, today_str),
        ).fetchone()[0]

        today_count = conn.execute(
            """
            SELECT COUNT(*) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date = ?
              AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id, today_str),
        ).fetchone()[0]

        week_rev = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date >= ?
              AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id, week_start),
        ).fetchone()[0]

        month_rev = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date >= ?
              AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id, month_start),
        ).fetchone()[0]

        prev_month_rev = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided'
              AND tx_date >= ? AND tx_date <= ?
              AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
            """,
            (business_id, prev_month_start, prev_month_end.isoformat()),
        ).fetchone()[0]

        month_expenses = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date >= ?
              AND tx_type IN ('expense', 'purchase')
            """,
            (business_id, month_start),
        ).fetchone()[0]

        payments_received_month = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date >= ? AND tx_type = 'payment'
            """,
            (business_id, month_start),
        ).fetchone()[0]

        # Customer dues
        dues_row = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN balance_due > 0 THEN balance_due ELSE 0 END), 0) AS total_dues,
                   COUNT(CASE WHEN balance_due > 0 THEN 1 END) AS pending_customers
            FROM customers WHERE business_id = ? AND is_active = 1
            """,
            (business_id,),
        ).fetchone()

        # Pending transactions count
        pending_tx_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt, COALESCE(SUM(amount - paid_amount), 0) AS amt
            FROM transactions
            WHERE business_id = ? AND status = 'pending'
            """,
            (business_id,),
        ).fetchone()

        # Inventory health
        inv_row = conn.execute(
            """
            SELECT COUNT(*) AS total_products,
                   COALESCE(SUM(stock_qty * cost_price), 0) AS inventory_value,
                   COUNT(CASE WHEN is_service = 0 AND stock_qty <= reorder_level THEN 1 END) AS low_stock_count
            FROM products WHERE business_id = ? AND is_active = 1
            """,
            (business_id,),
        ).fetchone()

        low_stock_items = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, category, unit, stock_qty, reorder_level, unit_price, cost_price, expiry_date
                FROM products
                WHERE business_id = ? AND is_active = 1 AND is_service = 0 AND stock_qty <= reorder_level
                ORDER BY (stock_qty - reorder_level) ASC LIMIT 8
                """,
                (business_id,),
            ).fetchall()
        ]

        # Expiring soon for pharmacy (within 90 days)
        expiry_cutoff = (today + timedelta(days=90)).isoformat()
        expiring_soon = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, batch_number, expiry_date, stock_qty, unit
                FROM products
                WHERE business_id = ? AND is_active = 1 AND expiry_date != '' AND expiry_date <= ?
                ORDER BY expiry_date ASC LIMIT 6
                """,
                (business_id, expiry_cutoff),
            ).fetchall()
        ]

        # Recent transactions
        recent_tx = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM transactions
                WHERE business_id = ?
                ORDER BY id DESC LIMIT 12
                """,
                (business_id,),
            ).fetchall()
        ]

        # Recent activity audit timeline
        activity = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM audit_logs
                WHERE business_id = ?
                ORDER BY id DESC LIMIT 12
                """,
                (business_id,),
            ).fetchall()
        ]

        # 14-day daily sales & expense series
        start_14 = (today - timedelta(days=13)).isoformat()
        daily_rows = conn.execute(
            """
            SELECT tx_date,
                   SUM(CASE WHEN tx_type IN ('sale', 'dairy_supply', 'service_invoice') THEN amount ELSE 0 END) AS sales,
                   SUM(CASE WHEN tx_type IN ('expense', 'purchase') THEN amount ELSE 0 END) AS outflow,
                   SUM(CASE WHEN tx_type = 'payment' THEN amount ELSE 0 END) AS payments
            FROM transactions
            WHERE business_id = ? AND status != 'voided' AND tx_date >= ?
            GROUP BY tx_date
            """,
            (business_id, start_14),
        ).fetchall()
        daily_map = {r["tx_date"]: dict(r) for r in daily_rows}
        daily_series: List[Dict[str, Any]] = []
        for i in range(13, -1, -1):
            d = today - timedelta(days=i)
            key = d.isoformat()
            entry = daily_map.get(key, {})
            daily_series.append(
                {
                    "date": key,
                    "label": d.strftime("%d %b"),
                    "day": d.strftime("%a"),
                    "sales": round(float(entry.get("sales") or 0), 2),
                    "outflow": round(float(entry.get("outflow") or 0), 2),
                    "payments": round(float(entry.get("payments") or 0), 2),
                }
            )

        # Weekly comparison (last 4 weeks)
        weekly_series: List[Dict[str, Any]] = []
        for w in range(3, -1, -1):
            w_end = today - timedelta(days=w * 7)
            w_start = w_end - timedelta(days=6)
            val = conn.execute(
                """
                SELECT COALESCE(SUM(amount), 0) FROM transactions
                WHERE business_id = ? AND status != 'voided'
                  AND tx_date >= ? AND tx_date <= ?
                  AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
                """,
                (business_id, w_start.isoformat(), w_end.isoformat()),
            ).fetchone()[0]
            weekly_series.append(
                {
                    "label": f"{w_start.strftime('%d %b')}",
                    "range": f"{w_start.strftime('%d %b')} – {w_end.strftime('%d %b')}",
                    "revenue": round(float(val or 0), 2),
                }
            )

        # Inventory distribution by category
        inv_dist = [
            {"category": r["category"] or "General", "value": round(float(r["val"] or 0), 2), "items": r["cnt"]}
            for r in conn.execute(
                """
                SELECT category, COUNT(*) AS cnt,
                       SUM(CASE WHEN is_service = 0 THEN stock_qty * unit_price ELSE unit_price END) AS val
                FROM products WHERE business_id = ? AND is_active = 1
                GROUP BY category ORDER BY val DESC LIMIT 6
                """,
                (business_id,),
            ).fetchall()
        ]

        # Expense breakdown
        exp_dist = [
            {"category": r["category"] or "Operating", "amount": round(float(r["amt"] or 0), 2)}
            for r in conn.execute(
                """
                SELECT category, SUM(amount) AS amt
                FROM transactions
                WHERE business_id = ? AND status != 'voided' AND tx_type IN ('expense', 'purchase')
                GROUP BY category ORDER BY amt DESC LIMIT 6
                """,
                (business_id,),
            ).fetchall()
        ]

        # Top customers by dues
        top_dues = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, phone, balance_due, daily_supply_item, daily_supply_qty
                FROM customers
                WHERE business_id = ? AND is_active = 1 AND balance_due > 0
                ORDER BY balance_due DESC LIMIT 6
                """,
                (business_id,),
            ).fetchall()
        ]

        growth_pct = 0.0
        if prev_month_rev > 0:
            growth_pct = round(((month_rev - prev_month_rev) / prev_month_rev) * 100, 1)

        return {
            "kpis": {
                "total_revenue": round(float(total_rev), 2),
                "today_sales": round(float(today_sales), 2),
                "today_orders": int(today_count),
                "week_revenue": round(float(week_rev), 2),
                "month_revenue": round(float(month_rev), 2),
                "prev_month_revenue": round(float(prev_month_rev), 2),
                "month_growth_pct": growth_pct,
                "month_expenses": round(float(month_expenses), 2),
                "month_profit_est": round(float(month_rev - month_expenses), 2),
                "payments_received_month": round(float(payments_received_month), 2),
                "outstanding_balances": round(float(dues_row["total_dues"]), 2),
                "pending_customers": int(dues_row["pending_customers"]),
                "pending_payments_amount": round(float(pending_tx_row["amt"]), 2),
                "pending_payments_count": int(pending_tx_row["cnt"]),
                "total_products": int(inv_row["total_products"]),
                "inventory_value": round(float(inv_row["inventory_value"]), 2),
                "low_stock_count": int(inv_row["low_stock_count"]),
            },
            "charts": {
                "daily_sales": daily_series,
                "weekly_revenue": weekly_series,
                "inventory_distribution": inv_dist,
                "expense_breakdown": exp_dist,
                "top_dues": top_dues,
            },
            "low_stock_items": low_stock_items,
            "expiring_soon": expiring_soon,
            "recent_transactions": recent_tx,
            "activity_timeline": activity,
        }
