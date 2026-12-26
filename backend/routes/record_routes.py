"""Business records CRUD routes: products, customers, transactions, dairy, bookings, reorder."""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from backend.auth.dependencies import get_current_user, require_business_access
from backend.database.connection import atomic_transaction, db_session
from backend.models.schemas import (
    CustomerRequest,
    CustomerUpdateRequest,
    DairySupplyRequest,
    DeleteConfirmRequest,
    ProductRequest,
    ProductUpdateRequest,
    ReorderStatusRequest,
    ServiceBookingRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    TransactionRequest,
)
from backend.services.business_config import has_business_feature
from backend.services.tasks import (
    complete_task as complete_task_service,
    create_task as create_task_service,
    list_tasks as list_tasks_service,
    reopen_task as reopen_task_service,
    update_task as update_task_service,
)
from backend.services.transactions import (
    TransactionError,
    generate_reorder_list,
    record_transaction,
    undo_last_transaction,
    write_audit_log,
)
from backend.services.validation import normalize_phone, redact_phone

router = APIRouter(prefix="/api/businesses/{business_id}", tags=["records"])


def _require_feature(biz: dict, feature: str, action_label: str) -> None:
    biz_type = str(biz.get("business_type") or "other")
    if not has_business_feature(biz_type, feature):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Feature '{feature}' is disabled for {biz_type} businesses; {action_label} is not allowed.",
        )


# ---------------- PRODUCTS / INVENTORY ----------------

@router.get("/products")
def list_products(biz: dict = Depends(require_business_access)):
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM products WHERE business_id = ? AND is_active = 1 ORDER BY name ASC",
                (biz["id"],),
            ).fetchall()
        ]
    return {"items": rows}


@router.post("/products", status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "inventory", "creating products")
    with atomic_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO products
                (business_id, name, sku, category, unit, unit_price, cost_price, stock_qty, reorder_level, batch_number, expiry_date, is_service)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"],
                payload.name.strip(),
                payload.sku.strip(),
                payload.category.strip() or "General",
                payload.unit.strip() or "unit",
                payload.unit_price,
                payload.cost_price,
                payload.stock_qty,
                payload.reorder_level,
                payload.batch_number.strip(),
                payload.expiry_date.strip(),
                1 if payload.is_service else 0,
            ),
        )
        pid = cur.lastrowid
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="product", entity_id=pid, action="create_product",
            summary=f"Added product {payload.name.strip()} ({payload.stock_qty:g} {payload.unit})", source="ui",
        )
        row = dict(conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone())
    return row


@router.patch("/products/{product_id}")
def update_product(
    product_id: int,
    payload: ProductUpdateRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "inventory", "updating products")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied to update.")

    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
            (product_id, biz["id"]),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Product not found.")

        set_clauses = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [product_id, biz["id"]]
        conn.execute(
            f"UPDATE products SET {set_clauses}, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?",
            values,
        )
        after = dict(conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone())
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="product", entity_id=product_id, action="update_product",
            summary=f"Updated {existing['name']}", before=dict(existing), after=after, source="ui",
        )
    return after


@router.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    confirm: bool = Query(default=False),
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "inventory", "archiving products")
    if not confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation required (?confirm=true) to delete a product.")
    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
            (product_id, biz["id"]),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Product not found.")
        conn.execute("UPDATE products SET is_active = 0, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?", (product_id, biz["id"]))
        conn.execute("UPDATE reorder_items SET status = 'dismissed', updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE business_id = ? AND product_id = ? AND status = 'open'", (biz["id"], product_id))
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="product", entity_id=product_id, action="delete_product",
            summary=f"Archived product {existing['name']}", before=dict(existing), source="ui",
        )
    return {"ok": True}


# ---------------- CUSTOMERS ----------------

@router.get("/customers")
def list_customers(biz: dict = Depends(require_business_access)):
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM customers WHERE business_id = ? AND is_active = 1 ORDER BY balance_due DESC, name ASC",
                (biz["id"],),
            ).fetchall()
        ]
    return {"items": rows}


@router.post("/customers", status_code=status.HTTP_201_CREATED)
def create_customer(
    payload: CustomerRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        clean_phone = normalize_phone(payload.phone, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    with atomic_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO customers
                (business_id, name, phone, email, address, balance_due, daily_supply_item, daily_supply_qty, monthly_billing_rate, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"],
                payload.name.strip(),
                clean_phone,
                payload.email.strip(),
                payload.address.strip(),
                payload.balance_due,
                payload.daily_supply_item.strip(),
                payload.daily_supply_qty,
                payload.monthly_billing_rate,
                payload.notes.strip(),
            ),
        )
        cid = cur.lastrowid
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="customer", entity_id=cid, action="create_customer",
            summary=f"Added customer {payload.name.strip()}" + (" (phone saved)" if clean_phone else ""),
            after={"name": payload.name.strip(), "phone_saved": bool(clean_phone)},
            source="ui",
        )
        row = dict(conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone())
    return row


