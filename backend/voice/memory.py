"""Deterministic, SQLite-backed conversational memory helpers (Phase 7).

Design principles:
- Zero extra LLM calls on normal voice turns (0ms API overhead).
- Strict PII minimization: never stores phone, email, address, notes, or raw DB blobs.
- Bounded size: rolling summary <= MAX_SUMMARY_CHARS, pinned facts capped.
- Live DB tool results ALWAYS override older memory/summary facts.
- Persists pending confirmations safely; reconnection NEVER auto-executes them.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from backend.database.connection import db_session
from backend.services.business_config import format_money
from backend.voice.language import localized

MAX_SUMMARY_CHARS = 900
MAX_RECENT_TXS = 5
MAX_USER_SNIPPET_CHARS = 70
MAX_LIST_NAMES = 5


def compact_tool_trace(tool_name: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Extract a minimal, non-PII structured trace from a validated tool result."""
    if not isinstance(result, dict):
        return {"tool": tool_name, "status": "ok"}

    status = str(result.get("status") or ("ok" if result.get("ok") else "error"))
    trace: Dict[str, Any] = {"tool": tool_name, "status": status}
    if result.get("deduplicated") is True:
        trace["deduplicated"] = True
    if result.get("error"):
        trace["error"] = str(result["error"])

    tx = result.get("transaction") if isinstance(result.get("transaction"), dict) else None
    reverted = result.get("reverted") if isinstance(result.get("reverted"), dict) else None
    cust = result.get("customer") if isinstance(result.get("customer"), dict) else None

    if tx:
        for k in ("id", "tx_type", "amount", "customer_name", "product_name", "quantity", "unit", "payment_method", "tx_date"):
            val = tx.get(k)
            if val not in (None, "", 0):
                trace["tx_id" if k == "id" else k] = val
    elif reverted:
        for k in ("id", "tx_type", "amount", "customer_name", "product_name"):
            val = reverted.get(k)
            if val not in (None, "", 0):
                trace["reverted_" + k] = val

    if cust:
        if cust.get("name"):
            trace["customer_name"] = str(cust["name"])
        if "balance_due" in cust:
            trace["balance_due"] = round(float(cust["balance_due"] or 0), 2)

    if "remaining_balance" in result:
        trace["remaining_balance"] = round(float(result["remaining_balance"] or 0), 2)
    if "stock_after" in result:
        trace["stock_after"] = float(result["stock_after"] or 0)
    if result.get("product_name") and "product_name" not in trace:
        trace["product_name"] = str(result["product_name"])
    if result.get("unit") and "unit" not in trace:
        trace["unit"] = str(result["unit"])
    if result.get("name") and tool_name in {"add_product", "add_customer"}:
        trace["name"] = str(result["name"])
        if tool_name == "add_customer":
            trace["customer_name"] = str(result["name"])
        else:
            trace["product_name"] = str(result["name"])
    if tool_name in {"add_customer", "update_customer"} and "phone_saved" in result:
        trace["phone_saved"] = bool(result["phone_saved"])
    if tool_name == "update_customer" and result.get("customer_name"):
        trace["customer_name"] = str(result["customer_name"])
    if tool_name in {"get_today_summary", "get_yesterday_sales", "get_monthly_performance"}:
        for k in ("today_sales", "today_orders", "today_expenses", "estimated_today_profit", "sales", "orders", "month_revenue", "month_expenses", "month_profit_est", "outstanding_balances"):
            if k in result:
                trace[k] = result[k]
    if tool_name in {"get_low_stock_items", "prepare_reorder_list"}:
        items = result.get("items") or []
        trace["count"] = int(result.get("count", len(items)))
        names = [str(i.get("name") or i.get("product_name") or "") for i in items[:MAX_LIST_NAMES] if i.get("name") or i.get("product_name")]
        if names:
            trace["items"] = names
    if tool_name == "search_transactions":
        items = result.get("items") or []
        trace["count"] = int(result.get("count", len(items)))
        compact_items = []
        for it in items[:3]:
            compact_items.append(
                {
                    k: it[k]
                    for k in ("tx_type", "amount", "customer_name", "product_name", "tx_date")
                    if it.get(k) not in (None, "", 0)
                }
            )
        if compact_items:
            trace["items"] = compact_items
    if tool_name == "switch_language" and result.get("language"):
        trace["language"] = str(result["language"])
    if result.get("requires_confirmation") and isinstance(result.get("confirmation_action"), dict):
        ca = result["confirmation_action"]
        trace["action"] = str(ca.get("action") or "")
        if ca.get("tx_id") is not None:
            trace["tx_id"] = int(ca["tx_id"])
        if ca.get("customer_name"):
            trace["customer_name"] = str(ca["customer_name"])
        if ca.get("product_name"):
            trace["product_name"] = str(ca["product_name"])
        if ca.get("stock_qty") is not None:
            trace["stock_qty"] = float(ca["stock_qty"])
        if ca.get("unit"):
            trace["unit"] = str(ca["unit"])
        if isinstance(result.get("before"), dict):
            trace["before"] = result["before"]
        if isinstance(result.get("after"), dict):
            trace["after"] = result["after"]

    return trace


