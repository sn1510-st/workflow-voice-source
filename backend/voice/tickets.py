"""Short-lived, single-use voice connection tickets for Self-hosted Agent handoff.

Only the SHA-256 hash of each ticket is stored in SQLite (`voice_connect_tickets`).
The raw ticket is returned once to the authenticated browser session and consumed
atomically inside the Self-hosted Cortex Brain on `on_session_start`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, Tuple

from backend.auth.security import generate_token, hash_token, iso_utc, utc_now
from backend.config.settings import settings
from backend.database.connection import atomic_transaction


class VoiceTicketError(Exception):
    """Raised when a voice handoff ticket is missing, invalid, expired, or reused."""


def issue_voice_ticket(
    user_id: int,
    business_id: int,
    ttl_seconds: int | None = None,
) -> Dict[str, Any]:
    """Create and persist a hashed, single-use ticket bound to (user_id, business_id)."""
    ttl = max(30, min(int(ttl_seconds or settings.voice_ticket_ttl_seconds), 600))
    raw_ticket = generate_token()
    token_hash = hash_token(raw_ticket)
    expires_at = iso_utc(utc_now() + timedelta(seconds=ttl))

    with atomic_transaction() as conn:
        # Clean up stale expired tickets opportunistically
        now_str = iso_utc(utc_now())
        conn.execute(
            "DELETE FROM voice_connect_tickets WHERE expires_at <= ? OR (used = 1 AND used_at <= ?)",
            (now_str, iso_utc(utc_now() - timedelta(hours=1))),
        )
        # Re-verify ownership right at ticket issuance time
        biz = conn.execute(
            "SELECT id FROM businesses WHERE id = ? AND owner_id = ?",
            (business_id, user_id),
        ).fetchone()
        if not biz:
            raise VoiceTicketError("Business not found or not owned by user.")

        conn.execute(
            """
            INSERT INTO voice_connect_tickets (token_hash, user_id, business_id, expires_at, used)
            VALUES (?, ?, ?, ?, 0)
            """,
            (token_hash, user_id, business_id, expires_at),
        )

    return {
        "ticket": raw_ticket,
        "expires_at": expires_at,
        "expires_in_seconds": ttl,
        "business_id": business_id,
    }


def consume_voice_ticket(raw_ticket: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Atomically validate, mark used, and return (user_dict, business_dict).

    Rejects missing, unknown, already-used, expired, inactive-user, or mismatched-owner tickets.
    """
    cleaned = (raw_ticket or "").strip()
    if not cleaned:
        raise VoiceTicketError("Missing voice connection ticket.")

    token_hash = hash_token(cleaned)
    now_str = iso_utc(utc_now())

    with atomic_transaction() as conn:
        ticket_row = conn.execute(
            "SELECT * FROM voice_connect_tickets WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()

        if not ticket_row:
            raise VoiceTicketError("Invalid voice connection ticket.")
        if ticket_row["used"]:
            raise VoiceTicketError("Voice connection ticket has already been used.")
        if ticket_row["expires_at"] <= now_str:
            raise VoiceTicketError("Voice connection ticket has expired.")

        # Mark used atomically so concurrent replay attempts fail
        updated = conn.execute(
            """
            UPDATE voice_connect_tickets
            SET used = 1, used_at = ?
            WHERE id = ? AND used = 0
            """,
            (now_str, ticket_row["id"]),
        ).rowcount
        if updated != 1:
            raise VoiceTicketError("Voice connection ticket has already been used.")

        # Re-verify active user and strict business ownership
        user_row = conn.execute(
            "SELECT id, full_name, email, phone, active_business_id, is_active FROM users WHERE id = ?",
            (ticket_row["user_id"],),
        ).fetchone()
        if not user_row or not user_row["is_active"]:
            raise VoiceTicketError("User account is missing or inactive.")

        biz_row = conn.execute(
            "SELECT * FROM businesses WHERE id = ? AND owner_id = ?",
            (ticket_row["business_id"], user_row["id"]),
        ).fetchone()
        if not biz_row:
            raise VoiceTicketError("Business ownership verification failed.")

        return dict(user_row), dict(biz_row)


def verify_business_ownership(user_id: int, business_id: int) -> Dict[str, Any]:
    """Non-HTTP ownership verification helper for the Cortex Brain before executing commands."""
    with atomic_transaction() as conn:
        biz = conn.execute(
            "SELECT * FROM businesses WHERE id = ? AND owner_id = ?",
            (business_id, user_id),
        ).fetchone()
        if not biz:
            raise VoiceTicketError("Business ownership verification failed.")
        return dict(biz)