@router.patch("/customers/{customer_id}")
def update_customer_route(
    customer_id: int,
    payload: CustomerUpdateRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied to update.")
    if "phone" in updates:
        try:
            updates["phone"] = normalize_phone(updates["phone"], allow_empty=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    for k in ("name", "email", "address", "daily_supply_item", "notes"):
        if k in updates and isinstance(updates[k], str):
            updates[k] = updates[k].strip()

    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM customers WHERE id = ? AND business_id = ? AND is_active = 1",
            (customer_id, biz["id"]),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Customer not found.")

        set_clauses = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [customer_id, biz["id"]]
        conn.execute(
            f"UPDATE customers SET {set_clauses}, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?",
            values,
        )
        after = dict(conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone())
        redacted_before = {k: (redact_phone(existing[k]) if k == "phone" else existing[k]) for k in updates.keys()}
        redacted_after = {k: (redact_phone(after[k]) if k == "phone" else after[k]) for k in updates.keys()}
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="customer", entity_id=customer_id, action="update_customer",
            summary=f"Updated customer {after['name']}",
            before=redacted_before, after=redacted_after, source="ui",
        )
    return after


@router.post("/customers/{customer_id}/delete")
def delete_customer(
    customer_id: int,
    payload: DeleteConfirmRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="Explicit authorization is required to remove a customer.")
    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM customers WHERE id = ? AND business_id = ? AND is_active = 1",
            (customer_id, biz["id"]),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Customer not found.")
        conn.execute("UPDATE customers SET is_active = 0 WHERE id = ? AND business_id = ?", (customer_id, biz["id"]))
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="customer", entity_id=customer_id, action="delete_customer",
            summary=f"Removed customer {existing['name']}", before=dict(existing), source="ui",
        )
    return {"ok": True}


# ---------------- TRANSACTIONS & UNDO ----------------

@router.get("/transactions")
def list_transactions(
    tx_type: Optional[str] = None,
    limit: int = 80,
    biz: dict = Depends(require_business_access),
):
    safe_limit = max(1, min(limit, 300))
    with db_session() as conn:
        if tx_type:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE business_id = ? AND tx_type = ? ORDER BY id DESC LIMIT ?",
                (biz["id"], tx_type, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE business_id = ? ORDER BY id DESC LIMIT ?",
                (biz["id"], safe_limit),
            ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/transactions", status_code=status.HTTP_201_CREATED)
def create_transaction(
    payload: TransactionRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        tx = record_transaction(
            business_id=biz["id"],
            user_id=user["id"],
            source="ui",
            **payload.model_dump(),
        )
        return tx
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/transactions/undo")
def undo_tx(
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        reverted = undo_last_transaction(business_id=biz["id"], user_id=user["id"], source="ui")
        return {"ok": True, "reverted": reverted}
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


# ---------------- DAIRY SUPPLY ----------------

@router.get("/dairy/supplies")
def list_dairy_supplies(month: Optional[str] = None, biz: dict = Depends(require_business_access)):
    target_month = month or date.today().strftime("%Y-%m")
    with db_session() as conn:
        logs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT ds.*, c.name AS customer_name
                FROM dairy_supplies ds
                JOIN customers c ON c.id = ds.customer_id
                WHERE ds.business_id = ? AND ds.billing_month = ? AND ds.status != 'skipped'
                ORDER BY ds.supply_date DESC, ds.id DESC
                """,
                (biz["id"], target_month),
            ).fetchall()
        ]
        summary = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.id AS customer_id, c.name AS customer_name, c.balance_due,
                       c.daily_supply_item, c.daily_supply_qty,
                       COALESCE(SUM(ds.quantity), 0) AS total_qty,
                       COALESCE(SUM(ds.total_amount), 0) AS monthly_bill,
                       COUNT(ds.id) AS deliveries
                FROM customers c
                LEFT JOIN dairy_supplies ds
                    ON ds.customer_id = c.id AND ds.billing_month = ? AND ds.status != 'skipped'
                WHERE c.business_id = ? AND c.is_active = 1
                GROUP BY c.id
                ORDER BY monthly_bill DESC, c.name ASC
                """,
                (target_month, biz["id"]),
            ).fetchall()
        ]
    return {"month": target_month, "supplies": logs, "monthly_accounts": summary}


@router.post("/dairy/supplies", status_code=status.HTTP_201_CREATED)
def log_dairy_supply(
    payload: DairySupplyRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "dairy_supply", "recording dairy supplies")
    try:
        tx = record_transaction(
            business_id=biz["id"],
            user_id=user["id"],
            tx_type="dairy_supply",
            customer_id=payload.customer_id,
            product_id=payload.product_id,
            product_name=payload.product_name,
            quantity=payload.quantity,
            tx_date=payload.supply_date,
            payment_method="monthly_bill",
            idempotency_key=payload.idempotency_key,
            source="ui",
        )
        return tx
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


# ---------------- SERVICE BOOKINGS ----------------

@router.get("/bookings")
def list_bookings(biz: dict = Depends(require_business_access)):
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM service_bookings WHERE business_id = ? ORDER BY scheduled_date DESC, id DESC",
                (biz["id"],),
            ).fetchall()
        ]
    return {"items": rows}


