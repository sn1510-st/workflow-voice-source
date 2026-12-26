"""Phase B2 offline mocked-Gemini tests for WorkFlow Voice.

Tests multi-turn conversational AI, follow-ups, topic changes, clarifications,
corrections, 11 new validated tools, feature restrictions, confirmation/cancel,
idempotency, cross-account isolation, reconnect safety, and honest fallback.

Zero live Gemini or Voqalize calls. Uses isolated temporary SQLite databases.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.config.settings import settings
from backend.database.connection import atomic_transaction, db_session, init_db
from backend.main import app
from backend.voice.llm_agent import GeminiConversationAgent
from backend.voice.tools import ToolContext, tool_registry


class _FakeFunctionCall:
    def __init__(self, name: str, args: dict | None = None) -> None:
        self.name = name
        self.args = args or {}


class _FakeResponse:
    def __init__(self, text: str = "", function_calls: list | None = None) -> None:
        self.text = text
        self.function_calls = function_calls or []
        self.candidates = [SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))]


class _ScriptedGeminiClient:
    """Deterministic fake google-genai client recording every call for assertions."""

    def __init__(self, script: list) -> None:
        self._script = list(script)
        self.calls: list[dict] = []
        self.models = SimpleNamespace(generate_content=self._generate_content)

    def _generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if not self._script:
            raise RuntimeError("Unexpected extra Gemini call in test script")
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class PhaseB2TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b2.db"
        self._orig = (
            settings.database_path,
            settings.seed_demo_data,
            settings.llm_enabled,
            settings.llm_provider,
            settings.gemini_api_key,
            settings.llm_model,
        )
        settings.database_path = self._db_path
        settings.seed_demo_data = False
        settings.llm_enabled = True
        settings.llm_provider = "gemini"
        settings.gemini_api_key = "fake-test-key-never-sent"
        settings.llm_model = "gemini-3.5-flash-lite"
        init_db()

        self.client_a = TestClient(app)
        self.client_b = TestClient(app)

    def tearDown(self) -> None:
        self.client_a.close()
        self.client_b.close()
        (
            settings.database_path,
            settings.seed_demo_data,
            settings.llm_enabled,
            settings.llm_provider,
            settings.gemini_api_key,
            settings.llm_model,
        ) = self._orig
        self._tmpdir.cleanup()

    def _signup(self, client: TestClient, *, name: str, email: str, phone: str, biz_name: str, biz_type: str):
        r = client.post(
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
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["user"], data["businesses"][0]

    def _run(self, coro):
        return asyncio.run(coro)

    def test_all_36_tools_declared_and_forbid_injected_ids(self) -> None:
        self.assertEqual(len(tool_registry.tool_names), 36)
        decls = tool_registry.get_tool_declarations()
        self.assertEqual(len(decls), 36)
        names = {d["name"] for d in decls}
        for expected in (
            "create_task", "list_tasks", "complete_task", "reopen_task",
            "create_booking", "list_bookings", "record_dairy_supply",
            "list_dairy_supplies", "request_update_product",
            "get_expiring_batches", "navigate_to_section",
        ):
            self.assertIn(expected, names)

        user, biz = self._signup(
            self.client_a, name="Asha", email="asha@b2.test", phone="9876510001", biz_name="Asha Mart", biz_type="retail"
        )
        ctx = ToolContext(user_id=user["id"], business_id=biz["id"], source="voice")
        bad = tool_registry.dispatch(ctx, "create_task", {"title": "Hack", "business_id": 999})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "invalid_arguments")

    def test_all_36_tool_schemas_preserve_properties_and_required_fields(self) -> None:
        decls = {d["name"]: d for d in tool_registry.get_tool_declarations()}
        self.assertEqual(len(decls), 36)

        # Explicitly verify tools with a real 'title' parameter expose it in properties
        for tool_name in ("create_task", "complete_task", "reopen_task"):
            props = decls[tool_name]["parameters"].get("properties") or {}
            self.assertIn("title", props, f"{tool_name} must expose properties['title']")
            self.assertNotIn("title", props["title"], f"{tool_name}.properties.title metadata title should be stripped")

        # Verify across ALL 36 tools: no dropped Pydantic property, every required param exists in properties,
        # and top-level/property metadata 'title' keys are still stripped.
        for name, spec in tool_registry._tools.items():
            raw_schema = spec.args_model.model_json_schema()
            decl_params = decls[name]["parameters"]
            raw_props = set((raw_schema.get("properties") or {}).keys())
            decl_props = set((decl_params.get("properties") or {}).keys())
            self.assertEqual(raw_props, decl_props, f"{name} dropped properties: {sorted(raw_props - decl_props)}")
            self.assertNotIn("title", decl_params, f"{name} top-level metadata title should be stripped")
            for req in decl_params.get("required") or []:
                self.assertIn(req, decl_props, f"{name} required param '{req}' missing from properties")
            for prop_name, prop_schema in (decl_params.get("properties") or {}).items():
                if isinstance(prop_schema, dict):
                    self.assertNotIn("title", prop_schema, f"{name}.properties.{prop_name} metadata title should be stripped")

    def test_multiturn_followup_no_repeat_greeting_and_navigation(self) -> None:
        user, retail = self._signup(
            self.client_a, name="Ravi", email="ravi@b2.test", phone="9876510002", biz_name="Ravi Store", biz_type="retail"
        )
        fake = _ScriptedGeminiClient([
            # Turn 1: today summary tool call -> spoken answer
            _FakeResponse(function_calls=[_FakeFunctionCall("get_today_summary")]),
            _FakeResponse(text="Today's sales are ₹0 across 0 orders."),
            # Turn 2: follow-up "What about yesterday?"
            _FakeResponse(function_calls=[_FakeFunctionCall("get_yesterday_sales")]),
            _FakeResponse(text="Yesterday had ₹0 in sales across 0 orders."),
            # Turn 3: navigate_to_section("sales")
            _FakeResponse(function_calls=[_FakeFunctionCall("navigate_to_section", {"section": "sales"})]),
            _FakeResponse(text="Opening Sales & Ledger."),
        ])
        agent = GeminiConversationAgent(client_factory=lambda: fake)

        t1 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="How are sales today?"))
        self.assertEqual(t1["engine"], "gemini")
        self.assertEqual(t1["intent"], "get_today_summary")
        sid = t1["session_id"]

        t2 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="What about yesterday?", session_id=sid))
        self.assertEqual(t2["intent"], "get_yesterday_sales")
        # Verify history was sent and system prompt instructed no repeated greeting
        turn2_call = fake.calls[2]
        self.assertGreaterEqual(len(turn2_call["contents"]), 3)
        self.assertIn("do NOT repeat greetings", turn2_call["config"].system_instruction)
        self.assertIn("Enabled modules:", turn2_call["config"].system_instruction)

        t3 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="Open sales", session_id=sid))
        self.assertEqual(t3["navigate"], "sales")
        self.assertEqual(t3["intent"], "navigate_to_section")

    def test_topic_change_clears_stale_pending_confirmation(self) -> None:
        user, retail = self._signup(
            self.client_a, name="Meera", email="meera@b2.test", phone="9876510003", biz_name="Meera Shop", biz_type="retail"
        )
        prod = self.client_a.post(
            f"/api/businesses/{retail['id']}/products",
            json={"name": "Sugar", "unit": "kg", "unit_price": 45, "cost_price": 38, "stock_qty": 20, "reorder_level": 5},
        ).json()
        fake = _ScriptedGeminiClient([
            # Turn 1: request_update_product -> confirm_required
            _FakeResponse(function_calls=[_FakeFunctionCall("request_update_product", {"product_name": "Sugar", "unit_price": 50})]),
            _FakeResponse(text="Change Sugar price from ₹45 to ₹50? Please confirm."),
            # Turn 2: user changes topic to creating a task!
            _FakeResponse(function_calls=[_FakeFunctionCall("create_task", {"title": "Call distributor"})]),
            _FakeResponse(text="Added task: Call distributor."),
            # Turn 3: later user says "yes confirm" — MUST NOT execute stale Sugar price update!
            _FakeResponse(text="There is no pending action to confirm right now."),
        ])
        agent = GeminiConversationAgent(client_factory=lambda: fake)

        t1 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="Change Sugar price to 50"))
        self.assertTrue(t1["requires_confirmation"])
        self.assertEqual(t1["confirmation_action"]["action"], "update_product")
        sid = t1["session_id"]

        t2 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="Create a task to call distributor", session_id=sid))
        self.assertEqual(t2["intent"], "create_task")
        self.assertFalse(t2["requires_confirmation"])

        t3 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="yes confirm", session_id=sid))
        self.assertEqual(t3["engine"], "gemini")

        # Sugar price MUST still be 45 in SQLite!
        with db_session() as conn:
            price = conn.execute("SELECT unit_price FROM products WHERE id = ?", (prod["id"],)).fetchone()["unit_price"]
            self.assertEqual(price, 45)
            task_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE business_id = ?", (retail["id"],)).fetchone()[0]
            self.assertEqual(task_cnt, 1)

    def test_update_product_confirm_and_cancel(self) -> None:
        user, retail = self._signup(
            self.client_a, name="Amit", email="amit@b2.test", phone="9876510004", biz_name="Amit Mart", biz_type="retail"
        )
        prod = self.client_a.post(
            f"/api/businesses/{retail['id']}/products",
            json={"name": "Tea", "unit": "pack", "unit_price": 140, "cost_price": 110, "stock_qty": 15, "reorder_level": 5},
        ).json()
        fake = _ScriptedGeminiClient([
            _FakeResponse(function_calls=[_FakeFunctionCall("request_update_product", {"product_name": "Tea", "unit_price": 160, "reorder_level": 10})]),
            _FakeResponse(text="Confirm updating Tea to price ₹160 and reorder level 10?"),
            _FakeResponse(function_calls=[_FakeFunctionCall("request_update_product", {"product_name": "Tea", "unit_price": 200})]),
            _FakeResponse(text="Confirm updating Tea to price ₹200?"),
        ])
        agent = GeminiConversationAgent(client_factory=lambda: fake)

        # Confirm path
        t1 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="Update Tea price to 160 and reorder level to 10"))
        self.assertTrue(t1["requires_confirmation"])
        t2 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="yes confirm", session_id=t1["session_id"]))
        self.assertEqual(t2["engine"], "confirmed_action")
        with db_session() as conn:
            row = conn.execute("SELECT unit_price, reorder_level FROM products WHERE id = ?", (prod["id"],)).fetchone()
            self.assertEqual(row["unit_price"], 160)
            self.assertEqual(row["reorder_level"], 10)

        # Cancel path
        t3 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="Set Tea price to 200", session_id=t1["session_id"]))
        self.assertTrue(t3["requires_confirmation"])
        t4 = self._run(agent.process_turn(business=retail, user_id=user["id"], text="no cancel", session_id=t1["session_id"]))
        self.assertEqual(t4["intent"], "cancel_confirmation")
        with db_session() as conn:
            row = conn.execute("SELECT unit_price FROM products WHERE id = ?", (prod["id"],)).fetchone()
            self.assertEqual(row["unit_price"], 160)

    def test_tasks_tools_lifecycle_ambiguity_and_isolation(self) -> None:
        user_a, biz_a = self._signup(
            self.client_a, name="Owner A", email="ta@b2.test", phone="9876510005", biz_name="Biz A", biz_type="services"
        )
        user_b, biz_b = self._signup(
            self.client_b, name="Owner B", email="tb@b2.test", phone="9876510006", biz_name="Biz B", biz_type="services"
        )
        ctx_a = ToolContext(user_id=user_a["id"], business_id=biz_a["id"], source="voice")
        ctx_b = ToolContext(user_id=user_b["id"], business_id=biz_b["id"], source="voice")

        c1 = tool_registry.dispatch(ctx_a, "create_task", {"title": "Call vendor", "description": "Quote check"})
        self.assertTrue(c1["ok"])
        t1_id = c1["task"]["id"]
        tool_registry.dispatch(ctx_a, "create_task", {"title": "Call electrician"})

        # Ambiguous title asks clarification
        amb = tool_registry.dispatch(ctx_a, "complete_task", {"title": "Call"})
        self.assertFalse(amb["ok"])
        self.assertEqual(amb["error"], "ambiguous_task")

        # Complete by exact title
        done = tool_registry.dispatch(ctx_a, "complete_task", {"title": "Call vendor"})
        self.assertTrue(done["ok"])
        self.assertEqual(done["task"]["status"], "completed")

        # Duplicate completion returns already_recorded
        dup = tool_registry.dispatch(ctx_a, "complete_task", {"task_id": t1_id})
        self.assertTrue(dup["ok"])
        self.assertEqual(dup["status"], "already_recorded")

        # Reopen
        reopen = tool_registry.dispatch(ctx_a, "reopen_task", {"task_id": t1_id})
        self.assertTrue(reopen["ok"])
        self.assertEqual(reopen["task"]["status"], "pending")

        # Cross-account isolation
        self.assertEqual(tool_registry.dispatch(ctx_b, "list_tasks", {})["count"], 0)
        cross = tool_registry.dispatch(ctx_b, "complete_task", {"task_id": t1_id})
        self.assertFalse(cross["ok"])
        self.assertEqual(cross["error"], "task_not_found")

    def test_domain_tools_and_feature_restrictions(self) -> None:
        u_svc, svc = self._signup(self.client_a, name="Svc", email="svc@b2.test", phone="9876510010", biz_name="Glow Studio", biz_type="services")
        u_dairy, dairy = self._signup(self.client_b, name="Dairy", email="dairy@b2.test", phone="9876510011", biz_name="Pure Dairy", biz_type="dairy")
        client_c = TestClient(app)
        try:
            u_pharm, pharm = self._signup(client_c, name="Pharm", email="pharm@b2.test", phone="9876510012", biz_name="Care Meds", biz_type="pharmacy")

            # Services: bookings work; dairy/expiry/inventory nav blocked
            ctx_svc = ToolContext(user_id=u_svc["id"], business_id=svc["id"], source="voice")
            b = tool_registry.dispatch(ctx_svc, "create_booking", {
                "client_name": "Priya", "service_name": "AC Servicing", "scheduled_date": "2026-12-28", "amount": 750
            })
            self.assertTrue(b["ok"])
            self.assertEqual(tool_registry.dispatch(ctx_svc, "list_bookings", {})["count"], 1)
            for tname, args in [
                ("record_dairy_supply", {"customer_name": "Priya", "quantity": 2}),
                ("list_dairy_supplies", {}),
                ("get_expiring_batches", {}),
                ("request_update_product", {"product_name": "AC Servicing", "unit_price": 900}),
                ("navigate_to_section", {"section": "inventory"}),
                ("navigate_to_section", {"section": "reorder"}),
            ]:
                r = tool_registry.dispatch(ctx_svc, tname, args)
                self.assertFalse(r["ok"], f"{tname} should fail on services")
                self.assertEqual(r["error"], "feature_disabled")

            # Dairy: supply + idempotency work; bookings & reorder nav blocked
            self.client_b.post(f"/api/businesses/{dairy['id']}/products", json={"name": "Milk", "unit": "L", "unit_price": 60, "stock_qty": 50})
            self.client_b.post(f"/api/businesses/{dairy['id']}/customers", json={"name": "Sharma"})
            ctx_d1 = ToolContext(user_id=u_dairy["id"], business_id=dairy["id"], source="voice", idempotency_key="dairy-idemp-1")
            s1 = tool_registry.dispatch(ctx_d1, "record_dairy_supply", {"customer_name": "Sharma", "product_name": "Milk", "quantity": 2})
            self.assertTrue(s1["ok"])
            self.assertEqual(s1["status"], "committed")
            s2 = tool_registry.dispatch(ctx_d1, "record_dairy_supply", {"customer_name": "Sharma", "product_name": "Milk", "quantity": 2})
            self.assertTrue(s2["ok"])
            self.assertTrue(s2["deduplicated"])
            self.assertEqual(tool_registry.dispatch(ctx_d1, "list_dairy_supplies", {})["count"], 1)
            self.assertEqual(tool_registry.dispatch(ctx_d1, "create_booking", {"client_name": "X", "service_name": "Y", "scheduled_date": "2026-12-28"})["error"], "feature_disabled")
            self.assertEqual(tool_registry.dispatch(ctx_d1, "navigate_to_section", {"section": "reorder"})["error"], "feature_disabled")

            # Pharmacy: expiring batches & customers nav work
            soon = (date.today() + timedelta(days=15)).isoformat()
            far = (date.today() + timedelta(days=200)).isoformat()
            client_c.post(f"/api/businesses/{pharm['id']}/products", json={"name": "ORS", "unit": "sachet", "unit_price": 25, "stock_qty": 10, "batch_number": "ORS-01", "expiry_date": soon})
            client_c.post(f"/api/businesses/{pharm['id']}/products", json={"name": "Vitamin D", "unit": "strip", "unit_price": 120, "stock_qty": 10, "batch_number": "VD-99", "expiry_date": far})
            ctx_p = ToolContext(user_id=u_pharm["id"], business_id=pharm["id"], source="voice")
            exp = tool_registry.dispatch(ctx_p, "get_expiring_batches", {"days_ahead": 60})
            self.assertTrue(exp["ok"])
            self.assertEqual(exp["count"], 1)
            self.assertEqual(exp["items"][0]["batch_number"], "ORS-01")
            self.assertEqual(exp["items"][0]["days_remaining"], 15)
            self.assertEqual(tool_registry.dispatch(ctx_p, "navigate_to_section", {"section": "customers"})["navigate"], "customers")
        finally:
            client_c.close()

    def test_honest_fallback_when_disabled_or_provider_error(self) -> None:
        user, retail = self._signup(
            self.client_a, name="Sunil", email="sunil@b2.test", phone="9876510020", biz_name="Sunil Store", biz_type="retail"
        )
        # 1. Quota/429 error falls back cleanly
        quota_client = _ScriptedGeminiClient([RuntimeError("429 RESOURCE_EXHAUSTED quota")])
        agent_q = GeminiConversationAgent(client_factory=lambda: quota_client)
        r1 = self._run(agent_q.process_turn(business=retail, user_id=user["id"], text="Show today's sales"))
        self.assertEqual(r1["engine"], "fallback_rules")
        self.assertEqual(r1["fallback_reason"], "quota_or_rate_limit")

        # 2. Timeout falls back cleanly
        timeout_client = _ScriptedGeminiClient([asyncio.TimeoutError()])
        agent_t = GeminiConversationAgent(client_factory=lambda: timeout_client)
        r2 = self._run(agent_t.process_turn(business=retail, user_id=user["id"], text="Show today's sales"))
        self.assertEqual(r2["engine"], "fallback_rules")
        self.assertEqual(r2["fallback_reason"], "timeout")

        # 3. LLM disabled falls back honestly
        settings.llm_enabled = False
        r3 = self._run(agent_q.process_turn(business=retail, user_id=user["id"], text="Show today's sales"))
        self.assertEqual(r3["engine"], "fallback_rules")
        self.assertEqual(r3["fallback_reason"], "llm_disabled")


if __name__ == "__main__":
    unittest.main()
