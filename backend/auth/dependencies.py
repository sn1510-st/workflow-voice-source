"""FastAPI authentication and business-isolation dependencies."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import Depends, HTTPException, Request, status

from backend.auth.security import hash_token, iso_utc, utc_now
from backend.config.settings import settings
from backend.database.connection import db_session


def _extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(settings.session_cookie_name)
    return cookie_token.strip() if cookie_token else None


def get_current_user(request: Request) -> Dict[str, Any]:
    """Resolve authenticated user from cookie or Bearer token."""
    token = _extract_token(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
        )

    token_hash = hash_token(token)
    now_str = iso_utc(utc_now())

    with db_session() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.full_name, u.email, u.phone, u.active_business_id,
                   u.is_active, s.id AS session_id, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()

        if not row or not row["is_active"]:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session invalid or user inactive.",
            )

        if row["expires_at"] <= now_str:
            conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Your session has expired. Please sign in again.",
            )

        return dict(row)


def require_business_access(
    business_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Enforce strict user-level ownership isolation for a business."""
    with db_session() as conn:
        biz = conn.execute(
            "SELECT * FROM businesses WHERE id = ? AND owner_id = ?",
            (business_id, user["id"]),
        ).fetchone()
        if not biz:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found or access denied.",
            )
        return dict(biz)


def get_user_business(user_id: int, business_id: int) -> Dict[str, Any]:
    """Internal helper verifying business ownership inside routes/services."""
    with db_session() as conn:
        biz = conn.execute(
            "SELECT * FROM businesses WHERE id = ? AND owner_id = ?",
            (business_id, user_id),
        ).fetchone()
        if not biz:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found or access denied.",
            )
        return dict(biz)