def format_tool_trace_tag(traces: List[Dict[str, Any]]) -> str:
    """Format compact tool traces as a single bracketed metadata tag for history replay."""
    if not traces:
        return ""
    parts: List[str] = []
    for tr in traces[:6]:
        tool = tr.get("tool", "tool")
        kv: List[str] = [str(tr.get("status", "ok"))]
        if tr.get("customer_name"):
            kv.append(f"cust={tr['customer_name']}")
        if tr.get("product_name"):
            kv.append(f"prod={tr['product_name']}")
        if tr.get("quantity") is not None:
            unit = f" {tr['unit']}" if tr.get("unit") else ""
            kv.append(f"qty={tr['quantity']:g}{unit}")
        if tr.get("amount") is not None:
            kv.append(f"amt={tr['amount']}")
        if tr.get("payment_method"):
            kv.append(f"pay={tr['payment_method']}")
        if tr.get("remaining_balance") is not None:
            kv.append(f"bal={tr['remaining_balance']}")
        elif tr.get("balance_due") is not None:
            kv.append(f"bal={tr['balance_due']}")
        if tr.get("stock_after") is not None:
            kv.append(f"stock={tr['stock_after']:g}")
        if tr.get("today_sales") is not None:
            kv.append(f"today_sales={tr['today_sales']}")
        if tr.get("count") is not None:
            kv.append(f"n={tr['count']}")
        if tr.get("error"):
            kv.append(f"err={tr['error']}")
        if tr.get("tx_id") is not None:
            kv.append(f"tx={tr['tx_id']}")
        if "phone_saved" in tr:
            kv.append(f"phone_saved={bool(tr['phone_saved'])}")
        parts.append(f"{tool}({', '.join(kv)})")
    return f"[tools: {'; '.join(parts)}]"


def update_memory_facts(
    prev_facts: Optional[Dict[str, Any]],
    traces: List[Dict[str, Any]],
    *,
    lang: str,
    pending_confirmation: Optional[Dict[str, Any]],
    clear_pending_confirmation: bool = False,
) -> Dict[str, Any]:
    """Deterministically merge verified tool facts into bounded session memory."""
    facts: Dict[str, Any] = dict(prev_facts or {})
    facts["lang"] = lang
    recent_txs: List[Dict[str, Any]] = list(facts.get("recent_transactions") or [])

    for tr in traces:
        cust = tr.get("customer_name")
        if cust:
            facts["active_customer"] = str(cust)

        prod = tr.get("product_name")
        if prod:
            last_prod: Dict[str, Any] = {"name": str(prod)}
            if tr.get("quantity") is not None:
                last_prod["quantity"] = tr["quantity"]
            if tr.get("unit"):
                last_prod["unit"] = tr["unit"]
            facts["last_product"] = last_prod

        status = tr.get("status")
        if status == "needs_info":
            facts["pending_info"] = {
                "tool": tr.get("tool", ""),
                "error": tr.get("error", ""),
            }
        elif status in {"committed", "already_recorded"}:
            facts.pop("pending_info", None)

        if status == "committed" and tr.get("tx_id") is not None:
            entry = {
                k: tr[k]
                for k in ("tx_id", "tx_type", "amount", "customer_name", "product_name", "payment_method", "remaining_balance")
                if tr.get(k) not in (None, "")
            }
            recent_txs = [t for t in recent_txs if t.get("tx_id") != entry.get("tx_id")]
            recent_txs.append(entry)
            recent_txs = recent_txs[-MAX_RECENT_TXS:]

    if recent_txs:
        facts["recent_transactions"] = recent_txs

    if clear_pending_confirmation:
        facts.pop("pending_confirmation", None)
    elif pending_confirmation:
        # Persist only minimal confirmation metadata (reconnection NEVER auto-executes this).
        facts["pending_confirmation"] = {
            k: pending_confirmation[k]
            for k in (
                "action", "customer_id", "customer_name", "product_id", "product_name",
                "stock_qty", "unit", "open_reorders", "tx_id", "tx_type", "changes",
                "before", "after", "label", "user_id", "business_id", "created_at", "expires_at",
            )
            if k in pending_confirmation
        }

    return facts


