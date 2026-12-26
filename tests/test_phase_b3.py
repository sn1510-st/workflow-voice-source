"""Phase B3 verification tests: Tasks UI/API contract, validated voice navigation,
mobile voice safeguards, business isolation, and frontend static security checks.

Runs completely offline against an isolated temporary SQLite database.
No live Gemini/Voqalize calls. Does NOT claim physical Android device testing.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.config.settings import settings
from backend.database.connection import init_db
from backend.main import app
from backend.voice.llm_agent import GeminiConversationAgent

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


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
    def __init__(self, script: list) -> None:
        self._script = list(script)
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, *, model, contents, config):
        if not self._script:
            raise RuntimeError("Unexpected extra Gemini call")
        return self._script.pop(0)


class PhaseB3TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b3.db"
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
        settings.gemini_api_key = "fake-key-never-sent"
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

    def test_frontend_static_assets_and_security(self) -> None:
        for route in ("/", "/js/api.js", "/js/app.js", "/js/views.js", "/js/voice.js", "/js/voqalize-rtc.js"):
            res = self.client_a.get(route)
            self.assertEqual(res.status_code, 200, f"{route} failed")

        secret_patterns = [
            re.compile(r"sk_(?:live|test)_[A-Za-z0-9]{10,}"),
            re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
            re.compile(r"GEMINI_API_KEY\s*[:=]"),
            re.compile(r"VOQALIZE_AGENT_SECRET\s*[:=]"),
        ]
        for js_file in (FRONTEND_DIR / "js").glob("*.js"):
            content = js_file.read_text(encoding="utf-8")
            for pat in secret_patterns:
                self.assertIsNone(pat.search(content), f"Potential secret in {js_file.name}")

    def test_frontend_phase_b3_hooks_present(self) -> None:
        views_js = (FRONTEND_DIR / "js" / "views.js").read_text(encoding="utf-8")
        app_js = (FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
        voice_js = (FRONTEND_DIR / "js" / "voice.js").read_text(encoding="utf-8")

        # Tasks UI hooks (no hardcoded demo tasks)
        for token in (
            "renderTasks(",
            "create-task-form",
            "data-task-complete",
            "data-task-reopen",
            "refresh-tasks-btn",
            "data-task-filter",
            "/tasks",
            "embedded-tasks-root",
        ):
            self.assertIn(token, views_js, f"Missing {token} in views.js")
        self.assertIn("features.inventory", views_js)
        self.assertIn("features.dairy_supply", views_js)

        # Validated navigation & business-switch reset hooks
        for token in (
            "getAllowedSections(",
            "navigateFromVoice(",
            "WFV.voice.resetSessionContext()",
            "allowInv",
            "viewId === 'tasks'",
            "tasksFilter",
        ):
            self.assertIn(token, app_js, f"Missing {token} in app.js")

        # Android / mobile SpeechRecognition safeguards & duplicate-session guards
        for token in (
            "_isMobileBrowser()",
            "startWatchdog",
            "recStarting",
            "recActive",
            "consecutiveErrors",
            "_stopOnError(",
            "resetSessionContext()",
            "WFV.app.navigateFromVoice(res.navigate)",
            "language-not-supported",
            "if (!this._isMobileBrowser())",
            "if (this.recognition !== rec) return;",
        ):
            self.assertIn(token, voice_js, f"Missing {token} in voice.js")

    def test_tasks_api_flow_isolation_and_clean_new_account(self) -> None:
        _, svc_a = self._signup(
            self.client_a, name="Neha", email="neha@b3.test", phone="9876520001", biz_name="Neha Studio", biz_type="services"
        )
        retail_a = self.client_a.post(
            "/api/businesses",
            json={"name": "Neha Retail", "business_type": "retail", "currency": "INR"},
        ).json()
        _, other_b = self._signup(
            self.client_b, name="Arjun", email="arjun@b3.test", phone="9876520002", biz_name="Arjun Shop", biz_type="retail"
        )

        # New accounts start completely clean (zero fake tasks / zero transactions)
        self.assertEqual(self.client_a.get(f"/api/businesses/{svc_a['id']}/tasks").json()["items"], [])
        self.assertEqual(self.client_a.get(f"/api/businesses/{svc_a['id']}/transactions").json()["items"], [])
        self.assertEqual(self.client_b.get(f"/api/businesses/{other_b['id']}/tasks").json()["items"], [])

        # Frontend Tasks CRUD flow on Services
        created = self.client_a.post(
            f"/api/businesses/{svc_a['id']}/tasks",
            json={"title": "Confirm AC visit", "description": "Call at 9 AM"},
        )
        self.assertEqual(created.status_code, 201)
        tid = created.json()["id"]

        done = self.client_a.post(f"/api/businesses/{svc_a['id']}/tasks/{tid}/complete")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["status"], "completed")

        reopened = self.client_a.post(f"/api/businesses/{svc_a['id']}/tasks/{tid}/reopen")
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(reopened.json()["status"], "pending")

        # Switching to second business isolates tasks and activates cleanly
        sw = self.client_a.post(f"/api/businesses/{retail_a['id']}/activate")
        self.assertEqual(sw.status_code, 200)
        self.assertEqual(sw.json()["active_business"]["id"], retail_a["id"])
        self.assertEqual(self.client_a.get(f"/api/businesses/{retail_a['id']}/tasks").json()["items"], [])
        self.assertEqual(self.client_a.post(f"/api/businesses/{retail_a['id']}/tasks/{tid}/complete").status_code, 404)

        # User B cannot access User A's tasks
        self.assertEqual(self.client_b.get(f"/api/businesses/{svc_a['id']}/tasks").status_code, 404)

    def test_voice_navigation_valid_vs_disabled_sections(self) -> None:
        u_svc, svc = self._signup(
            self.client_a, name="Priya", email="priya@b3.test", phone="9876520003", biz_name="Priya Studio", biz_type="services"
        )
        u_dairy, dairy = self._signup(
            self.client_b, name="Mohan", email="mohan@b3.test", phone="9876520004", biz_name="Mohan Dairy", biz_type="dairy"
        )
        fake = _ScriptedGeminiClient([
            # Services -> valid navigation to bookings
            _FakeResponse(function_calls=[_FakeFunctionCall("navigate_to_section", {"section": "bookings"})]),
            _FakeResponse(text="Opening Bookings & Tasks."),
            # Services -> disabled navigation to inventory
            _FakeResponse(function_calls=[_FakeFunctionCall("navigate_to_section", {"section": "inventory"})]),
            _FakeResponse(text="Inventory is not available for Services businesses."),
            # Dairy -> disabled navigation to reorder
            _FakeResponse(function_calls=[_FakeFunctionCall("navigate_to_section", {"section": "reorder"})]),
            _FakeResponse(text="Reorder List is not available for Dairy businesses."),
        ])
        agent = GeminiConversationAgent(client_factory=lambda: fake)

        r1 = asyncio.run(agent.process_turn(business=svc, user_id=u_svc["id"], text="Open bookings"))
        self.assertEqual(r1["navigate"], "bookings")

        r2 = asyncio.run(agent.process_turn(business=svc, user_id=u_svc["id"], text="Open inventory"))
        self.assertIsNone(r2["navigate"])
        self.assertEqual(r2["data"].get("error"), "feature_disabled")

        r3 = asyncio.run(agent.process_turn(business=dairy, user_id=u_dairy["id"], text="Open reorder"))
        self.assertIsNone(r3["navigate"])
        self.assertEqual(r3["data"].get("error"), "feature_disabled")


if __name__ == "__main__":
    unittest.main()
