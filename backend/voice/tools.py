"""Strictly typed, allowlisted business tool layer for WorkFlow Voice (Phase 1).

Security invariants:
- NO tool accepts `user_id`, `business_id`, raw SQL, or arbitrary code.
- Every Pydantic input schema uses `extra="forbid"`, rejecting injected/unexpected fields.
- Every execution re-verifies business ownership via `verify_business_ownership()`
  using the server-verified `ToolContext`.
- Write tools reuse existing atomic SQLite services (`transactions.py`) with
  deterministic per-turn idempotency keys and audit logging.
- Sensitive actions (`request_delete_customer`, `request_logout`) NEVER execute
  directly; deletion requires an explicit server-checked confirmation payload
  via `execute_confirmed_action()`.
- Read tool outputs strip unnecessary PII (phone, email, address, notes) so
  minimal business data is ever passed to an external LLM.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.database.connection import atomic_transaction, db_session
from backend.services.analytics import get_dashboard_summary
from backend.services.business_config import get_business_module_config, has_business_feature
from backend.services.tasks import (
    complete_task as complete_task_service,
    create_task as create_task_service,
    list_tasks as list_tasks_service,
    reopen_task as reopen_task_service,
)
from backend.services.transactions import (
    TransactionError,
    correct_transaction,
    generate_reorder_list,
    get_low_stock_products,
    record_transaction,
    undo_last_transaction,
    write_audit_log,
)
from backend.services.validation import normalize_phone, redact_phone
from backend.voice.language import expand_aliases, normalize_devanagari
from backend.voice.tickets import VoiceTicketError, verify_business_ownership


@dataclass(frozen=True)
class ToolContext:
    """Server-side authenticated context injected into every tool call.

    Never exposed to, parsed from, or writable by an LLM.
    """

    user_id: int
    business_id: int
    source: Literal["voice", "ui", "system"] = "voice"
    idempotency_key: Optional[str] = None


# ---------------- STRICT INPUT SCHEMAS (extra="forbid") ----------------

class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EmptyArgs(_StrictModel):
    pass


class SearchTransactionsArgs(_StrictModel):
    query: str = Field(default="", max_length=80, description="Optional customer or product keyword")
    tx_type: Optional[Literal["sale", "purchase", "payment", "expense", "inventory_adjust", "dairy_supply", "service_invoice"]] = None
    limit: int = Field(default=8, ge=1, le=20)


class CustomerLookupArgs(_StrictModel):
    customer_name: str = Field(..., min_length=1, max_length=120)


class RecordSaleArgs(_StrictModel):
    product_name: Optional[str] = Field(default=None, max_length=120)
    customer_name: Optional[str] = Field(default=None, max_length=120)
    quantity: float = Field(default=1.0, gt=0, le=100000)
    unit: str = Field(default="", max_length=30)
    unit_price: Optional[float] = Field(default=None, ge=0, le=10000000)
    amount: Optional[float] = Field(default=None, gt=0, le=100000000)
    payment_method: Optional[Literal["cash", "upi", "credit", "card", "bank"]] = Field(
        default=None,
        description="Pass ONLY if the user explicitly stated cash, upi, credit, card, or bank. Do NOT guess or default to cash.",
    )
    description: str = Field(default="", max_length=200)


class RecordPaymentArgs(_StrictModel):
    customer_name: str = Field(..., min_length=1, max_length=120)
    amount: float = Field(..., gt=0, le=100000000)
    payment_method: Literal["cash", "upi", "card", "bank"] = "cash"
    description: str = Field(default="", max_length=200)


class RecordExpenseArgs(_StrictModel):
    amount: float = Field(..., gt=0, le=100000000)
    category: str = Field(default="Operating", min_length=1, max_length=60)
    description: str = Field(default="", max_length=200)


class RecordPurchaseArgs(_StrictModel):
    product_name: Optional[str] = Field(default=None, max_length=120)
    quantity: float = Field(default=0.0, ge=0, le=100000)
    amount: Optional[float] = Field(default=None, gt=0, le=100000000)
    unit: str = Field(default="", max_length=30)
    payment_method: Literal["cash", "upi", "credit", "card", "bank"] = "cash"
    description: str = Field(default="", max_length=200)


class AdjustInventoryArgs(_StrictModel):
    product_name: str = Field(..., min_length=1, max_length=120)
    quantity: float = Field(..., gt=0, le=100000)
    unit: str = Field(default="", max_length=30)
    description: str = Field(default="", max_length=200)


class AddProductArgs(_StrictModel):
    name: str = Field(..., min_length=1, max_length=120)
    unit: str = Field(default="unit", min_length=1, max_length=30)
    unit_price: float = Field(..., ge=0, le=10000000)
    cost_price: Optional[float] = Field(default=None, ge=0, le=10000000)
    stock_qty: float = Field(default=0.0, ge=0, le=100000)
    reorder_level: float = Field(default=5.0, ge=0, le=100000)
    category: str = Field(default="General", max_length=60)


class AddCustomerArgs(_StrictModel):
    name: str = Field(..., min_length=1, max_length=120)
    phone: str = Field(default="", max_length=30, description="Optional phone number (10-digit Indian, +91, spaces, hyphens, or Devanagari digits).")
    opening_balance: float = Field(default=0.0, ge=0, le=100000000)


class UpdateCustomerArgs(_StrictModel):
    customer_name: str = Field(..., min_length=1, max_length=120)
    phone: Optional[str] = Field(default=None, max_length=30, description="Normalized phone number to save.")
    address: Optional[str] = Field(default=None, max_length=250)
    notes: Optional[str] = Field(default=None, max_length=400)
    confirm_overwrite: bool = Field(default=False, description="Set true ONLY after explicit user confirmation when replacing an existing saved phone number.")


class SwitchLanguageArgs(_StrictModel):
    language: Literal["hi", "en", "hinglish"]


class DeleteProductArgs(_StrictModel):
    product_id: Optional[int] = Field(default=None, gt=0, description="Optional product ID (always revalidated server-side).")
    product_name: Optional[str] = Field(default=None, max_length=120, description="Product name to archive.")


class CorrectTransactionArgs(_StrictModel):
    transaction_id: Optional[int] = Field(default=None, gt=0, description="Optional existing transaction ID from session memory or search_transactions (always revalidated server-side).")
    customer_name: Optional[str] = Field(default=None, max_length=120, description="Current customer name to help identify the original transaction.")
    product_name: Optional[str] = Field(default=None, max_length=120, description="Product name to help identify the original transaction.")
    tx_type: Optional[Literal["sale", "purchase", "payment", "expense", "inventory_adjust", "dairy_supply", "service_invoice"]] = None
    match_quantity: Optional[float] = Field(default=None, gt=0, le=100000, description="Original wrong quantity mentioned by the user (e.g., 5 in '6, not 5').")
    match_amount: Optional[float] = Field(default=None, gt=0, le=100000000, description="Original wrong amount mentioned by the user (e.g., 4000 in '5000, not 4000').")
    new_quantity: Optional[float] = Field(default=None, gt=0, le=100000)
    new_amount: Optional[float] = Field(default=None, gt=0, le=100000000)
    new_payment_method: Optional[Literal["cash", "upi", "credit", "card", "bank"]] = None
    new_customer_name: Optional[str] = Field(default=None, max_length=120)
    reason: str = Field(default="Corrected by user", max_length=200)


class ListArgs(_StrictModel):
    limit: int = Field(default=20, ge=1, le=50)


class CreateTaskArgs(_StrictModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)


class ListTasksArgs(_StrictModel):
    status: Optional[Literal["pending", "completed"]] = None
    limit: int = Field(default=20, ge=1, le=50)


class TaskLookupArgs(_StrictModel):
    task_id: Optional[int] = Field(default=None, gt=0)
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)


class CreateBookingArgs(_StrictModel):
    client_name: str = Field(..., min_length=1, max_length=120)
    service_name: str = Field(..., min_length=1, max_length=140)
    scheduled_date: str = Field(..., min_length=10, max_length=10, description="YYYY-MM-DD")
    scheduled_time: str = Field(default="10:00", max_length=20)
    amount: float = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=400)


class ListBookingsArgs(_StrictModel):
    status: Optional[Literal["scheduled", "in_progress", "completed", "invoiced", "cancelled"]] = None
    limit: int = Field(default=20, ge=1, le=50)


class RecordDairySupplyArgs(_StrictModel):
    customer_name: str = Field(..., min_length=1, max_length=120)
    quantity: float = Field(..., gt=0, le=10000)
    product_name: Optional[str] = Field(default=None, max_length=120)
    supply_date: Optional[str] = Field(default=None, min_length=10, max_length=10, description="YYYY-MM-DD")


class ListDairySuppliesArgs(_StrictModel):
    month: Optional[str] = Field(default=None, min_length=7, max_length=7, description="YYYY-MM")
    limit: int = Field(default=20, ge=1, le=50)


class UpdateProductArgs(_StrictModel):
    product_id: Optional[int] = Field(default=None, gt=0)
    product_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    unit_price: Optional[float] = Field(default=None, ge=0)
    cost_price: Optional[float] = Field(default=None, ge=0)
    reorder_level: Optional[float] = Field(default=None, ge=0)


class ExpiringBatchesArgs(_StrictModel):
    days_ahead: int = Field(default=90, ge=1, le=365)


class NavigateArgs(_StrictModel):
    section: Literal[
        "overview", "sales", "inventory", "customers", "dairy",
        "bookings", "reorder", "reports", "activity", "settings", "back",
    ]


# ---------------- SAFE ENTITY RESOLUTION HELPERS ----------------

def _match_by_alias(conn, table: Literal["products", "customers"], business_id: int, raw_name: str) -> Optional[Dict[str, Any]]:
    """Resolve Hindi/Hinglish/English product or customer name strictly within business_id."""
    if not raw_name or not raw_name.strip():
        return None
    expanded = expand_aliases(raw_name)
    norm_raw = normalize_devanagari(raw_name).lower()
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE business_id = ? AND is_active = 1",
        (business_id,),
    ).fetchall()
    best: Optional[Dict[str, Any]] = None
    best_score = 0
    for row in rows:
        name = row["name"].lower()
        if name == norm_raw or name in expanded:
            score = len(name) + 120
        else:
            tokens = [tok for tok in name.split() if len(tok) >= 3]
            hits = sum(1 for tok in tokens if tok in expanded)
            score = hits * 20 if hits else 0
        if score > best_score:
            best = dict(row)
            best_score = score
    return best


def _strip_customer_pii(row: Dict[str, Any]) -> Dict[str, Any]:
    """Expose only minimal fields needed for business conversation (no phone/email/address)."""
    return {
        "id": row["id"],
        "name": row["name"],
        "balance_due": round(float(row.get("balance_due") or 0), 2),
    }


def _strip_product_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "unit": row["unit"],
        "unit_price": round(float(row.get("unit_price") or 0), 2),
        "stock_qty": float(row.get("stock_qty") or 0),
        "reorder_level": float(row.get("reorder_level") or 0),
        "category": row.get("category") or "General",
        "is_service": bool(row.get("is_service")),
    }


def _strip_schema_titles(obj: Any) -> Any:
    """Remove redundant Pydantic metadata 'title' keys without dropping actual property names."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k == "title":
                continue
            if k == "properties" and isinstance(v, dict):
                out[k] = {prop_name: _strip_schema_titles(prop_schema) for prop_name, prop_schema in v.items()}
            else:
                out[k] = _strip_schema_titles(v)
        return out
    if isinstance(obj, list):
        return [_strip_schema_titles(item) for item in obj]
    return obj


