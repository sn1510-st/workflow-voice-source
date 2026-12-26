"""Voqalize Self-hosted Agent Brain (Cortex dial-out) for WorkFlow Voice.

Run separately from Uvicorn:
    python -m backend.voice.agent_brain

Required environment variables (loaded from .env via backend.config.settings):
    VOQALIZE_AGENT_ID       (optional locally, used for logging/identification)
    VOQALIZE_AGENT_SECRET   (passed as api_key to serve() — NEVER logged)
    VOQALIZE_CORTEX_URL     (passed as cortex_url to serve())

Optional environment variables:
    VOQALIZE_AGENT_VERSION  (default: "0.1.0")
    VOQALIZE_DEFAULT_VOICE  (default: "aurivox-1/ananya")

Security model:
- Reads ONLY an opaque, single-use ticket from `session.init` (`ticket` or `wfv_ticket`).
- Never trusts raw `user_id` or `business_id` from `session.init`, caller speech, or any payload.
- Atomically validates and marks the ticket used via `consume_voice_ticket()`.
- Re-verifies business ownership before every command execution.
- Rejects missing, invalid, expired, or reused tickets immediately via `session.end()`.
- Never prints or logs `VOQALIZE_AGENT_SECRET` or raw tickets.
- Does NOT use MCP.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, AsyncGenerator, Dict, Optional

from voqalize.sdk import (
    Brain,
    Error,
    Session,
    Speech,
    SpeechChunk,
    SpeechEnd,
    SpeechStart,
    UserMessage,
    serve,
)
from voqalize.sdk.wire import AckConfig, Config, SttConfig, TtsConfig

from backend.config.settings import settings
from backend.database.connection import db_session, init_db
from backend.voice.confirmation import CONFIRM_WORDS_RE, DENY_WORDS_RE, validate_pending_confirmation
from backend.voice.language import detect_language
from backend.voice.llm_agent import GeminiConversationAgent, gemini_agent
from backend.voice.tickets import (
    VoiceTicketError,
    consume_voice_ticket,
    verify_business_ownership,
)

logger = logging.getLogger("workflow_voice.cortex_brain")


def _tts_lang_code(lang: str) -> str:
    """Return short Voqalize TTS language tag matching aurivox-1 multilingual voices."""
    return "hi" if lang in {"hi", "hinglish"} or str(lang).startswith("hi") else "en"


def _clean_for_speech(text: str, lang: str) -> str:
    """Normalize currency, units, abbreviations, and markup for clear Hindi/English TTS."""
    if not text:
        return ""
    cleaned = text.replace("**", "").replace("*", "").replace("`", "")
    is_hi = _tts_lang_code(lang) == "hi"
    if is_hi:
        cleaned = cleaned.replace("₹", "रुपये ")
        cleaned = re.sub(r"\b(\d+(?:\.\d+)?)\s*kgs?\b", r"\1 किलो", cleaned, flags=re.I)
        cleaned = re.sub(r"\b(\d+(?:\.\d+)?)\s*L\b", r"\1 लीटर", cleaned)
        cleaned = re.sub(r"\bqty\b", "मात्रा", cleaned, flags=re.I)
    else:
        cleaned = cleaned.replace("₹", "rupees ")
        cleaned = re.sub(r"\b(\d+(?:\.\d+)?)\s*kgs?\b", r"\1 kilos", cleaned, flags=re.I)
        cleaned = re.sub(r"\b(\d+(?:\.\d+)?)\s*L\b", r"\1 litres", cleaned)
        cleaned = re.sub(r"\bqty\b", "quantity", cleaned, flags=re.I)
    cleaned = re.sub(r"\bUPI\b", "U P I", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def _find_or_create_voice_session(business_id: int, user_id: int, external_session_id: str) -> int:
    """Map a Voqalize session.id to a business/user-scoped SQLite voice_sessions row.

    Within `settings.voice_reconnect_window_seconds` (default 15 min), reconnecting
    for the SAME `(business_id, user_id)` reuses the recent session so memory,
    language, and pending confirmations persist safely across reconnects and restarts.
    """
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT id FROM voice_sessions
            WHERE business_id = ? AND user_id = ? AND external_session_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (business_id, user_id, external_session_id),
        ).fetchone()
        if row:
            return int(row["id"])

        window = int(getattr(settings, "voice_reconnect_window_seconds", 900) or 0)
        if window > 0:
            recent = conn.execute(
                """
                SELECT id FROM voice_sessions
                WHERE business_id = ? AND user_id = ? AND provider = 'voqalize_cortex'
                  AND datetime(updated_at) >= datetime('now', ?)
                ORDER BY updated_at DESC, id DESC LIMIT 1
                """,
                (business_id, user_id, f"-{window} seconds"),
            ).fetchone()
            if recent:
                conn.execute(
                    """
                    UPDATE voice_sessions
                    SET external_session_id = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ? AND business_id = ? AND user_id = ?
                    """,
                    (external_session_id, int(recent["id"]), business_id, user_id),
                )
                return int(recent["id"])

        cur = conn.execute(
            """
            INSERT INTO voice_sessions (business_id, user_id, provider, external_session_id, context_json)
            VALUES (?, ?, 'voqalize_cortex', ?, '{}')
            """,
            (business_id, user_id, external_session_id),
        )
        return int(cur.lastrowid)


def _load_session_memory_state(session_id: int, business_id: int, user_id: int) -> Dict[str, Any]:
    """Load persisted language and pending confirmation safely from SQLite."""
    with db_session() as conn:
        row = conn.execute(
            "SELECT context_json FROM voice_sessions WHERE id = ? AND business_id = ? AND user_id = ?",
            (session_id, business_id, user_id),
        ).fetchone()
    if not row:
        return {}
    try:
        ctx = json.loads(row["context_json"] or "{}")
        return ctx if isinstance(ctx, dict) else {}
    except Exception:
        return {}


def _clear_persisted_confirmation(session_id: int, business_id: int, user_id: int) -> None:
    """Clear a cancelled pending confirmation in SQLite so reconnects cannot resurrect it."""
    with db_session() as conn:
        row = conn.execute(
            "SELECT context_json FROM voice_sessions WHERE id = ? AND business_id = ? AND user_id = ?",
            (session_id, business_id, user_id),
        ).fetchone()
        if not row:
            return
        try:
            ctx = json.loads(row["context_json"] or "{}")
        except Exception:
            ctx = {}
        if isinstance(ctx, dict):
            facts = ctx.get("memory_facts")
            if isinstance(facts, dict):
                facts.pop("pending_confirmation", None)
                ctx["memory_facts"] = facts
            conn.execute(
                "UPDATE voice_sessions SET context_json = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ? AND user_id = ?",
                (json.dumps(ctx), session_id, business_id, user_id),
            )


class WorkFlowVoiceBrain(Brain):
    """Self-hosted Voqalize Brain backed by WorkFlow Voice's authenticated command engine."""

    def __init__(self, agent: Optional[GeminiConversationAgent] = None) -> None:
        super().__init__()
        self._agent: GeminiConversationAgent = agent or gemini_agent
        self._authorized: bool = False
        self._user: Optional[Dict[str, Any]] = None
        self._business: Optional[Dict[str, Any]] = None
        self._voice_session_id: Optional[int] = None
        self._active_lang: str = "en"
        self._turn_seq: int = 0
        self._pending_confirmation: Optional[Dict[str, Any]] = None

    def _extract_ticket(self, init: Dict[str, Any] | None) -> str:
        if not isinstance(init, dict):
            return ""
        raw = init.get("wfv_ticket") or init.get("ticket") or ""
        return str(raw).strip()

    async def on_session_start(self, session: Session) -> None:
        """Verify single-use ticket and configure multilingual Hindi/English STT & TTS."""
        raw_ticket = self._extract_ticket(session.init)
        try:
            user, biz = consume_voice_ticket(raw_ticket)
        except VoiceTicketError as exc:
            self._authorized = False
            logger.warning("Rejected Voqalize session %s: %s", session.id, str(exc))
            session.end("unauthorized")
            return

        self._authorized = True
        self._user = user
        self._business = biz
        self._voice_session_id = _find_or_create_voice_session(
            business_id=biz["id"],
            user_id=user["id"],
            external_session_id=session.id,
        )
        persisted = _load_session_memory_state(self._voice_session_id, biz["id"], user["id"])
        persisted_lang = persisted.get("lang")
        if persisted_lang in {"en", "hi", "hinglish"}:
            self._active_lang = persisted_lang
        else:
            self._active_lang = "hi" if str(biz.get("preferred_language", "")).startswith("hi") else "en"
        # Restore valid pending confirmation metadata only — NEVER auto-execute on reconnect.
        facts = persisted.get("memory_facts") if isinstance(persisted.get("memory_facts"), dict) else {}
        pc = facts.get("pending_confirmation")
        if isinstance(pc, dict) and validate_pending_confirmation(pc, user_id=user["id"], business_id=biz["id"])[0]:
            self._pending_confirmation = dict(pc)
        else:
            if pc:
                _clear_persisted_confirmation(self._voice_session_id, biz["id"], user["id"])
            self._pending_confirmation = None

        # Configure multilingual STT (stable ["hi", "en"] + patience) and matching TTS voice + acks
        await session.configure(
            Config(
                stt=SttConfig(
                    model="audira-multi",
                    languages=["hi", "en"],
                    patience=settings.voqalize_stt_patience,
                ),
                tts=TtsConfig(
                    voice=settings.voqalize_default_voice,
                    language=_tts_lang_code(self._active_lang),
                ),
                ack=AckConfig(enabled=settings.voqalize_ack_enabled),
            )
        )
        logger.info(
            "Authorized Voqalize session %s for business_id=%s (lang=%s)",
            session.id,
            biz["id"],
            self._active_lang,
        )

    async def greet(self, session: Session) -> str | None:
        """Short template greeting with no DB round-trip latency."""
        if not self._authorized or not self._user or not self._business:
            return None
        first_name = (self._user.get("full_name") or "").split(" ")[0] or "there"
        biz_name = self._business.get("name") or "your business"
        if _tts_lang_code(self._active_lang) == "hi":
            return f"नमस्ते {first_name}! {biz_name} के लिए WorkFlow Voice तैयार है। बताइए, क्या मदद करूँ?"
        return f"Namaste {first_name}! WorkFlow Voice is ready for {biz_name}. How can I help?"

    async def on_user_message(
        self,
        session: Session,
        msg: UserMessage,
    ) -> AsyncGenerator[Speech, None]:
        """Process a finalized user utterance through the verified business command engine."""
        if not self._authorized or not self._user or not self._business:
            yield SpeechStart()
            yield SpeechChunk("This session is not authorized. Please reconnect from WorkFlow Voice.")
            yield SpeechEnd()
            session.end("unauthorized")
            return

        text = (msg.text or "").strip()
        if not text:
            return

        self._turn_seq += 1
        idempotency_key = f"cortex_{session.id}_{self._turn_seq}"

        # Re-verify business ownership in SQLite before executing every command
        try:
            verified_biz = verify_business_ownership(self._user["id"], self._business["id"])
        except VoiceTicketError:
            self._authorized = False
            yield SpeechStart()
            yield SpeechChunk("Access to this business is no longer authorized. Ending session.")
            yield SpeechEnd()
            session.end("unauthorized")
            return

        self._business = verified_biz

        # Delegate confirmation/cancellation/expiry/clarification/stale-clearing to shared orchestrator
        # so Cortex and HTTP /voice/command behave identically.
        try:
            result = await self._agent.process_turn(
                business=verified_biz,
                user_id=self._user["id"],
                text=text,
                session_id=self._voice_session_id,
                idempotency_key=idempotency_key,
                confirmed=False,
                confirmation_action=None,
                source="voice",
                preferred_lang="auto",
            )
        except Exception as exc:
            logger.warning("Unexpected Cortex turn error (type=%s)", exc.__class__.__name__)
            err_reply = (
                "क्षमा करें, अभी यह अनुरोध पूरा नहीं हो सका। कृपया दोबारा कोशिश करें।"
                if _tts_lang_code(self._active_lang) == "hi"
                else "Sorry, I couldn't process that right now. Please try again."
            )
            yield SpeechStart()
            yield SpeechChunk(err_reply)
            yield SpeechEnd()
            return

        # Mirror persisted pending confirmation state cleanly in memory
        if result.get("requires_confirmation") and result.get("confirmation_action"):
            self._pending_confirmation = result["confirmation_action"]
        elif not result.get("pending_confirmation_preserved"):
            self._pending_confirmation = None

        detected = detect_language(text, current_lang=self._active_lang)
        reply_lang = result.get("detected_language") or detected
        if _tts_lang_code(reply_lang) != _tts_lang_code(self._active_lang):
            self._active_lang = reply_lang
            target_tts = _tts_lang_code(reply_lang)
            # Keep multilingual STT language order stable as ["hi", "en"] to avoid destabilizing
            # Hinglish code-switching mid-session (both legs must be sent per SDK Config guard).
            await session.configure(
                Config(
                    stt=SttConfig(
                        model="audira-multi",
                        languages=["hi", "en"],
                        patience=settings.voqalize_stt_patience,
                    ),
                    tts=TtsConfig(
                        voice=settings.voqalize_default_voice,
                        language=target_tts,
                    ),
                )
            )
        else:
            self._active_lang = reply_lang

        spoken_text = _clean_for_speech(result.get("reply", ""), reply_lang)
        yield SpeechStart()
        yield SpeechChunk(spoken_text)
        yield SpeechEnd()

        if result.get("control_action") in {"stop_listening", "logout"}:
            session.end(result["control_action"])

    async def on_error(self, session: Session, error: Error) -> None:
        logger.warning("Voqalize wire error on session %s: %s", session.id, error)

    async def on_session_end(self, session: Session) -> None:
        logger.info("Voqalize session %s ended.", session.id)
        self._pending_confirmation = None


async def run_worker() -> None:
    """Connect to the Voqalize Cortex relay and serve WorkFlowVoiceBrain."""
    init_db()

    if not settings.voqalize_cortex_url or not settings.voqalize_agent_secret:
        raise RuntimeError(
            "Missing VOQALIZE_CORTEX_URL or VOQALIZE_AGENT_SECRET in environment/.env."
        )

    logger.info(
        "Starting WorkFlow Voice Cortex worker (agent_id_set=%s, version=%s, voice=%s)",
        bool(settings.voqalize_agent_id),
        settings.voqalize_agent_version,
        settings.voqalize_default_voice,
    )
    await serve(
        WorkFlowVoiceBrain,
        version=settings.voqalize_agent_version,
        cortex_url=settings.voqalize_cortex_url,
        api_key=settings.voqalize_agent_secret,
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        logger.info("WorkFlow Voice Cortex worker stopped.")


if __name__ == "__main__":
    main()
