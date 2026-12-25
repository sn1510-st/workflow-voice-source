"""Centralized environment-driven configuration for WorkFlow Voice."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import List

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_list(value: str | None, default: List[str]) -> List[str]:
    if not value:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings:
    """Application settings loaded from environment variables."""

    def __init__(self) -> None:
        self.app_name: str = "WorkFlow Voice"
        self.tagline: str = "Your Business. Just Speak."
        self.app_env: str = os.getenv("APP_ENV", "development")
        self.app_host: str = os.getenv("APP_HOST", "127.0.0.1")
        self.app_port: int = int(os.getenv("APP_PORT", "8000"))

        env_secret = os.getenv("APP_SECRET_KEY", "").strip()
        self.secret_key: str = env_secret if env_secret else secrets.token_urlsafe(32)

        self.allowed_origins: List[str] = _parse_list(
            os.getenv("ALLOWED_ORIGINS"),
            ["http://127.0.0.1:8000", "http://localhost:8000"],
        )

        db_rel = os.getenv("DATABASE_PATH", "data/workflow_voice.db")
        self.database_path: Path = (BASE_DIR / db_rel).resolve() if not Path(db_rel).is_absolute() else Path(db_rel)

        backup_rel = os.getenv("BACKUP_DIR", "data/backups")
        self.backup_dir: Path = (BASE_DIR / backup_rel).resolve() if not Path(backup_rel).is_absolute() else Path(backup_rel)

        self.seed_demo_data: bool = _parse_bool(os.getenv("SEED_DEMO_DATA"), default=True)

        self.session_cookie_name: str = os.getenv("SESSION_COOKIE_NAME", "wfv_session")
        self.session_cookie_secure: bool = _parse_bool(os.getenv("SESSION_COOKIE_SECURE"), default=False)
        self.session_default_hours: int = int(os.getenv("SESSION_DEFAULT_HOURS", "24"))
        self.session_remember_days: int = int(os.getenv("SESSION_REMEMBER_DAYS", "30"))

        # Voqalize Managed Agent official settings
        self.voqalize_publishable_key: str = os.getenv("VOQALIZE_PUBLISHABLE_KEY", "").strip()
        self.voqalize_secret_key: str = os.getenv("VOQALIZE_SECRET_KEY", "").strip()
        self.voqalize_api_base_url: str = os.getenv(
            "VOQALIZE_API_BASE_URL", "https://app.voqalize.com/v1"
        ).rstrip("/")
        self.voqalize_embed_script_url: str = "https://cdn.voqalize.com/sites/site.js"
        self.voqalize_enable_embed: bool = _parse_bool(os.getenv("VOQALIZE_ENABLE_EMBED"), default=True)

        # Voqalize Self-hosted Agent (Cortex dial-out) settings — SERVER-SIDE ONLY
        self.voqalize_agent_id: str = os.getenv("VOQALIZE_AGENT_ID", "").strip()
        self.voqalize_agent_secret: str = os.getenv("VOQALIZE_AGENT_SECRET", "").strip()
        self.voqalize_cortex_url: str = os.getenv("VOQALIZE_CORTEX_URL", "").strip()
        self.voqalize_connect_url: str = os.getenv(
            "VOQALIZE_CONNECT_URL",
            "https://signal.voqalize.com/api/v1/sessions.connect",
        ).strip()
        self.voqalize_agent_version: str = os.getenv("VOQALIZE_AGENT_VERSION", "0.1.0").strip() or "0.1.0"
        self.voqalize_default_voice: str = os.getenv("VOQALIZE_DEFAULT_VOICE", "aurivox-1/ananya").strip() or "aurivox-1/ananya"
        self.voice_ticket_ttl_seconds: int = int(os.getenv("VOICE_TICKET_TTL_SECONDS", "120"))
        self.voice_reconnect_window_seconds: int = max(0, int(os.getenv("VOICE_RECONNECT_WINDOW_SECONDS", "900")))
        # Verified voqalize-agent-sdk==0.18.0 knobs: SttConfig.patience (0..10 scale) & AckConfig.enabled
        self.voqalize_stt_patience: int = max(0, min(int(os.getenv("VOQALIZE_STT_PATIENCE", "8")), 10))
        self.voqalize_ack_enabled: bool = _parse_bool(os.getenv("VOQALIZE_ACK_ENABLED"), default=True)

        # Conversational LLM settings — SERVER-SIDE ONLY
        self.llm_provider: str = os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini"
        self.llm_model: str = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
        self.gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
        raw_timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "12"))
        self.llm_timeout_seconds: float = max(3.0, min(raw_timeout, 60.0))
        raw_history = int(os.getenv("LLM_MAX_HISTORY_TURNS", "12"))
        self.llm_max_history_turns: int = max(2, min(raw_history, 40))
        self.llm_enabled: bool = _parse_bool(os.getenv("LLM_ENABLED"), default=False)

        self.frontend_dir: Path = BASE_DIR / "frontend"

    @property
    def is_llm_configured(self) -> bool:
        """True only when LLM is explicitly enabled and the selected provider key is present."""
        if not self.llm_enabled:
            return False
        if self.llm_provider == "gemini":
            return bool(self.gemini_api_key)
        return False

    @property
    def voqalize_server_api_key(self) -> str:
        """Return the configured server-side sk_ key (preferring VOQALIZE_SECRET_KEY)."""
        if self.voqalize_secret_key.startswith("sk_"):
            return self.voqalize_secret_key
        if self.voqalize_agent_secret.startswith("sk_"):
            return self.voqalize_agent_secret
        return ""

    @property
    def is_voqalize_embed_configured(self) -> bool:
        return bool(self.voqalize_enable_embed and self.voqalize_publishable_key.startswith("pk_"))

    @property
    def is_voqalize_api_configured(self) -> bool:
        return bool(self.voqalize_server_api_key)

    @property
    def is_voqalize_self_hosted_configured(self) -> bool:
        return bool(self.voqalize_cortex_url and self.voqalize_agent_secret)

    @property
    def is_voqalize_webrtc_connect_ready(self) -> bool:
        return bool(self.voqalize_connect_url and self.voqalize_agent_id and self.voqalize_server_api_key)


settings = Settings()