def _strip_tx_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "tx_type": row["tx_type"],
        "amount": round(float(row.get("amount") or 0), 2),
        "paid_amount": round(float(row.get("paid_amount") or 0), 2),
        "customer_name": row.get("customer_name") or "",
        "product_name": row.get("product_name") or "",
        "quantity": float(row.get("quantity") or 0),
        "unit": row.get("unit") or "",
        "payment_method": row.get("payment_method") or "",
        "status": row.get("status") or "",
        "description": row.get("description") or "",
        "tx_date": row.get("tx_date") or "",
    }


# ---------------- TOOL REGISTRY ----------------

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: Type[_StrictModel]
    handler: Callable[[ToolContext, Dict[str, Any], Any], Dict[str, Any]]
    requires_confirmation: bool = False


class BusinessToolRegistry:
    """Allowlisted, strictly validated business tool executor scoped to a ToolContext."""

    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {
            t.name: t
            for t in (
                ToolSpec("get_today_summary", "Get today's sales, orders, expenses, estimated profit, and pending dues.", EmptyArgs, self._get_today_summary),
                ToolSpec("get_yesterday_sales", "Get yesterday's total sales and order count.", EmptyArgs, self._get_yesterday_sales),
                ToolSpec("get_monthly_performance", "Get this month's revenue, expenses, estimated profit, and growth.", EmptyArgs, self._get_monthly_performance),
                ToolSpec("get_low_stock_items", "List products whose stock is at or below reorder level.", EmptyArgs, self._get_low_stock_items),
                ToolSpec("get_customer_balance", "Look up a customer's current outstanding credit balance.", CustomerLookupArgs, self._get_customer_balance),
                ToolSpec("search_transactions", "Search recent transactions by optional customer/product keyword or type.", SearchTransactionsArgs, self._search_transactions),
                ToolSpec("list_products", "List active products/services with price and stock quantity.", ListArgs, self._list_products),
                ToolSpec("list_customers", "List active customer names and credit balances (no PII).", ListArgs, self._list_customers),
                ToolSpec("get_invoice_summary", "Get a customer's balance and recent transactions for an invoice summary.", CustomerLookupArgs, self._get_invoice_summary),
                ToolSpec("record_sale", "Atomically record a sale once payment_method is explicitly known; do NOT guess cash or credit.", RecordSaleArgs, self._record_sale),
                ToolSpec("record_payment", "Atomically record a payment received from an existing customer.", RecordPaymentArgs, self._record_payment),
                ToolSpec("record_expense", "Record a business operating expense.", RecordExpenseArgs, self._record_expense),
                ToolSpec("record_purchase", "Record a supplier stock purchase and increase inventory.", RecordPurchaseArgs, self._record_purchase),
                ToolSpec("adjust_inventory", "Add stock quantity to an existing product.", AdjustInventoryArgs, self._adjust_inventory),
                ToolSpec("add_product", "Create a new product in the business catalog.", AddProductArgs, self._add_product),
                ToolSpec("add_customer", "Create a new customer account in the business (supports optional phone number).", AddCustomerArgs, self._add_customer),
                ToolSpec("update_customer", "Add or update phone number, address, or notes for an existing customer.", UpdateCustomerArgs, self._update_customer),
                ToolSpec("prepare_reorder_list", "Refresh and return the business reorder list from low-stock items.", EmptyArgs, self._prepare_reorder_list),
                ToolSpec("undo_last_transaction", "Atomically reverse the most recent non-voided transaction.", EmptyArgs, self._undo_last_transaction),
                ToolSpec("request_correct_transaction", "Request confirmation to correct an existing transaction's quantity, amount, payment method, or customer (NEVER edits directly).", CorrectTransactionArgs, self._request_correct_transaction, requires_confirmation=True),
                ToolSpec("request_delete_product", "Request confirmation to archive/remove a product from the active catalog (soft-archive only; NEVER hard-deletes).", DeleteProductArgs, self._request_delete_product, requires_confirmation=True),
                ToolSpec("request_delete_customer", "Request confirmation to remove a customer (NEVER deletes directly).", CustomerLookupArgs, self._request_delete_customer, requires_confirmation=True),
                ToolSpec("request_logout", "Request confirmation to log out the current user.", EmptyArgs, self._request_logout, requires_confirmation=True),
                ToolSpec("switch_language", "Switch conversation language between Hindi (hi), English (en), or Hinglish.", SwitchLanguageArgs, self._switch_language),
                ToolSpec("end_voice_session", "End the active voice session cleanly when requested by the user.", EmptyArgs, self._end_voice_session),
                ToolSpec("create_task", "Create a new persistent business task or to-do reminder.", CreateTaskArgs, self._create_task),
                ToolSpec("list_tasks", "List business tasks, optionally filtered by status ('pending' or 'completed').", ListTasksArgs, self._list_tasks),
                ToolSpec("complete_task", "Mark an existing business task as completed by task_id or title.", TaskLookupArgs, self._complete_task),
                ToolSpec("reopen_task", "Reopen a completed business task back to pending by task_id or title.", TaskLookupArgs, self._reopen_task),
                ToolSpec("create_booking", "Create a service booking (only for businesses with service_bookings enabled).", CreateBookingArgs, self._create_booking),
                ToolSpec("list_bookings", "List service bookings (only for businesses with service_bookings enabled).", ListBookingsArgs, self._list_bookings),
                ToolSpec("record_dairy_supply", "Atomically log a daily dairy supply delivery (only for dairy businesses).", RecordDairySupplyArgs, self._record_dairy_supply),
                ToolSpec("list_dairy_supplies", "List monthly dairy supply logs and customer totals (only for dairy businesses).", ListDairySuppliesArgs, self._list_dairy_supplies),
                ToolSpec("request_update_product", "Request confirmation to update an existing product's unit_price, cost_price, or reorder_level (NEVER updates directly).", UpdateProductArgs, self._request_update_product, requires_confirmation=True),
                ToolSpec("get_expiring_batches", "List pharmacy batches approaching expiry within days_ahead (only when batch_expiry is enabled).", ExpiringBatchesArgs, self._get_expiring_batches),
                ToolSpec("navigate_to_section", "Navigate the app UI to an allowed business section, settings, or back.", NavigateArgs, self._navigate_to_section),
            )
        }

    @property
    def tool_names(self) -> List[str]:
        return sorted(self._tools.keys())

    def get_tool_declarations(self) -> List[Dict[str, Any]]:
        """Return safe, compact JSON-Schema declarations suitable for Gemini function calling."""
        decls: List[Dict[str, Any]] = []
        for spec in self._tools.values():
            decls.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": _strip_schema_titles(spec.args_model.model_json_schema()),
                }
            )
        return decls

    def dispatch(self, ctx: ToolContext, tool_name: str, raw_args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Validate tool allowlist, schema, and business ownership before executing."""
        spec = self._tools.get(tool_name)
        if spec is None:
            return {"ok": False, "error": "unknown_tool", "message": f"Tool '{tool_name}' is not allowed."}

        try:
            validated_args = spec.args_model.model_validate(raw_args or {})
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            field = ".".join(str(x) for x in first.get("loc", ()))
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": f"Invalid argument '{field}': {first.get('msg', 'validation failed')}",
            }

        try:
            business = verify_business_ownership(ctx.user_id, ctx.business_id)
        except VoiceTicketError:
            return {"ok": False, "error": "unauthorized", "message": "Business access denied."}

        try:
            return spec.handler(ctx, business, validated_args)
        except TransactionError as exc:
            return {"ok": False, "error": "validation_error", "message": exc.message}
        except Exception:
            return {"ok": False, "error": "internal_error", "message": "Tool execution failed safely."}

    def _feature_disabled(self, biz: Dict[str, Any], feature: str, action_label: str) -> Optional[Dict[str, Any]]:
        biz_type = str(biz.get("business_type") or "other")
        if not has_business_feature(biz_type, feature):
            return {
                "ok": False,
                "error": "feature_disabled",
                "feature": feature,
                "business_type": biz_type,
                "message": f"Feature '{feature}' is disabled for {biz_type} businesses; {action_label} is not allowed.",
            }
        return None

    def execute_confirmed_action(self, ctx: ToolContext, confirmation_action: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a previously requested sensitive action ONLY after explicit user confirmation."""
        try:
            biz = verify_business_ownership(ctx.user_id, ctx.business_id)
        except VoiceTicketError:
            return {"ok": False, "error": "unauthorized", "message": "Business access denied."}

        action = (confirmation_action or {}).get("action")
        if action == "delete_customer":
            cid = confirmation_action.get("customer_id")
            if not isinstance(cid, int):
                return {"ok": False, "error": "invalid_confirmation", "message": "Invalid customer reference."}
            with atomic_transaction() as conn:
                row = conn.execute(
                    "SELECT id, name FROM customers WHERE id = ? AND business_id = ? AND is_active = 1",
                    (cid, ctx.business_id),
                ).fetchone()
                if not row:
                    return {"ok": False, "error": "not_found", "message": "Customer not found."}
                conn.execute(
                    "UPDATE customers SET is_active = 0 WHERE id = ? AND business_id = ?",
                    (cid, ctx.business_id),
                )
                write_audit_log(
                    conn,
                    business_id=ctx.business_id,
                    user_id=ctx.user_id,
                    entity_type="customer",
                    entity_id=cid,
                    action="delete_customer",
                    summary=f"Archived customer {row['name']} via confirmed action",
                    source=ctx.source,
                )
            return {"ok": True, "status": "committed", "action": "delete_customer", "customer_name": row["name"], "refresh_dashboard": True}

        if action == "delete_product":
            blocked = self._feature_disabled(biz, "inventory", "archiving products")
            if blocked:
                return blocked
            pid = confirmation_action.get("product_id")
            if not isinstance(pid, int):
                return {"ok": False, "error": "invalid_confirmation", "message": "Invalid product reference."}
            with atomic_transaction() as conn:
                row = conn.execute(
                    "SELECT id, name, stock_qty, unit FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
                    (pid, ctx.business_id),
                ).fetchone()
                if not row:
                    return {"ok": False, "error": "not_found", "message": "Product not found or already archived."}
                conn.execute(
                    "UPDATE products SET is_active = 0, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?",
                    (pid, ctx.business_id),
                )
                dismissed = conn.execute(
                    "UPDATE reorder_items SET status = 'dismissed', updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE business_id = ? AND product_id = ? AND status = 'open'",
                    (ctx.business_id, pid),
                ).rowcount
                write_audit_log(
                    conn,
                    business_id=ctx.business_id,
                    user_id=ctx.user_id,
                    entity_type="product",
                    entity_id=pid,
                    action="delete_product",
                    summary=f"Archived product {row['name']} via confirmed action",
                    before={"id": pid, "name": row["name"], "stock_qty": float(row["stock_qty"] or 0), "is_active": 1},
                    after={"is_active": 0, "dismissed_reorders": dismissed},
                    source=ctx.source,
                )
            return {
                "ok": True,
                "status": "committed",
                "action": "delete_product",
                "product_id": pid,
                "product_name": row["name"],
                "dismissed_reorders": dismissed,
                "refresh_dashboard": True,
            }

        if action == "correct_transaction":
            tx_id = confirmation_action.get("tx_id")
            changes = confirmation_action.get("changes")
            if not isinstance(tx_id, int) or not isinstance(changes, dict):
                return {"ok": False, "error": "invalid_confirmation", "message": "Invalid transaction correction reference."}
            try:
                updated = correct_transaction(
                    business_id=ctx.business_id,
                    user_id=ctx.user_id,
                    target_tx_id=tx_id,
                    new_quantity=changes.get("new_quantity"),
                    new_amount=changes.get("new_amount"),
                    new_payment_method=changes.get("new_payment_method"),
                    new_customer_id=changes.get("new_customer_id"),
                    new_customer_name=changes.get("new_customer_name"),
                    reason=str(changes.get("reason") or "Corrected by user"),
                    source=ctx.source,
                    idempotency_key=ctx.idempotency_key,
                )
            except TransactionError as exc:
                return {"ok": False, "error": "validation_error", "message": exc.message}
            is_dup = bool(updated.get("deduplicated"))
            return {
                "ok": True,
                "status": "already_recorded" if is_dup else "committed",
                "deduplicated": is_dup,
                "action": "correct_transaction",
                "tx_id": updated["id"],
                "transaction": _strip_tx_fields(updated),
                "before": confirmation_action.get("before") or updated.get("before") or {},
                "after": confirmation_action.get("after") or updated.get("after") or {},
                "refresh_dashboard": not is_dup,
            }

        if action == "update_product":
            blocked = self._feature_disabled(biz, "inventory", "updating products")
            if blocked:
                return blocked
            pid = confirmation_action.get("product_id")
            changes = confirmation_action.get("changes")
            if not isinstance(pid, int) or not isinstance(changes, dict) or not changes:
                return {"ok": False, "error": "invalid_confirmation", "message": "Invalid product update reference."}
            allowed_fields = {"unit_price", "cost_price", "reorder_level"}
            filtered = {k: float(v) for k, v in changes.items() if k in allowed_fields and v is not None}
            if not filtered or any(v < 0 for v in filtered.values()):
                return {"ok": False, "error": "invalid_arguments", "message": "Product price and reorder values must be non-negative."}
            with atomic_transaction() as conn:
                existing = conn.execute(
                    "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
                    (pid, ctx.business_id),
                ).fetchone()
                if not existing:
                    return {"ok": False, "error": "not_found", "message": "Product not found or already archived."}
                set_sql = ", ".join(f"{k} = ?" for k in filtered.keys())
                conn.execute(
                    f"UPDATE products SET {set_sql}, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?",
                    list(filtered.values()) + [pid, ctx.business_id],
                )
                after = dict(conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone())
                before_vals = {k: round(float(existing[k] or 0), 2) for k in filtered.keys()}
                after_vals = {k: round(float(after[k] or 0), 2) for k in filtered.keys()}
                write_audit_log(
                    conn,
                    business_id=ctx.business_id,
                    user_id=ctx.user_id,
                    entity_type="product",
                    entity_id=pid,
                    action="update_product",
                    summary=f"Updated {existing['name']} via confirmed action",
                    before=before_vals,
                    after=after_vals,
                    source=ctx.source,
                )
            return {
                "ok": True,
                "status": "committed",
                "action": "update_product",
                "product_id": pid,
                "product_name": existing["name"],
                "before": before_vals,
                "after": after_vals,
                "refresh_dashboard": True,
            }

        if action == "logout":
            return {"ok": True, "action": "logout", "control_action": "logout"}

        return {"ok": False, "error": "unsupported_confirmation", "message": "Unsupported confirmation action."}

    # ---------------- READ TOOLS ----------------

    def _get_today_summary(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        dash = get_dashboard_summary(biz["id"])
        k = dash["kpis"]
        today = date.today().isoformat()
        with db_session() as conn:
            exp_today = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE business_id = ? AND status != 'voided' AND tx_date = ? AND tx_type = 'expense'",
                (biz["id"], today),
            ).fetchone()[0]
        return {
            "ok": True,
            "business_name": biz["name"],
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "date": today,
            "today_sales": k["today_sales"],
            "today_orders": k["today_orders"],
            "today_expenses": round(float(exp_today or 0), 2),
            "estimated_today_profit": round(float(k["today_sales"]) - float(exp_today or 0), 2),
            "outstanding_balances": k["outstanding_balances"],
            "pending_customers": k["pending_customers"],
            "low_stock_count": k["low_stock_count"],
        }

    def _get_yesterday_sales(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        yday = (date.today() - timedelta(days=1)).isoformat()
        with db_session() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS tot
                FROM transactions
                WHERE business_id = ? AND status != 'voided' AND tx_date = ?
                  AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
                """,
                (biz["id"], yday),
            ).fetchone()
        return {
            "ok": True,
            "date": yday,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "sales": round(float(row["tot"] or 0), 2),
            "orders": int(row["cnt"] or 0),
        }

    def _get_monthly_performance(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        k = get_dashboard_summary(biz["id"])["kpis"]
        return {
            "ok": True,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "month_revenue": k["month_revenue"],
            "prev_month_revenue": k["prev_month_revenue"],
            "month_growth_pct": k["month_growth_pct"],
            "month_expenses": k["month_expenses"],
            "month_profit_est": k["month_profit_est"],
            "payments_received_month": k["payments_received_month"],
            "outstanding_balances": k["outstanding_balances"],
        }

    def _get_low_stock_items(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        items = [_strip_product_fields(p) for p in get_low_stock_products(biz["id"])]
        return {"ok": True, "count": len(items), "items": items}

    def _get_customer_balance(self, ctx: ToolContext, biz: Dict[str, Any], args: CustomerLookupArgs) -> Dict[str, Any]:
        with db_session() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
        if not cust:
            return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found."}
        return {"ok": True, "currency_symbol": biz.get("currency_symbol", "₹"), "customer": _strip_customer_pii(cust)}

    def _search_transactions(self, ctx: ToolContext, biz: Dict[str, Any], args: SearchTransactionsArgs) -> Dict[str, Any]:
        clauses = ["business_id = ?"]
        params: List[Any] = [biz["id"]]
        if args.tx_type:
            clauses.append("tx_type = ?")
            params.append(args.tx_type)
        if args.query:
            q = f"%{normalize_devanagari(args.query).lower()}%"
            clauses.append("(lower(description) LIKE ? OR lower(customer_name) LIKE ? OR lower(product_name) LIKE ?)")
            params.extend([q, q, q])
        params.append(args.limit)
        with db_session() as conn:
            rows = conn.execute(
                f"SELECT * FROM transactions WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        items = [_strip_tx_fields(dict(r)) for r in rows]
        return {"ok": True, "count": len(items), "items": items}

    def _list_products(self, ctx: ToolContext, biz: Dict[str, Any], args: ListArgs) -> Dict[str, Any]:
        with db_session() as conn:
            rows = conn.execute(
                "SELECT * FROM products WHERE business_id = ? AND is_active = 1 ORDER BY name ASC LIMIT ?",
                (biz["id"], args.limit),
            ).fetchall()
        return {"ok": True, "items": [_strip_product_fields(dict(r)) for r in rows]}

    def _list_customers(self, ctx: ToolContext, biz: Dict[str, Any], args: ListArgs) -> Dict[str, Any]:
        with db_session() as conn:
            rows = conn.execute(
                "SELECT * FROM customers WHERE business_id = ? AND is_active = 1 ORDER BY balance_due DESC, name ASC LIMIT ?",
                (biz["id"], args.limit),
            ).fetchall()
        return {"ok": True, "items": [_strip_customer_pii(dict(r)) for r in rows]}

    def _get_invoice_summary(self, ctx: ToolContext, biz: Dict[str, Any], args: CustomerLookupArgs) -> Dict[str, Any]:
        with db_session() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
            if not cust:
                return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found."}
            txs = conn.execute(
                "SELECT * FROM transactions WHERE business_id = ? AND customer_id = ? AND status != 'voided' ORDER BY id DESC LIMIT 10",
                (biz["id"], cust["id"]),
            ).fetchall()
        return {
            "ok": True,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "customer": _strip_customer_pii(cust),
            "transactions": [_strip_tx_fields(dict(r)) for r in txs],
            "control_action": "show_invoice",
        }

    # ---------------- WRITE TOOLS ----------------

    def _record_sale(self, ctx: ToolContext, biz: Dict[str, Any], args: RecordSaleArgs) -> Dict[str, Any]:
        if args.payment_method is None:
            return {
                "ok": False,
                "status": "needs_info",
                "error": "missing_payment_method",
                "message": "Payment method was not specified. Ask the user whether this sale was cash or credit before recording.",
            }
        with db_session() as conn:
            prod = _match_by_alias(conn, "products", biz["id"], args.product_name) if args.product_name else None
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name) if args.customer_name else None
        if args.product_name and not prod:
            return {"ok": False, "error": "product_not_found", "message": f"Product '{args.product_name}' was not found in this business."}
        if args.customer_name and not cust:
            return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found in this business."}
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="sale",
            product_id=prod["id"] if prod else None,
            customer_id=cust["id"] if cust else None,
            quantity=args.quantity,
            unit=args.unit or (prod["unit"] if prod else ""),
            unit_price=args.unit_price,
            amount=args.amount,
            payment_method=args.payment_method,
            description=args.description,
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "transaction": _strip_tx_fields(tx),
            "refresh_dashboard": not is_dup,
        }

    def _record_payment(self, ctx: ToolContext, biz: Dict[str, Any], args: RecordPaymentArgs) -> Dict[str, Any]:
        with db_session() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
        if not cust:
            return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found in this business."}
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="payment",
            customer_id=cust["id"],
            amount=args.amount,
            payment_method=args.payment_method,
            description=args.description,
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        if is_dup:
            # Never subtract args.amount again on a deduplicated retry — return actual DB balance.
            remaining_balance = round(max(0.0, float(cust["balance_due"] or 0)), 2)
        else:
            remaining_balance = round(max(0.0, float(tx.get("meta", {}).get("balance_after", cust["balance_due"] - args.amount))), 2)
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "transaction": _strip_tx_fields(tx),
            "remaining_balance": remaining_balance,
            "refresh_dashboard": not is_dup,
        }

    def _record_expense(self, ctx: ToolContext, biz: Dict[str, Any], args: RecordExpenseArgs) -> Dict[str, Any]:
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="expense",
            amount=args.amount,
            category=args.category,
            description=args.description or f"{args.category} expense",
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "transaction": _strip_tx_fields(tx),
            "refresh_dashboard": not is_dup,
        }

    def _record_purchase(self, ctx: ToolContext, biz: Dict[str, Any], args: RecordPurchaseArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "recording inventory purchases")
        if blocked:
            return blocked
        with db_session() as conn:
            prod = _match_by_alias(conn, "products", biz["id"], args.product_name) if args.product_name else None
        if args.product_name and not prod:
            return {"ok": False, "error": "product_not_found", "message": f"Product '{args.product_name}' was not found in this business."}
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="purchase",
            product_id=prod["id"] if prod else None,
            quantity=args.quantity,
            unit=args.unit or (prod["unit"] if prod else ""),
            amount=args.amount,
            payment_method=args.payment_method,
            description=args.description,
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "transaction": _strip_tx_fields(tx),
            "refresh_dashboard": not is_dup,
        }

    def _adjust_inventory(self, ctx: ToolContext, biz: Dict[str, Any], args: AdjustInventoryArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "adjusting inventory")
        if blocked:
            return blocked
        with db_session() as conn:
            prod = _match_by_alias(conn, "products", biz["id"], args.product_name)
        if not prod:
            return {"ok": False, "error": "product_not_found", "message": f"Product '{args.product_name}' was not found in this business."}
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="inventory_adjust",
            product_id=prod["id"],
            quantity=args.quantity,
            unit=args.unit or prod["unit"],
            description=args.description,
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        if is_dup:
            # Never add args.quantity again on a deduplicated retry — return actual DB stock.
            stock_after = float(prod["stock_qty"] or 0)
        else:
            stock_after = float(tx.get("meta", {}).get("stock_after", prod["stock_qty"] + args.quantity))
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "product_name": prod["name"],
            "stock_after": stock_after,
            "unit": prod["unit"],
            "refresh_dashboard": not is_dup,
        }

    def _add_product(self, ctx: ToolContext, biz: Dict[str, Any], args: AddProductArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "creating products")
        if blocked:
            return blocked
        cost = args.cost_price if args.cost_price is not None else round(args.unit_price * 0.8, 2)
        with atomic_transaction() as conn:
            existing = conn.execute(
                "SELECT id, name FROM products WHERE business_id = ? AND is_active = 1 AND lower(name) = ?",
                (biz["id"], args.name.lower()),
            ).fetchone()
            if existing:
                return {"ok": False, "error": "duplicate_product", "message": f"Product '{existing['name']}' already exists."}
            cur = conn.execute(
                """
                INSERT INTO products (business_id, name, category, unit, unit_price, cost_price, stock_qty, reorder_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (biz["id"], args.name, args.category, args.unit, args.unit_price, cost, args.stock_qty, args.reorder_level),
            )
            pid = cur.lastrowid
            write_audit_log(
                conn, business_id=biz["id"], user_id=ctx.user_id,
                entity_type="product", entity_id=pid, action="create_product",
                summary=f"Added product {args.name} ({args.stock_qty:g} {args.unit})", source=ctx.source,
            )
        return {"ok": True, "status": "committed", "product_id": pid, "name": args.name, "unit": args.unit, "unit_price": args.unit_price, "stock_qty": args.stock_qty, "refresh_dashboard": True}

    def _add_customer(self, ctx: ToolContext, biz: Dict[str, Any], args: AddCustomerArgs) -> Dict[str, Any]:
        try:
            clean_phone = normalize_phone(args.phone, allow_empty=True)
        except ValueError as exc:
            return {"ok": False, "error": "invalid_phone", "message": str(exc)}
        with atomic_transaction() as conn:
            existing = conn.execute(
                "SELECT id, name FROM customers WHERE business_id = ? AND is_active = 1 AND lower(name) = ?",
                (biz["id"], args.name.lower()),
            ).fetchone()
            if existing:
                return {"ok": False, "error": "duplicate_customer", "message": f"Customer '{existing['name']}' already exists. Use update_customer to add or update their phone number."}
            cur = conn.execute(
                "INSERT INTO customers (business_id, name, phone, balance_due) VALUES (?, ?, ?, ?)",
                (biz["id"], args.name, clean_phone, args.opening_balance),
            )
            cid = cur.lastrowid
            write_audit_log(
                conn, business_id=biz["id"], user_id=ctx.user_id,
                entity_type="customer", entity_id=cid, action="create_customer",
                summary=f"Added customer {args.name}" + (" (phone saved)" if clean_phone else ""),
                after={"name": args.name, "phone_saved": bool(clean_phone)},
                source=ctx.source,
            )
        # Never echo the raw phone number back into Gemini history, tool traces, or logs.
        return {
            "ok": True,
            "status": "committed",
            "customer_id": cid,
            "name": args.name,
            "balance_due": args.opening_balance,
            "phone_saved": bool(clean_phone),
            "refresh_dashboard": True,
        }

    def _update_customer(self, ctx: ToolContext, biz: Dict[str, Any], args: UpdateCustomerArgs) -> Dict[str, Any]:
        if args.phone is None and args.address is None and args.notes is None:
            return {"ok": False, "status": "needs_info", "error": "no_fields", "message": "Please specify a phone number, address, or note to update."}

        clean_phone: Optional[str] = None
        if args.phone is not None:
            try:
                clean_phone = normalize_phone(args.phone, allow_empty=False)
            except ValueError as exc:
                return {"ok": False, "error": "invalid_phone", "message": str(exc)}

        with atomic_transaction() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
            if not cust:
                return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found in this business."}

            existing_phone = (cust.get("phone") or "").strip()
            if clean_phone is not None and existing_phone and existing_phone != clean_phone and not args.confirm_overwrite:
                return {
                    "ok": False,
                    "status": "confirm_required",
                    "error": "phone_already_exists",
                    "message": f"{cust['name']} already has a phone number saved. Ask the user to confirm replacing it before calling update_customer with confirm_overwrite=true.",
                }

            updates: Dict[str, Any] = {}
            if clean_phone is not None:
                updates["phone"] = clean_phone
            if args.address is not None:
                updates["address"] = args.address.strip()
            if args.notes is not None:
                updates["notes"] = args.notes.strip()

            set_sql = ", ".join(f"{k} = ?" for k in updates.keys())
            conn.execute(
                f"UPDATE customers SET {set_sql}, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?",
                list(updates.values()) + [cust["id"], biz["id"]],
            )
            redacted_before = {k: (redact_phone(cust.get(k)) if k == "phone" else cust.get(k)) for k in updates.keys()}
            redacted_after = {k: (redact_phone(v) if k == "phone" else v) for k, v in updates.items()}
            write_audit_log(
                conn, business_id=biz["id"], user_id=ctx.user_id,
                entity_type="customer", entity_id=cust["id"], action="update_customer",
                summary=f"Updated customer {cust['name']}" + (" (phone saved)" if clean_phone is not None else ""),
                before=redacted_before, after=redacted_after, source=ctx.source,
            )

        return {
            "ok": True,
            "status": "committed",
            "customer_id": cust["id"],
            "customer_name": cust["name"],
            "phone_saved": clean_phone is not None,
            "refresh_dashboard": True,
        }

    def _prepare_reorder_list(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "generating a reorder list") or self._feature_disabled(
            biz, "reordering", "generating a reorder list"
        )
        if blocked:
            return blocked
        items = generate_reorder_list(biz["id"], ctx.user_id, source=ctx.source)
        est = round(sum(float(i.get("estimated_cost") or 0) for i in items), 2)
        trimmed = [
            {
                "product_name": i["product_name"],
                "current_qty": i["current_qty"],
                "suggested_qty": i["suggested_qty"],
                "unit": i["unit"],
                "estimated_cost": i["estimated_cost"],
                "status": i["status"],
            }
            for i in items
        ]
        return {"ok": True, "count": len(trimmed), "estimated_total": est, "items": trimmed, "refresh_dashboard": True}

    def _undo_last_transaction(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        reverted = undo_last_transaction(business_id=biz["id"], user_id=ctx.user_id, source=ctx.source)
        return {"ok": True, "status": "committed", "reverted": _strip_tx_fields(reverted), "refresh_dashboard": True}

    # ---------------- CONFIRMATION-GATED & CONTROL TOOLS ----------------

    def _request_correct_transaction(self, ctx: ToolContext, biz: Dict[str, Any], args: CorrectTransactionArgs) -> Dict[str, Any]:
        if (
            args.new_quantity is None
            and args.new_amount is None
            and args.new_payment_method is None
            and not args.new_customer_name
        ):
            return {
                "ok": False,
                "status": "needs_info",
                "error": "missing_correction_value",
                "message": "Please specify the corrected value (quantity, amount, payment method, or customer).",
            }

        with db_session() as conn:
            target = None
            if args.transaction_id is not None:
                # Always revalidate model-supplied transaction ID against verified business_id.
                target = conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND business_id = ? AND status != 'voided' AND tx_type != 'undo'",
                    (args.transaction_id, biz["id"]),
                ).fetchone()
                if not target:
                    return {
                        "ok": False,
                        "error": "transaction_not_found",
                        "message": f"Transaction #{args.transaction_id} was not found in this business.",
                    }
            else:
                clauses = ["business_id = ?", "status != 'voided'", "tx_type != 'undo'"]
                params: List[Any] = [biz["id"]]
                if args.tx_type:
                    clauses.append("tx_type = ?")
                    params.append(args.tx_type)
                if args.customer_name:
                    c = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
                    if not c:
                        return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found in this business."}
                    clauses.append("customer_id = ?")
                    params.append(c["id"])
                if args.product_name:
                    p = _match_by_alias(conn, "products", biz["id"], args.product_name)
                    if not p:
                        return {"ok": False, "error": "product_not_found", "message": f"Product '{args.product_name}' was not found in this business."}
                    clauses.append("product_id = ?")
                    params.append(p["id"])
                if args.match_quantity is not None:
                    clauses.append("ABS(quantity - ?) < 0.001")
                    params.append(float(args.match_quantity))
                if args.match_amount is not None:
                    clauses.append("ABS(amount - ?) < 0.01")
                    params.append(float(args.match_amount))

                rows = conn.execute(
                    f"SELECT * FROM transactions WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT 6",
                    params,
                ).fetchall()
                if not rows:
                    return {
                        "ok": False,
                        "error": "transaction_not_found",
                        "message": "No matching transaction was found to correct.",
                    }
                if len(rows) > 1:
                    candidates = [
                        {
                            "id": r["id"],
                            "tx_type": r["tx_type"],
                            "customer_name": r["customer_name"] or "",
                            "product_name": r["product_name"] or "",
                            "quantity": float(r["quantity"] or 0),
                            "unit": r["unit"] or "",
                            "amount": round(float(r["amount"] or 0), 2),
                            "payment_method": r["payment_method"] or "",
                            "tx_date": r["tx_date"] or "",
                        }
                        for r in rows[:5]
                    ]
                    return {
                        "ok": False,
                        "status": "needs_info",
                        "error": "ambiguous_transaction",
                        "message": "Multiple transactions match. Ask the user to clarify which transaction ID/date/amount to correct.",
                        "candidates": candidates,
                    }
                target = rows[0]

            new_cust_row = None
            if args.new_customer_name:
                new_cust_row = _match_by_alias(conn, "customers", biz["id"], args.new_customer_name)
                if not new_cust_row:
                    return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.new_customer_name}' was not found in this business."}

            # Preview stock feasibility without modifying DB
            tx_meta = {}
            try:
                import json as _json
                tx_meta = _json.loads(target["meta_json"] or "{}")
            except Exception:
                pass
            eff_qty = float(args.new_quantity) if args.new_quantity is not None else float(target["quantity"] or 0)
            eff_method = args.new_payment_method if args.new_payment_method is not None else (target["payment_method"] or "cash")
            eff_unit_price = float(target["unit_price"] or 0)
            if args.new_amount is not None:
                eff_amount = round(float(args.new_amount), 2)
            elif args.new_quantity is not None and eff_unit_price > 0 and target["tx_type"] in {"sale", "dairy_supply", "service_invoice", "purchase"}:
                eff_amount = round(eff_qty * eff_unit_price, 2)
            else:
                eff_amount = round(float(target["amount"] or 0), 2)

            if target["product_id"] and target["tx_type"] in {"sale", "dairy_supply", "service_invoice"} and args.new_quantity is not None:
                prod_row = conn.execute("SELECT stock_qty, is_service, name, unit FROM products WHERE id = ? AND business_id = ?", (target["product_id"], biz["id"])).fetchone()
                if prod_row and not prod_row["is_service"]:
                    old_delta = float(tx_meta.get("stock_delta") or 0.0)
                    new_delta = -eff_qty
                    if round(float(prod_row["stock_qty"]) + (new_delta - old_delta), 3) < 0:
                        return {
                            "ok": False,
                            "error": "insufficient_stock",
                            "message": f"Not enough stock for {prod_row['name']} (available: {prod_row['stock_qty']:g} {prod_row['unit']}).",
                        }

            before_preview = {
                "tx_id": target["id"],
                "tx_type": target["tx_type"],
                "customer_name": target["customer_name"] or "",
                "product_name": target["product_name"] or "",
                "quantity": float(target["quantity"] or 0),
                "unit": target["unit"] or "",
                "amount": round(float(target["amount"] or 0), 2),
                "payment_method": target["payment_method"] or "",
            }
            after_preview = {
                "tx_id": target["id"],
                "tx_type": target["tx_type"],
                "customer_name": new_cust_row["name"] if new_cust_row else (target["customer_name"] or ""),
                "product_name": target["product_name"] or "",
                "quantity": eff_qty,
                "unit": target["unit"] or "",
                "amount": eff_amount,
                "payment_method": eff_method,
            }
            changes: Dict[str, Any] = {"reason": args.reason}
            if args.new_quantity is not None:
                changes["new_quantity"] = float(args.new_quantity)
            if args.new_amount is not None:
                changes["new_amount"] = round(float(args.new_amount), 2)
            if args.new_payment_method is not None:
                changes["new_payment_method"] = args.new_payment_method
            if new_cust_row is not None:
                changes["new_customer_id"] = int(new_cust_row["id"])
                changes["new_customer_name"] = str(new_cust_row["name"])

        return {
            "ok": True,
            "status": "confirm_required",
            "requires_confirmation": True,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "before": before_preview,
            "after": after_preview,
            "confirmation_action": {
                "action": "correct_transaction",
                "tx_id": int(target["id"]),
                "tx_type": str(target["tx_type"]),
                "changes": changes,
                "before": before_preview,
                "after": after_preview,
                "label": f"Update #{target['id']} ({target['tx_type']})",
            },
        }

    def _request_delete_product(self, ctx: ToolContext, biz: Dict[str, Any], args: DeleteProductArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "archiving products")
        if blocked:
            return blocked
        if args.product_id is None and not (args.product_name and args.product_name.strip()):
            return {"ok": False, "status": "needs_info", "error": "missing_product", "message": "Please specify which product you want to archive."}
        with db_session() as conn:
            if args.product_id is not None:
                prod = conn.execute(
                    "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
                    (args.product_id, biz["id"]),
                ).fetchone()
                prod = dict(prod) if prod else None
            else:
                prod = _match_by_alias(conn, "products", biz["id"], args.product_name or "")
            if not prod:
                return {"ok": False, "error": "product_not_found", "message": "Product was not found in this business."}
            open_reorders = int(
                conn.execute(
                    "SELECT COUNT(*) FROM reorder_items WHERE business_id = ? AND product_id = ? AND status = 'open'",
                    (biz["id"], prod["id"]),
                ).fetchone()[0]
            )
        stock_qty = float(prod.get("stock_qty") or 0)
        unit = prod.get("unit") or "unit"
        return {
            "ok": True,
            "status": "confirm_required",
            "requires_confirmation": True,
            "product_name": prod["name"],
            "stock_qty": stock_qty,
            "unit": unit,
            "open_reorders": open_reorders,
            "confirmation_action": {
                "action": "delete_product",
                "product_id": int(prod["id"]),
                "product_name": prod["name"],
                "stock_qty": stock_qty,
                "unit": unit,
                "open_reorders": open_reorders,
                "label": f"Archive {prod['name']}",
            },
        }

    def _request_delete_customer(self, ctx: ToolContext, biz: Dict[str, Any], args: CustomerLookupArgs) -> Dict[str, Any]:
        with db_session() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
        if not cust:
            return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found."}
        return {
            "ok": True,
            "status": "confirm_required",
            "requires_confirmation": True,
            "confirmation_action": {
                "action": "delete_customer",
                "customer_id": cust["id"],
                "customer_name": cust["name"],
                "label": f"Remove {cust['name']}",
            },
        }

    def _request_logout(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        return {
            "ok": True,
            "status": "confirm_required",
            "requires_confirmation": True,
            "confirmation_action": {"action": "logout", "label": "Log Out"},
        }

    def _switch_language(self, ctx: ToolContext, biz: Dict[str, Any], args: SwitchLanguageArgs) -> Dict[str, Any]:
        return {"ok": True, "language": args.language, "control_action": f"set_lang:{args.language}"}

    def _end_voice_session(self, ctx: ToolContext, biz: Dict[str, Any], args: EmptyArgs) -> Dict[str, Any]:
        return {"ok": True, "control_action": "stop_listening"}

    # ---------------- PHASE B2 TOOLS: TASKS, BOOKINGS, DAIRY, BATCHES, NAV ----------------

    def _resolve_task(self, business_id: int, args: TaskLookupArgs, *, target_status: Optional[str] = None) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if args.task_id is None and not (args.title and args.title.strip()):
            return None, {
                "ok": False,
                "status": "needs_info",
                "error": "missing_task",
                "message": "Please specify which task (by title or ID).",
            }
        tasks = list_tasks_service(business_id, status=target_status, limit=100)
        if args.task_id is not None:
            for t in tasks:
                if int(t["id"]) == int(args.task_id):
                    return t, None
            all_tasks = list_tasks_service(business_id, limit=200)
            for t in all_tasks:
                if int(t["id"]) == int(args.task_id):
                    return t, None
            return None, {"ok": False, "error": "task_not_found", "message": f"Task #{args.task_id} was not found in this business."}

        needle = normalize_devanagari(args.title or "").lower().strip()
        exact = [t for t in tasks if (t.get("title") or "").lower().strip() == needle]
        matches = exact if exact else [t for t in tasks if needle in (t.get("title") or "").lower()]
        if not matches:
            return None, {"ok": False, "error": "task_not_found", "message": f"No matching task found for '{args.title}'."}
        if len(matches) > 1:
            return None, {
                "ok": False,
                "status": "needs_info",
                "error": "ambiguous_task",
                "message": "Multiple tasks match. Ask the user to clarify which task to update.",
                "candidates": [{"id": m["id"], "title": m["title"], "status": m["status"]} for m in matches[:5]],
            }
        return matches[0], None

    def _create_task(self, ctx: ToolContext, biz: Dict[str, Any], args: CreateTaskArgs) -> Dict[str, Any]:
        task = create_task_service(
            business_id=biz["id"],
            user_id=ctx.user_id,
            title=args.title,
            description=args.description,
            source=ctx.source,
        )
        return {
            "ok": True,
            "status": "committed",
            "task": {
                "id": task["id"],
                "title": task["title"],
                "status": task["status"],
                "description": task.get("description") or "",
            },
            "refresh_dashboard": True,
        }

    def _list_tasks(self, ctx: ToolContext, biz: Dict[str, Any], args: ListTasksArgs) -> Dict[str, Any]:
        items = list_tasks_service(biz["id"], status=args.status, limit=args.limit)
        trimmed = [
            {
                "id": t["id"],
                "title": t["title"],
                "status": t["status"],
                "description": t.get("description") or "",
            }
            for t in items
        ]
        return {"ok": True, "count": len(trimmed), "items": trimmed}

    def _complete_task(self, ctx: ToolContext, biz: Dict[str, Any], args: TaskLookupArgs) -> Dict[str, Any]:
        task, err = self._resolve_task(biz["id"], args, target_status="pending")
        if err:
            return err
        assert task is not None
        if task["status"] == "completed":
            return {
                "ok": True,
                "status": "already_recorded",
                "task": {"id": task["id"], "title": task["title"], "status": "completed"},
                "message": f"Task '{task['title']}' is already marked completed.",
            }
        updated = complete_task_service(business_id=biz["id"], user_id=ctx.user_id, task_id=task["id"], source=ctx.source)
        return {
            "ok": True,
            "status": "committed",
            "task": {"id": updated["id"], "title": updated["title"], "status": updated["status"]},
            "refresh_dashboard": True,
        }

    def _reopen_task(self, ctx: ToolContext, biz: Dict[str, Any], args: TaskLookupArgs) -> Dict[str, Any]:
        task, err = self._resolve_task(biz["id"], args, target_status="completed")
        if err:
            return err
        assert task is not None
        if task["status"] == "pending":
            return {
                "ok": True,
                "status": "already_recorded",
                "task": {"id": task["id"], "title": task["title"], "status": "pending"},
                "message": f"Task '{task['title']}' is already pending.",
            }
        updated = reopen_task_service(business_id=biz["id"], user_id=ctx.user_id, task_id=task["id"], source=ctx.source)
        return {
            "ok": True,
            "status": "committed",
            "task": {"id": updated["id"], "title": updated["title"], "status": updated["status"]},
            "refresh_dashboard": True,
        }

    def _create_booking(self, ctx: ToolContext, biz: Dict[str, Any], args: CreateBookingArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "service_bookings", "creating service bookings")
        if blocked:
            return blocked
        try:
            date.fromisoformat(args.scheduled_date)
        except ValueError:
            return {"ok": False, "error": "invalid_date", "message": "scheduled_date must be in YYYY-MM-DD format."}
        with atomic_transaction() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.client_name)
            cid = cust["id"] if cust else None
            cname = cust["name"] if cust else args.client_name.strip()
            cur = conn.execute(
                """
                INSERT INTO service_bookings (business_id, customer_id, client_name, service_name, scheduled_date, scheduled_time, amount, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    biz["id"], cid, cname, args.service_name.strip(),
                    args.scheduled_date, args.scheduled_time.strip() or "10:00",
                    args.amount, args.notes.strip(),
                ),
            )
            bid = cur.lastrowid
            write_audit_log(
                conn,
                business_id=biz["id"],
                user_id=ctx.user_id,
                entity_type="booking",
                entity_id=bid,
                action="create_booking",
                summary=f"Booked {args.service_name.strip()} for {cname} on {args.scheduled_date}",
                source=ctx.source,
            )
        return {
            "ok": True,
            "status": "committed",
            "booking": {
                "id": bid,
                "client_name": cname,
                "service_name": args.service_name.strip(),
                "scheduled_date": args.scheduled_date,
                "scheduled_time": args.scheduled_time.strip() or "10:00",
                "amount": round(float(args.amount), 2),
                "status": "scheduled",
            },
            "refresh_dashboard": True,
        }

    def _list_bookings(self, ctx: ToolContext, biz: Dict[str, Any], args: ListBookingsArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "service_bookings", "listing service bookings")
        if blocked:
            return blocked
        with db_session() as conn:
            if args.status:
                rows = conn.execute(
                    """
                    SELECT id, client_name, service_name, scheduled_date, scheduled_time, amount, status
                    FROM service_bookings
                    WHERE business_id = ? AND status = ?
                    ORDER BY scheduled_date DESC, id DESC LIMIT ?
                    """,
                    (biz["id"], args.status, args.limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, client_name, service_name, scheduled_date, scheduled_time, amount, status
                    FROM service_bookings
                    WHERE business_id = ?
                    ORDER BY scheduled_date DESC, id DESC LIMIT ?
                    """,
                    (biz["id"], args.limit),
                ).fetchall()
        items = [dict(r) for r in rows]
        return {"ok": True, "count": len(items), "items": items}

    def _record_dairy_supply(self, ctx: ToolContext, biz: Dict[str, Any], args: RecordDairySupplyArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "dairy_supply", "recording dairy supplies")
        if blocked:
            return blocked
        if args.supply_date:
            try:
                date.fromisoformat(args.supply_date)
            except ValueError:
                return {"ok": False, "error": "invalid_date", "message": "supply_date must be in YYYY-MM-DD format."}
        with db_session() as conn:
            cust = _match_by_alias(conn, "customers", biz["id"], args.customer_name)
            prod = _match_by_alias(conn, "products", biz["id"], args.product_name) if args.product_name else None
        if not cust:
            return {"ok": False, "error": "customer_not_found", "message": f"Customer '{args.customer_name}' was not found in this business."}
        if args.product_name and not prod:
            return {"ok": False, "error": "product_not_found", "message": f"Product '{args.product_name}' was not found in this business."}
        tx = record_transaction(
            business_id=biz["id"],
            user_id=ctx.user_id,
            tx_type="dairy_supply",
            customer_id=cust["id"],
            product_id=prod["id"] if prod else None,
            product_name=prod["name"] if prod else (cust.get("daily_supply_item") or "Milk"),
            quantity=args.quantity,
            tx_date=args.supply_date,
            payment_method="monthly_bill",
            source=ctx.source,
            idempotency_key=ctx.idempotency_key,
        )
        is_dup = bool(tx.get("deduplicated"))
        return {
            "ok": True,
            "status": "already_recorded" if is_dup else "committed",
            "deduplicated": is_dup,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "transaction": _strip_tx_fields(tx),
            "refresh_dashboard": not is_dup,
        }

    def _list_dairy_supplies(self, ctx: ToolContext, biz: Dict[str, Any], args: ListDairySuppliesArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "dairy_supply", "listing dairy supplies")
        if blocked:
            return blocked
        target_month = args.month or date.today().strftime("%Y-%m")
        with db_session() as conn:
            logs = conn.execute(
                """
                SELECT ds.id, c.name AS customer_name, ds.product_name, ds.quantity, ds.unit, ds.total_amount, ds.supply_date, ds.status
                FROM dairy_supplies ds
                JOIN customers c ON c.id = ds.customer_id
                WHERE ds.business_id = ? AND ds.billing_month = ? AND ds.status != 'skipped'
                ORDER BY ds.supply_date DESC, ds.id DESC LIMIT ?
                """,
                (biz["id"], target_month, args.limit),
            ).fetchall()
        items = [dict(r) for r in logs]
        total_qty = round(sum(float(i.get("quantity") or 0) for i in items), 2)
        total_amt = round(sum(float(i.get("total_amount") or 0) for i in items), 2)
        return {"ok": True, "month": target_month, "count": len(items), "total_qty": total_qty, "total_amount": total_amt, "items": items}

    def _request_update_product(self, ctx: ToolContext, biz: Dict[str, Any], args: UpdateProductArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "inventory", "updating products")
        if blocked:
            return blocked
        if args.unit_price is None and args.cost_price is None and args.reorder_level is None:
            return {
                "ok": False,
                "status": "needs_info",
                "error": "no_fields",
                "message": "Please specify the new unit_price, cost_price, or reorder_level to update.",
            }
        if args.product_id is None and not (args.product_name and args.product_name.strip()):
            return {
                "ok": False,
                "status": "needs_info",
                "error": "missing_product",
                "message": "Please specify which product you want to update.",
            }
        with db_session() as conn:
            if args.product_id is not None:
                row = conn.execute(
                    "SELECT * FROM products WHERE id = ? AND business_id = ? AND is_active = 1",
                    (args.product_id, biz["id"]),
                ).fetchone()
                prod = dict(row) if row else None
            else:
                prod = _match_by_alias(conn, "products", biz["id"], args.product_name or "")
            if not prod:
                return {"ok": False, "error": "product_not_found", "message": "Product was not found in this business."}

        changes: Dict[str, float] = {}
        before: Dict[str, float] = {}
        after: Dict[str, float] = {}
        for field in ("unit_price", "cost_price", "reorder_level"):
            new_val = getattr(args, field)
            if new_val is not None:
                changes[field] = round(float(new_val), 2)
                before[field] = round(float(prod.get(field) or 0), 2)
                after[field] = round(float(new_val), 2)

        return {
            "ok": True,
            "status": "confirm_required",
            "requires_confirmation": True,
            "currency_symbol": biz.get("currency_symbol", "₹"),
            "product_name": prod["name"],
            "before": before,
            "after": after,
            "confirmation_action": {
                "action": "update_product",
                "product_id": int(prod["id"]),
                "product_name": prod["name"],
                "changes": changes,
                "before": before,
                "after": after,
                "label": f"Update {prod['name']}",
            },
        }

    def _get_expiring_batches(self, ctx: ToolContext, biz: Dict[str, Any], args: ExpiringBatchesArgs) -> Dict[str, Any]:
        blocked = self._feature_disabled(biz, "batch_expiry", "checking expiring batches")
        if blocked:
            return blocked
        today = date.today()
        cutoff = (today + timedelta(days=args.days_ahead)).isoformat()
        with db_session() as conn:
            rows = conn.execute(
                """
                SELECT id, name, batch_number, expiry_date, stock_qty, unit
                FROM products
                WHERE business_id = ? AND is_active = 1 AND expiry_date != '' AND expiry_date <= ?
                ORDER BY expiry_date ASC LIMIT 25
                """,
                (biz["id"], cutoff),
            ).fetchall()
        items: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                days_left = (date.fromisoformat(d["expiry_date"]) - today).days
            except ValueError:
                days_left = None
            d["days_remaining"] = days_left
            items.append(d)
        return {"ok": True, "days_ahead": args.days_ahead, "count": len(items), "items": items}

    def _navigate_to_section(self, ctx: ToolContext, biz: Dict[str, Any], args: NavigateArgs) -> Dict[str, Any]:
        section = args.section
        if section in {"settings", "back"}:
            return {"ok": True, "status": "ok", "navigate": section}
        cfg = get_business_module_config(str(biz.get("business_type") or "other"))
        allowed_nav = {item["id"] for item in (cfg.get("nav") or [])}
        if section not in allowed_nav:
            return {
                "ok": False,
                "error": "feature_disabled",
                "feature": section,
                "business_type": str(biz.get("business_type") or "other"),
                "message": f"Section '{section}' is not available for {biz.get('business_type', 'this')} businesses.",
            }
        return {"ok": True, "status": "ok", "navigate": section}


tool_registry = BusinessToolRegistry()
