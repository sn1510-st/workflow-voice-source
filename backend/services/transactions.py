"""Atomic business transaction engine with idempotency, audit trail, and undo."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from backend.database.connection import atomic_transaction, db_session
from backend.services.business_config import has_business_feature


class TransactionError(Exception):
    """Domain validation error returned safely to callers."""

    def __init__(self, message: str, status_code: int = 400, extra: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.extra = extra or {}


def _today_str() -> str:
    return date.today().isoformat()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_audit_log(
    conn: sqlite3.Connection,
    *,
    business_id: int,
    user_id: Optional[int],
    entity_type: str,
    entity_id: Optional[int],
    action: str,
    summary: str,
    before: Optional[Dict[str, Any]] = None,
    after: Optional[Dict[str, Any]] = None,
    source: str = "ui",
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs
            (business_id, user_id, entity_type, entity_id, action, summary, before_json, after_json, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            business_id,
            user_id,
            entity_type,
            entity_id,
            action,
            summary,
            json.dumps(before) if before is not None else None,
            json.dumps(after) if after is not None else None,
            source,
        ),
    )


def _find_product(
    conn: sqlite3.Connection,
    business_id: int,
    product_id: Optional[int] = None,
    product_name: Optional[str] = None,
) -> Optional[sqlite3.Row]:
    if product_id:
        return conn.execute(
            "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
            (product_id, business_id),
        ).fetchone()
    if product_name and product_name.strip():
        needle = product_name.strip().lower()
        exact = conn.execute(
            "SELECT * FROM products WHERE business_id = ? AND is_active = 1 AND lower(name) = ?",
            (business_id, needle),
        ).fetchone()
        if exact:
            return exact
        return conn.execute(
            "SELECT * FROM products WHERE business_id = ? AND is_active = 1 AND lower(name) LIKE ? ORDER BY length(name) ASC LIMIT 1",
            (business_id, f"%{needle}%"),
        ).fetchone()
    return None


def _find_customer(
    conn: sqlite3.Connection,
    business_id: int,
    customer_id: Optional[int] = None,
    customer_name: Optional[str] = None,
) -> Optional[sqlite3.Row]:
    if customer_id:
        return conn.execute(
            "SELECT * FROM customers WHERE id = ? AND business_id = ? AND is_active = 1",
            (customer_id, business_id),
        ).fetchone()
    if customer_name and customer_name.strip():
        needle = customer_name.strip().lower()
        exact = conn.execute(
            "SELECT * FROM customers WHERE business_id = ? AND is_active = 1 AND lower(name) = ?",
            (business_id, needle),
        ).fetchone()
        if exact:
            return exact
        return conn.execute(
            "SELECT * FROM customers WHERE business_id = ? AND is_active = 1 AND lower(name) LIKE ? ORDER BY length(name) ASC LIMIT 1",
            (business_id, f"%{needle}%"),
        ).fetchone()
    return None


def _get_business_type(conn: sqlite3.Connection, business_id: int) -> str:
    row = conn.execute("SELECT business_type FROM businesses WHERE id = ?", (business_id,)).fetchone()
    if not row:
        raise TransactionError("Business not found.", status_code=404)
    return str(row["business_type"])


def _require_business_feature(conn: sqlite3.Connection, business_id: int, feature: str, action_label: str) -> str:
    biz_type = _get_business_type(conn, business_id)
    if not has_business_feature(biz_type, feature):
        raise TransactionError(
            f"Feature '{feature}' is disabled for {biz_type} businesses; {action_label} is not allowed.",
            status_code=403,
            extra={"error": "feature_disabled", "feature": feature, "business_type": biz_type},
        )
    return biz_type


def _sync_reorder_for_product(conn: sqlite3.Connection, business_id: int, product_row: sqlite3.Row, new_qty: float) -> None:
    """Keep reorder list automatically synchronized when stock drops below reorder level."""
    if product_row["is_service"]:
        return
    biz_row = conn.execute("SELECT business_type FROM businesses WHERE id = ?", (business_id,)).fetchone()
    if not biz_row or not (
        has_business_feature(str(biz_row["business_type"]), "inventory")
        and has_business_feature(str(biz_row["business_type"]), "reordering")
    ):
        return
    reorder_level = float(product_row["reorder_level"] or 0)
    existing = conn.execute(
        "SELECT id FROM reorder_items WHERE business_id = ? AND product_id = ? AND status = 'open'",
        (business_id, product_row["id"]),
    ).fetchone()
    if new_qty <= reorder_level:
        suggested = max(10.0, round(reorder_level * 2 - new_qty, 2))
        est_cost = round(suggested * float(product_row["cost_price"] or product_row["unit_price"] or 0), 2)
        if existing:
            conn.execute(
                """
                UPDATE reorder_items
                SET current_qty = ?, suggested_qty = ?, estimated_cost = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_qty, suggested, est_cost, _now_iso(), existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO reorder_items
                    (business_id, product_id, product_name, current_qty, suggested_qty, unit, estimated_cost, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (business_id, product_row["id"], product_row["name"], new_qty, suggested, product_row["unit"], est_cost),
            )
    elif existing:
        conn.execute(
            "UPDATE reorder_items SET current_qty = ?, status = 'received', updated_at = ? WHERE id = ?",
            (new_qty, _now_iso(), existing["id"]),
        )


