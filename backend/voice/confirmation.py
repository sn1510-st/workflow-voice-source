"""Shared confirmation, cancellation, binding, and expiry helpers (Cortex + HTTP pathways).

Security invariants:
- Confirmations are accepted ONLY when a valid pending confirmation exists in SQLite.
- Each pending confirmation is stamped with user_id, business_id, action, target ID, and expires_at.
- Never executes destructive actions on ambiguous, unrelated, expired, or cross-business utterances.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Literal, Optional, Tuple

from backend.voice.language import normalize_devanagari

CONFIRMATION_TTL_SECONDS = 300  # 5 minutes

ALLOWED_CONFIRM_ACTIONS = {
    "delete_product",
    "update_product",
    "delete_customer",
    "correct_transaction",
    "logout",
}

CONFIRM_WORDS_RE = re.compile(
    r"^\s*(?:"
    r"yes|yes[,\s]+please|yes[,\s]+confirm|yes[,\s]+go\s+ahead|yes[,\s]+do\s+it|yes[,\s]+archive\s+it|yes[,\s]+delete\s+it|"
    r"confirm|confirmed|proceed|go\s+ahead|ok[,\s]+confirm|ok[,\s]+proceed|okay[,\s]+confirm|sure[,\s]+confirm|sure[,\s]+go\s+ahead|"
    r"haan|haan\s+ji|ha\s+ji|ha\s+confirm|haan\s+confirm|haan\s+kar\s+do|haan\s+ji\s+kar\s+do|ha\s+kar\s+do|"
    r"theek\s+hai\s+kar\s+do|thik\s+hai\s+kar\s+do|archive\s+kar\s+do|delete\s+kar\s+do|"
    r"हाँ|हां|हाँ\s+जी|हां\s+जी|हाँ\s+कर\s+दो|हां\s+कर\s+दो|हाँ\s+जी\s+कर\s+दो|हां\s+जी\s+कर\s+दो|"
    r"पुष्टि|पुष्टि\s+करो|ठीक\s+है\s+पुष्टि|ठीक\s+है\s+कर\s+दो"
    r")\s*[.!?।]*\s*$",
    re.I,
)

DENY_WORDS_RE = re.compile(
    r"^\s*(?:"
    r"no|nope|leave\s+it|no[,\s]+thanks|no[,\s]+thank\s+you|no[,\s]+cancel|no[,\s]+cancel\s+it|"
    r"cancel|cancel\s+it|don't|dont|don't\s+do\s+it|dont\s+do\s+it|never\s+mind|nevermind|stop|"
    r"nahi|nahin|nahi\s+ji|nahi[,\s]+cancel|nahi[,\s]+cancel\s+karo|cancel\s+karo|mat\s+karo|radd\s+karo|"
    r"rehne\s+do|rahne\s+do|chhod\s+do|"
    r"नहीं|नही|रद्द|रद्द\s+करो|मत\s+करो|नहीं\s+रद्द|रहने\s+दो|छोड़\s+दो"
    r")\s*[.!?।]*\s*$",
    re.I,
)

CLARIFICATION_HINT_RE = re.compile(
    r"(?:\?|\b(?:why|which|what|how\s+much|how\s+many|stock|balance|details|repeat|again|explain|amount|price|quantity)\b|"
    r"कितना|कितने|कितनी|कौन|क्या|क्यों|स्टॉक|बकाया|दोबारा|विवरण|"
    r"\b(?:kitna|kitne|kitni|kaun|kya|kyu|kyun|baki|bakaya|dobara)\b)",
    re.I,
)


def match_confirmation_intent(text: str) -> Literal["confirm", "deny", "clarify", "other"]:
    """Classify a user utterance while a pending confirmation is active."""
    raw = (text or "").strip()
    if not raw:
        return "other"
    norm = normalize_devanagari(raw)
    if DENY_WORDS_RE.match(raw) or DENY_WORDS_RE.match(norm):
        return "deny"
    if CONFIRM_WORDS_RE.match(raw) or CONFIRM_WORDS_RE.match(norm):
        return "confirm"
    # Keep short clarification questions tied to the active confirmation alive.
    if len(raw) <= 120 and (CLARIFICATION_HINT_RE.search(raw) or CLARIFICATION_HINT_RE.search(norm)):
        return "clarify"
    return "other"


def stamp_pending_confirmation(
    action: Dict[str, Any],
    *,
    user_id: int,
    business_id: int,
    ttl_seconds: int = CONFIRMATION_TTL_SECONDS,
) -> Dict[str, Any]:
    """Bind a pending confirmation strictly to user, business, creation time, and expiry."""
    now_ts = int(time.time())
    stamped = dict(action)
    stamped["user_id"] = int(user_id)
    stamped["business_id"] = int(business_id)
    stamped["created_at"] = now_ts
    stamped["expires_at"] = now_ts + max(30, int(ttl_seconds))
    return stamped


def validate_pending_confirmation(
    pc: Any,
    *,
    user_id: int,
    business_id: int,
    now_ts: Optional[float] = None,
) -> Tuple[bool, str]:
    """Validate action type, target ID, ownership binding, and expiry."""
    if not isinstance(pc, dict):
        return False, "invalid_confirmation"

    action = pc.get("action")
    if action not in ALLOWED_CONFIRM_ACTIONS:
        return False, "unsupported_action"

    # Reject mismatched user_id or business_id bindings whenever present.
    if "user_id" in pc and int(pc["user_id"]) != int(user_id):
        return False, "user_mismatch"
    if "business_id" in pc and int(pc["business_id"]) != int(business_id):
        return False, "business_mismatch"

    # Validate expiry whenever stamped.
    exp = pc.get("expires_at")
    if exp is not None:
        check_now = time.time() if now_ts is None else float(now_ts)
        try:
            if check_now > float(exp):
                return False, "expired"
        except (TypeError, ValueError):
            return False, "invalid_expiry"

    # Validate required target ID by action type.
    if action == "delete_product" and not isinstance(pc.get("product_id"), int):
        return False, "missing_target_id"
    if action == "update_product" and not (
        isinstance(pc.get("product_id"), int) and isinstance(pc.get("changes"), dict)
    ):
        return False, "missing_target_id"
    if action == "delete_customer" and not isinstance(pc.get("customer_id"), int):
        return False, "missing_target_id"
    if action == "correct_transaction" and not (
        isinstance(pc.get("tx_id"), int) and isinstance(pc.get("changes"), dict)
    ):
        return False, "missing_target_id"

    return True, "ok"
