"""Authentication routes: signup, login, logout, session check, password reset."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from backend.auth.dependencies import get_current_user
from backend.auth.security import (
    generate_token,
    hash_password,
    hash_token,
    is_valid_email,
    is_valid_phone,
    iso_utc,
    normalize_phone,
    reset_expiry,
    session_expiry,
    utc_now,
    verify_password,
)
from backend.config.settings import settings
from backend.database.connection import atomic_transaction, db_session
from backend.models.schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    ResetPasswordRequest,
    SignupRequest,
)
from backend.services.business_config import get_business_module_config

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _set_session_cookie(response: Response, token: str, remember_me: bool) -> None:
    max_age = (settings.session_remember_days * 86400) if remember_me else (settings.session_default_hours * 3600)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
        max_age=max_age,
        path="/",
    )


def _load_user_payload(user_id: int) -> dict:
    with db_session() as conn:
        user = conn.execute(
            "SELECT id, full_name, email, phone, active_business_id, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        businesses = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM businesses WHERE owner_id = ? ORDER BY id ASC",
                (user_id,),
            ).fetchall()
        ]
        for b in businesses:
            b["module_config"] = get_business_module_config(b["business_type"])
        return {"user": dict(user), "businesses": businesses}


@router.post("/signup", status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, response: Response):
    email = payload.email.strip().lower()
    phone = normalize_phone(payload.phone)

    if not is_valid_email(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if not is_valid_phone(phone):
        raise HTTPException(status_code=400, detail="Please enter a valid phone number (7–15 digits).")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    with db_session() as conn:
        existing = conn.execute(
            "SELECT id, email, phone FROM users WHERE lower(email) = ? OR phone = ?",
            (email, phone),
        ).fetchone()
        if existing:
            field = "email address" if existing["email"].lower() == email else "phone number"
            raise HTTPException(status_code=409, detail=f"An account with this {field} already exists.")

    raw_token = generate_token()
    exp = session_expiry(remember_me=True)

    with atomic_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (full_name, email, phone, password_hash)
            VALUES (?, ?, ?, ?)
            """,
            (payload.full_name.strip(), email, phone, hash_password(payload.password)),
        )
        user_id = cur.lastrowid

        bcur = conn.execute(
            """
            INSERT INTO businesses (owner_id, name, business_type, currency, currency_symbol, preferred_language, setup_completed)
            VALUES (?, ?, ?, 'INR', '₹', 'en-IN', 0)
            """,
            (user_id, payload.business_name.strip(), payload.business_type),
        )
        biz_id = bcur.lastrowid
        conn.execute("UPDATE users SET active_business_id = ? WHERE id = ?", (biz_id, user_id))

        conn.execute(
            "INSERT INTO sessions (user_id, token_hash, remember_me, expires_at) VALUES (?, ?, 1, ?)",
            (user_id, hash_token(raw_token), exp),
        )

    _set_session_cookie(response, raw_token, remember_me=True)
    data = _load_user_payload(user_id)
    data["needs_setup"] = True
    return data


@router.post("/login")
def login(payload: LoginRequest, response: Response):
    ident = payload.identifier.strip()
    ident_phone = normalize_phone(ident)

    with db_session() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE lower(email) = ? OR phone = ?",
            (ident.lower(), ident_phone),
        ).fetchone()

    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email/phone or password.")

    if not user["is_active"]:
        raise HTTPException(status_code=403, detail="This account is inactive.")

    raw_token = generate_token()
    exp = session_expiry(payload.remember_me)
    with db_session() as conn:
        conn.execute(
            "INSERT INTO sessions (user_id, token_hash, remember_me, expires_at) VALUES (?, ?, ?, ?)",
            (user["id"], hash_token(raw_token), 1 if payload.remember_me else 0, exp),
        )

    _set_session_cookie(response, raw_token, remember_me=payload.remember_me)
    return _load_user_payload(user["id"])


@router.post("/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(settings.session_cookie_name)
    auth_header = request.headers.get("Authorization", "")
    if not token and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if token:
        with db_session() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
    response.delete_cookie(settings.session_cookie_name, path="/")
    return {"ok": True}


@router.get("/me")
def me(current_user: dict = Depends(get_current_user)):
    return _load_user_payload(current_user["id"])


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordRequest):
    ident = payload.identifier.strip()
    ident_phone = normalize_phone(ident)

    with db_session() as conn:
        user = conn.execute(
            "SELECT id, email FROM users WHERE lower(email) = ? OR phone = ?",
            (ident.lower(), ident_phone),
        ).fetchone()

        if not user:
            return {
                "ok": True,
                "message": "If an account matches that email or phone, a reset token has been issued.",
            }

        raw_token = generate_token()
        conn.execute(
            "INSERT INTO password_resets (user_id, token_hash, expires_at) VALUES (?, ?, ?)",
            (user["id"], hash_token(raw_token), reset_expiry(30)),
        )

    # In production, send raw_token via email/SMS provider.
    # For local prototype mode, return it explicitly so the flow can be tested without faking email delivery.
    return {
        "ok": True,
        "message": (
            "Reset token generated. In production this is sent by email/SMS; "
            "for this local prototype, use the token below within 30 minutes."
        ),
        "prototype_reset_token": raw_token if settings.app_env != "production" else None,
    }


@router.post("/reset-password")
def reset_password(payload: ResetPasswordRequest):
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    now_str = iso_utc(utc_now())
    thash = hash_token(payload.token.strip())

    with atomic_transaction() as conn:
        row = conn.execute(
            "SELECT * FROM password_resets WHERE token_hash = ? AND used = 0",
            (thash,),
        ).fetchone()
        if not row or row["expires_at"] <= now_str:
            raise HTTPException(status_code=400, detail="Invalid or expired password reset token.")

        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(payload.new_password), now_str, row["user_id"]),
        )
        conn.execute("UPDATE password_resets SET used = 1 WHERE id = ?", (row["id"],))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))

    return {"ok": True, "message": "Password updated successfully. Please sign in with your new password."}
