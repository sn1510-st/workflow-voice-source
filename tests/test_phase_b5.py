"""Phase B5 offline regression tests: natural conversation, EN/HI/Hinglish detection,
confirmation/cancellation polish, missing-info synthesis, safe error classification,
and system prompt context quality.

Zero live Gemini or Voqalize calls. Uses isolated temporary SQLite databases.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.config.settings import settings
from backend.database.connection import db_session, init_db
from backend.main import app
from backend.voice.confirmation import match_confirmation_intent
from backend.voice.language import detect_language
from backend.voice.llm_agent import GeminiConversationAgent, _build_system_instruction
from backend.voice.memory import synthesize_tool_round_reply


class _FakeError(RuntimeError):
    def __init__(self, msg: str, code: int | None = None) -> None:
        super().__init__(msg)
        self.code = code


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
        self.calls: list[dict] = []
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class PhaseB5TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b5.db"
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
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.client.close()
        (
            settings.database_path,
            settings.seed_demo_data,
            settings.llm_enabled,
            settings.llm_provider,
            settings.gemini_api_key,
            settings.llm_model,
        ) = self._orig
        self._tmpdir.cleanup()

    def _signup(self, biz_type: str = "retail"):
        r = self.client.post(
            "/api/auth/signup",
            json={
                "full_name": "Kiran Patel",
                "business_name": "Patel Store",
                "email": f"kiran_{biz_type}@b5.test",
                "phone": "9876530001",
                "password": "Password123!",
                "confirm_password": "Password123!",
                "business_type": biz_type,
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["user"], data["businesses"][0]

    def test_multilingual_detection_and_short_followups(self) -> None:
        # English stays English (no false Hinglish trigger on "me")
        self.assertEqual(detect_language("Show me today's sales"), "en")
        self.assertEqual(detect_language("Please check pending tasks"), "en")

        # Devanagari Hindi
        self.assertEqual(detect_language("आज की बिक्री बताओ"), "hi")
        self.assertEqual(detect_language("रहने दो"), "hi")

        # Natural Romanized Hinglish (including newly added markers)
        for phrase in ("theek hai kar do", "nahin chahiye", "rehne do bhai", "kya pending kaam hai", "price badal do"):
            self.assertEqual(detect_language(phrase), "hinglish", f"Expected hinglish for {phrase!r}")

        # Short follow-ups preserve active language
        self.assertEqual(detect_language("two more", current_lang="hinglish"), "hinglish")
        self.assertEqual(detect_language("cash please", current_lang="hi"), "hi")
        self.assertEqual(detect_language("yes proceed", current_lang="en"), "en")

    def test_natural_confirmation_and_cancellation_phrases(self) -> None:
        for yes_phrase in ("yes do it", "ok proceed", "sure go ahead", "haan ji kar do", "theek hai kar do", "हाँ जी कर दो", "ठीक है कर दो"):
            self.assertEqual(match_confirmation_intent(yes_phrase), "confirm", f"Failed confirm: {yes_phrase}")

        for no_phrase in ("nope", "leave it", "don't do it", "no, cancel it", "rehne do", "chhod do", "रहने दो", "छोड़ दो"):
            self.assertEqual(match_confirmation_intent(no_phrase), "deny", f"Failed deny: {no_phrase}")

        # Unrelated sentences containing yes/no MUST NOT trigger confirm/deny
        self.assertNotEqual(match_confirmation_intent("yes, show me yesterday's sales instead"), "confirm")
        self.assertNotEqual(match_confirmation_intent("no I want to add a task called check milk"), "deny")

    def test_system_prompt_includes_local_date_features_and_semantic_guidance(self) -> None:
        biz = {"name": "Patel Store", "business_type": "services", "currency_symbol": "₹"}
        prompt = _build_system_instruction(biz, "en", has_history=True)
        self.assertIn(date.today().isoformat(), prompt)
        self.assertIn("service_bookings", prompt)
        self.assertIn("Disabled modules:", prompt)
        self.assertIn("do NOT repeat greetings", prompt)
        self.assertIn("Interpret varied phrasings semantically", prompt)
        self.assertIn("Never claim a write succeeded unless", prompt)

    def test_missing_info_and_feature_disabled_synthesis_multilingual(self) -> None:
        self.assertIn("task", synthesize_tool_round_reply([{"tool": "complete_task", "status": "needs_info", "error": "ambiguous_task"}], "en").lower())
        self.assertIn("टास्क", synthesize_tool_round_reply([{"tool": "complete_task", "status": "needs_info", "error": "ambiguous_task"}], "hi"))
        self.assertIn("tasks", synthesize_tool_round_reply([{"tool": "complete_task", "status": "needs_info", "error": "ambiguous_task"}], "hinglish").lower())

        self.assertIn("detail", synthesize_tool_round_reply([{"tool": "request_update_product", "status": "needs_info", "error": "no_fields"}], "en").lower())
        self.assertIn("enabled", synthesize_tool_round_reply([{"tool": "record_dairy_supply", "status": "error", "error": "feature_disabled"}], "hinglish").lower())
        self.assertIn("2 service bookings", synthesize_tool_round_reply([{"tool": "list_bookings", "status": "ok", "count": 2}], "en"))
        self.assertIn("batch", synthesize_tool_round_reply([{"tool": "get_expiring_batches", "status": "ok", "count": 0}], "en").lower())

    def test_safe_error_classification_without_leaking_secrets(self) -> None:
        user, retail = self._signup("retail")
        cases = [
            (_FakeError("API key invalid", code=401), "auth_error"),
            (_FakeError("INVALID_ARGUMENT schema mismatch", code=400), "invalid_request"),
            (_FakeError("RESOURCE_EXHAUSTED", code=429), "quota_or_rate_limit"),
            (_FakeError("Internal upstream glitch", code=500), "provider_error"),
        ]
        for exc, expected_reason in cases:
            agent = GeminiConversationAgent(client_factory=lambda e=exc: _ScriptedGeminiClient([e]))
            res = asyncio.run(agent.process_turn(business=retail, user_id=user["id"], text="Show today's sales"))
            self.assertEqual(res["engine"], "fallback_rules")
            self.assertEqual(res["fallback_reason"], expected_reason)
            self.assertNotIn("fake-key-never-sent", res["reply"])

    def test_post_tool_timeout_recovers_with_verified_result_not_fabrication(self) -> None:
        user, retail = self._signup("retail")
        fake = _ScriptedGeminiClient([
            _FakeResponse(function_calls=[_FakeFunctionCall("create_task", {"title": "Count cash drawer"})]),
            asyncio.TimeoutError(),
        ])
        agent = GeminiConversationAgent(client_factory=lambda: fake)
        res = asyncio.run(agent.process_turn(business=retail, user_id=user["id"], text="Remind me to count cash drawer"))
        self.assertEqual(res["engine"], "gemini")
        self.assertEqual(res["intent"], "create_task")
        self.assertIn("Count cash drawer", res["reply"])
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks WHERE business_id = ?", (retail["id"],)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