def _summarize_row(row: Dict[str, Any]) -> str:
    role = row.get("role") or ""
    if role == "assistant":
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except Exception:
            payload = {}
        traces = payload.get("tool_traces") or []
        if traces:
            return f"A: {format_tool_trace_tag(traces)}"
        txt = (row.get("text") or "").strip().replace("\n", " ")
        if txt:
            return f"A: {txt[:MAX_USER_SNIPPET_CHARS]}"
        return ""
    if role == "user":
        txt = (row.get("text") or "").strip().replace("\n", " ")
        if txt:
            return f"U: {txt[:MAX_USER_SNIPPET_CHARS]}"
    return ""


def update_rolling_summary(
    session_id: int,
    business_id: int,
    *,
    keep_rows_count: int,
    existing_summary: str,
    existing_last_msg_id: int,
) -> Tuple[str, int]:
    """Deterministically fold aged-out messages (past keep_rows_count) into a compact summary."""
    with db_session() as conn:
        recent_rows = conn.execute(
            """
            SELECT id FROM voice_messages
            WHERE session_id = ? AND business_id = ? AND role IN ('user', 'assistant')
            ORDER BY id DESC LIMIT ?
            """,
            (session_id, business_id, keep_rows_count),
        ).fetchall()
        if len(recent_rows) < keep_rows_count:
            return existing_summary, existing_last_msg_id

        oldest_kept_id = min(int(r["id"]) for r in recent_rows)
        aged_rows = conn.execute(
            """
            SELECT id, role, text, intent, payload_json FROM voice_messages
            WHERE session_id = ? AND business_id = ? AND role IN ('user', 'assistant')
              AND id > ? AND id < ?
            ORDER BY id ASC
            """,
            (session_id, business_id, existing_last_msg_id, oldest_kept_id),
        ).fetchall()

    if not aged_rows:
        return existing_summary, existing_last_msg_id

    lines = [ln for ln in (existing_summary or "").splitlines() if ln.strip()]
    new_last = existing_last_msg_id
    for r in aged_rows:
        new_last = max(new_last, int(r["id"]))
        piece = _summarize_row(dict(r))
        if piece:
            lines.append(piece)

    # Keep the newest lines within MAX_SUMMARY_CHARS
    kept: List[str] = []
    total_len = 0
    for ln in reversed(lines):
        add = len(ln) + (1 if kept else 0)
        if total_len + add > MAX_SUMMARY_CHARS:
            break
        kept.append(ln)
        total_len += add
    kept.reverse()
    return "\n".join(kept), new_last


