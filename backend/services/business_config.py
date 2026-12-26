"""Adaptive business-type module configurations and currency catalog."""

from __future__ import annotations

from typing import Any, Dict, List

CURRENCY_SYMBOLS: Dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "AED": "AED ",
}

BUSINESS_MODULES: Dict[str, Dict[str, Any]] = {
    "retail": {
        "label": "Retail & Kirana",
        "subtitle": "Inventory, sales, purchases, customer credit & smart reordering",
        "accent": "coral",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "sales", "label": "Sales & Ledger", "icon": "receipt"},
            {"id": "inventory", "label": "Inventory", "icon": "box"},
            {"id": "customers", "label": "Customers & Credit", "icon": "users"},
            {"id": "reorder", "label": "Reorder List", "icon": "refresh"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": True,
            "dairy_supply": False,
            "batch_expiry": False,
            "service_bookings": False,
            "bulk_orders": False,
        },
        "starter_products": [
            {"name": "Basmati Rice", "unit": "kg", "unit_price": 120, "cost_price": 98, "stock_qty": 45, "reorder_level": 15, "category": "Grains"},
            {"name": "Wheat Atta", "unit": "kg", "unit_price": 52, "cost_price": 43, "stock_qty": 60, "reorder_level": 20, "category": "Grains"},
            {"name": "Sunflower Oil", "unit": "L", "unit_price": 165, "cost_price": 142, "stock_qty": 8, "reorder_level": 12, "category": "Oil"},
            {"name": "Assam Tea", "unit": "pack", "unit_price": 140, "cost_price": 115, "stock_qty": 18, "reorder_level": 10, "category": "Beverages"},
        ],
        "voice_prompts": [
            "Show me today's revenue",
            "Ramesh paid 2,000 rupees",
            "Record a sale of 5 kg Basmati Rice",
            "Which products are running low?",
            "Prepare my reorder list",
        ],
    },
    "dairy": {
        "label": "Dairy & Milk Supply",
        "subtitle": "Daily milk delivery, customer accounts, monthly bills & payments",
        "accent": "lime",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "dairy", "label": "Daily Supply", "icon": "droplet"},
            {"id": "inventory", "label": "Dairy Products", "icon": "box"},
            {"id": "customers", "label": "Monthly Accounts", "icon": "users"},
            {"id": "sales", "label": "Bills & Payments", "icon": "receipt"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": False,
            "dairy_supply": True,
            "batch_expiry": False,
            "service_bookings": False,
            "bulk_orders": False,
        },
        "starter_products": [
            {"name": "Full Cream Milk", "unit": "L", "unit_price": 68, "cost_price": 56, "stock_qty": 95, "reorder_level": 30, "category": "Milk"},
            {"name": "Toned Milk", "unit": "L", "unit_price": 56, "cost_price": 46, "stock_qty": 120, "reorder_level": 35, "category": "Milk"},
            {"name": "Fresh Curd", "unit": "kg", "unit_price": 90, "cost_price": 68, "stock_qty": 14, "reorder_level": 10, "category": "Cultured"},
            {"name": "Malai Paneer", "unit": "kg", "unit_price": 380, "cost_price": 300, "stock_qty": 6, "reorder_level": 8, "category": "Paneer"},
        ],
        "voice_prompts": [
            "Show me today's revenue",
            "Log 2 L Full Cream Milk for Sharma family",
            "Which products are running low?",
            "Show this month's performance",
            "Undo my last transaction",
        ],
    },
    "pharmacy": {
        "label": "Pharmacy & Medical",
        "subtitle": "Medicine stock, batch numbers, expiry alerts & sales tracking",
        "accent": "coral",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "sales", "label": "Sales & Bills", "icon": "receipt"},
            {"id": "inventory", "label": "Medicine & Batches", "icon": "box"},
            {"id": "customers", "label": "Patient Accounts", "icon": "users"},
            {"id": "reorder", "label": "Reorder List", "icon": "refresh"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": True,
            "dairy_supply": False,
            "batch_expiry": True,
            "service_bookings": False,
            "bulk_orders": False,
        },
        "starter_products": [
            {"name": "Paracetamol 500mg", "unit": "strip", "unit_price": 22, "cost_price": 15, "stock_qty": 40, "reorder_level": 15, "category": "Fever", "batch_number": "PCM-26A", "expiry_date": "2027-08-31"},
            {"name": "ORS Electrolyte", "unit": "sachet", "unit_price": 25, "cost_price": 17, "stock_qty": 12, "reorder_level": 20, "category": "Hydration", "batch_number": "ORS-26K", "expiry_date": "2027-02-28"},
        ],
        "voice_prompts": [
            "Record a sale of 3 strips Paracetamol 500mg",
            "Which products are running low?",
            "Add 20 boxes ORS Electrolyte to inventory",
            "Show me today's revenue",
        ],
    },
    "hardware": {
        "label": "Hardware Store",
        "subtitle": "Tools, unit stock, sales, customer dues & supplier purchases",
        "accent": "coral",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "sales", "label": "Sales & Purchases", "icon": "receipt"},
            {"id": "inventory", "label": "Product Units", "icon": "box"},
            {"id": "customers", "label": "Customer Dues", "icon": "users"},
            {"id": "reorder", "label": "Reorder List", "icon": "refresh"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": True,
            "dairy_supply": False,
            "batch_expiry": False,
            "service_bookings": False,
            "bulk_orders": False,
        },
        "starter_products": [
            {"name": "PVC Pipe 1 inch", "unit": "length", "unit_price": 180, "cost_price": 140, "stock_qty": 32, "reorder_level": 10, "category": "Plumbing"},
            {"name": "Wall Putty 20kg", "unit": "bag", "unit_price": 620, "cost_price": 510, "stock_qty": 7, "reorder_level": 10, "category": "Paint"},
        ],
        "voice_prompts": [
            "Add 20 boxes to inventory",
            "Record a sale of 4 bags Wall Putty",
            "Show me today's revenue",
            "Prepare my reorder list",
        ],
    },
    "wholesale": {
        "label": "Wholesale & Distribution",
        "subtitle": "Bulk stock, wholesale orders, party accounts & payments",
        "accent": "lime",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "sales", "label": "Bulk Orders", "icon": "receipt"},
            {"id": "inventory", "label": "Bulk Inventory", "icon": "box"},
            {"id": "customers", "label": "Party Accounts", "icon": "users"},
            {"id": "reorder", "label": "Reorder List", "icon": "refresh"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": True,
            "dairy_supply": False,
            "batch_expiry": False,
            "service_bookings": False,
            "bulk_orders": True,
        },
        "starter_products": [
            {"name": "Sugar Carton 50kg", "unit": "carton", "unit_price": 2150, "cost_price": 1980, "stock_qty": 18, "reorder_level": 8, "category": "Bulk"},
            {"name": "Toor Dal Sack 25kg", "unit": "sack", "unit_price": 3400, "cost_price": 3100, "stock_qty": 6, "reorder_level": 8, "category": "Bulk"},
        ],
        "voice_prompts": [
            "Add 20 boxes Sugar Carton to inventory",
            "Show me today's revenue",
            "Which products are running low?",
        ],
    },
    "services": {
        "label": "Services & Studio",
        "subtitle": "Clients, bookings, invoices, payments & expenses",
        "accent": "lime",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "bookings", "label": "Bookings & Tasks", "icon": "calendar"},
            {"id": "customers", "label": "Clients", "icon": "users"},
            {"id": "sales", "label": "Invoices & Payments", "icon": "receipt"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": False,
            "credit_balances": True,
            "reordering": False,
            "dairy_supply": False,
            "batch_expiry": False,
            "service_bookings": True,
            "bulk_orders": False,
        },
        "starter_products": [
            {"name": "AC Servicing", "unit": "visit", "unit_price": 750, "cost_price": 250, "stock_qty": 0, "reorder_level": 0, "category": "Maintenance", "is_service": True},
            {"name": "Consultation Session", "unit": "hour", "unit_price": 1200, "cost_price": 0, "stock_qty": 0, "reorder_level": 0, "category": "Advisory", "is_service": True},
        ],
        "voice_prompts": [
            "Show me today's revenue",
            "Show this month's performance",
            "Record an expense of 500 rupees for transport",
        ],
    },
    "other": {
        "label": "Small & Medium Business",
        "subtitle": "Flexible sales, inventory, customer accounts & voice tracking",
        "accent": "coral",
        "nav": [
            {"id": "overview", "label": "Dashboard", "icon": "grid"},
            {"id": "sales", "label": "Transactions", "icon": "receipt"},
            {"id": "inventory", "label": "Catalog", "icon": "box"},
            {"id": "customers", "label": "Customers", "icon": "users"},
            {"id": "reorder", "label": "Reorder List", "icon": "refresh"},
            {"id": "reports", "label": "Reports", "icon": "chart"},
            {"id": "activity", "label": "Audit Trail", "icon": "history"},
        ],
        "features": {
            "inventory": True,
            "credit_balances": True,
            "reordering": True,
            "dairy_supply": False,
            "batch_expiry": False,
            "service_bookings": False,
            "bulk_orders": False,
        },
        "starter_products": [],
        "voice_prompts": [
            "Show me today's revenue",
            "Which products are running low?",
            "Show this month's performance",
        ],
    },
}


def get_business_module_config(business_type: str) -> Dict[str, Any]:
    return BUSINESS_MODULES.get(business_type, BUSINESS_MODULES["other"])


def get_business_features(business_type: str) -> Dict[str, bool]:
    cfg = get_business_module_config(business_type)
    raw = cfg.get("features") or {}
    return {k: bool(v) for k, v in raw.items()}


def has_business_feature(business_type: str, feature: str) -> bool:
    return get_business_features(business_type).get(feature, False)


def get_currency_symbol(currency: str) -> str:
    return CURRENCY_SYMBOLS.get(currency.upper(), f"{currency.upper()} ")


def format_money(amount: float, currency_symbol: str = "₹") -> str:
    rounded = round(float(amount or 0), 2)
    if rounded == int(rounded):
        return f"{currency_symbol}{int(rounded):,}"
    return f"{currency_symbol}{rounded:,.2f}"
