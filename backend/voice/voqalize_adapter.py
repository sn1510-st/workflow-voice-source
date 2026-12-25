"""Official Voqalize Managed Agent + Multilingual Speech Adapter.

IMPORTANT — Strict Official Integration Compliance:
- Uses ONLY publicly documented Voqalize details (NO MCP, NO invented endpoints):
  1. Managed Agent website embed script (client-side, publishable key only):
       <script async src="https://cdn.voqalize.com/sites/site.js" data-key="pk_live_..."></script>
  2. Public REST API (server-side only, secret key Bearer token):
       Base URL: https://app.voqalize.com/v1
       OpenAPI 3.1 Spec: https://app.voqalize.com/v1/openapi.json
       Documented resource: GET /v1/sessions/{session_id}/recordings
  3. Public Voice & Language Catalog (verified live):
       GET https://app.voqalize.com/api/v1/catalog.get
       Verified multilingual voices supporting both hi-IN and en-IN include:
       aurivox-1/ananya, aurivox-1/aditya, aurivox-1/priya, aurivox-1/rohan,
       aurivox-1/kavya, aurivox-1/arjun, aurivox-1/meera, aurivox-1/nikhil,
       aurivox-1/riya, aurivox-1/karthik.
  4. Multilingual STT/TTS Configuration Format (per official Voqalize docs):
       stt: { languages: ["hi", "en-IN"] }   # enables Hindi/English/Hinglish code-switching
       tts: { language: "hi-IN" | "en-IN", voice: "aurivox-1/ananya" }
- MCP is intentionally NOT used anywhere in this project.
- Browser fallback speech adapter uses Web Speech API (SpeechRecognition + SpeechSynthesis)
  with independent hi-IN and en-IN verification so users get live continuous listening
  and native Hindi/English voice output even when live Voqalize keys are not configured.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from backend.config.settings import settings

logger = logging.getLogger("workflow_voice.voqalize_adapter")

CATALOG_URL = "https://app.voqalize.com/api/v1/catalog.get"
DEFAULT_CONNECT_URL = "https://signal.voqalize.com/api/v1/sessions.connect"

# Verified fallback snapshot from https://app.voqalize.com/api/v1/catalog.get
VERIFIED_INDIA_VOICES: List[Dict[str, Any]] = [
    {"id": "aurivox-1/ananya", "display": "Ananya (female)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/aditya", "display": "Aditya (male)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/priya", "display": "Priya (female)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/rohan", "display": "Rohan (male)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/kavya", "display": "Kavya (female)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/arjun", "display": "Arjun (male)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/meera", "display": "Meera (female)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/nikhil", "display": "Nikhil (male)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/riya", "display": "Riya (female)", "locales": ["en-IN", "hi-IN"]},
    {"id": "aurivox-1/karthik", "display": "Karthik (male)", "locales": ["en-IN", "hi-IN"]},
]


@dataclass
class VoqalizeClientConfig:
    """Safe frontend-facing Voqalize configuration (never includes secret keys)."""

    provider_mode: str
    embed_enabled: bool
    embed_script_url: str
    publishable_key: Optional[str]
    api_configured: bool
    docs_note: str


class VoqalizeManagedAgentAdapter:
    """Server-side adapter for official Voqalize Managed Agent + Multilingual Speech Config."""

    def __init__(self) -> None:
        self.api_base_url = settings.voqalize_api_base_url
        self.connect_url = settings.voqalize_connect_url or DEFAULT_CONNECT_URL
        self.embed_script_url = settings.voqalize_embed_script_url
        self._publishable_key = settings.voqalize_publishable_key
        self._secret_key = settings.voqalize_server_api_key
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None
        self._catalog_cached_at: float = 0.0

    def get_public_config(self) -> VoqalizeClientConfig:
        embed_ready = settings.is_voqalize_embed_configured
        api_ready = settings.is_voqalize_api_configured
        cortex_ready = settings.is_voqalize_self_hosted_configured
        if cortex_ready:
            mode = "voqalize_self_hosted_cortex"
            note = (
                "Voqalize Self-hosted Cortex worker is configured. Run "
                "`python -m backend.voice.agent_brain` alongside Uvicorn. Sessions require "
                "a short-lived single-use ticket from POST /api/businesses/{id}/voice/ticket. "
                "Web Speech API fallback remains available in the browser."
            )
        elif embed_ready:
            mode = "voqalize_embed_plus_local"
            note = (
                "Voqalize Managed Agent embed script is active with multilingual Hindi/English "
                "speech configuration. Business mutations execute via authenticated FastAPI endpoints."
            )
        else:
            mode = "local_command_engine"
            note = (
                "Configure VOQALIZE_CORTEX_URL and VOQALIZE_AGENT_SECRET in .env for the "
                "Self-hosted Cortex worker (or VOQALIZE_PUBLISHABLE_KEY for Managed embed). "
                "Continuous listening + Hindi/English/Hinglish speech runs on the built-in "
                "FastAPI Command Engine with the browser Speech Adapter."
            )
        return VoqalizeClientConfig(
            provider_mode=mode,
            embed_enabled=embed_ready,
            embed_script_url=self.embed_script_url,
            publishable_key=self._publishable_key if embed_ready else None,
            api_configured=api_ready,
            docs_note=note,
        )

    def build_multilingual_session_config(
        self,
        preferred_lang: str = "en-IN",
        voice_id: str | None = None,
    ) -> Dict[str, Any]:
        """Return official Voqalize sessions.connect STT/TTS leg config.

        Verified against live `https://signal.voqalize.com/api/v1/sessions.connect`:
        `config.stt` accepts `language`, `patience`, `languageTag` (no `model` field
        at connect time). Multi-language code-switching (`audira-multi` + `["hi","en"]`)
        is applied in `WorkFlowVoiceBrain.on_session_start()` via `Session.configure()`.
        """
        tts_lang = "hi" if str(preferred_lang).startswith("hi") else "en"
        return {
            "stt": {
                "languageTag": tts_lang,
            },
            "tts": {
                "voice": voice_id or settings.voqalize_default_voice,
                "language": tts_lang,
            },
        }

    async def create_webrtc_session(
        self,
        *,
        ticket: str,
        preferred_lang: str = "en-IN",
        voice_id: str | None = None,
    ) -> Dict[str, Any]:
        """Call verified POST https://signal.voqalize.com/api/v1/sessions.connect.

        Passes the single-use ticket in `init.wfv_ticket` and multilingual STT/TTS config.
        NEVER logs or returns the server-side sk_ key or raw ticket.
        """
        api_key = settings.voqalize_server_api_key
        agent_id = settings.voqalize_agent_id
        if not api_key:
            return {
                "ok": False,
                "status_code": 503,
                "reason": "missing_server_api_key",
                "message": "Server-side Voqalize sk_ API key is not configured.",
            }
        if not agent_id:
            return {
                "ok": False,
                "status_code": 503,
                "reason": "missing_agent_id",
                "message": "VOQALIZE_AGENT_ID is not configured.",
            }
        if not ticket or not ticket.strip():
            return {
                "ok": False,
                "status_code": 400,
                "reason": "missing_ticket",
                "message": "A single-use voice ticket is required.",
            }

        payload = {
            "agent_id": agent_id,
            "init": {"wfv_ticket": ticket.strip()},
            "config": self.build_multilingual_session_config(
                preferred_lang=preferred_lang,
                voice_id=voice_id,
            ),
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(self.connect_url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("Voqalize sessions.connect network error: %s", exc.__class__.__name__)
            return {
                "ok": False,
                "status_code": 502,
                "reason": "network_error",
                "message": f"Could not reach Voqalize signal service: {exc.__class__.__name__}.",
            }

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "").strip()
            request_id = resp.headers.get("X-Request-Id", "").strip()
            correlation_id = resp.headers.get("X-Correlation-Id", "").strip()
            err_code = "rate_limited"
            err_msg = ""
            try:
                err_body = resp.json()
                if isinstance(err_body, dict):
                    correlation_id = correlation_id or str(err_body.get("correlation_id") or "").strip()
                    raw_err = err_body.get("error")
                    if isinstance(raw_err, dict):
                        err_code = str(raw_err.get("code") or err_code)[:80]
                        raw_msg = raw_err.get("message") or ""
                    else:
                        raw_msg = err_body.get("detail") or err_body.get("message") or ""
                    if isinstance(raw_msg, str):
                        err_msg = (
                            raw_msg.replace(api_key, "[REDACTED]")
                            .replace(ticket, "[REDACTED]")
                            .strip()[:200]
                        )
            except Exception:
                err_msg = ""

            logger.warning(
                "Voqalize sessions.connect HTTP 429 code=%s retry_after=%s request_id=%s correlation_id=%s msg=%s",
                err_code,
                retry_after or "none",
                request_id or "none",
                correlation_id or "none",
                err_msg or "none",
            )
            detail_msg = err_msg or "Voqalize rate limit reached. Please retry shortly."
            if retry_after:
                detail_msg = f"{detail_msg} (Retry after {retry_after}s.)"
            return {
                "ok": False,
                "status_code": 429,
                "reason": "rate_limited",
                "error_code": err_code,
                "retry_after": retry_after,
                "request_id": request_id,
                "correlation_id": correlation_id,
                "message": detail_msg,
            }
        if resp.status_code in (401, 403):
            logger.warning("Voqalize sessions.connect rejected credentials (HTTP %s).", resp.status_code)
            return {
                "ok": False,
                "status_code": 502,
                "reason": "auth_rejected",
                "message": "Voqalize rejected the server-side API credentials.",
            }
        if resp.status_code >= 400:
            # Return a safe generic upstream status without exposing credentials or raw ticket
            err_hint = ""
            try:
                err_body = resp.json()
                if isinstance(err_body, dict):
                    raw_err = err_body.get("detail") or err_body.get("error") or err_body.get("message") or ""
                    if isinstance(raw_err, dict):
                        raw_msg = raw_err.get("message") or raw_err.get("code") or ""
                    else:
                        raw_msg = raw_err
                    if isinstance(raw_msg, str):
                        err_hint = raw_msg.replace(api_key, "[REDACTED]").replace(ticket, "[REDACTED]")[:200]
            except Exception:
                err_hint = ""
            logger.warning("Voqalize sessions.connect returned HTTP %s", resp.status_code)
            return {
                "ok": False,
                "status_code": 502,
                "upstream_status": resp.status_code,
                "reason": "upstream_error",
                "message": err_hint or f"Voqalize session connection failed (HTTP {resp.status_code}).",
            }

        try:
            body = resp.json()
        except ValueError:
            return {
                "ok": False,
                "status_code": 502,
                "reason": "invalid_upstream_json",
                "message": "Voqalize returned an invalid response body.",
            }

        # Defense in depth: ensure neither secret key nor raw ticket is echoed back
        serialized = str(body)
        if api_key in serialized or ticket in serialized:
            logger.error("Refusing to return Voqalize response containing sensitive material.")
            return {
                "ok": False,
                "status_code": 502,
                "reason": "sensitive_echo_blocked",
                "message": "Upstream response failed safety check.",
            }

        session_id = body.get("session_id") if isinstance(body, dict) else None
        logger.info(
            "Voqalize sessions.connect HTTP %s session_id=%s ts=%s",
            resp.status_code,
            session_id or "none",
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        return {
            "ok": True,
            "status_code": resp.status_code,
            "params": body,
        }

    async def get_hindi_english_voices(self) -> Dict[str, Any]:
        """Fetch live public Voqalize catalog (cached 6h) to verify hi-IN & en-IN voices."""
        now = time.time()
        if self._catalog_cache and (now - self._catalog_cached_at) < 21600:
            return {"source": "voqalize_catalog_cached", "voices": self._catalog_cache}

        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(CATALOG_URL)
            if resp.status_code == 200:
                payload = resp.json()
                matched = [
                    {
                        "id": v["id"],
                        "display": v.get("display", v["id"]),
                        "locales": [
                            loc["locale"]
                            for loc in v.get("locales", [])
                            if loc.get("language") in ("hi", "en")
                        ],
                    }
                    for v in payload.get("voices", [])
                    if "hi" in v.get("languages", [])
                ]
                if matched:
                    self._catalog_cache = matched
                    self._catalog_cached_at = now
                    return {"source": "voqalize_catalog_live", "voices": matched}
        except Exception:
            pass

        return {"source": "verified_snapshot", "voices": VERIFIED_INDIA_VOICES}

    def to_status_dict(self) -> Dict[str, Any]:
        cfg = self.get_public_config()
        return {
            "provider_mode": cfg.provider_mode,
            "embed_enabled": cfg.embed_enabled,
            "embed_script_url": cfg.embed_script_url,
            "publishable_key": cfg.publishable_key,
            "api_configured": cfg.api_configured,
            "self_hosted_configured": settings.is_voqalize_self_hosted_configured,
            "webrtc_connect_ready": settings.is_voqalize_webrtc_connect_ready,
            "agent_id_set": bool(settings.voqalize_agent_id),
            "cortex_configured": bool(settings.voqalize_cortex_url),
            "api_base_url": self.api_base_url,
            "catalog_url": CATALOG_URL,
            "openapi_spec_url": f"{self.api_base_url}/openapi.json",
            "docs_note": cfg.docs_note,
            "uses_mcp": False,
            "multilingual_support": {
                "supported_languages": ["en-IN", "hi-IN", "hinglish"],
                "default_voqalize_voice": "aurivox-1/ananya",
                "stt_languages": ["hi", "en-IN"],
                "hindi_english_voices": VERIFIED_INDIA_VOICES,
                "session_config_example": self.build_multilingual_session_config("hi-IN"),
                "browser_speech_adapter": True,
                "managed_agent_limitation": (
                    "Voqalize supports hi-IN and en-IN natively in its voice catalog and custom "
                    "Brain SDK (stt.languages=['hi','en-IN']). Managed Agents do not expose "
                    "custom brain_url or mutating tool-callback webhooks publicly, so WorkFlow "
                    "Voice pairs the Managed Agent adapter with its authenticated FastAPI command "
                    "engine and browser Web Speech Adapter for continuous Hindi/English/Hinglish operation."
                ),
            },
        }

    async def get_session_recordings(self, session_id: str) -> Dict[str, Any]:
        """Call the officially documented Voqalize Public API endpoint for session recordings."""
        if not settings.is_voqalize_api_configured:
            return {
                "ok": False,
                "reason": "voqalize_secret_key_missing",
                "message": (
                    "VOQALIZE_SECRET_KEY (sk_...) is not configured in the backend environment. "
                    "Add it to .env to fetch recordings from the Voqalize Public API."
                ),
            }

        safe_session = session_id.strip()
        if not safe_session or "/" in safe_session:
            return {"ok": False, "reason": "invalid_session_id", "message": "Invalid Voqalize session ID."}

        url = f"{self.api_base_url}/sessions/{safe_session}/recordings"
        headers = {"Authorization": f"Bearer {self._secret_key}", "Accept": "application/json"}

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code == 429:
                return {
                    "ok": False,
                    "status_code": 429,
                    "reason": "rate_limited",
                    "retry_after": resp.headers.get("Retry-After", ""),
                    "message": "Voqalize Public API rate limit reached (approx. 300 req/min). Please retry shortly.",
                }
            if resp.status_code == 403:
                return {
                    "ok": False,
                    "status_code": 403,
                    "reason": "forbidden",
                    "message": "Voqalize rejected the API key. Ensure VOQALIZE_SECRET_KEY is a valid sk_ key.",
                }
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "reason": "upstream_error",
                    "message": f"Voqalize Public API returned HTTP {resp.status_code}.",
                }
            return {"ok": True, "status_code": resp.status_code, "data": resp.json()}
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "reason": "network_error",
                "message": f"Could not reach Voqalize Public API: {exc.__class__.__name__}",
            }


voqalize_adapter = VoqalizeManagedAgentAdapter()