def format_memory_context_block(summary: str, facts: Dict[str, Any]) -> str:
    """Render a compact, safe memory block for the system prompt."""
    sections: List[str] = []
    fact_lines: List[str] = []
    if facts.get("active_customer"):
        fact_lines.append(f"- active_customer: {facts['active_customer']}")
    lp = facts.get("last_product")
    if isinstance(lp, dict) and lp.get("name"):
        qty = f" ({lp['quantity']:g} {lp.get('unit', '')})" if lp.get("quantity") is not None else ""
        fact_lines.append(f"- last_product: {lp['name']}{qty}")
    if facts.get("pending_info"):
        pi = facts["pending_info"]
        fact_lines.append(f"- pending_info: {pi.get('tool', '')} ({pi.get('error', '')})")
    if facts.get("pending_confirmation"):
        pc = facts["pending_confirmation"]
        fact_lines.append(f"- pending_confirmation: {pc.get('label') or pc.get('action', '')} (awaiting explicit user confirmation)")
    rtx = facts.get("recent_transactions") or []
    if rtx:
        items = []
        for t in rtx[-MAX_RECENT_TXS:]:
            bits = [str(t.get("tx_type", "tx"))]
            if t.get("tx_id") is not None:
                bits.append(f"#{t['tx_id']}")
            if t.get("customer_name"):
                bits.append(str(t["customer_name"]))
            if t.get("amount") is not None:
                bits.append(str(t["amount"]))
            if t.get("remaining_balance") is not None:
                bits.append(f"bal={t['remaining_balance']}")
            items.append(" ".join(bits))
        fact_lines.append(f"- recent_txs: {'; '.join(items)}")

    if fact_lines:
        sections.append("Pinned session facts:\n" + "\n".join(fact_lines))
    if (summary or "").strip():
        sections.append("Earlier session summary:\n" + summary.strip())

    if not sections:
        return ""
    return (
        "\n\nSESSION MEMORY (historical context for this business/session only — "
        "always trust live tool results over older memory facts):\n"
        + "\n".join(sections)
    )


