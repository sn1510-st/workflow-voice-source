"""Business management, multi-business switching, setup wizard, and backup routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from backend.auth.dependencies import get_current_user, require_business_access
from backend.database.connection import atomic_transaction, db_session
from backend.models.schemas import BusinessCreateRequest, SetupWizardRequest
from backend.services.backup import create_database_backup, list_backups
from backend.services.business_config import (
    BUSINESS_MODULES,
    CURRENCY_SYMBOLS,
    get_business_module_config,
    get_currency_symbol,
)
from backend.services.transactions import write_audit_log

router = APIRouter(prefix="/api/businesses", tags=["businesses"])
logger = logging.getLogger("workflow_voice.businesses")


@router.get("/catalog")
def module_catalog():
    return {"modules": BUSINESS_MODULES, "currencies": CURRENCY_SYMBOLS}


@router.get("")
def list_businesses(user: dict = Depends(get_current_user)):
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM businesses WHERE owner_id = ? ORDER BY id ASC",
                (user["id"],),
            ).fetchall()
        ]
    for r in rows:
        r["module_config"] = get_business_module_config(r["business_type"])
    return {"businesses": rows, "active_business_id": user.get("active_business_id")}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_business(payload: BusinessCreateRequest, user: dict = Depends(get_current_user)):
    sym = get_currency_symbol(payload.currency)
    with atomic_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO businesses (owner_id, name, business_type, currency, currency_symbol, preferred_language, address, setup_completed)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                user["id"],
                payload.name.strip(),
                payload.business_type,
                payload.currency.upper(),
                sym,
                payload.preferred_language,
                payload.address.strip(),
            ),
        )
        biz_id = cur.lastrowid
        conn.execute("UPDATE users SET active_business_id = ? WHERE id = ?", (biz_id, user["id"]))
        write_audit_log(
            conn,
            business_id=biz_id,
            user_id=user["id"],
            entity_type="business",
            entity_id=biz_id,
            action="create_business",
            summary=f"Created business '{payload.name.strip()}' ({payload.business_type})",
            source="ui",
        )
        row = dict(conn.execute("SELECT * FROM businesses WHERE id = ?", (biz_id,)).fetchone())
    row["module_config"] = get_business_module_config(row["business_type"])
    return row


@router.post("/{business_id}/activate")
def activate_business(
    business_id: int,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    with db_session() as conn:
        conn.execute("UPDATE users SET active_business_id = ? WHERE id = ?", (business_id, user["id"]))
    biz["module_config"] = get_business_module_config(biz["business_type"])
    return {"ok": True, "active_business": biz}


@router.post("/{business_id}/setup")
def complete_setup_wizard(
    business_id: int,
    payload: SetupWizardRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    sym = get_currency_symbol(payload.currency)
    with atomic_transaction() as conn:
        conn.execute(
            """
            UPDATE businesses
            SET name = ?, business_type = ?, currency = ?, currency_symbol = ?,
                preferred_language = ?, address = ?, setup_completed = 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ? AND owner_id = ?
            """,
            (
                payload.name.strip(),
                payload.business_type,
                payload.currency.upper(),
                sym,
                payload.preferred_language,
                payload.address.strip(),
                business_id,
                user["id"],
            ),
        )

        # Insert starter products if provided
        for p in payload.products:
            conn.execute(
                """
                INSERT INTO products
                    (business_id, name, category, unit, unit_price, cost_price, stock_qty, reorder_level, batch_number, expiry_date, is_service)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    business_id,
                    p.name.strip(),
                    p.category.strip() or "General",
                    p.unit.strip() or "unit",
                    p.unit_price,
                    p.cost_price,
                    p.stock_qty,
                    p.reorder_level,
                    p.batch_number.strip(),
                    p.expiry_date.strip(),
                    1 if p.is_service else 0,
                ),
            )

        # Insert optional starter customers
        for c in payload.customers:
            conn.execute(
                """
                INSERT INTO customers (business_id, name, phone, balance_due, daily_supply_item, daily_supply_qty)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    business_id,
                    c.name.strip(),
                    c.phone.strip(),
                    c.balance_due,
                    c.daily_supply_item.strip(),
                    c.daily_supply_qty,
                ),
            )

        conn.execute("UPDATE users SET active_business_id = ? WHERE id = ?", (business_id, user["id"]))
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user["id"],
            entity_type="business",
            entity_id=business_id,
            action="setup_completed",
            summary=f"Completed setup wizard for {payload.name.strip()} with {len(payload.products)} items and {len(payload.customers)} customers",
            source="ui",
        )
        updated = dict(conn.execute("SELECT * FROM businesses WHERE id = ?", (business_id,)).fetchone())

    updated["module_config"] = get_business_module_config(updated["business_type"])
    return {"ok": True, "business": updated}


@router.get("/{business_id}/backups")
def get_backups(biz: dict = Depends(require_business_access)):
    return {"backups": list_backups()}


@router.post("/{business_id}/backups")
def trigger_backup(biz: dict = Depends(require_business_access)):
    try:
        info = create_database_backup(label=f"biz{biz['id']}")
    except Exception as exc:
        logger.warning("Database backup failed (type=%s)", exc.__class__.__name__)
        raise HTTPException(status_code=500, detail="Backup failed. Please check server logs.")
    return {"ok": True, "backup": info}
