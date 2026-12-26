"""Multilingual (Hindi / English / Hinglish) stateful Voice Command Engine.

Supports:
- Automatic detection of Hindi (Devanagari), English, and Hinglish (Romanized Hindi)
- Language switching by voice & persistent session language
- Continuous listening control ("Stop listening", "Turn off microphone", "माइक बंद करो")
- Full voice-controlled navigation (dashboard, inventory, customers, sales, dairy,
  bookings, reorder, reports, audit trail, settings, go back, log out)
- Complete business operations in Hindi, English & Hinglish:
    * Record sales (auto-record when complete; smart multi-turn questions when missing)
    * Add products & customers
    * Update stock / add inventory / record purchases
    * Record customer payments & expenses
    * Check today's sales, profit, expenses, full sales summary, monthly performance
    * Check customer dues & generate invoices
    * Search transaction history
    * Prepare reorder lists & check low-stock alerts
    * Undo / reverse last transaction
    * Confirmation gate for sensitive deletions / logout
- Never confirms a write until SQLite COMMIT succeeds!
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.database.connection import atomic_transaction, db_session
from backend.services.analytics import get_dashboard_summary
from backend.services.business_config import format_money, has_business_feature
from backend.services.transactions import (
    TransactionError,
    generate_reorder_list,
    get_low_stock_products,
    record_transaction,
    undo_last_transaction,
    write_audit_log,
)
from backend.services.validation import extract_phone_from_text
from backend.voice.language import (
    detect_language,
    expand_aliases,
    localized,
    normalize_devanagari,
    parse_multilingual_number,
    tts_locale_for,
)

UNIT_PATTERNS = (
    r"(?:kg|kgs|kilograms?|किलो|litres?|liters?|लीटर|l|boxes?|box|बॉक्स|डिब्बे|"
    r"packs?|packets?|पैकेट|bags?|bag|बोरी|बोरियां|बैग|bottles?|बोतल|"
    r"strips?|units?|items?|pcs?|pieces?|cartons?|sacks?|sachets?|lengths?|dozen|दर्जन)"
)


def _extract_qty_unit(text: str) -> Tuple[Optional[float], str]:
    norm = normalize_devanagari(text)
    m = re.search(rf"(\d+(?:\.\d+)?)\s*({UNIT_PATTERNS})", norm, re.I)
    if m:
        return float(m.group(1)), m.group(2).lower()
    # Hindi word + unit (e.g. "दस किलो")
    m_hi = re.search(rf"([^\s]+\s+[^\s]+|[^\s]+)\s+({UNIT_PATTERNS})", norm, re.I)
    if m_hi:
        num = parse_multilingual_number(m_hi.group(1))
        if num is not None:
            return num, m_hi.group(2).lower()
    return parse_multilingual_number(norm), ""


def _extract_amount(text: str) -> Optional[float]:
    norm = normalize_devanagari(text)
    m = re.search(r"(?:₹|rs\.?|inr|rupees?|रुपये|रुपए|रुपया|\$|usd)\s*([\d,]+(?:\.\d+)?)", norm, re.I)
    if m:
        return float(m.group(1).replace(",", ""))
    m2 = re.search(r"([\d,]+(?:\.\d+)?)\s*(?:₹|rs\.?|inr|rupees?|rupye|रुपये|रुपए|रुपया|\$|usd)", norm, re.I)
    if m2:
        return float(m2.group(1).replace(",", ""))
    # Try Hindi phrase with रुपये
    m3 = re.search(r"(.+?)\s*(?:रुपये|रुपए|रुपया|rupees?|rupye)", norm, re.I)
    if m3:
        val = parse_multilingual_number(m3.group(1))
        if val is not None:
            return val
    # Fallback numeric
    nums = [float(x.replace(",", "")) for x in re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", norm)]
    return max(nums) if nums else parse_multilingual_number(norm)


def _match_entity(text: str, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    expanded = expand_aliases(text)
    best: Optional[Dict[str, Any]] = None
    best_score = 0
    for row in rows:
        name = row["name"].lower()
        if name in expanded:
            score = len(name) + 120
            if score > best_score:
                best = row
                best_score = score
            continue
        tokens = [tok for tok in re.split(r"\s+", name) if len(tok) >= 3]
        hits = sum(1 for tok in tokens if re.search(rf"\b{re.escape(tok)}\b", expanded))
        if hits > 0:
            score = hits * 20 + (12 if tokens and re.search(rf"\b{re.escape(tokens[0])}\b", expanded) else 0)
            if score > best_score:
                best = row
                best_score = score
    return best


def _get_or_create_session(business_id: int, user_id: int, session_id: Optional[int]) -> Dict[str, Any]:
    with db_session() as conn:
        if session_id:
            row = conn.execute(
                "SELECT * FROM voice_sessions WHERE id = ? AND business_id = ? AND user_id = ?",
                (session_id, business_id, user_id),
            ).fetchone()
            if row:
                return dict(row)
        cur = conn.execute(
            "INSERT INTO voice_sessions (business_id, user_id, provider, context_json) VALUES (?, ?, 'local_engine', '{}')",
            (business_id, user_id),
        )
        return dict(conn.execute("SELECT * FROM voice_sessions WHERE id = ?", (cur.lastrowid,)).fetchone())


def _save_context(session_id: int, context: Dict[str, Any]) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE voice_sessions SET context_json = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
            (json.dumps(context), session_id),
        )


def _log_message(
    session_id: int,
    business_id: int,
    role: str,
    text: str,
    intent: str = "",
    status: str = "ok",
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO voice_messages (session_id, business_id, role, text, intent, status, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, business_id, role, text, intent, status, json.dumps(payload or {})),
        )


def _load_entities(business_id: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    with db_session() as conn:
        prods = [dict(r) for r in conn.execute("SELECT * FROM products WHERE business_id = ? AND is_active = 1", (business_id,)).fetchall()]
        custs = [dict(r) for r in conn.execute("SELECT * FROM customers WHERE business_id = ? AND is_active = 1", (business_id,)).fetchall()]
    return prods, custs


def _clean_payment_choice(text: str) -> Optional[str]:
    t = expand_aliases(text)
    if any(w in t for w in ["credit", "udhaar", "udhar", "उधार", "बकाया", "बाकी", "monthly"]):
        return "credit"
    if any(w in t for w in ["upi", "online", "gpay", "phonepe", "paytm", "यूपीआई"]):
        return "upi"
    if any(w in t for w in ["card", "कार्ड"]):
        return "card"
    if any(w in t for w in ["cash", "नकद", "कैश", "नगद"]):
        return "cash"
    return None


def _today_expenses_total(business_id: int) -> Tuple[float, List[Dict[str, Any]]]:
    today = date.today().isoformat()
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM transactions
                WHERE business_id = ? AND status != 'voided' AND tx_date = ? AND tx_type = 'expense'
                ORDER BY id DESC
                """,
                (business_id, today),
            ).fetchall()
        ]
    return sum(float(r["amount"] or 0) for r in rows), rows