def synthesize_tool_round_reply(traces: List[Dict[str, Any]], lang: str, fallback_sym: str = "₹") -> str:
    """Produce a concise, verified deterministic reply when MAX_TOOL_ROUNDS finishes without model text."""
    if not traces:
        return localized(
            lang,
            en="I checked your request, please try rephrasing slightly.",
            hi="मैंने आपका अनुरोध जाँचा। कृपया थोड़ा स्पष्ट करके दोबारा बोलें।",
            hinglish="Maine check kiya, kripya thoda clear karke dobara bolein.",
        )

    sym = fallback_sym or "₹"
    # Prefer the most significant action/read trace from the end
    tr = traces[-1]
    tool = tr.get("tool", "")
    status = tr.get("status", "ok")

    if status == "needs_info" and tr.get("error") == "missing_payment_method":
        return localized(
            lang,
            en="Was this sale paid by cash or credit?",
            hi="क्या यह बिक्री नकद थी या उधार?",
            hinglish="Ye sale cash thi ya credit?",
        )

    if status == "needs_info" and tr.get("error") == "ambiguous_transaction":
        return localized(
            lang,
            en="Multiple matching transactions were found. Which date, customer, or amount do you want to correct?",
            hi="कई मिलते-जुलते लेनदेन मिले हैं। आप किस तारीख, ग्राहक या राशि वाला लेनदेन सही करना चाहते हैं?",
            hinglish="Kai matching transactions mile hain. Aap kaunsi date, customer ya amount wala transaction correct karna chahte hain?",
        )

    if status == "confirm_required" and tool == "request_delete_product":
        pname = tr.get("product_name") or "product"
        stk = f"{float(tr.get('stock_qty') or 0):g} {tr.get('unit', '')}".strip()
        return localized(
            lang,
            en=f"Please confirm before archiving {pname} (remaining stock: {stk}). Past sales will be preserved.",
            hi=f"{pname} (शेष स्टॉक: {stk}) को सक्रिय सूची से हटाने से पहले कृपया पुष्टि करें। पुरानी बिक्री सुरक्षित रहेगी।",
            hinglish=f"{pname} (baki stock: {stk}) ko archive karne se pehle please confirm karein. Purani sales safe rahengi.",
        )

    if status == "confirm_required" and tool == "request_correct_transaction":
        tid = tr.get("tx_id") or ""
        return localized(
            lang,
            en=f"Please confirm before I update transaction #{tid}.",
            hi=f"लेनदेन #{tid} में बदलाव करने से पहले कृपया पुष्टि करें।",
            hinglish=f"Transaction #{tid} update karne se pehle please confirm karein.",
        )

    if tool == "get_today_summary" and status == "ok":
        sales = format_money(float(tr.get("today_sales") or 0), sym)
        orders = int(tr.get("today_orders") or 0)
        return localized(
            lang,
            en=f"Today's sales total {sales} across {orders} orders.",
            hi=f"आज की कुल बिक्री {sales} ({orders} ऑर्डर) रही।",
            hinglish=f"Aaj ki total sales {sales} ({orders} orders) hai.",
        )

    if tool == "get_low_stock_items" and status == "ok":
        cnt = int(tr.get("count") or 0)
        names = ", ".join(tr.get("items") or [])
        if cnt == 0:
            return localized(lang, en="No products are running low right now.", hi="अभी कोई भी सामान कम स्टॉक में नहीं है।", hinglish="Abhi koi product low stock mein nahi hai.")
        return localized(
            lang,
            en=f"{cnt} products are running low: {names}.",
            hi=f"{cnt} प्रोडक्ट कम स्टॉक में हैं: {names}।",
            hinglish=f"{cnt} products low stock mein hain: {names}.",
        )

    if tool == "get_customer_balance" and status == "ok":
        cname = tr.get("customer_name", "Customer")
        bal = format_money(float(tr.get("balance_due") or 0), sym)
        return localized(
            lang,
            en=f"{cname} currently owes {bal}.",
            hi=f"{cname} के खाते में अभी {bal} बकाया है।",
            hinglish=f"{cname} par abhi {bal} baki hai.",
        )

    if tool == "search_transactions" and status == "ok":
        cnt = int(tr.get("count") or 0)
        return localized(
            lang,
            en=f"I found {cnt} matching transactions.",
            hi=f"{cnt} मिलते-जुलते लेनदेन मिले।",
            hinglish=f"{cnt} matching transactions mile.",
        )

    if status == "committed":
        if tool == "record_payment":
            amt = format_money(float(tr.get("amount") or 0), sym)
            cname = tr.get("customer_name", "")
            bal = format_money(float(tr.get("remaining_balance") or 0), sym)
            return localized(
                lang,
                en=f"Recorded {amt} payment from {cname}. Remaining balance is {bal}.",
                hi=f"{cname} से {amt} का भुगतान दर्ज हो गया। अब बकाया {bal} है।",
                hinglish=f"{cname} ka {amt} payment record ho gaya. Ab baki {bal} hai.",
            )
        if tool == "record_sale":
            amt = format_money(float(tr.get("amount") or 0), sym)
            return localized(
                lang,
                en=f"Sale of {amt} has been recorded.",
                hi=f"{amt} की बिक्री दर्ज कर दी गई है।",
                hinglish=f"{amt} ki sale record ho gayi hai.",
            )
        if tool == "adjust_inventory":
            pname = tr.get("product_name", "item")
            stock = f"{float(tr.get('stock_after') or 0):g} {tr.get('unit', '')}".strip()
            return localized(
                lang,
                en=f"Updated {pname}. Current stock is {stock}.",
                hi=f"{pname} का स्टॉक अपडेट हो गया। अब कुल स्टॉक {stock} है।",
                hinglish=f"{pname} ka stock update ho gaya. Total stock {stock} hai.",
            )

    if tr.get("error"):
        return localized(
            lang,
            en="I couldn't complete that step with the current details. Could you clarify?",
            hi="मौजूदा जानकारी से यह काम पूरा नहीं हो सका। कृपया थोड़ा स्पष्ट करें।",
            hinglish="Current details se ye complete nahi ho saka. Kripya thoda clarify karein.",
        )

    return localized(
        lang,
        en=f"Done checking {tool.replace('_', ' ')}. What would you like to do next?",
        hi="जानकारी जाँच ली गई है। आगे क्या करना है?",
        hinglish="Check kar liya hai. Aage kya karna hai?",
    )
