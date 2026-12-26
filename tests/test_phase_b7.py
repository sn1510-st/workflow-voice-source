"""Phase B7 offline voice pipeline and Android readiness tests.

Mocks Voqalize Session and Google GenAI client against isolated temporary SQLite databases.
Zero live Gemini, Voqalize, or Cortex calls. Does NOT claim physical Android device testing.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from voqalize.sdk import SpeechChunk, SpeechEnd, SpeechStart, UserMessage

from backend.config.settings import settings
from backend.database.connection import atomic_transaction, db_session, init_db
from backend.main import app
from backend.voice.agent_brain import WorkFlowVoiceBrain, _clean_for_speech
from backend.voice.llm_agent import GeminiConversationAgent
from backend.voice.tickets import issue_voice_ticket

FRONTEND_JS = Path(__file__).resolve().parent.parent / "frontend" / "js"


class _FakeVoqalizeSession:
    def __init__(self, session_id: str, init: dict | None = None) -> None:
        self.id = session_id
        self.init = init or {}
        self.configs: list = []
        self.ended_reason: str | None = None

    async def configure(self, cfg) -> None:
        self.configs.append(cfg)

    def end(self, reason: str = "") -> None:
        # Mirrors voqalize-agent-sdk==0.18.0 synchronous Session.end()
        self.ended_reason = reason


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
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


async def _collect_speech(gen) -> list:
    out = []
    async for frame in gen:
        out.append(frame)
    return out


class PhaseB7TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b7.db"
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

    def _signup(self):
        r = self.client.post(
            "/api/auth/signup",
            json={
                "full_name": "Ananya Test",
                "business_name": "Ananya Kirana",
                "email": "ananya@b7.test",
                "phone": "9876550001",
                "password": "Password123!",
                "confirm_password": "Password123!",
                "business_type": "retail",
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["user"], data["businesses"][0]

    def test_cortex_full_pipeline_ticket_replay_context_and_cleanup(self) -> None:
        user, biz = self._signup()
        ticket = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])["ticket"]

        # 1. Missing ticket rejected synchronously
        unauth_brain = WorkFlowVoiceBrain()
        s_bad = _FakeVoqalizeSession("sess-bad", init={})
        asyncio.run(unauth_brain.on_session_start(s_bad))
        self.assertEqual(s_bad.ended_reason, "unauthorized")

        # 2. Valid ticket authorizes Brain, configures audira-multi + ["hi", "en"]
        fake_client = _ScriptedGeminiClient([
            _FakeResponse(function_calls=[_FakeFunctionCall("create_task", {"title": "Order oil"})]),
            _FakeResponse(text="Added task: Order oil for ₹500 via UPI."),
            _FakeResponse(function_calls=[_FakeFunctionCall("list_tasks", {"status": "pending"})]),
            _FakeResponse(text="You have 1 pending task: Order oil."),
            _FakeResponse(function_calls=[_FakeFunctionCall("end_voice_session")]),
            _FakeResponse(text="Goodbye!"),
        ])
        brain = WorkFlowVoiceBrain(agent=GeminiConversationAgent(client_factory=lambda: fake_client))
        s1 = _FakeVoqalizeSession("sess-1", init={"wfv_ticket": ticket})
        asyncio.run(brain.on_session_start(s1))
        self.assertIsNone(s1.ended_reason)
        self.assertEqual(len(s1.configs), 1)
        self.assertEqual(list(s1.configs[0].stt.languages), ["hi", "en"])
        self.assertIn("Ananya", asyncio.run(brain.greet(s1)))

        # 3. Replaying the exact same ticket MUST be rejected
        replay_brain = WorkFlowVoiceBrain()
        s_replay = _FakeVoqalizeSession("sess-replay", init={"wfv_ticket": ticket})
        asyncio.run(replay_brain.on_session_start(s_replay))
        self.assertEqual(s_replay.ended_reason, "unauthorized")

        # 4. Turn 1: create_task executes against real SQLite and cleans speech output
        frames1 = asyncio.run(_collect_speech(brain.on_user_message(s1, UserMessage(text="Create a task to order oil"))))
        self.assertIsInstance(frames1[0], SpeechStart)
        self.assertIsInstance(frames1[-1], SpeechEnd)
        spoken1 = "".join(f.text for f in frames1 if isinstance(f, SpeechChunk))
        self.assertIn("rupees 500", spoken1)
        self.assertIn("U P I", spoken1)
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks WHERE business_id = ?", (biz["id"],)).fetchone()[0], 1)

        # 5. Turn 2: follow-up reuses same SQLite voice session
        sid = brain._voice_session_id
        frames2 = asyncio.run(_collect_speech(brain.on_user_message(s1, UserMessage(text="List my pending tasks"))))
        spoken2 = "".join(f.text for f in frames2 if isinstance(f, SpeechChunk))
        self.assertIn("Order oil", spoken2)
        self.assertEqual(brain._voice_session_id, sid)

        # 6. Turn 3: stop_listening ends session synchronously
        asyncio.run(_collect_speech(brain.on_user_message(s1, UserMessage(text="Stop listening"))))
        self.assertEqual(s1.ended_reason, "stop_listening")

        # 7. Reconnect with fresh ticket reuses recent voice_sessions row
        ticket2 = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])["ticket"]
        brain2 = WorkFlowVoiceBrain(agent=GeminiConversationAgent(client_factory=lambda: fake_client))
        s2 = _FakeVoqalizeSession("sess-2", init={"wfv_ticket": ticket2})
        asyncio.run(brain2.on_session_start(s2))
        self.assertEqual(brain2._voice_session_id, sid)

    def test_cortex_handles_unexpected_agent_error_and_revoked_ownership(self) -> None:
        user, biz = self._signup()
        ticket = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])["ticket"]

        class _BoomAgent:
            async def process_turn(self, **kwargs):
                raise RuntimeError("synthetic failure")

        brain = WorkFlowVoiceBrain(agent=_BoomAgent())  # type: ignore[arg-type]
        s = _FakeVoqalizeSession("sess-err", init={"wfv_ticket": ticket})
        asyncio.run(brain.on_session_start(s))
        frames = asyncio.run(_collect_speech(brain.on_user_message(s, UserMessage(text="Hello"))))
        spoken = "".join(f.text for f in frames if isinstance(f, SpeechChunk))
        self.assertIn("try again", spoken.lower())
        self.assertNotIn("synthetic failure", spoken)

        # Revoke ownership (transfer to a real second user so FK integrity holds) -> next utterance ends session
        with atomic_transaction() as conn:
            other_uid = conn.execute(
                "INSERT INTO users (full_name, email, phone, password_hash) VALUES ('Other', 'other@b7.test', '9876550099', 'hash')"
            ).lastrowid
            conn.execute("UPDATE businesses SET owner_id = ? WHERE id = ?", (other_uid, biz["id"]))
        frames_rev = asyncio.run(_collect_speech(brain.on_user_message(s, UserMessage(text="Show sales"))))
        self.assertEqual(s.ended_reason, "unauthorized")
        self.assertIn("no longer authorized", "".join(f.text for f in frames_rev if isinstance(f, SpeechChunk)).lower())

    def test_clean_for_speech_multilingual(self) -> None:
        self.assertEqual(_clean_for_speech("**₹1,200** for 2 kg and 3 L via UPI", "en"), "rupees 1,200 for 2 kilos and 3 litres via U P I")
        self.assertEqual(_clean_for_speech("₹500 का 5 kg", "hi"), "रुपये 500 का 5 किलो")

    def test_frontend_android_readiness_and_real_backend_only(self) -> None:
        api_js = (FRONTEND_JS / "api.js").read_text(encoding="utf-8")
        voice_js = (FRONTEND_JS / "voice.js").read_text(encoding="utf-8")
        rtc_js = (FRONTEND_JS / "voqalize-rtc.js").read_text(encoding="utf-8")

        # api.js MUST call real backend fetch(), never localStorage mock store
        self.assertIn("fetch(path, opts)", api_js)
        self.assertNotIn("localStorage", api_js)

        # voice.js Android readiness, HTTPS check, TTS cleanup, race guards, live UI refresh
        for token in (
            "_isSecureVoiceContext()",
            "_cancelSpeechOutput()",
            "if (this.rtcConnecting) return;",
            "if (this.manualStop)",
            "WFV.app.refreshActiveData()",
            "_isMobileBrowser()",
            "startWatchdog",
            "recStarting",
            "recActive",
            "consecutiveErrors",
        ):
            self.assertIn(token, voice_js, f"Missing {token} in voice.js")

        # voqalize-rtc.js keeps same-origin credentials and Request headers fix
        self.assertIn("credentials: 'same-origin'", rtc_js)
        self.assertIn("new Request(", rtc_js)


if __name__ == "__main__":
    unittest.main()