@router.post("/bookings", status_code=status.HTTP_201_CREATED)
def create_booking(
    payload: ServiceBookingRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "service_bookings", "creating service bookings")
    try:
        date.fromisoformat(payload.scheduled_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="scheduled_date must be in YYYY-MM-DD format.")
    with atomic_transaction() as conn:
        if payload.customer_id is not None:
            cust = conn.execute(
                "SELECT id FROM customers WHERE id = ? AND business_id = ? AND is_active = 1",
                (payload.customer_id, biz["id"]),
            ).fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found in this business.")
        cur = conn.execute(
            """
            INSERT INTO service_bookings (business_id, customer_id, client_name, service_name, scheduled_date, scheduled_time, amount, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz["id"], payload.customer_id, payload.client_name.strip(),
                payload.service_name.strip(), payload.scheduled_date, payload.scheduled_time,
                payload.amount, payload.notes.strip(),
            ),
        )
        bid = cur.lastrowid
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="booking", entity_id=bid, action="create_booking",
            summary=f"Booked {payload.service_name} for {payload.client_name} on {payload.scheduled_date}", source="ui",
        )
        row = dict(conn.execute("SELECT * FROM service_bookings WHERE id = ?", (bid,)).fetchone())
    return row


# ---------------- REORDER LIST ----------------

@router.get("/reorder")
def list_reorder(biz: dict = Depends(require_business_access)):
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM reorder_items WHERE business_id = ? ORDER BY CASE status WHEN 'open' THEN 1 WHEN 'ordered' THEN 2 ELSE 3 END, estimated_cost DESC",
                (biz["id"],),
            ).fetchall()
        ]
    return {"items": rows}


@router.post("/reorder/generate")
def refresh_reorder(
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "inventory", "generating reorder lists")
    _require_feature(biz, "reordering", "generating reorder lists")
    try:
        items = generate_reorder_list(biz["id"], user["id"], source="ui")
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return {"items": items}


@router.patch("/reorder/{item_id}")
def update_reorder_status(
    item_id: int,
    payload: ReorderStatusRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    _require_feature(biz, "inventory", "updating reorder items")
    _require_feature(biz, "reordering", "updating reorder items")
    with atomic_transaction() as conn:
        row = conn.execute(
            "SELECT * FROM reorder_items WHERE id = ? AND business_id = ?",
            (item_id, biz["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Reorder item not found.")
        conn.execute(
            "UPDATE reorder_items SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
            (payload.status, item_id),
        )
        write_audit_log(
            conn, business_id=biz["id"], user_id=user["id"],
            entity_type="reorder_item", entity_id=item_id, action="update_reorder_status",
            summary=f"Marked reorder for {row['product_name']} as {payload.status}", source="ui",
        )
        updated = dict(conn.execute("SELECT * FROM reorder_items WHERE id = ?", (item_id,)).fetchone())
    return updated


# ---------------- TASKS ----------------

@router.get("/tasks")
def list_tasks(
    task_status: Optional[str] = Query(default=None, alias="status"),
    biz: dict = Depends(require_business_access),
):
    try:
        items = list_tasks_service(biz["id"], status=task_status)
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return {"items": items}


@router.post("/tasks", status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreateRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        return create_task_service(
            business_id=biz["id"],
            user_id=user["id"],
            title=payload.title,
            description=payload.description,
            source="ui",
        )
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.patch("/tasks/{task_id}")
def update_task(
    task_id: int,
    payload: TaskUpdateRequest,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    updates = payload.model_dump(exclude_unset=True)
    try:
        return update_task_service(
            business_id=biz["id"],
            user_id=user["id"],
            task_id=task_id,
            updates=updates,
            source="ui",
        )
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/tasks/{task_id}/complete")
def complete_task(
    task_id: int,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        return complete_task_service(
            business_id=biz["id"],
            user_id=user["id"],
            task_id=task_id,
            source="ui",
        )
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/tasks/{task_id}/reopen")
def reopen_task(
    task_id: int,
    user: dict = Depends(get_current_user),
    biz: dict = Depends(require_business_access),
):
    try:
        return reopen_task_service(
            business_id=biz["id"],
            user_id=user["id"],
            task_id=task_id,
            source="ui",
        )
    except TransactionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
