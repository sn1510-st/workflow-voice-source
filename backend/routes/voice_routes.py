"""Voice assistant and Voqalize Managed Agent integration routes."""

from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status

from backend.auth.dependencies import get_current_user, require_business_access
from backend.database.connection import db_session
from backend.models.schemas import VoiceCommandRequest
from backend.voice.llm_agent import gemini_agent
from backend.voice.tickets import VoiceTicketError, issue_voice_ticket
from backend.voice.voqalize_adapter import voqalize_adapter

router = APIRouter(prefix="/api", tags=["voice"])


@router.get("/voice/config")
def voice_config(user: dict = Depends(get_current_user)):
    """Return safe public Voqalize status (never exposes secrets)."""
    return voqalize_adapter.to_status_dict()


@router.post("/businesses/{business_id}/voice/ticket")
def create_voice_ticket(
    biz: dict = Depends(require_business_access),
    user: dict = Depends(get_current_user),
):
    """Issue a short-lived, single-use handoff ticket for the Self-hosted Cortex Agent."""
    try:
        return issue_voice_ticket(user_id=user["id"], business_id=biz["id"])
    except VoiceTicketError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


@router.post("/businesses/{business_id}/voice/connect")
async def connect_voice_session(
    biz: dict = Depends(require_business_access),
    user: dict = Depends(get_current_user),
):
    """Mint a single-use ticket and proxy Voqalize sessions.connect for browser WebRTC.

    Returns the exact Voqalize WebRTC connection parameters needed by `client.connect(params)`.
    Never exposes server-side API keys or the raw single-use ticket.
    """
    try:
        ticket_info = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])
    except VoiceTicketError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))

    result = await voqalize_adapter.create_webrtc_session(
        ticket=ticket_info["ticket"],
        preferred_lang=biz.get("preferred_language", "en-IN"),
    )
    if not result.get("ok"):
        status_code = int(result.get("status_code") or 502)
        resp_headers = None
        if status_code == 429 and result.get("retry_after"):
            resp_headers = {"Retry-After": str(result["retry_after"])}
        raise HTTPException(
            status_code=status_code,
            detail=result.get("message", "Could not create Voqalize voice session."),
            headers=resp_headers,
        )
    return result["params"]


@router.get("/voice/catalog")
async def voice_catalog(user: dict = Depends(get_current_user)):
    """Return live/verified Hindi & Indian-English voices from Voqalize public catalog."""
    return await voqalize_adapter.get_hindi_english_voices()


@router.get("/businesses/{business_id}/voice/history")
def voice_history(
    session_id: Optional[int] = None,
    biz: dict = Depends(require_business_access),
    user: dict = Depends(get_current_user),
):
    with db_session() as conn:
        if session_id:
            sess = conn.execute(
                "SELECT id FROM voice_sessions WHERE id = ? AND business_id = ? AND user_id = ?",
                (session_id, biz["id"], user["id"]),
            ).fetchone()
        else:
            sess = conn.execute(
                "SELECT id FROM voice_sessions WHERE business_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1",
                (biz["id"], user["id"]),
            ).fetchone()

        if not sess:
            return {"session_id": None, "messages": []}

        rows = conn.execute(
            "SELECT id, role, text, intent, status, payload_json, created_at FROM voice_messages WHERE session_id = ? ORDER BY id DESC LIMIT 40",
            (sess["id"],),
        ).fetchall()
        msgs = []
        for r in reversed(rows):
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            msgs.append(d)
        return {"session_id": sess["id"], "messages": msgs}


@router.post("/businesses/{business_id}/voice/command")
async def voice_command(
    payload: VoiceCommandRequest,
    biz: dict = Depends(require_business_access),
    user: dict = Depends(get_current_user),
):
    return await gemini_agent.process_turn(
        business=biz,
        user_id=user["id"],
        text=payload.text,
        session_id=payload.session_id,
        idempotency_key=payload.idempotency_key,
        confirmed=payload.confirmed,
        confirmation_action=payload.confirmation_action,
        source=payload.source,
        preferred_lang=payload.preferred_lang or "auto",
    )


@router.get("/voice/voqalize/sessions/{session_id}/recordings")
async def voqalize_recordings(session_id: str, user: dict = Depends(get_current_user)):
    """Server-side proxy for Voqalize Public API GET /v1/sessions/{session_id}/recordings."""
    return await voqalize_adapter.get_session_recordings(session_id)
