"""Phase B6 offline business operations verification matrix across all 7 business types.

Verifies:
- All 7 types: retail, dairy, pharmacy, hardware, wholesale, services, other.
- Every core business operation across REST, services, and Gemini tools.
- Feature guards, ownership/cross-business ID rejection, auth enforcement.
- Dashboard zero-baseline accuracy and post-transaction/undo reconciliation.
- Explicit confirmation gates for destructive/consequential operations.

Zero live Gemini/Voqalize/Cortex calls. Isolated temporary SQLite databases.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config.settings import settings
from backend.database.connection import db_session, init_db
from backend.main import app
from backend.voice.tools import ToolContext, tool_registry

ALL_TYPES = ("retail", "dairy", "pharmacy", "hardware", "wholesale", "services", "other")


class PhaseB6TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b6.db"
        self._orig = (
            settings.database_path,
            settings.seed_demo_data,
            settings.llm_enabled,
        )
        settings.database_path = self._db_path
        settings.seed_demo_data = False
        settings.llm_enabled = False
        init_db()
        self.client_a = TestClient(app)
        self.client_b = TestClient(app)
        self.anon = TestClient(app)

    def tearDown(self) -> None:
        self.client_a.close()
        self.client_b.close()
        self.anon.close()
        settings.database_path, settings.seed_demo_data, settings.llm_enabled = self._orig
        self._tmpdir.cleanup()

    def _signup(self, client: TestClient, *, email: str, phone: str, biz_type: str, name: str = "Owner"):
        r = client.post(
            "/api/auth/signup",
            json={
                "full_name": name,
                "business_name": f"{biz_type.title()} Biz",
                "email": email,
                "phone": phone,
                "password": "Password123!",
                "confirm_password": "Password123!",
                "business_type": biz_type,
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["user"], data["businesses"][0]

    def _create_biz(self, client: TestClient, biz_type: str):
        r = client.post("/api/businesses", json={"name": f"{biz_type.title()} Branch", "business_type": biz_type})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_all_7_business_types_feature_matrix_and_zero_baseline(self) -> None:
        user, first = self._signup(self.client_a, email="matrix@b6.test", phone="9876540001", biz_type="retail")
        businesses = {"retail": first}
        for btype in ALL_TYPES:
            if btype != "retail":
                businesses[btype] = self._create_biz(self.client_a, btype)

        for btype in ALL_TYPES:
            biz = businesses[btype]
            bid = biz["id"]
            ctx = ToolContext(user_id=user["id"], business_id=bid, source="voice")

            # Clean zero baseline dashboard & tasks (no fabricated metrics/records)
            dash = self.client_a.get(f"/api/businesses/{bid}/dashboard")
            self.assertEqual(dash.status_code, 200, f"{btype} dashboard failed")
            k = dash.json()["kpis"]
            self.assertEqual(k["today_sales"], 0)
            self.assertEqual(k["today_orders"], 0)
            self.assertEqual(k["outstanding_balances"], 0)
            self.assertEqual(k["total_products"], 0)
            self.assertEqual(self.client_a.get(f"/api/businesses/{bid}/tasks").json()["items"], [])

            # Tasks allowed on ALL 7 types
            tr = self.client_a.post(f"/api/businesses/{bid}/tasks", json={"title": f"{btype} check"})
            self.assertEqual(tr.status_code, 201, f"{btype} create task failed")

            # Customers allowed on ALL 7 types (including Pharmacy Patient Accounts)
            cr = self.client_a.post(f"/api/businesses/{bid}/customers", json={"name": f"{btype} Customer"})
            self.assertEqual(cr.status_code, 201, f"{btype} create customer failed")
            cid = cr.json()["id"]

            # Inventory feature check
            inv_allowed = btype != "services"
            pr = self.client_a.post(
                f"/api/businesses/{bid}/products",
                json={"name": f"{btype} Item", "unit": "unit", "unit_price": 100, "cost_price": 80, "stock_qty": 4, "reorder_level": 10},
            )
            self.assertEqual(pr.status_code, 201 if inv_allowed else 403, f"{btype} create product")

            # Reordering feature check
            reorder_allowed = btype not in {"services", "dairy"}
            rr = self.client_a.post(f"/api/businesses/{bid}/reorder/generate")
            self.assertEqual(rr.status_code, 200 if reorder_allowed else 403, f"{btype} reorder generate")

            # Dairy supply feature check
            dairy_allowed = btype == "dairy"
            dr = self.client_a.post(
                f"/api/businesses/{bid}/dairy/supplies",
                json={"customer_id": cid, "quantity": 2},
            )
            self.assertEqual(dr.status_code, 201 if dairy_allowed else 403, f"{btype} dairy supply")

            # Service bookings & service_invoice feature check
            svc_allowed = btype == "services"
            br = self.client_a.post(
                f"/api/businesses/{bid}/bookings",
                json={"customer_id": cid, "client_name": "Client", "service_name": "Consult", "scheduled_date": "2026-12-28", "amount": 500},
            )
            self.assertEqual(br.status_code, 201 if svc_allowed else 403, f"{btype} booking create")
            sir = self.client_a.post(
                f"/api/businesses/{bid}/transactions",
                json={"tx_type": "service_invoice", "customer_id": cid, "amount": 500, "payment_method": "upi"},
            )
            self.assertEqual(sir.status_code, 201 if svc_allowed else 403, f"{btype} service_invoice")

            # Pharmacy batch expiry tool check
            exp = tool_registry.dispatch(ctx, "get_expiring_batches", {"days_ahead": 60})
            if btype == "pharmacy":
                self.assertTrue(exp["ok"], f"{btype} get_expiring_batches should succeed")
            else:
                self.assertFalse(exp["ok"], f"{btype} get_expiring_batches should fail")
                self.assertEqual(exp["error"], "feature_disabled")

    def test_cross_business_id_injection_and_date_validation(self) -> None:
        _, svc_a = self._signup(self.client_a, email="sec_a@b6.test", phone="9876540010", biz_type="services")
        dairy_a = self._create_biz(self.client_a, "dairy")
        retail_a = self._create_biz(self.client_a, "retail")
        _, retail_b = self._signup(self.client_b, email="sec_b@b6.test", phone="9876540011", biz_type="retail")

        cust_b = self.client_b.post(f"/api/businesses/{retail_b['id']}/customers", json={"name": "Foreign Cust"}).json()
        prod_b = self.client_b.post(f"/api/businesses/{retail_b['id']}/products", json={"name": "Foreign Prod", "unit_price": 50, "stock_qty": 10}).json()

        # Booking with foreign customer_id -> 404
        r = self.client_a.post(
            f"/api/businesses/{svc_a['id']}/bookings",
            json={"customer_id": cust_b["id"], "client_name": "Spoof", "service_name": "Fix", "scheduled_date": "2026-12-28", "amount": 100},
        )
        self.assertEqual(r.status_code, 404)

        # Booking with malformed date -> 400
        r = self.client_a.post(
            f"/api/businesses/{svc_a['id']}/bookings",
            json={"client_name": "Legit", "service_name": "Fix", "scheduled_date": "tomorrow", "amount": 100},
        )
        self.assertEqual(r.status_code, 400)

        # Dairy supply with foreign customer_id -> 404 and NO orphan transaction!
        r = self.client_a.post(
            f"/api/businesses/{dairy_a['id']}/dairy/supplies",
            json={"customer_id": cust_b["id"], "quantity": 2},
        )
        self.assertEqual(r.status_code, 404)
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions WHERE business_id = ?", (dairy_a["id"],)).fetchone()[0], 0)

        # Retail transaction with foreign product_id or customer_id -> 404
        r1 = self.client_a.post(
            f"/api/businesses/{retail_a['id']}/transactions",
            json={"tx_type": "sale", "product_id": prod_b["id"], "quantity": 1, "amount": 50},
        )
        r2 = self.client_a.post(
            f"/api/businesses/{retail_a['id']}/transactions",
            json={"tx_type": "sale", "customer_id": cust_b["id"], "amount": 50},
        )
        self.assertEqual(r1.status_code, 404)
        self.assertEqual(r2.status_code, 404)

    def test_confirmation_gates_undo_and_dashboard_reconciliation(self) -> None:
        user, retail = self._signup(self.client_a, email="ops@b6.test", phone="9876540020", biz_type="retail")
        bid = retail["id"]
        prod = self.client_a.post(
            f"/api/businesses/{bid}/products",
            json={"name": "Atta", "unit": "kg", "unit_price": 50, "cost_price": 40, "stock_qty": 20, "reorder_level": 5},
        ).json()
        cust = self.client_a.post(f"/api/businesses/{bid}/customers", json={"name": "Ramesh"}).json()

        # Destructive REST routes require explicit confirmation
        self.assertEqual(self.client_a.delete(f"/api/businesses/{bid}/products/{prod['id']}").status_code, 400)
        self.assertEqual(self.client_a.post(f"/api/businesses/{bid}/customers/{cust['id']}/delete", json={"confirm": False}).status_code, 400)

        # Credit sale updates stock, customer due, and dashboard
        sale = self.client_a.post(
            f"/api/businesses/{bid}/transactions",
            json={"tx_type": "sale", "product_id": prod["id"], "customer_id": cust["id"], "quantity": 4, "payment_method": "credit"},
        )
        self.assertEqual(sale.status_code, 201)
        dash = self.client_a.get(f"/api/businesses/{bid}/dashboard").json()["kpis"]
        self.assertEqual(dash["today_sales"], 200)
        self.assertEqual(dash["outstanding_balances"], 200)

        # Undo atomically reverses sale, stock, and balance
        undo = self.client_a.post(f"/api/businesses/{bid}/transactions/undo")
        self.assertEqual(undo.status_code, 200)
        dash2 = self.client_a.get(f"/api/businesses/{bid}/dashboard").json()["kpis"]
        self.assertEqual(dash2["today_sales"], 0)
        self.assertEqual(dash2["outstanding_balances"], 0)
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT stock_qty FROM products WHERE id = ?", (prod["id"],)).fetchone()["stock_qty"], 20)

    def test_unauthenticated_requests_rejected_401(self) -> None:
        for method, path in [
            ("GET", "/api/businesses/1/tasks"),
            ("GET", "/api/businesses/1/products"),
            ("GET", "/api/businesses/1/customers"),
            ("GET", "/api/businesses/1/transactions"),
            ("GET", "/api/businesses/1/dairy/supplies"),
            ("GET", "/api/businesses/1/bookings"),
            ("GET", "/api/businesses/1/reorder"),
            ("GET", "/api/businesses/1/dashboard"),
            ("POST", "/api/businesses/1/voice/command"),
        ]:
            fn = getattr(self.anon, method.lower())
            r = fn(path, json={"text": "hi"}) if method == "POST" else fn(path)
            self.assertEqual(r.status_code, 401, f"{method} {path} must require auth")


if __name__ == "__main__":
    unittest.main()