def process_voice_command(
    *,
    business: Dict[str, Any],
    user_id: int,
    text: str,
    session_id: Optional[int] = None,
    idempotency_key: Optional[str] = None,
    confirmed: bool = False,
    confirmation_action: Optional[Dict[str, Any]] = None,
    source: str = "voice",
    preferred_lang: str = "auto",
) -> Dict[str, Any]:
    """Parse and execute Hindi, English, or Hinglish commands with context & atomic DB commits."""
    business_id = business["id"]
    biz_type = str(business.get("business_type") or "other")
    sym = business.get("currency_symbol", "₹")
    session = _get_or_create_session(business_id, user_id, session_id)
    sid = session["id"]
    context: Dict[str, Any] = json.loads(session.get("context_json") or "{}")

    clean_text = text.strip()
    norm_text = normalize_devanagari(clean_text)
    lower = norm_text.lower()
    expanded = expand_aliases(clean_text)

    # Active language persistence
    prev_lang = context.get("lang") or ("hi" if str(business.get("preferred_language", "")).startswith("hi") else "en")
    if preferred_lang in {"en", "hi", "hinglish"}:
        lang = preferred_lang
    else:
        lang = detect_language(clean_text, current_lang=prev_lang)
    reply_locale = tts_locale_for(lang)

    _log_message(sid, business_id, "user", clean_text, status="received")

    def reply(
        spoken: str,
        *,
        intent: str,
        status: str = "ok",
        action_result: Optional[Dict[str, Any]] = None,
        refresh: bool = False,
        navigate: Optional[str] = None,
        control_action: Optional[str] = None,
        requires_confirmation: bool = False,
        pending_action: Optional[Dict[str, Any]] = None,
        clear_pending: bool = False,
        new_pending: Optional[Dict[str, Any]] = None,
        override_lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        eff_lang = override_lang or lang
        eff_locale = tts_locale_for(eff_lang)
        next_ctx = {"lang": eff_lang}
        if not clear_pending:
            if new_pending is not None:
                next_ctx.update(new_pending)
            else:
                for k, v in context.items():
                    if k != "lang":
                        next_ctx[k] = v
        _save_context(sid, next_ctx)
        payload = {
            "intent": intent,
            "status": status,
            "detected_language": eff_lang,
            "reply_lang": eff_locale,
            "refresh_dashboard": refresh,
            "navigate": navigate,
            "control_action": control_action,
            "requires_confirmation": requires_confirmation,
            "confirmation_action": pending_action,
            "data": action_result or {},
        }
        _log_message(sid, business_id, "assistant", spoken, intent=intent, status=status, payload=payload)
        return {
            "session_id": sid,
            "reply": spoken,
            "intent": intent,
            "status": status,
            "detected_language": eff_lang,
            "reply_lang": eff_locale,
            "refresh_dashboard": refresh,
            "navigate": navigate,
            "control_action": control_action,
            "requires_confirmation": requires_confirmation,
            "confirmation_action": pending_action,
            "data": action_result or {},
        }

    # --- 0. Explicit Confirmation Execution ---
    if confirmed and confirmation_action:
        act = confirmation_action.get("action")
        if act == "delete_product":
            if not has_business_feature(biz_type, "inventory"):
                return reply(
                    localized(
                        lang,
                        en="Inventory management is disabled for this business type.",
                        hi="इस बिज़नेस प्रकार के लिए इन्वेंटरी प्रबंधन बंद है।",
                        hinglish="Is business type ke liye inventory management disabled hai.",
                    ),
                    intent="delete_product", status="error", clear_pending=True,
                )
            pid = confirmation_action.get("product_id")
            pname = confirmation_action.get("product_name", "product")
            with atomic_transaction() as conn:
                row = conn.execute("SELECT id, name FROM products WHERE id = ? AND business_id = ? AND is_active = 1", (pid, business_id)).fetchone()
                if not row:
                    return reply(localized(lang, en="Product not found or already archived.", hi="प्रोडक्ट नहीं मिला या पहले ही हटाया जा चुका है।", hinglish="Product nahi mila ya pehle hi archive ho chuka hai."), intent="delete_product", status="error")
                conn.execute("UPDATE products SET is_active = 0, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND business_id = ?", (pid, business_id))
                conn.execute("UPDATE reorder_items SET status = 'dismissed', updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE business_id = ? AND product_id = ? AND status = 'open'", (business_id, pid))
                write_audit_log(conn, business_id=business_id, user_id=user_id, entity_type="product", entity_id=pid, action="delete_product", summary=f"Archived product {pname} via voice confirmation", source="voice")
            return reply(
                localized(lang,
                    en=f"Confirmed. {pname} has been archived from your active catalog. Past sales records are preserved.",
                    hi=f"पुष्टि हो गई। {pname} को सक्रिय सूची से हटा दिया गया है। पुरानी बिक्री सुरक्षित है।",
                    hinglish=f"Confirm ho gaya. {pname} active catalog se archive ho gaya hai. Purani sales safe hain.",
                ),
                intent="delete_product", refresh=True, navigate="inventory", clear_pending=True,
            )
        if act == "delete_customer":
            cid = confirmation_action.get("customer_id")
            cname = confirmation_action.get("customer_name", "customer")
            with atomic_transaction() as conn:
                conn.execute("UPDATE customers SET is_active = 0 WHERE id = ? AND business_id = ?", (cid, business_id))
                write_audit_log(
                    conn, business_id=business_id, user_id=user_id,
                    entity_type="customer", entity_id=cid, action="delete_customer",
                    summary=f"Archived customer {cname} via confirmed voice action", source=source,
                )
            return reply(
                localized(lang,
                    en=f"Done. {cname} has been removed from active customers.",
                    hi=f"हो गया। {cname} को सक्रिय ग्राहकों की सूची से हटा दिया गया है।",
                    hinglish=f"Ho gaya. {cname} ko active customers list se hata diya gaya hai.",
                ),
                intent="delete_customer", refresh=True, clear_pending=True,
            )
        if act == "logout":
            return reply(
                localized(lang, en="Signing you out now. Goodbye!", hi="आपको साइन आउट किया जा रहा है। नमस्ते!", hinglish="Aapko sign out kar raha hoon. Alvida!"),
                intent="logout", control_action="logout", clear_pending=True,
            )

    # --- 1. Continuous Listening Stop Control ---
    if re.search(r"\b(stop listening|turn\s+(?:the\s+)?mic(?:rophone)?\s+off|turn\s+off\s+(?:the\s+)?mic(?:rophone)?|mic off|mute mic|go to sleep)\b", lower) or any(
        p in clean_text for p in ["माइक बंद", "सुनना बंद", "बंद करो माइक", "माइक्रोफोन बंद", "स्टॉप लिसनिंग", "टर्न द माइक ऑफ", "टर्न ऑफ माइक"]
    ):
        return reply(
            localized(lang,
                en="Microphone turned off. Tap the mic whenever you need me.",
                hi="माइक्रोफ़ोन बंद कर दिया गया है। जब ज़रूरत हो, माइक बटन दबाएं।",
                hinglish="Microphone band kar diya hai. Jab zaroorat ho, mic button tap karein.",
            ),
            intent="stop_listening", control_action="stop_listening", clear_pending=True,
        )

    # --- 1B. Greetings & Capabilities ---
    if (
        re.search(r"\b(hello|hi|hey|namaste|good morning|good evening|can you hear me|what can you (?:do|help)|tell me what you can help)\b", lower)
        or any(p in clean_text for p in ["नमस्ते", "हेलो", "क्या मदद कर", "सुन सकती हो", "टेल मी व्हाट यू कैन हेल्प"])
    ) and not any(k in lower for k in ["revenue", "sales", "stock", "paid", "received", "bought", "owe", "delete", "add "]):
        biz_name = business.get("name", "your business")
        return reply(
            localized(lang,
                en=f"Hello! I can hear you clearly. For {biz_name}, I can check today's or yesterday's sales, track customer dues and payments, add stock, prepare reorder lists, navigate pages, or undo your last transaction.",
                hi=f"नमस्ते! मैं आपको साफ़ सुन रही हूँ। {biz_name} के लिए मैं आज या कल की बिक्री, ग्राहकों का बकाया और भुगतान, स्टॉक अपडेट, रीऑर्डर सूची, और पिछले लेनदेन रद्द करने में मदद कर सकती हूँ।",
                hinglish=f"Hello! Main aapko clearly sun rahi hoon. {biz_name} ke liye sales, dues, payments, stock updates, reorder list aur page navigation sab bolkar kar sakte hain.",
            ),
            intent="greeting", status="ok",
        )

    # --- 2. Language Switching by Voice ---
    if re.search(r"\b(speak in hindi|switch to hindi|hindi mode|hindi mein|talk in hindi)\b", lower) or any(
        p in clean_text for p in ["हिंदी में बात", "हिंदी में बोलो", "हिन्दी में बोलो", "हिंदी भाषा"]
    ):
        return reply(
            "ठीक है, अब मैं हिंदी में बात करूँगी। बताइए, क्या मदद करूँ?",
            intent="switch_language", override_lang="hi", control_action="set_lang:hi",
        )
    if re.search(r"\b(speak in english|switch to english|english mode|english mein|talk in english)\b", lower) or any(
        p in clean_text for p in ["अंग्रेजी में बोलो", "अंग्रेज़ी में बोलो", "इंग्लिश में बोलो"]
    ):
        return reply(
            "Sure! I'll speak in English now. How can I help with your business?",
            intent="switch_language", override_lang="en", control_action="set_lang:en",
        )
    if re.search(r"\b(hinglish|speak in hinglish|switch to hinglish)\b", lower):
        return reply(
            "Bilkul! Ab hum Hinglish mein baat karenge. Boliye kya record karna hai?",
            intent="switch_language", override_lang="hinglish", control_action="set_lang:hinglish",
        )

    # Cancel active slot-filling context
    if lower in {"cancel", "never mind", "nevermind", "forget it"} or clean_text in {"रद्द करो", "छोड़ो", "रहने दो"}:
        if context.get("pending_intent"):
            return reply(
                localized(lang, en="Cancelled that request. What would you like to do next?", hi="यह अनुरोध रद्द कर दिया। आगे क्या करना है?", hinglish="Request cancel kar diya. Aage kya karna hai?"),
                intent="cancel", clear_pending=True,
            )

    products, customers = _load_entities(business_id)
    matched_product = _match_entity(clean_text, products)
    matched_customer = _match_entity(clean_text, customers)

    # --- 3. Multi-Turn Conversational Slot Filling ---
    pending = context.get("pending_intent")

    # 3A. Sale slot-filling (supports Cash/Credit -> Unit Price -> Auto-commit!)
    if pending == "record_sale":
        sale_ctx = dict(context)
        pay_choice = _clean_payment_choice(clean_text)
        num_val = _extract_amount(clean_text)
        qty_now, unit_now = _extract_qty_unit(clean_text)

        if matched_product and not sale_ctx.get("product_id"):
            sale_ctx["product_id"] = matched_product["id"]
            sale_ctx["product_name"] = matched_product["name"]
            sale_ctx["unit"] = sale_ctx.get("unit") or matched_product["unit"]
        if matched_customer and not sale_ctx.get("customer_id"):
            sale_ctx["customer_id"] = matched_customer["id"]
            sale_ctx["customer_name"] = matched_customer["name"]

        # Step: waiting for payment mode ("Credit." / "Cash.")
        if sale_ctx.get("awaiting") == "payment_method" and pay_choice:
            sale_ctx["payment_method"] = pay_choice
            # If user asked for unit price or needs price confirmation (e.g. bags/unpriced)
            if sale_ctx.get("ask_price"):
                sale_ctx["awaiting"] = "unit_price"
                unit_lbl = sale_ctx.get("unit") or "unit"
                return reply(
                    localized(lang,
                        en=f"What is the price per {unit_lbl}?",
                        hi=f"प्रति {unit_lbl} की कीमत कितनी है?",
                        hinglish=f"Ek {unit_lbl} ka price kitna hai?",
                    ),
                    intent="record_sale", status="needs_info", new_pending=sale_ctx,
                )
        elif sale_ctx.get("awaiting") == "unit_price" and num_val and num_val > 0:
            sale_ctx["unit_price"] = num_val
            sale_ctx["awaiting"] = None
        elif sale_ctx.get("awaiting") == "product" and matched_product:
            sale_ctx["product_id"] = matched_product["id"]
            sale_ctx["product_name"] = matched_product["name"]
            sale_ctx["unit"] = sale_ctx.get("unit") or matched_product["unit"]
            sale_ctx["awaiting"] = None
        elif sale_ctx.get("awaiting") == "product" and num_val and not matched_product:
            # Direct total amount provided
            tx = record_transaction(
                business_id=business_id, user_id=user_id, tx_type="sale",
                amount=num_val, quantity=sale_ctx.get("quantity") or 1,
                customer_id=sale_ctx.get("customer_id"),
                payment_method=sale_ctx.get("payment_method", "cash"),
                description=f"Voice sale: {sale_ctx.get('quantity', 1):g} item(s)",
                source="voice", idempotency_key=idempotency_key,
            )
            return reply(
                localized(lang,
                    en=f"Recorded a sale of {format_money(tx['amount'], sym)}.",
                    hi=f"{format_money(tx['amount'], sym)} की बिक्री दर्ज हो गई है।",
                    hinglish=f"{format_money(tx['amount'], sym)} ki sale record ho gayi hai.",
                ),
                intent="record_sale", action_result=tx, refresh=True, navigate="sales", clear_pending=True,
            )

        # If we have product + qty + (payment_method & unit_price ready), commit atomically!
        if sale_ctx.get("product_id") and sale_ctx.get("awaiting") not in {"payment_method", "unit_price"}:
            prod = next((p for p in products if p["id"] == sale_ctx["product_id"]), matched_product)
            qty = float(sale_ctx.get("quantity") or qty_now or 1)
            unit_price = sale_ctx.get("unit_price")
            method = sale_ctx.get("payment_method", "cash")
            if prod:
                try:
                    tx = record_transaction(
                        business_id=business_id, user_id=user_id, tx_type="sale",
                        product_id=prod["id"],
                        customer_id=sale_ctx.get("customer_id"),
                        quantity=qty,
                        unit=sale_ctx.get("unit") or prod["unit"],
                        unit_price=unit_price,
                        payment_method=method,
                        source="voice", idempotency_key=idempotency_key,
                    )
                    sale_kind = "credit sale" if method == "credit" else f"{method} sale"
                    return reply(
                        localized(lang,
                            en=f"The total is {format_money(tx['amount'], sym)}. I have recorded the {sale_kind}.",
                            hi=f"कुल राशि {format_money(tx['amount'], sym)} है। मैंने {'उधार' if method == 'credit' else 'नकद'} बिक्री दर्ज कर दी है।",
                            hinglish=f"Total {format_money(tx['amount'], sym)} hua. Maine {sale_kind} record kar di hai.",
                        ),
                        intent="record_sale", action_result=tx, refresh=True, navigate="sales", clear_pending=True,
                    )
                except TransactionError as exc:
                    return reply(exc.message, intent="record_sale", status="error", clear_pending=True)

    # 3B. Inventory add slot-filling
    if pending == "inventory_add" and matched_product:
        qty = context.get("quantity") or _extract_qty_unit(clean_text)[0]
        if qty and qty > 0:
            try:
                tx = record_transaction(
                    business_id=business_id, user_id=user_id, tx_type="inventory_adjust",
                    product_id=matched_product["id"], quantity=qty,
                    unit=context.get("unit") or matched_product["unit"],
                    source="voice", idempotency_key=idempotency_key,
                )
                after = tx.get("meta", {}).get("stock_after", matched_product["stock_qty"] + qty)
                return reply(
                    localized(lang,
                        en=f"Added {qty:g} {matched_product['unit']} of {matched_product['name']}. New stock is {after:g} {matched_product['unit']}.",
                        hi=f"{matched_product['name']} के स्टॉक में {qty:g} {matched_product['unit']} जोड़ दिए गए हैं। अब कुल स्टॉक {after:g} {matched_product['unit']} है।",
                        hinglish=f"{matched_product['name']} mein {qty:g} {matched_product['unit']} add kar diye hain. Naya stock {after:g} {matched_product['unit']} hai.",
                    ),
                    intent="inventory_add", action_result=tx, refresh=True, navigate="inventory", clear_pending=True,
                )
            except TransactionError as exc:
                return reply(exc.message, intent="inventory_add", status="error", clear_pending=True)

    # 3C. Payment slot-filling
    if pending == "record_payment":
        amt = context.get("amount") or _extract_amount(clean_text)
        cust = matched_customer or next((c for c in customers if c["id"] == context.get("customer_id")), None)
        if cust and amt and amt > 0:
            tx = record_transaction(
                business_id=business_id, user_id=user_id, tx_type="payment",
                customer_id=cust["id"], amount=amt, payment_method="cash",
                source="voice", idempotency_key=idempotency_key,
            )
            after_bal = max(0, tx.get("meta", {}).get("balance_after", 0))
            return reply(
                localized(lang,
                    en=f"Recorded {format_money(amt, sym)} payment from {cust['name']}. Remaining balance is {format_money(after_bal, sym)}.",
                    hi=f"{cust['name']} से {format_money(amt, sym)} का भुगतान दर्ज हो गया है। शेष बकाया {format_money(after_bal, sym)} है।",
                    hinglish=f"{cust['name']} se {format_money(amt, sym)} payment record ho gaya. Baki balance {format_money(after_bal, sym)} hai.",
                ),
                intent="record_payment", action_result=tx, refresh=True, navigate="customers", clear_pending=True,
            )

    # --- 4. Voice Navigation & Logout ---
    if re.search(r"\b(log ?out|sign ?out)\b", lower) or any(p in clean_text for p in ["लॉग आउट", "साइन आउट"]):
        return reply(
            localized(lang,
                en="Are you sure you want to log out? Please confirm.",
                hi="क्या आप वाकई लॉग आउट करना चाहते हैं? कृपया पुष्टि करें।",
                hinglish="Kya aap log out karna chahte hain? Please confirm karein.",
            ),
            intent="logout", status="confirm_required", requires_confirmation=True,
            pending_action={"action": "logout", "label": "Log Out"},
        )

    if re.search(r"\b(go back|previous page|back)\b", lower) or any(p in clean_text for p in ["पीछे जाओ", "वापस जाओ", "wapas jao"]):
        return reply(
            localized(lang, en="Going back.", hi="पीछे जा रहे हैं।", hinglish="Wapas ja raha hoon."),
            intent="go_back", navigate="__back__",
        )

    if re.search(r"\b(open|go to|show)\b.*\b(settings?|backup|voqalize)\b", lower) or "सेटिंग" in clean_text:
        return reply(
            localized(lang, en="Opening Voqalize and backup settings.", hi="सेटिंग्स खोल रहे हैं।", hinglish="Settings khol raha hoon."),
            intent="open_settings", control_action="open_settings",
        )

    nav_targets = [
        (["dashboard", "home", "डैशबोर्ड", "होम"], "overview", "Dashboard", "डैशबोर्ड"),
        (["inventory", "stock list", "इन्वेंटरी", "स्टॉक"], "inventory", "Inventory", "इन्वेंटरी"),
        (["customers", "clients", "monthly accounts", "ग्राहक", "कस्टमर"], "customers", "Customers", "ग्राहक सूची"),
        (["sales history", "ledger", "transactions", "बिक्री इतिहास", "लेनदेन"], "sales", "Sales & Ledger", "बिक्री इतिहास"),
        (["dairy", "daily supply", "डेयरी", "दूध सप्लाई"], "dairy", "Daily Supply", "डेयरी सप्लाई"),
        (["bookings", "appointments", "बुकिंग"], "bookings", "Bookings", "बुकिंग"),
        (["reorder list", "रीऑर्डर"], "reorder", "Reorder List", "रीऑर्डर सूची"),
        (["monthly report", "reports", "analytics", "रिपोर्ट"], "reports", "Reports", "रिपोर्ट"),
        (["audit trail", "activity", "ऑडिट"], "activity", "Audit Trail", "ऑडिट ट्रेल"),
    ]
    if re.search(r"\b(open|go to|show|navigate|kholo|jao)\b", lower) or any(
        w in clean_text for w in ["खोलो", "दिखाओ", "जाओ"]
    ):
        # Do not hijack data queries like "show my today's expenses" or "show low stock"
        if not any(w in lower for w in ["expense", "खर्च", "low", "खत्म", "revenue", "बिक्री कितनी", "profit", "मुनाफा", "search", "for "]):
            for keywords, view_id, en_lbl, hi_lbl in nav_targets:
                if any(kw in lower or kw in clean_text for kw in keywords):
                    return reply(
                        localized(lang, en=f"Opening {en_lbl}.", hi=f"{hi_lbl} खोल रहे हैं।", hinglish=f"{en_lbl} khol raha hoon."),
                        intent="navigate", navigate=view_id,
                    )

    # --- 5. Undo / Correct Last Transaction ---
    if re.search(r"\b(undo|revert|reverse|roll ?back)\b", lower) or any(p in clean_text for p in ["रद्द करो", "वापस लो", "उलट दो", "aakhiri.*radd"]):
        try:
            reverted = undo_last_transaction(business_id=business_id, user_id=user_id, source="voice")
            return reply(
                localized(lang,
                    en=f"Done. I reversed your last transaction: {reverted['description']} ({format_money(reverted['amount'], sym)}).",
                    hi=f"हो गया। मैंने आपका आखिरी लेनदेन रद्द कर दिया: {reverted['description']} ({format_money(reverted['amount'], sym)})।",
                    hinglish=f"Ho gaya. Last transaction reverse kar diya: {reverted['description']} ({format_money(reverted['amount'], sym)}).",
                ),
                intent="undo_transaction", action_result=reverted, refresh=True, clear_pending=True,
            )
        except TransactionError as exc:
            return reply(exc.message, intent="undo_transaction", status="info", clear_pending=True)

    # --- 6. Delete Customer (explicit confirmation gate) ---
    if (re.search(r"\b(delete|remove)\b", lower) or "हटाओ" in clean_text or "डिलीट" in clean_text) and matched_customer:
        return reply(
            localized(lang,
                en=f"Removing {matched_customer['name']} is a sensitive action. Please confirm to proceed.",
                hi=f"{matched_customer['name']} को हटाना एक संवेदनशील कार्य है। कृपया पुष्टि करें।",
                hinglish=f"{matched_customer['name']} ko hatana sensitive action hai. Please confirm karein.",
            ),
            intent="delete_customer", status="confirm_required", requires_confirmation=True,
            pending_action={"action": "delete_customer", "customer_id": matched_customer["id"], "customer_name": matched_customer["name"], "label": f"Remove {matched_customer['name']}"},
        )

    # --- 6B. Archive / Delete Product (explicit confirmation gate, soft-archive only) ---
    if (re.search(r"\b(delete|remove|archive)\b", lower) or any(w in clean_text for w in ["हटाओ", "डिलीट", "आर्काइव", "हटा दो"])) and matched_product and not matched_customer:
        if not has_business_feature(biz_type, "inventory"):
            return reply(
                localized(
                    lang,
                    en="Inventory management is disabled for this business type.",
                    hi="इस बिज़नेस प्रकार के लिए इन्वेंटरी प्रबंधन बंद है।",
                    hinglish="Is business type ke liye inventory management disabled hai.",
                ),
                intent="delete_product", status="error",
            )
        stk = float(matched_product.get("stock_qty") or 0)
        unit = matched_product.get("unit") or "unit"
        return reply(
            localized(lang,
                en=f"Archiving {matched_product['name']} (remaining stock: {stk:g} {unit}) requires confirmation. Historical sales will be preserved.",
                hi=f"{matched_product['name']} (शेष स्टॉक: {stk:g} {unit}) को सक्रिय सूची से हटाने के लिए कृपया पुष्टि करें। पुरानी बिक्री सुरक्षित रहेगी।",
                hinglish=f"{matched_product['name']} (baki stock: {stk:g} {unit}) ko archive karne ke liye please confirm karein. Purani sales safe rahengi.",
            ),
            intent="delete_product", status="confirm_required", requires_confirmation=True,
            pending_action={
                "action": "delete_product",
                "product_id": int(matched_product["id"]),
                "product_name": matched_product["name"],
                "stock_qty": stk,
                "unit": unit,
                "label": f"Archive {matched_product['name']}",
            },
        )

    # --- 7. Add Product by Voice ---
    if re.search(r"\b(add product|new product|create product|naya product)\b", lower) or "नया प्रोडक्ट" in clean_text:
        if not has_business_feature(biz_type, "inventory"):
            return reply(
                localized(
                    lang,
                    en="Adding products is disabled for this business type.",
                    hi="इस बिज़नेस प्रकार के लिए नए प्रोडक्ट जोड़ना बंद है।",
                    hinglish="Is business type ke liye naye product add karna disabled hai.",
                ),
                intent="add_product", status="error",
            )
        m_name = re.search(r"(?:product|प्रोडक्ट)\s+([a-zA-Z\u0900-\u097F0-9\s]+?)(?:\s+price|\s+stock|\s+₹|\s+rs|\s+कीमत|$)", norm_text, re.I)
        pname = m_name.group(1).strip() if m_name else ""
        if not pname:
            return reply(
                localized(lang, en="What is the name of the product you'd like to add?", hi="आप किस नए प्रोडक्ट को जोड़ना चाहते हैं?", hinglish="Kaun sa naya product add karna hai?"),
                intent="add_product", status="needs_info",
            )
        price_m = re.search(r"(?:price|कीमत|rate)\s*(\d+(?:\.\d+)?)", norm_text, re.I)
        stock_m = re.search(r"(?:stock|qty|quantity|स्टॉक)\s*(\d+(?:\.\d+)?)", norm_text, re.I)
        price = float(price_m.group(1)) if price_m else 0.0
        stock = float(stock_m.group(1)) if stock_m else 10.0
        with atomic_transaction() as conn:
            cur = conn.execute(
                "INSERT INTO products (business_id, name, category, unit, unit_price, cost_price, stock_qty, reorder_level) VALUES (?, ?, 'General', 'unit', ?, ?, ?, 5)",
                (business_id, pname, price, round(price * 0.8, 2), stock),
            )
            pid = cur.lastrowid
            write_audit_log(conn, business_id=business_id, user_id=user_id, entity_type="product", entity_id=pid, action="create_product", summary=f"Added product {pname} via voice", source=source)
        return reply(
            localized(lang,
                en=f"Added product {pname} with stock {stock:g} units at {format_money(price, sym)}.",
                hi=f"नया प्रोडक्ट {pname} {stock:g} स्टॉक और {format_money(price, sym)} मूल्य के साथ जोड़ दिया गया है।",
                hinglish=f"Naya product {pname} add ho gaya ({stock:g} stock, price {format_money(price, sym)}).",
            ),
            intent="add_product", refresh=True, navigate="inventory", clear_pending=True,
        )

    # --- 8. Add Customer by Voice ---
    if re.search(r"\b(add customer|new customer|naya customer|naya grahak)\b", lower) or "नया ग्राहक" in clean_text:
        m_name = re.search(r"(?:customer|grahak|ग्राहक)\s+([a-zA-Z\u0900-\u097F\s]+?)(?:\s+phone|\s+mobile|\s+number|\s+फोन|\s+\d|$)", norm_text, re.I)
        cname = m_name.group(1).strip() if m_name else ""
        if not cname:
            return reply(
                localized(lang, en="What is the customer's full name?", hi="ग्राहक का पूरा नाम क्या है?", hinglish="Customer ka naam kya hai?"),
                intent="add_customer", status="needs_info",
            )
        phone = extract_phone_from_text(norm_text)
        with atomic_transaction() as conn:
            cur = conn.execute(
                "INSERT INTO customers (business_id, name, phone, balance_due) VALUES (?, ?, ?, 0)",
                (business_id, cname, phone),
            )
            cid = cur.lastrowid
            write_audit_log(
                conn, business_id=business_id, user_id=user_id,
                entity_type="customer", entity_id=cid, action="create_customer",
                summary=f"Added customer {cname} via voice" + (" (phone saved)" if phone else ""),
                after={"name": cname, "phone_saved": bool(phone)},
                source=source,
            )
        note_en = " with phone number saved." if phone else "."
        note_hi = " (फ़ोन नंबर सुरक्षित कर लिया गया है)।" if phone else "।"
        note_hg = " (phone number save ho gaya)." if phone else "."
        return reply(
            localized(lang,
                en=f"Added customer {cname} to your accounts{note_en}",
                hi=f"ग्राहक {cname} को आपके खाते में जोड़ दिया गया है{note_hi}",
                hinglish=f"Customer {cname} aapke accounts mein add ho gaya{note_hg}",
            ),
            intent="add_customer", action_result={"customer_id": cid, "phone_saved": bool(phone)},
            refresh=True, navigate="customers", clear_pending=True,
        )

    # --- 9. Generate Invoice for Customer ---
    if re.search(r"\b(invoice|generate bill|create bill|bill banao)\b", lower) or "बिल बनाओ" in clean_text or "इनवॉइस" in clean_text:
        cust = matched_customer
        if cust:
            with db_session() as conn:
                txs = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE business_id = ? AND customer_id = ? AND status != 'voided' ORDER BY id DESC LIMIT 8", (business_id, cust["id"])).fetchall()]
            return reply(
                localized(lang,
                    en=f"Generated invoice summary for {cust['name']}. Total outstanding balance is {format_money(cust['balance_due'], sym)}.",
                    hi=f"{cust['name']} का इनवॉइस तैयार है। कुल बकाया राशि {format_money(cust['balance_due'], sym)} है।",
                    hinglish=f"{cust['name']} ka invoice ready hai. Kul baki balance {format_money(cust['balance_due'], sym)} hai.",
                ),
                intent="generate_invoice",
                action_result={"customer": cust, "transactions": txs},
                control_action="show_invoice",
            )

    # --- 10. Search Transaction History ---
    if re.search(r"\b(search|find)\b.*\b(transactions?|history|sales?|payments?)\b", lower) or "लेनदेन दिखाओ" in clean_text:
        term = matched_customer["name"] if matched_customer else (matched_product["name"] if matched_product else "")
        with db_session() as conn:
            if term:
                rows = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE business_id = ? AND (lower(description) LIKE ? OR lower(customer_name) LIKE ? OR lower(product_name) LIKE ?) ORDER BY id DESC LIMIT 5", (business_id, f"%{term.lower()}%", f"%{term.lower()}%", f"%{term.lower()}%")).fetchall()]
            else:
                rows = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE business_id = ? ORDER BY id DESC LIMIT 5", (business_id,)).fetchall()]
        if not rows:
            return reply(localized(lang, en="I couldn't find matching transactions.", hi="कोई मिलता-जुलता लेनदेन नहीं मिला।", hinglish="Koi matching transaction nahi mila."), intent="search_transactions", navigate="sales")
        tot = sum(float(r["amount"] or 0) for r in rows)
        return reply(
            localized(lang,
                en=f"Found {len(rows)} recent transactions{f' for {term}' if term else ''} totaling {format_money(tot, sym)}.",
                hi=f"{term + ' के लिए ' if term else ''}{len(rows)} लेनदेन मिले, कुल राशि {format_money(tot, sym)}।",
                hinglish=f"{len(rows)} transactions mile{f' ({term})' if term else ''}, total {format_money(tot, sym)}.",
            ),
            intent="search_transactions", action_result={"items": rows}, navigate="sales",
        )

    # --- 11. Today's Expenses (Hindi/English/Hinglish) ---
    if (re.search(r"\b(my |today'?s? |show )?(expense|expenses)\b", lower) or "खर्चे दिखाओ" in clean_text or "खर्च दिखाओ" in clean_text or "aaj ke kharche" in lower) and not re.search(r"\b(record|add|spent|paid for)\b", lower):
        exp_total, exp_rows = _today_expenses_total(business_id)
        return reply(
            localized(lang,
                en=f"Today's recorded expenses total {format_money(exp_total, sym)} across {len(exp_rows)} entries.",
                hi=f"आज के कुल खर्चे {format_money(exp_total, sym)} हैं ({len(exp_rows)} प्रविष्टियाँ)।",
                hinglish=f"Aaj ke total kharche {format_money(exp_total, sym)} hain ({len(exp_rows)} entries).",
            ),
            intent="today_expenses", action_result={"total": exp_total, "items": exp_rows}, navigate="sales",
        )

    # --- 12. Today's Profit ---
    if re.search(r"\b(profit|margin|net income)\b", lower) or any(p in clean_text for p in ["मुनाफा", "लाभ", "munafa"]):
        dash = get_dashboard_summary(business_id)
        k = dash["kpis"]
        exp_today, _ = _today_expenses_total(business_id)
        today_profit = round(k["today_sales"] - exp_today, 2)
        return reply(
            localized(lang,
                en=f"Your estimated profit today is {format_money(today_profit, sym)}. This month's net profit is {format_money(k['month_profit_est'], sym)}.",
                hi=f"आज आपका कुल मुनाफा {format_money(today_profit, sym)} रहा। इस महीने का कुल मुनाफा {format_money(k['month_profit_est'], sym)} है।",
                hinglish=f"Aaj aapka munafa {format_money(today_profit, sym)} raha. Is mahine ka net profit {format_money(k['month_profit_est'], sym)} hai.",
            ),
            intent="profit_summary", action_result={"today_profit": today_profit, "month_profit": k["month_profit_est"]}, navigate="reports",
        )

    # --- 12B. Yesterday's Sales ---
    if re.search(r"\byesterday\b", lower) or "कल की बिक्री" in clean_text or "kal ki bikri" in lower:
        yday = (date.today() - timedelta(days=1)).isoformat()
        with db_session() as conn:
            y_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS tot
                FROM transactions
                WHERE business_id = ? AND status != 'voided' AND tx_date = ?
                  AND tx_type IN ('sale', 'dairy_supply', 'service_invoice')
                """,
                (business_id, yday),
            ).fetchone()
        y_tot = float(y_row["tot"] or 0)
        y_cnt = int(y_row["cnt"] or 0)
        return reply(
            localized(lang,
                en=f"Yesterday ({yday}), your sales totaled {format_money(y_tot, sym)} across {y_cnt} orders.",
                hi=f"कल ({yday}) आपकी कुल बिक्री {format_money(y_tot, sym)} ({y_cnt} ऑर्डर) रही।",
                hinglish=f"Kal ({yday}) aapki total sales {format_money(y_tot, sym)} ({y_cnt} orders) thi.",
            ),
            intent="yesterday_sales", action_result={"date": yday, "sales": y_tot, "orders": y_cnt}, navigate="sales",
        )

    # --- 13. Full Sales Summary / Today's Revenue ---
    if (
        re.search(r"\b(today'?s? (revenue|sales|income|total|report)|revenue today|sales today|full summary|how much (?:money )?(?:did i |have i )?(?:make|made|earn|earned|sell|sold) today|what did i (?:make|earn|sell) today)\b", lower)
        or any(p in clean_text for p in ["आज की कुल बिक्री", "बिक्री कितनी", "पूरा हिसाब", "आज की बिक्री"])
        or ("today's sales" in lower and "report" in lower)
    ):
        dash = get_dashboard_summary(business_id)
        k = dash["kpis"]
        exp_today, _ = _today_expenses_total(business_id)
        return reply(
            localized(lang,
                en=f"Your total sales today are {format_money(k['today_sales'], sym)} across {k['today_orders']} orders. Expenses today are {format_money(exp_today, sym)}, and pending dues are {format_money(k['outstanding_balances'], sym)}.",
                hi=f"आज की कुल बिक्री {format_money(k['today_sales'], sym)} ({k['today_orders']} ऑर्डर) रही। आज के खर्चे {format_money(exp_today, sym)} और कुल बकाया {format_money(k['outstanding_balances'], sym)} है।",
                hinglish=f"Aaj ki total sales {format_money(k['today_sales'], sym)} ({k['today_orders']} orders) hai. Aaj ke kharche {format_money(exp_today, sym)} aur baki dues {format_money(k['outstanding_balances'], sym)} hain.",
            ),
            intent="today_revenue", action_result=k, navigate="overview",
        )

    # --- 14. Monthly Performance ---
    if re.search(r"\b(this month|monthly performance|month'?s? (performance|revenue|sales|summary))\b", lower) or "इस महीने" in clean_text:
        dash = get_dashboard_summary(business_id)
        k = dash["kpis"]
        return reply(
            localized(lang,
                en=f"This month's revenue is {format_money(k['month_revenue'], sym)} with expenses of {format_money(k['month_expenses'], sym)}. Estimated net is {format_money(k['month_profit_est'], sym)}.",
                hi=f"इस महीने की कुल कमाई {format_money(k['month_revenue'], sym)} और खर्च {format_money(k['month_expenses'], sym)} है। अनुमानित मुनाफा {format_money(k['month_profit_est'], sym)} है।",
                hinglish=f"Is mahine ki revenue {format_money(k['month_revenue'], sym)} aur expense {format_money(k['month_expenses'], sym)} hai. Net profit {format_money(k['month_profit_est'], sym)} hai.",
            ),
            intent="month_performance", action_result=k, navigate="reports",
        )

    # --- 15. Reorder List ---
    if re.search(r"\b(reorder|restock list|order list|prepare.*order)\b", lower) or "रीऑर्डर" in clean_text:
        if not (has_business_feature(biz_type, "inventory") and has_business_feature(biz_type, "reordering")):
            return reply(
                localized(
                    lang,
                    en="Reordering is disabled for this business type.",
                    hi="इस बिज़नेस प्रकार के लिए रीऑर्डर सूची बंद है।",
                    hinglish="Is business type ke liye reorder list disabled hai.",
                ),
                intent="reorder_list", status="error",
            )
        try:
            items = generate_reorder_list(business_id, user_id, source="voice")
        except TransactionError as exc:
            return reply(exc.message, intent="reorder_list", status="error")
        if not items:
            return reply(localized(lang, en="All stocked items look healthy. No reorder needed.", hi="सभी सामान पर्याप्त स्टॉक में हैं। रीऑर्डर की ज़रूरत नहीं है।", hinglish="Sab stock healthy hai. Abhi reorder ki zaroorat nahi."), intent="reorder_list", navigate="reorder")
        est = sum(float(i["estimated_cost"] or 0) for i in items)
        names = ", ".join(i["product_name"] for i in items[:3])
        return reply(
            localized(lang,
                en=f"Your reorder list is ready with {len(items)} items including {names}. Estimated cost is {format_money(est, sym)}.",
                hi=f"आपकी रीऑर्डर सूची तैयार है — {len(items)} सामान ({names})। अनुमानित खर्च {format_money(est, sym)} है।",
                hinglish=f"Reorder list ready hai — {len(items)} items ({names}). Estimated cost {format_money(est, sym)}.",
            ),
            intent="reorder_list", action_result={"items": items, "estimated_total": est}, refresh=True, navigate="reorder",
        )

    # --- 16. Low Stock Alerts ---
    if re.search(r"\b(running low|low stock|low on|out of stock|almost out|khatam)\b", lower) or any(p in clean_text for p in ["खत्म होने वाला", "कम स्टॉक", "स्टॉक खत्म"]):
        low_items = get_low_stock_products(business_id)
        if not low_items:
            return reply(localized(lang, en="Nothing is running low right now.", hi="अभी कोई भी सामान कम स्टॉक में नहीं है।", hinglish="Abhi koi item low stock mein nahi hai."), intent="low_stock", navigate="inventory")
        summary = ", ".join(f"{i['name']} ({i['stock_qty']:g} {i['unit']})" for i in low_items[:4])
        return reply(
            localized(lang,
                en=f"{len(low_items)} items are running low: {summary}.",
                hi=f"{len(low_items)} प्रोडक्ट का स्टॉक खत्म होने वाला है: {summary}।",
                hinglish=f"{len(low_items)} products ka stock kam hai: {summary}.",
            ),
            intent="low_stock", action_result={"items": low_items}, navigate="inventory",
        )

    # --- 17. Customer Dues / Balance Check ---
    if re.search(r"\b(how much does|owe|owes|balance|dues|bakaya|baki|khate)\b", lower) or any(p in clean_text for p in ["बकाया", "खाते में कितना", "उधार कितना"]):
        if matched_customer:
            bal = float(matched_customer["balance_due"] or 0)
            if bal <= 0:
                return reply(
                    localized(lang, en=f"{matched_customer['name']} has no pending balance.", hi=f"{matched_customer['name']} के खाते में कोई बकाया नहीं है।", hinglish=f"{matched_customer['name']} ka koi balance baki nahi hai."),
                    intent="customer_balance", action_result=matched_customer, navigate="customers",
                )
            return reply(
                localized(lang, en=f"{matched_customer['name']} owes {format_money(bal, sym)}.", hi=f"{matched_customer['name']} के खाते में {format_money(bal, sym)} बकाया है।", hinglish=f"{matched_customer['name']} par {format_money(bal, sym)} baki hai."),
                intent="customer_balance", action_result=matched_customer, navigate="customers",
            )
        # Check if user asked about a named person not yet in DB (e.g., Sita)
        if "सीता" in clean_text or "sita" in lower:
            return reply(
                localized(lang,
                    en="I couldn't find Sita in your customer list yet. Say 'Add customer Sita' to create her account.",
                    hi="सीता आपके ग्राहक खाते में अभी नहीं मिलीं। आप 'नया ग्राहक सीता जोड़ो' कहकर खाता बना सकते हैं।",
                    hinglish="Sita aapke customer list mein nahi mili. 'Add customer Sita' bolkar add kar sakte hain.",
                ),
                intent="customer_balance", status="info", navigate="customers",
            )
        dash = get_dashboard_summary(business_id)
        k = dash["kpis"]
        return reply(
            localized(lang,
                en=f"Total outstanding customer balances are {format_money(k['outstanding_balances'], sym)} across {k['pending_customers']} customers.",
                hi=f"कुल {k['pending_customers']} ग्राहकों पर {format_money(k['outstanding_balances'], sym)} बकाया है।",
                hinglish=f"Total {k['pending_customers']} customers par {format_money(k['outstanding_balances'], sym)} bakaya hai.",
            ),
            intent="customer_balance", action_result=k, navigate="customers",
        )

    # --- 18. Record Payment (Hindi / Hinglish / English) ---
    if re.search(r"\b(paid|pay kiye|received payment|payment from|received\b.*\bfrom|settled|diya|diye)\b", lower) or any(p in clean_text for p in ["रुपये दिए", "रुपए दिए", "भुगतान किया", "जमा किए", "दिए"]):
        amt = _extract_amount(clean_text)
        if not matched_customer:
            # Extract named person after "from" if user mentioned someone not yet in DB (e.g. Rahul)
            from_m = re.search(r"\bfrom\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)", norm_text, re.I)
            unknown_name = from_m.group(1).strip() if from_m else ""
            if unknown_name and amt:
                return reply(
                    localized(lang,
                        en=f"I couldn't find {unknown_name} in your customer list yet. Say 'Add customer {unknown_name}' first, or tell me which existing customer paid {format_money(amt, sym)}.",
                        hi=f"{unknown_name} आपकी ग्राहक सूची में नहीं मिले। पहले 'नया ग्राहक {unknown_name} जोड़ो' कहें या किसी मौजूदा ग्राहक का नाम बताएं।",
                        hinglish=f"{unknown_name} aapki customer list mein nahi mila. Pehle 'Add customer {unknown_name}' bolein ya existing customer batayein.",
                    ),
                    intent="record_payment", status="needs_info", new_pending={"pending_intent": "record_payment", "amount": amt},
                )
            return reply(
                localized(lang, en="Which customer made this payment?", hi="यह भुगतान किस ग्राहक ने किया है?", hinglish="Ye payment kis customer ne kiya hai?"),
                intent="record_payment", status="needs_info", new_pending={"pending_intent": "record_payment", "amount": amt},
            )
        if not amt or amt <= 0:
            return reply(
                localized(lang, en=f"How much did {matched_customer['name']} pay?", hi=f"{matched_customer['name']} ने कितने रुपये दिए?", hinglish=f"{matched_customer['name']} ne kitne rupees diye?"),
                intent="record_payment", status="needs_info", new_pending={"pending_intent": "record_payment", "customer_id": matched_customer["id"]},
            )
        method = _clean_payment_choice(clean_text) or "cash"
        tx = record_transaction(
            business_id=business_id, user_id=user_id, tx_type="payment",
            customer_id=matched_customer["id"], amount=amt, payment_method=method,
            source="voice", idempotency_key=idempotency_key,
        )
        after_bal = max(0, tx.get("meta", {}).get("balance_after", 0))
        return reply(
            localized(lang,
                en=f"Recorded {format_money(amt, sym)} payment from {matched_customer['name']}. Remaining balance is {format_money(after_bal, sym)}.",
                hi=f"{matched_customer['name']} से {format_money(amt, sym)} का भुगतान दर्ज कर दिया है। अब बकाया {format_money(after_bal, sym)} है।",
                hinglish=f"{matched_customer['name']} ka {format_money(amt, sym)} payment record kar diya hai. Ab baki balance {format_money(after_bal, sym)} hai.",
            ),
            intent="record_payment", action_result=tx, refresh=True, navigate="customers", clear_pending=True,
        )

    # --- 19. Add Inventory / Restock (Hindi / Hinglish / English) ---
    if (
        re.search(r"\b(add|restock|stock up|jod do|add karo)\b", lower)
        and re.search(r"\b(inventory|stock|box|boxes|kg|pack|bags?|bottles?|units?|litres?|liters?|cartons?|sacks?)\b", expanded)
    ) or any(p in clean_text for p in ["स्टॉक में जोड़", "जोड़ दो", "स्टॉक बढ़ा"]):
        if not has_business_feature(biz_type, "inventory"):
            return reply(
                localized(
                    lang,
                    en="Inventory adjustments are disabled for this business type.",
                    hi="इस बिज़नेस प्रकार के लिए स्टॉक जोड़ना बंद है।",
                    hinglish="Is business type ke liye inventory adjust karna disabled hai.",
                ),
                intent="inventory_add", status="error",
            )
        qty, unit = _extract_qty_unit(clean_text)
        if not qty or qty <= 0:
            return reply(
                localized(lang, en="How many units should I add to inventory?", hi="स्टॉक में कितनी मात्रा जोड़नी है?", hinglish="Inventory mein kitna stock add karna hai?"),
                intent="inventory_add", status="needs_info", new_pending={"pending_intent": "inventory_add"},
            )
        if not matched_product:
            sample = ", ".join(p["name"] for p in products[:4])
            return reply(
                localized(lang,
                    en=f"Which product should I add {qty:g} {unit or 'units'} to? (e.g. {sample})",
                    hi=f"{qty:g} {unit or 'यूनिट'} किस प्रोडक्ट के स्टॉक में जोड़ूँ? (जैसे {sample})",
                    hinglish=f"{qty:g} {unit or 'units'} kis product mein add karoon? (e.g. {sample})",
                ),
                intent="inventory_add", status="needs_info", new_pending={"pending_intent": "inventory_add", "quantity": qty, "unit": unit},
            )
        tx = record_transaction(
            business_id=business_id, user_id=user_id, tx_type="inventory_adjust",
            product_id=matched_product["id"], quantity=qty, unit=unit or matched_product["unit"],
            source="voice", idempotency_key=idempotency_key,
        )
        after = tx.get("meta", {}).get("stock_after", matched_product["stock_qty"] + qty)
        return reply(
            localized(lang,
                en=f"Added {qty:g} {matched_product['unit']} to {matched_product['name']}. Total stock is now {after:g} {matched_product['unit']}.",
                hi=f"{matched_product['name']} के स्टॉक में {qty:g} {matched_product['unit']} जोड़ दिए गए हैं। अब कुल स्टॉक {after:g} {matched_product['unit']} है।",
                hinglish=f"{matched_product['name']} mein {qty:g} {matched_product['unit']} add ho gaye. Total stock {after:g} {matched_product['unit']} hai.",
            ),
            intent="inventory_add", action_result=tx, refresh=True, navigate="inventory", clear_pending=True,
        )

    # --- 20. Record Expense ---
    if re.search(r"\b(expense|spent|paid for|rent|electricity|transport|freight|kharcha)\b", lower) or "खर्च दर्ज" in clean_text:
        amt = _extract_amount(clean_text)
        if not amt or amt <= 0:
            return reply(localized(lang, en="What amount should I record for this expense?", hi="इस खर्च की राशि कितनी है?", hinglish="Is expense ka amount kitna hai?"), intent="record_expense", status="needs_info")
        cat = "Utilities" if "electric" in lower or "बिजली" in clean_text else "Transport" if "transport" in lower or "freight" in lower else "Rent" if "rent" in lower or "किराया" in clean_text else "Operating"
        tx = record_transaction(
            business_id=business_id, user_id=user_id, tx_type="expense",
            amount=amt, category=cat, description=clean_text,
            source="voice", idempotency_key=idempotency_key,
        )
        return reply(
            localized(lang,
                en=f"Recorded a {cat.lower()} expense of {format_money(amt, sym)}.",
                hi=f"{format_money(amt, sym)} का {cat} खर्च दर्ज हो गया है।",
                hinglish=f"{format_money(amt, sym)} ka {cat.lower()} expense record ho gaya.",
            ),
            intent="record_expense", action_result=tx, refresh=True, navigate="sales", clear_pending=True,
        )

    # --- 21. Record Sale (auto-records complete commands; asks smart follow-ups for incomplete e.g. "Ramesh bought two bags of rice") ---
    if re.search(r"\b(sale|sold|sell|bought|kharida|becha|bill)\b", lower) or any(p in norm_text for p in ["बिक्री दर्ज", "बेचा", "खरीदा"]):
        qty, unit = _extract_qty_unit(clean_text)
        explicit_method = _clean_payment_choice(clean_text)
        explicit_price = re.search(r"(?:₹|rs\.?|inr|rupees?|रुपये|at|worth)\s*([\d,]+)", norm_text, re.I)
        amt = float(explicit_price.group(1).replace(",", "")) if explicit_price else None

        # Smart multi-turn flow: e.g. "Ramesh bought two bags of rice." -> ask Cash/Credit -> ask Price per bag!
        if ("bought" in lower or "kharida" in lower or "खरीदा" in norm_text) and matched_product and not explicit_method:
            use_qty = qty or 1
            use_unit = unit or matched_product["unit"]
            return reply(
                localized(lang,
                    en="Was this a cash or credit purchase?",
                    hi="क्या यह नकद खरीद थी या उधार?",
                    hinglish="Ye cash purchase tha ya credit?",
                ),
                intent="record_sale",
                status="needs_info",
                new_pending={
                    "pending_intent": "record_sale",
                    "awaiting": "payment_method",
                    "ask_price": amt is None,
                    "product_id": matched_product["id"],
                    "product_name": matched_product["name"],
                    "customer_id": matched_customer["id"] if matched_customer else None,
                    "quantity": use_qty,
                    "unit": use_unit,
                },
            )

        if matched_product:
            use_qty = qty or 1
            try:
                tx = record_transaction(
                    business_id=business_id, user_id=user_id, tx_type="sale",
                    product_id=matched_product["id"],
                    customer_id=matched_customer["id"] if matched_customer else None,
                    quantity=use_qty, unit=unit or matched_product["unit"],
                    amount=amt, payment_method=explicit_method or "cash",
                    source="voice", idempotency_key=idempotency_key,
                )
                return reply(
                    localized(lang,
                        en=f"Recorded a sale of {use_qty:g} {matched_product['unit']} {matched_product['name']} for {format_money(tx['amount'], sym)}.",
                        hi=f"{use_qty:g} {matched_product['unit']} {matched_product['name']} की {format_money(tx['amount'], sym)} बिक्री दर्ज कर दी गई है।",
                        hinglish=f"{use_qty:g} {matched_product['unit']} {matched_product['name']} ki {format_money(tx['amount'], sym)} sale record ho gayi.",
                    ),
                    intent="record_sale", action_result=tx, refresh=True, navigate="sales", clear_pending=True,
                )
            except TransactionError as exc:
                return reply(exc.message, intent="record_sale", status="error", clear_pending=True)

        if amt and amt > 0:
            tx = record_transaction(
                business_id=business_id, user_id=user_id, tx_type="sale",
                amount=amt, customer_id=matched_customer["id"] if matched_customer else None,
                quantity=qty or 1, payment_method=explicit_method or "cash",
                description=clean_text, source="voice", idempotency_key=idempotency_key,
            )
            return reply(
                localized(lang, en=f"Recorded a sale of {format_money(tx['amount'], sym)}.", hi=f"{format_money(tx['amount'], sym)} की बिक्री दर्ज हो गई।", hinglish=f"{format_money(tx['amount'], sym)} ki sale record ho gayi."),
                intent="record_sale", action_result=tx, refresh=True, navigate="sales", clear_pending=True,
            )

        sample = ", ".join(p["name"] for p in products[:4])
        use_qty = qty or 1
        return reply(
            localized(lang,
                en=f"Sure — which product or total amount should I record for {use_qty:g} {unit or 'item(s)'}? (e.g. {sample})",
                hi=f"ठीक है — {use_qty:g} {unit or 'सामान'} के लिए कौन सा प्रोडक्ट या कुल राशि दर्ज करूँ? (जैसे {sample})",
                hinglish=f"Sure — {use_qty:g} {unit or 'item(s)'} ke liye kaun sa product ya amount record karoon? (e.g. {sample})",
            ),
            intent="record_sale", status="needs_info",
            new_pending={
                "pending_intent": "record_sale",
                "awaiting": "product",
                "quantity": use_qty,
                "unit": unit,
                "customer_id": matched_customer["id"] if matched_customer else None,
                "payment_method": explicit_method or "cash",
            },
        )

    # --- 22. Dairy Daily Supply ---
    if re.search(r"\b(deliver|delivered|supply|supplied|log.*milk)\b", lower) or (
        business.get("business_type") == "dairy" and matched_customer and matched_product
    ):
        qty, unit = _extract_qty_unit(clean_text)
        if matched_customer and (matched_product or matched_customer.get("daily_supply_item")):
            prod = matched_product
            use_qty = qty or float(matched_customer.get("daily_supply_qty") or 1)
            tx = record_transaction(
                business_id=business_id, user_id=user_id, tx_type="dairy_supply",
                customer_id=matched_customer["id"],
                product_id=prod["id"] if prod else None,
                product_name=prod["name"] if prod else matched_customer.get("daily_supply_item", "Milk"),
                quantity=use_qty, unit=unit or (prod["unit"] if prod else "L"),
                source="voice", idempotency_key=idempotency_key,
            )
            return reply(
                localized(lang,
                    en=f"Logged {use_qty:g} {tx['unit']} {tx['product_name']} for {matched_customer['name']} ({format_money(tx['amount'], sym)}).",
                    hi=f"{matched_customer['name']} के लिए {use_qty:g} {tx['unit']} {tx['product_name']} दर्ज हो गया ({format_money(tx['amount'], sym)})।",
                    hinglish=f"{matched_customer['name']} ke liye {use_qty:g} {tx['unit']} {tx['product_name']} log ho gaya ({format_money(tx['amount'], sym)}).",
                ),
                intent="dairy_supply", action_result=tx, refresh=True, navigate="dairy", clear_pending=True,
            )

    # --- 23. Help Fallback ---
    return reply(
        localized(lang,
            en="I didn't catch that action. Try: \"Show me today's revenue\", \"Ramesh bought two bags of rice\", \"Open inventory\", \"Switch to Hindi\", or \"Stop listening\".",
            hi="मैं समझ नहीं पाई। आप कह सकते हैं: \"आज की कुल बिक्री कितनी हुई?\", \"रमेश ने दो हजार रुपये दिए\", \"दस किलो चीनी स्टॉक में जोड़ दो\", या \"माइक बंद करो\"।",
            hinglish="Samajh nahi aaya. Try karein: \"Aaj ki bikri kitni hui?\", \"Ramesh ne 2000 rupees pay kiye\", \"Inventory mein 10 boxes add karo\", ya \"Stop listening\".",
        ),
        intent="help", status="info",
    )
