"""Phase B1 verification tests: business feature guards, config alignment, tasks module, and migrations.

Runs completely offline against an isolated temporary SQLite database.
Never modifies the project database and never calls Gemini or Voqalize.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.config.settings import settings
from backend.database.connection import atomic_transaction, db_session, init_db
from backend.main import app
from backend.services.business_config import BUSINESS_MODULES, has_business_feature
from backend.services.transactions import (
    TransactionError,
    correct_transaction,
    generate_reorder_list,
    record_transaction,
)
from backend.voice.command_engine import process_voice_command
from backend.voice.tools import ToolContext, tool_registry


class PhaseB1TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv.db"
        self._orig_db_path = settings.database_path
        self._orig_seed = settings.seed_demo_data
        self._orig_llm_enabled = settings.llm_enabled

        settings.database_path = self._db_path
        settings.seed_demo_data = False
        settings.llm_enabled = False
        init_db()

        self.client_a = TestClient(app)
        self.client_b = TestClient(app)

    def tearDown(self) -> None:
        self.client_a.close()
        self.client_b.close()
        settings.database_path = self._orig_db_path
        settings.seed_demo_data = self._orig_seed
        settings.llm_enabled = self._orig_llm_enabled
        self._tmpdir.cleanup()

    def _signup(self, client: TestClient, *, name: str, email: str, phone: str, biz_name: str, biz_type: str):
        resp = client.post(
            "/api/auth/signup",
            json={
                "full_name": name,
                "business_name": biz_name,
                "email": email,
                "phone": phone,
                "password": "Password123!",
                "confirm_password": "Password123!",
                "business_type": biz_type,
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        data = resp.json()
        return data["user"], data["businesses"][0]

    def _create_business(self, client: TestClient, *, name: str, biz_type: str):
        resp = client.post(
            "/api/businesses",
            json={"name": name, "business_type": biz_type, "currency": "INR"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def test_business_config_alignment(self) -> None:
        self.assertEqual(
            set(BUSINESS_MODULES.keys()),
            {"retail", "dairy", "pharmacy", "hardware", "wholesale", "services", "other"},
        )
        # Dairy: reordering must be false, dairy_supply true, inventory true
        self.assertFalse(has_business_feature("dairy", "reordering"))
        self.assertTrue(has_business_feature("dairy", "dairy_supply"))
        self.assertTrue(has_business_feature("dairy", "inventory"))

        # Pharmacy: Customers nav entry present, credit_balances enabled, batch_expiry enabled
        pharmacy_nav_ids = [item["id"] for item in BUSINESS_MODULES["pharmacy"]["nav"]]
        self.assertIn("customers", pharmacy_nav_ids)
        self.assertTrue(has_business_feature("pharmacy", "credit_balances"))
        self.assertTrue(has_business_feature("pharmacy", "batch_expiry"))
        self.assertTrue(has_business_feature("pharmacy", "reordering"))

        # Services: no inventory or reorder nav/features
        services_nav_ids = [item["id"] for item in BUSINESS_MODULES["services"]["nav"]]
        self.assertNotIn("inventory", services_nav_ids)
        self.assertNotIn("reorder", services_nav_ids)
        self.assertFalse(has_business_feature("services", "inventory"))
        self.assertFalse(has_business_feature("services", "reordering"))
        self.assertTrue(has_business_feature("services", "service_bookings"))

    def test_inventory_enabled_business_operations_work(self) -> None:
        user, retail = self._signup(
            self.client_a,
            name="Asha Verma",
            email="asha@example.com",
            phone="9876500001",
            biz_name="Asha Kirana",
            biz_type="retail",
        )
        bid = retail["id"]

        # Create product
        r = self.client_a.post(
            f"/api/businesses/{bid}/products",
            json={"name": "Basmati Rice", "unit": "kg", "unit_price": 120, "cost_price": 95, "stock_qty": 3, "reorder_level": 10},
        )
        self.assertEqual(r.status_code, 201, r.text)
        pid = r.json()["id"]

        # Update product
        r = self.client_a.patch(f"/api/businesses/{bid}/products/{pid}", json={"unit_price": 125})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["unit_price"], 125)

        # Inventory adjustment & purchase
        r = self.client_a.post(
            f"/api/businesses/{bid}/transactions",
            json={"tx_type": "inventory_adjust", "product_id": pid, "quantity": 2},
        )
        self.assertEqual(r.status_code, 201, r.text)
        r = self.client_a.post(
            f"/api/businesses/{bid}/transactions",
            json={"tx_type": "purchase", "product_id": pid, "quantity": 1, "amount": 95},
        )
        self.assertEqual(r.status_code, 201, r.text)

        # Reorder list generate & status update
        r = self.client_a.post(f"/api/businesses/{bid}/reorder/generate")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreaterEqual(len(r.json()["items"]), 1)
        rid = r.json()["items"][0]["id"]
        r = self.client_a.patch(f"/api/businesses/{bid}/reorder/{rid}", json={"status": "ordered"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "ordered")

        # Archive product
        r = self.client_a.delete(f"/api/businesses/{bid}/products/{pid}?confirm=true")
        self.assertEqual(r.status_code, 200, r.text)

        # Dairy supply disabled on retail
        cust = self.client_a.post(f"/api/businesses/{bid}/customers", json={"name": "Ramesh"}).json()
        r = self.client_a.post(
            f"/api/businesses/{bid}/dairy/supplies",
            json={"customer_id": cust["id"], "quantity": 2},
        )
        self.assertEqual(r.status_code, 403, r.text)
        r = self.client_a.post(
            f"/api/businesses/{bid}/transactions",
            json={"tx_type": "dairy_supply", "customer_id": cust["id"], "quantity": 2, "amount": 120},
        )
        self.assertEqual(r.status_code, 403, r.text)

    def test_services_inventory_and_reorder_rejected_everywhere(self) -> None:
        user, svc = self._signup(
            self.client_a,
            name="Neha Rao",
            email="neha@example.com",
            phone="9876500002",
            biz_name="Neha Studio",
            biz_type="services",
        )
        bid = svc["id"]

        # Seed a service row + reorder row directly to test PATCH/DELETE/correct guards
        with atomic_transaction() as conn:
            pid = conn.execute(
                "INSERT INTO products (business_id, name, unit, unit_price, is_service) VALUES (?, 'AC Servicing', 'visit', 750, 1)",
                (bid,),
            ).lastrowid
            rid = conn.execute(
                "INSERT INTO reorder_items (business_id, product_id, product_name, status) VALUES (?, ?, 'Legacy Item', 'open')",
                (bid, pid),
            ).lastrowid

        # REST API 403s
        self.assertEqual(self.client_a.post(f"/api/businesses/{bid}/products", json={"name": "Wrench", "unit": "pc"}).status_code, 403)
        self.assertEqual(self.client_a.patch(f"/api/businesses/{bid}/products/{pid}", json={"unit_price": 800}).status_code, 403)
        self.assertEqual(self.client_a.delete(f"/api/businesses/{bid}/products/{pid}?confirm=true").status_code, 403)
        self.assertEqual(
            self.client_a.post(f"/api/businesses/{bid}/transactions", json={"tx_type": "inventory_adjust", "product_id": pid, "quantity": 5}).status_code,
            403,
        )
        self.assertEqual(
            self.client_a.post(f"/api/businesses/{bid}/transactions", json={"tx_type": "purchase", "product_id": pid, "quantity": 5, "amount": 500}).status_code,
            403,
        )
        self.assertEqual(self.client_a.post(f"/api/businesses/{bid}/reorder/generate").status_code, 403)
        self.assertEqual(self.client_a.patch(f"/api/businesses/{bid}/reorder/{rid}", json={"status": "ordered"}).status_code, 403)

        # Shared service guards
        for tx_type in ("inventory_adjust", "purchase", "dairy_supply"):
            with self.assertRaises(TransactionError) as cm:
                record_transaction(business_id=bid, user_id=user["id"], tx_type=tx_type, product_id=pid, quantity=2, amount=100)
            self.assertEqual(cm.exception.status_code, 403)
        with self.assertRaises(TransactionError) as cm:
            generate_reorder_list(bid, user["id"])
        self.assertEqual(cm.exception.status_code, 403)

        # Gemini tool guards
        ctx = ToolContext(user_id=user["id"], business_id=bid, source="voice", idempotency_key="svc-test-1")
        for tname, args in [
            ("add_product", {"name": "Soap", "unit_price": 50}),
            ("adjust_inventory", {"product_name": "AC Servicing", "quantity": 5}),
            ("record_purchase", {"product_name": "AC Servicing", "quantity": 2, "amount": 200}),
            ("prepare_reorder_list", {}),
            ("request_delete_product", {"product_id": pid}),
        ]:
            res = tool_registry.dispatch(ctx, tname, args)
            self.assertFalse(res["ok"], f"{tname} should be blocked")
            self.assertEqual(res.get("error"), "feature_disabled", f"{tname}: {res}")

        confirmed_res = tool_registry.execute_confirmed_action(ctx, {"action": "delete_product", "product_id": pid})
        self.assertFalse(confirmed_res["ok"])
        self.assertEqual(confirmed_res.get("error"), "feature_disabled")

        # Command engine fallback guards
        self.assertEqual(process_voice_command(business=svc, user_id=user["id"], text="add product Filter price 100")["status"], "error")
        self.assertEqual(process_voice_command(business=svc, user_id=user["id"], text="prepare reorder list")["status"], "error")
        self.assertEqual(process_voice_command(business=svc, user_id=user["id"], text="add 5 boxes to inventory")["status"], "error")
        self.assertEqual(
            process_voice_command(
                business=svc, user_id=user["id"], text="yes", confirmed=True,
                confirmation_action={"action": "delete_product", "product_id": pid, "product_name": "AC Servicing"},
            )["status"],
            "error",
        )

        # Verify stored rows remained untouched
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM products WHERE business_id = ? AND is_active = 1", (bid,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT status FROM reorder_items WHERE id = ?", (rid,)).fetchone()["status"], "open")

        # Legitimate Services operations still work
        cust = self.client_a.post(f"/api/businesses/{bid}/customers", json={"name": "Priya"}).json()
        self.assertEqual(
            self.client_a.post(
                f"/api/businesses/{bid}/bookings",
                json={"customer_id": cust["id"], "client_name": "Priya", "service_name": "AC Servicing", "scheduled_date": "2026-12-27", "amount": 750},
            ).status_code,
            201,
        )
        self.assertEqual(
            self.client_a.post(
                f"/api/businesses/{bid}/transactions",
                json={"tx_type": "service_invoice", "customer_id": cust["id"], "amount": 750, "payment_method": "upi"},
            ).status_code,
            201,
        )

    def test_dairy_allows_supply_but_rejects_reorder(self) -> None:
        user, dairy = self._signup(
            self.client_a,
            name="Vikram Dairy",
            email="vikram@example.com",
            phone="9876500003",
            biz_name="Fresh Dairy",
            biz_type="dairy",
        )
        bid = dairy["id"]

        prod = self.client_a.post(
            f"/api/businesses/{bid}/products",
            json={"name": "Full Cream Milk", "unit": "L", "unit_price": 68, "cost_price": 56, "stock_qty": 5, "reorder_level": 20},
        )
        self.assertEqual(prod.status_code, 201, prod.text)
        pid = prod.json()["id"]
        cust = self.client_a.post(f"/api/businesses/{bid}/customers", json={"name": "Sharma Family"}).json()

        # Dairy supply succeeds
        sup = self.client_a.post(
            f"/api/businesses/{bid}/dairy/supplies",
            json={"customer_id": cust["id"], "product_id": pid, "quantity": 2},
        )
        self.assertEqual(sup.status_code, 201, sup.text)

        # Dairy sale below reorder_level must NOT auto-create reorder_items
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reorder_items WHERE business_id = ?", (bid,)).fetchone()[0], 0)

        # Reorder mutations are 403
        self.assertEqual(self.client_a.post(f"/api/businesses/{bid}/reorder/generate").status_code, 403)
        with atomic_transaction() as conn:
            rid = conn.execute(
                "INSERT INTO reorder_items (business_id, product_id, product_name, status) VALUES (?, ?, 'Full Cream Milk', 'open')",
                (bid, pid),
            ).lastrowid
        self.assertEqual(self.client_a.patch(f"/api/businesses/{bid}/reorder/{rid}", json={"status": "dismissed"}).status_code, 403)

        ctx = ToolContext(user_id=user["id"], business_id=bid, source="voice")
        res = tool_registry.dispatch(ctx, "prepare_reorder_list", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("error"), "feature_disabled")
        self.assertEqual(res.get("feature"), "reordering")

    def test_correct_transaction_enforces_disabled_feature(self) -> None:
        user, svc = self._signup(
            self.client_a,
            name="Kiran",
            email="kiran@example.com",
            phone="9876500004",
            biz_name="Kiran Services",
            biz_type="services",
        )
        bid = svc["id"]
        with atomic_transaction() as conn:
            tx_id = conn.execute(
                """
                INSERT INTO transactions (business_id, tx_type, amount, paid_amount, status, description, source)
                VALUES (?, 'dairy_supply', 100, 100, 'completed', 'Legacy supply', 'system')
                """,
                (bid,),
            ).lastrowid
        with self.assertRaises(TransactionError) as cm:
            correct_transaction(business_id=bid, user_id=user["id"], target_tx_id=tx_id, new_amount=150)
        self.assertEqual(cm.exception.status_code, 403)

    def test_tasks_crud_lifecycle_and_isolation(self) -> None:
        user_a, biz_a1 = self._signup(
            self.client_a,
            name="Owner A",
            email="ownera@example.com",
            phone="9876500010",
            biz_name="Studio A",
            biz_type="services",
        )
        biz_a2 = self._create_business(self.client_a, name="Retail A2", biz_type="retail")
        user_b, biz_b = self._signup(
            self.client_b,
            name="Owner B",
            email="ownerb@example.com",
            phone="9876500011",
            biz_name="Shop B",
            biz_type="retail",
        )

        # Fresh business has zero tasks
        self.assertEqual(self.client_a.get(f"/api/businesses/{biz_a1['id']}/tasks").json()["items"], [])

        # Validation: empty title & bad filter
        self.assertEqual(self.client_a.post(f"/api/businesses/{biz_a1['id']}/tasks", json={"title": "   "}).status_code, 400)
        self.assertEqual(self.client_a.get(f"/api/businesses/{biz_a1['id']}/tasks?status=invalid").status_code, 400)

        # Create task
        r = self.client_a.post(
            f"/api/businesses/{biz_a1['id']}/tasks",
            json={"title": "Call supplier", "description": "Confirm Friday delivery"},
        )
        self.assertEqual(r.status_code, 201, r.text)
        t = r.json()
        tid = t["id"]
        self.assertEqual(t["status"], "pending")
        self.assertEqual(t["description"], "Confirm Friday delivery")
        self.assertIsNone(t["completed_at"])
        self.assertTrue(t["created_at"])

        # Complete task
        r = self.client_a.post(f"/api/businesses/{biz_a1['id']}/tasks/{tid}/complete")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "completed")
        self.assertIsNotNone(r.json()["completed_at"])

        self.assertEqual(len(self.client_a.get(f"/api/businesses/{biz_a1['id']}/tasks?status=completed").json()["items"]), 1)
        self.assertEqual(len(self.client_a.get(f"/api/businesses/{biz_a1['id']}/tasks?status=pending").json()["items"]), 0)

        # Reopen task
        r = self.client_a.post(f"/api/businesses/{biz_a1['id']}/tasks/{tid}/reopen")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "pending")
        self.assertIsNone(r.json()["completed_at"])

        # Patch title & status
        r = self.client_a.patch(
            f"/api/businesses/{biz_a1['id']}/tasks/{tid}",
            json={"title": "Call supplier tomorrow", "status": "completed"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["title"], "Call supplier tomorrow")
        self.assertEqual(r.json()["status"], "completed")
        self.assertIsNotNone(r.json()["completed_at"])

        # Cross-business isolation (same user, different business)
        self.assertEqual(self.client_a.get(f"/api/businesses/{biz_a2['id']}/tasks").json()["items"], [])
        self.assertEqual(self.client_a.patch(f"/api/businesses/{biz_a2['id']}/tasks/{tid}", json={"title": "Hijack"}).status_code, 404)
        self.assertEqual(self.client_a.post(f"/api/businesses/{biz_a2['id']}/tasks/{tid}/reopen").status_code, 404)

        # Cross-user isolation (require_business_access returns 404 to prevent existence leaks)
        self.assertEqual(self.client_b.get(f"/api/businesses/{biz_a1['id']}/tasks").status_code, 404)
        self.assertEqual(self.client_b.post(f"/api/businesses/{biz_a1['id']}/tasks", json={"title": "Inject"}).status_code, 404)
        self.assertEqual(self.client_b.post(f"/api/businesses/{biz_a1['id']}/tasks/{tid}/complete").status_code, 404)
        self.assertEqual(self.client_b.get(f"/api/businesses/{biz_b['id']}/tasks").json()["items"], [])

    def test_migration_preserves_existing_database(self) -> None:
        legacy_db = Path(self._tmpdir.name) / "legacy.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                phone TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                active_business_id INTEGER,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            );
            CREATE TABLE businesses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                business_type TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'INR',
                currency_symbol TEXT NOT NULL DEFAULT '₹',
                preferred_language TEXT NOT NULL DEFAULT 'en-IN',
                address TEXT DEFAULT '',
                setup_completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            );
            INSERT INTO users (full_name, email, phone, password_hash) VALUES ('Legacy Owner', 'legacy@example.com', '9876543210', 'hash');
            INSERT INTO businesses (owner_id, name, business_type) VALUES (1, 'Legacy Shop', 'retail');
            """
        )
        conn.commit()
        conn.close()

        settings.database_path = legacy_db
        init_db()
        init_db()  # idempotent second call

        with db_session() as c:
            owner = c.execute("SELECT full_name FROM users WHERE email = 'legacy@example.com'").fetchone()
            self.assertEqual(owner["full_name"], "Legacy Owner")
            biz = c.execute("SELECT name FROM businesses WHERE id = 1").fetchone()
            self.assertEqual(biz["name"], "Legacy Shop")
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
            self.assertIn("tasks", tables)
            indexes = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()}
            self.assertIn("idx_tasks_business_status", indexes)

    def test_existing_gemini_tools_intact(self) -> None:
        names = set(tool_registry.tool_names)
        self.assertGreaterEqual(len(names), 25)
        for core_tool in (
            "get_today_summary", "get_yesterday_sales", "get_monthly_performance",
            "get_low_stock_items", "get_customer_balance", "search_transactions",
            "list_products", "list_customers", "get_invoice_summary",
            "record_sale", "record_payment", "record_expense", "record_purchase",
            "adjust_inventory", "add_product", "add_customer", "update_customer",
            "prepare_reorder_list", "undo_last_transaction", "request_correct_transaction",
            "request_delete_product", "request_delete_customer", "request_logout",
            "switch_language", "end_voice_session",
        ):
            self.assertIn(core_tool, names)
        decls = tool_registry.get_tool_declarations()
        self.assertEqual(len(decls), len(names))

        user, retail = self._signup(
            self.client_a,
            name="Tool Tester",
            email="tools@example.com",
            phone="9876500099",
            biz_name="Tool Mart",
            biz_type="retail",
        )
        ctx = ToolContext(user_id=user["id"], business_id=retail["id"], source="voice")
        self.assertTrue(tool_registry.dispatch(ctx, "get_today_summary", {})["ok"])
        self.assertTrue(tool_registry.dispatch(ctx, "add_customer", {"name": "Sita"})["ok"])
        self.assertTrue(tool_registry.dispatch(ctx, "list_customers", {})["ok"])
        # record_sale still asks for payment_method when missing
        sale_res = tool_registry.dispatch(ctx, "record_sale", {"amount": 250})
        self.assertFalse(sale_res["ok"])
        self.assertEqual(sale_res.get("error"), "missing_payment_method")


if __name__ == "__main__":
    unittest.main()