def record_transaction(
    *,
    business_id: int,
    user_id: Optional[int],
    tx_type: str,
    amount: Optional[float] = None,
    paid_amount: Optional[float] = None,
    customer_id: Optional[int] = None,
    customer_name: Optional[str] = None,
    product_id: Optional[int] = None,
    product_name: Optional[str] = None,
    quantity: float = 0,
    unit: str = "",
    unit_price: Optional[float] = None,
    payment_method: str = "cash",
    category: str = "",
    description: str = "",
    tx_date: Optional[str] = None,
    source: str = "ui",
    idempotency_key: Optional[str] = None,
    existing_conn: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """Atomically record a transaction and update inventory, credit balances, reorder list, and audit log."""

    def _run(conn: sqlite3.Connection) -> Dict[str, Any]:
        # 0. Server-side business feature validation
        if tx_type == "inventory_adjust":
            _require_business_feature(conn, business_id, "inventory", "adjusting inventory")
        elif tx_type == "purchase":
            _require_business_feature(conn, business_id, "inventory", "recording inventory purchases")
        elif tx_type == "dairy_supply":
            _require_business_feature(conn, business_id, "dairy_supply", "recording dairy supplies")
        elif tx_type == "service_invoice":
            _require_business_feature(conn, business_id, "service_bookings", "recording service invoices")

        # 1. Duplicate/retry prevention
        if idempotency_key:
            dup = conn.execute(
                "SELECT * FROM transactions WHERE business_id = ? AND idempotency_key = ?",
                (business_id, idempotency_key),
            ).fetchone()
            if dup:
                result = dict(dup)
                result["deduplicated"] = True
                return result

        # 2. Resolve optional product & customer within business scope
        product = _find_product(conn, business_id, product_id, product_name)
        if product_id is not None and not product:
            raise TransactionError("Product not found in this business.", status_code=404)
        customer = _find_customer(conn, business_id, customer_id, customer_name)
        if customer_id is not None and not customer:
            raise TransactionError("Customer not found in this business.", status_code=404)

        eff_date = tx_date or _today_str()
        eff_description = description
        eff_category = category
        qty = float(quantity or 0)
        eff_unit = unit or (product["unit"] if product else "")
        eff_product_name = product["name"] if product else (product_name or "").strip()
        eff_customer_name = customer["name"] if customer else (customer_name or "").strip()
        eff_unit_price = float(unit_price) if unit_price is not None else (
            float(product["unit_price"]) if product and tx_type in {"sale", "dairy_supply", "service_invoice"}
            else float(product["cost_price"] or product["unit_price"]) if product and tx_type == "purchase"
            else 0.0
        )

        # 3. Compute authoritative totals server-side
        if amount is not None and amount > 0:
            total = round(float(amount), 2)
        elif qty > 0 and eff_unit_price > 0:
            total = round(qty * eff_unit_price, 2)
        else:
            total = 0.0

        stock_delta = 0.0
        balance_impact = 0.0
        status = "completed"
        eff_paid = total if paid_amount is None else round(float(paid_amount), 2)
        meta: Dict[str, Any] = {}

        if tx_type in {"sale", "dairy_supply", "service_invoice"}:
            if total <= 0 and qty <= 0:
                raise TransactionError("Please provide a valid amount or product quantity for this sale.")
            if tx_type == "sale" and payment_method == "credit":
                eff_paid = 0.0
            if tx_type == "dairy_supply" and paid_amount is None:
                eff_paid = 0.0
            unpaid = round(max(0.0, total - eff_paid), 2)
            if unpaid > 0:
                balance_impact = unpaid
                status = "completed" if eff_paid > 0 else "pending"
            if product and qty > 0 and not product["is_service"]:
                stock_delta = -qty
                if float(product["stock_qty"]) + stock_delta < 0:
                    raise TransactionError(
                        f"Not enough stock for {product['name']} (available: {product['stock_qty']:g} {product['unit']})."
                    )
            if not eff_description:
                if eff_product_name and qty > 0:
                    eff_description = f"{tx_type.replace('_', ' ').title()}: {qty:g} {eff_unit} {eff_product_name}".strip()
                else:
                    eff_description = f"{tx_type.replace('_', ' ').title()}"
                if eff_customer_name:
                    eff_description += f" — {eff_customer_name}"

        elif tx_type == "payment":
            if total <= 0:
                raise TransactionError("Please provide a payment amount greater than zero.")
            if not customer:
                raise TransactionError(
                    f"Customer '{customer_name or ''}' was not found in this business."
                )
            eff_paid = total
            balance_impact = -total
            eff_description = eff_description or f"Payment received from {customer['name']} ({payment_method})"

        elif tx_type == "purchase":
            if total <= 0 and qty <= 0:
                raise TransactionError("Please specify purchase quantity or amount.")
            if product and qty > 0 and not product["is_service"]:
                stock_delta = qty
            eff_paid = total if paid_amount is None else round(float(paid_amount), 2)
            eff_description = eff_description or (
                f"Purchased {qty:g} {eff_unit} {eff_product_name}".strip() if eff_product_name else "Stock purchase"
            )

        elif tx_type == "inventory_adjust":
            if not product:
                raise TransactionError("Please choose an existing product to adjust inventory.")
            if qty <= 0:
                raise TransactionError("Adjustment quantity must be greater than zero.")
            stock_delta = qty
            eff_paid = total
            eff_description = eff_description or f"Added {qty:g} {eff_unit} of {product['name']} to inventory"

        elif tx_type == "expense":
            if total <= 0:
                raise TransactionError("Please provide an expense amount greater than zero.")
            eff_paid = total
            eff_category = eff_category or "Operating"
            eff_description = eff_description or f"{eff_category} expense"

        else:
            raise TransactionError(f"Unsupported transaction type: {tx_type}")

        # 4. Apply stock update
        if product and stock_delta != 0:
            before_stock = float(product["stock_qty"])
            after_stock = round(before_stock + stock_delta, 3)
            conn.execute(
                "UPDATE products SET stock_qty = ?, updated_at = ? WHERE id = ?",
                (after_stock, _now_iso(), product["id"]),
            )
            _sync_reorder_for_product(conn, business_id, product, after_stock)
            meta["stock_delta"] = stock_delta
            meta["stock_before"] = before_stock
            meta["stock_after"] = after_stock

        # 5. Apply customer balance update
        if customer and balance_impact != 0:
            before_bal = float(customer["balance_due"])
            after_bal = round(before_bal + balance_impact, 2)
            conn.execute(
                "UPDATE customers SET balance_due = ?, updated_at = ? WHERE id = ?",
                (after_bal, _now_iso(), customer["id"]),
            )
            meta["balance_delta"] = balance_impact
            meta["balance_before"] = before_bal
            meta["balance_after"] = after_bal

        # 6. Insert transaction record
        cursor = conn.execute(
            """
            INSERT INTO transactions (
                business_id, tx_type, amount, paid_amount, balance_impact,
                customer_id, customer_name, product_id, product_name,
                quantity, unit, unit_price, payment_method, status,
                category, description, source, idempotency_key, tx_date, meta_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                business_id,
                tx_type,
                total,
                eff_paid,
                balance_impact,
                customer["id"] if customer else None,
                eff_customer_name,
                product["id"] if product else None,
                eff_product_name,
                qty,
                eff_unit,
                eff_unit_price,
                payment_method,
                status,
                eff_category or tx_type.replace("_", " ").title(),
                eff_description,
                source,
                idempotency_key,
                eff_date,
                json.dumps(meta),
            ),
        )
        tx_id = cursor.lastrowid

        # 7. Audit trail entry
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="transaction",
            entity_id=tx_id,
            action=f"create_{tx_type}",
            summary=eff_description,
            before=None,
            after={"id": tx_id, "tx_type": tx_type, "amount": total, "quantity": qty, "meta": meta},
            source=source,
        )

        # 8. For dairy_supply, also create dairy_supplies log entry
        if tx_type == "dairy_supply" and customer:
            billing_month = eff_date[:7]
            conn.execute(
                """
                INSERT INTO dairy_supplies (
                    business_id, customer_id, product_id, product_name,
                    quantity, unit, rate, total_amount, supply_date, billing_month, status, transaction_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    business_id,
                    customer["id"],
                    product["id"] if product else None,
                    eff_product_name or customer["daily_supply_item"] or "Milk",
                    qty,
                    eff_unit or "L",
                    eff_unit_price,
                    total,
                    eff_date,
                    billing_month,
                    "paid" if eff_paid >= total and total > 0 else "delivered",
                    tx_id,
                ),
            )

        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        result = dict(row)
        result["deduplicated"] = False
        result["meta"] = meta
        return result

    if existing_conn is not None:
        return _run(existing_conn)
    with atomic_transaction() as conn:
        return _run(conn)


def correct_transaction(
    *,
    business_id: int,
    user_id: Optional[int],
    target_tx_id: int,
    new_quantity: Optional[float] = None,
    new_amount: Optional[float] = None,
    new_payment_method: Optional[str] = None,
    new_customer_id: Optional[int] = None,
    new_customer_name: Optional[str] = None,
    reason: str = "Corrected by user",
    source: str = "voice",
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically correct an existing non-voided transaction in place without duplicating it.

    Reverses old inventory and customer-balance deltas, applies new validated deltas,
    preserves correction history inside `meta_json`, supports idempotency keys, and
    writes a full before/after audit log entry.
    """
    valid_methods = {"cash", "upi", "credit", "card", "bank"}
    if (
        new_quantity is None
        and new_amount is None
        and new_payment_method is None
        and new_customer_id is None
        and not (new_customer_name and new_customer_name.strip())
    ):
        raise TransactionError("Please specify what should be changed on this transaction.")
    if new_quantity is not None and float(new_quantity) <= 0:
        raise TransactionError("Corrected quantity must be greater than zero.")
    if new_amount is not None and float(new_amount) <= 0:
        raise TransactionError("Corrected amount must be greater than zero.")
    if new_payment_method is not None and new_payment_method not in valid_methods:
        raise TransactionError(f"Unsupported payment method: {new_payment_method}")

    with atomic_transaction() as conn:
        tx = conn.execute(
            "SELECT * FROM transactions WHERE id = ? AND business_id = ? AND status != 'voided'",
            (target_tx_id, business_id),
        ).fetchone()
        if not tx:
            raise TransactionError("Target transaction was not found in this business.", status_code=404)
        tx_type = tx["tx_type"]
        if tx_type == "undo":
            raise TransactionError("Undo entries cannot be edited directly.")
        if tx_type == "inventory_adjust":
            _require_business_feature(conn, business_id, "inventory", "correcting inventory adjustments")
        elif tx_type == "purchase":
            _require_business_feature(conn, business_id, "inventory", "correcting inventory purchases")
        elif tx_type == "dairy_supply":
            _require_business_feature(conn, business_id, "dairy_supply", "correcting dairy supplies")
        elif tx_type == "service_invoice":
            _require_business_feature(conn, business_id, "service_bookings", "correcting service invoices")

        meta = json.loads(tx["meta_json"] or "{}")
        corr_keys: List[str] = list(meta.get("correction_keys") or [])
        if idempotency_key and idempotency_key in corr_keys:
            out = dict(tx)
            out["deduplicated"] = True
            out["meta"] = meta
            return out

        before_snapshot = {
            "id": tx["id"],
            "tx_type": tx_type,
            "amount": round(float(tx["amount"] or 0), 2),
            "paid_amount": round(float(tx["paid_amount"] or 0), 2),
            "quantity": float(tx["quantity"] or 0),
            "unit": tx["unit"] or "",
            "payment_method": tx["payment_method"] or "cash",
            "customer_id": tx["customer_id"],
            "customer_name": tx["customer_name"] or "",
            "product_id": tx["product_id"],
            "product_name": tx["product_name"] or "",
            "status": tx["status"],
        }

        eff_qty = float(new_quantity) if new_quantity is not None else float(tx["quantity"] or 0)
        eff_method = new_payment_method if new_payment_method is not None else (tx["payment_method"] or "cash")
        eff_unit_price = float(tx["unit_price"] or 0)

        # Resolve product if linked
        product = None
        if tx["product_id"]:
            product = conn.execute(
                "SELECT * FROM products WHERE id = ? AND business_id = ?",
                (tx["product_id"], business_id),
            ).fetchone()

        # Resolve old & new customers strictly inside business_id
        old_customer = None
        if tx["customer_id"]:
            old_customer = conn.execute(
                "SELECT * FROM customers WHERE id = ? AND business_id = ?",
                (tx["customer_id"], business_id),
            ).fetchone()

        new_customer = old_customer
        if new_customer_id is not None or (new_customer_name and new_customer_name.strip()):
            found = _find_customer(conn, business_id, new_customer_id, new_customer_name)
            if not found:
                raise TransactionError("Corrected customer was not found in this business.")
            new_customer = found
        eff_customer_id = new_customer["id"] if new_customer else None
        eff_customer_name = new_customer["name"] if new_customer else (tx["customer_name"] or "")

        # Authoritative total calculation
        if new_amount is not None:
            eff_total = round(float(new_amount), 2)
        elif new_quantity is not None and eff_unit_price > 0 and tx_type in {"sale", "dairy_supply", "service_invoice", "purchase"}:
            eff_total = round(eff_qty * eff_unit_price, 2)
        else:
            eff_total = round(float(tx["amount"] or 0), 2)

        # Compute new stock delta & balance impact matching record_transaction() rules
        old_stock_delta = float(meta.get("stock_delta") or 0.0)
        old_balance_delta = float(meta.get("balance_delta") or 0.0)
        new_stock_delta = old_stock_delta
        new_balance_delta = 0.0
        eff_paid = eff_total
        eff_status = "completed"

        if tx_type in {"sale", "dairy_supply", "service_invoice"}:
            if tx_type == "sale" and eff_method == "credit":
                eff_paid = 0.0
            elif tx_type == "dairy_supply" and float(tx["paid_amount"] or 0) <= 0:
                eff_paid = 0.0
            else:
                eff_paid = eff_total
            unpaid = round(max(0.0, eff_total - eff_paid), 2)
            if unpaid > 0:
                new_balance_delta = unpaid
                eff_status = "completed" if eff_paid > 0 else "pending"
            if product and not product["is_service"] and eff_qty > 0:
                new_stock_delta = -eff_qty
        elif tx_type == "payment":
            if not new_customer:
                raise TransactionError("A payment transaction must be linked to an existing customer.")
            eff_paid = eff_total
            new_balance_delta = -eff_total
        elif tx_type in {"purchase", "inventory_adjust"}:
            if product and not product["is_service"] and eff_qty > 0:
                new_stock_delta = eff_qty
            eff_paid = eff_total
        elif tx_type == "expense":
            eff_paid = eff_total
        else:
            raise TransactionError(f"Unsupported transaction type for correction: {tx_type}")

        # Apply inventory delta adjustment atomically (reverse old -> apply new)
        if product and (new_stock_delta != old_stock_delta):
            before_stock = float(product["stock_qty"])
            net_stock_change = round(new_stock_delta - old_stock_delta, 3)
            after_stock = round(before_stock + net_stock_change, 3)
            if after_stock < 0:
                raise TransactionError(
                    f"Not enough stock for {product['name']} to apply this correction (available: {before_stock:g} {product['unit']})."
                )
            conn.execute(
                "UPDATE products SET stock_qty = ?, updated_at = ? WHERE id = ? AND business_id = ?",
                (after_stock, _now_iso(), product["id"], business_id),
            )
            _sync_reorder_for_product(conn, business_id, product, after_stock)
            meta["stock_delta"] = new_stock_delta
            meta["stock_after"] = after_stock

        # Apply customer balance updates atomically (handles same-customer & customer-reassign!)
        old_cid = old_customer["id"] if old_customer else None
        if old_cid == eff_customer_id:
            if old_customer and (new_balance_delta != old_balance_delta):
                after_bal = round(float(old_customer["balance_due"]) + (new_balance_delta - old_balance_delta), 2)
                conn.execute(
                    "UPDATE customers SET balance_due = ?, updated_at = ? WHERE id = ? AND business_id = ?",
                    (after_bal, _now_iso(), old_customer["id"], business_id),
                )
                meta["balance_delta"] = new_balance_delta
                meta["balance_after"] = after_bal
        else:
            if old_customer and old_balance_delta != 0:
                restored_old = round(float(old_customer["balance_due"]) - old_balance_delta, 2)
                conn.execute(
                    "UPDATE customers SET balance_due = ?, updated_at = ? WHERE id = ? AND business_id = ?",
                    (restored_old, _now_iso(), old_customer["id"], business_id),
                )
            if new_customer and new_balance_delta != 0:
                new_bal = round(float(new_customer["balance_due"]) + new_balance_delta, 2)
                conn.execute(
                    "UPDATE customers SET balance_due = ?, updated_at = ? WHERE id = ? AND business_id = ?",
                    (new_bal, _now_iso(), new_customer["id"], business_id),
                )
                meta["balance_delta"] = new_balance_delta
                meta["balance_after"] = new_bal
            else:
                meta["balance_delta"] = new_balance_delta
                if new_customer:
                    meta["balance_after"] = round(float(new_customer["balance_due"]), 2)
                else:
                    meta.pop("balance_after", None)

        # Regenerate clear description matching updated values
        eff_unit = tx["unit"] or (product["unit"] if product else "")
        eff_product_name = tx["product_name"] or (product["name"] if product else "")
        if tx_type == "payment":
            eff_desc = f"Payment received from {eff_customer_name} ({eff_method})"
        elif tx_type in {"sale", "dairy_supply", "service_invoice"}:
            if eff_product_name and eff_qty > 0:
                eff_desc = f"{tx_type.replace('_', ' ').title()}: {eff_qty:g} {eff_unit} {eff_product_name}".strip()
            else:
                eff_desc = tx_type.replace("_", " ").title()
            if eff_customer_name:
                eff_desc += f" — {eff_customer_name}"
        elif tx_type == "purchase" and eff_product_name:
            eff_desc = f"Purchased {eff_qty:g} {eff_unit} {eff_product_name}".strip()
        elif tx_type == "inventory_adjust" and eff_product_name:
            eff_desc = f"Added {eff_qty:g} {eff_unit} of {eff_product_name} to inventory"
        else:
            eff_desc = tx["description"]

        if idempotency_key:
            corr_keys.append(idempotency_key)
            meta["correction_keys"] = corr_keys[-20:]
        history: List[Dict[str, Any]] = list(meta.get("corrections") or [])
        history.append(
            {
                "at": _now_iso(),
                "reason": reason,
                "before": {k: before_snapshot[k] for k in ("quantity", "amount", "payment_method", "customer_name")},
                "after": {"quantity": eff_qty, "amount": eff_total, "payment_method": eff_method, "customer_name": eff_customer_name},
            }
        )
        meta["corrections"] = history[-10:]

        conn.execute(
            """
            UPDATE transactions
            SET amount = ?, paid_amount = ?, balance_impact = ?,
                customer_id = ?, customer_name = ?,
                quantity = ?, payment_method = ?, status = ?,
                description = ?, meta_json = ?
            WHERE id = ? AND business_id = ?
            """,
            (
                eff_total,
                eff_paid,
                new_balance_delta,
                eff_customer_id,
                eff_customer_name,
                eff_qty,
                eff_method,
                eff_status,
                eff_desc,
                json.dumps(meta),
                target_tx_id,
                business_id,
            ),
        )

        if tx_type == "dairy_supply" and eff_customer_id:
            conn.execute(
                """
                UPDATE dairy_supplies
                SET customer_id = ?, quantity = ?, total_amount = ?, status = ?
                WHERE transaction_id = ? AND business_id = ?
                """,
                (
                    eff_customer_id,
                    eff_qty,
                    eff_total,
                    "paid" if eff_paid >= eff_total and eff_total > 0 else "delivered",
                    target_tx_id,
                    business_id,
                ),
            )

        after_snapshot = {
            "id": target_tx_id,
            "tx_type": tx_type,
            "amount": eff_total,
            "paid_amount": eff_paid,
            "quantity": eff_qty,
            "unit": eff_unit,
            "payment_method": eff_method,
            "customer_id": eff_customer_id,
            "customer_name": eff_customer_name,
            "product_id": tx["product_id"],
            "product_name": eff_product_name,
            "status": eff_status,
        }

        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="transaction",
            entity_id=target_tx_id,
            action="correct_transaction",
            summary=f"Corrected transaction #{target_tx_id}: {eff_desc} ({reason})",
            before=before_snapshot,
            after=after_snapshot,
            source=source,
        )

        updated = dict(conn.execute("SELECT * FROM transactions WHERE id = ?", (target_tx_id,)).fetchone())
        updated["deduplicated"] = False
        updated["meta"] = meta
        updated["before"] = before_snapshot
        updated["after"] = after_snapshot
        return updated


def undo_last_transaction(
    *,
    business_id: int,
    user_id: Optional[int],
    source: str = "voice",
    target_tx_id: Optional[int] = None,
    reason: str = "Reverted by user",
) -> Dict[str, Any]:
    """Atomically reverse the last non-voided transaction (or specific transaction ID)."""
    with atomic_transaction() as conn:
        if target_tx_id:
            tx = conn.execute(
                "SELECT * FROM transactions WHERE id = ? AND business_id = ? AND status != 'voided'",
                (target_tx_id, business_id),
            ).fetchone()
        else:
            tx = conn.execute(
                """
                SELECT * FROM transactions
                WHERE business_id = ? AND status != 'voided' AND tx_type != 'undo'
                ORDER BY id DESC LIMIT 1
                """,
                (business_id,),
            ).fetchone()

        if not tx:
            raise TransactionError("There is no recent transaction left to undo.", status_code=404)

        meta = json.loads(tx["meta_json"] or "{}")

        # Reverse inventory delta
        if tx["product_id"] and meta.get("stock_delta"):
            delta = float(meta["stock_delta"])
            prod = conn.execute(
                "SELECT * FROM products WHERE id = ? AND business_id = ?",
                (tx["product_id"], business_id),
            ).fetchone()
            if prod:
                reverted_qty = round(max(0.0, float(prod["stock_qty"]) - delta), 3)
                conn.execute(
                    "UPDATE products SET stock_qty = ?, updated_at = ? WHERE id = ?",
                    (reverted_qty, _now_iso(), prod["id"]),
                )
                _sync_reorder_for_product(conn, business_id, prod, reverted_qty)

        # Reverse customer balance impact
        if tx["customer_id"] and meta.get("balance_delta"):
            bal_delta = float(meta["balance_delta"])
            cust = conn.execute(
                "SELECT * FROM customers WHERE id = ? AND business_id = ?",
                (tx["customer_id"], business_id),
            ).fetchone()
            if cust:
                reverted_bal = round(float(cust["balance_due"]) - bal_delta, 2)
                conn.execute(
                    "UPDATE customers SET balance_due = ?, updated_at = ? WHERE id = ?",
                    (reverted_bal, _now_iso(), cust["id"]),
                )

        # Remove linked dairy supply row if present
        if tx["tx_type"] == "dairy_supply":
            conn.execute(
                "UPDATE dairy_supplies SET status = 'skipped' WHERE transaction_id = ? AND business_id = ?",
                (tx["id"], business_id),
            )

        conn.execute(
            "UPDATE transactions SET status = 'voided', voided_at = ?, void_reason = ? WHERE id = ?",
            (_now_iso(), reason, tx["id"]),
        )

        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="transaction",
            entity_id=tx["id"],
            action="undo_transaction",
            summary=f"Undid transaction #{tx['id']}: {tx['description']}",
            before=dict(tx),
            after={"status": "voided", "reason": reason},
            source=source,
        )

        return dict(tx)


def generate_reorder_list(business_id: int, user_id: Optional[int], source: str = "voice") -> List[Dict[str, Any]]:
    """Scan inventory for low-stock products and refresh the business reorder list atomically."""
    with atomic_transaction() as conn:
        _require_business_feature(conn, business_id, "inventory", "generating a reorder list")
        _require_business_feature(conn, business_id, "reordering", "generating a reorder list")
        low_products = conn.execute(
            """
            SELECT * FROM products
            WHERE business_id = ? AND is_active = 1 AND is_service = 0 AND stock_qty <= reorder_level
            ORDER BY (stock_qty - reorder_level) ASC
            """,
            (business_id,),
        ).fetchall()

        for prod in low_products:
            _sync_reorder_for_product(conn, business_id, prod, float(prod["stock_qty"]))

        items = conn.execute(
            """
            SELECT * FROM reorder_items
            WHERE business_id = ? AND status IN ('open', 'ordered')
            ORDER BY status ASC, estimated_cost DESC
            """,
            (business_id,),
        ).fetchall()

        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="reorder_list",
            entity_id=None,
            action="generate_reorder_list",
            summary=f"Generated reorder list with {len(items)} item(s)",
            after={"count": len(items)},
            source=source,
        )

        return [dict(row) for row in items]


def get_low_stock_products(business_id: int) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM products
            WHERE business_id = ? AND is_active = 1 AND is_service = 0 AND stock_qty <= reorder_level
            ORDER BY (stock_qty / CASE WHEN reorder_level <= 0 THEN 1 ELSE reorder_level END) ASC, name ASC
            """,
            (business_id,),
        ).fetchall()
        return [dict(r) for r in rows]
