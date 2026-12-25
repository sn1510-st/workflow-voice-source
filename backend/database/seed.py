"""Fictional Indian business demo seed data (Retail/Kirana + Dairy)."""

from __future__ import annotations

from datetime import date, timedelta

from backend.auth.security import hash_password
from backend.database.connection import atomic_transaction, db_session
from backend.services.transactions import write_audit_log


def seed_demo_data() -> None:
    """Seed one demo user owning both a Retail/Kirana store and a Dairy business."""
    with db_session() as conn:
        exists = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if exists > 0:
            return

    today = date.today()
    month_str = today.strftime("%Y-%m")

    with atomic_transaction() as conn:
        # Demo owner
        cur = conn.execute(
            """
            INSERT INTO users (full_name, email, phone, password_hash)
            VALUES (?, ?, ?, ?)
            """,
            ("Ananya Kulkarni", "ananya@workflowvoice.in", "9876543210", hash_password("Demo@2026")),
        )
        user_id = cur.lastrowid

        # Business 1: Retail / Kirana
        cur = conn.execute(
            """
            INSERT INTO businesses (owner_id, name, business_type, currency, currency_symbol, preferred_language, address, setup_completed)
            VALUES (?, ?, 'retail', 'INR', '₹', 'en-IN', ?, 1)
            """,
            (user_id, "Shree Lakshmi Kirana", "Shop 14, Kothrud Main Road, Pune"),
        )
        retail_id = cur.lastrowid

        # Business 2: Dairy
        cur = conn.execute(
            """
            INSERT INTO businesses (owner_id, name, business_type, currency, currency_symbol, preferred_language, address, setup_completed)
            VALUES (?, ?, 'dairy', 'INR', '₹', 'en-IN', ?, 1)
            """,
            (user_id, "Gokul Fresh Dairy", "Plot 7, Cooperative Colony, Anand"),
        )
        dairy_id = cur.lastrowid

        conn.execute("UPDATE users SET active_business_id = ? WHERE id = ?", (retail_id, user_id))

        # --- Retail Products ---
        retail_products = [
            ("Basmati Rice", "RICE-01", "Grains", "kg", 120, 96, 48, 15),
            ("Wheat Atta", "ATTA-02", "Grains", "kg", 54, 44, 65, 20),
            ("Sunflower Oil", "OIL-03", "Oils", "L", 168, 145, 7, 15),
            ("Toor Dal", "DAL-04", "Pulses", "kg", 160, 132, 9, 14),
            ("Assam Tea Pack", "TEA-05", "Beverages", "pack", 145, 118, 22, 10),
            ("Sugar", "SUG-06", "Essentials", "kg", 46, 39, 11, 20),
            ("Bath Soap Box", "SOP-07", "Personal Care", "box", 180, 148, 16, 8),
            ("Masala Chai Spice", "SPC-08", "Spices", "pack", 85, 62, 5, 10),
        ]
        prod_ids = {}
        for name, sku, cat, unit, price, cost, qty, reorder in retail_products:
            c = conn.execute(
                """
                INSERT INTO products (business_id, name, sku, category, unit, unit_price, cost_price, stock_qty, reorder_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (retail_id, name, sku, cat, unit, price, cost, qty, reorder),
            )
            prod_ids[name] = c.lastrowid

        # Low-stock reorder rows for Retail
        for low_name, cur_q, sug_q, unit, est_cost, sup in [
            ("Sunflower Oil", 7, 24, "L", 3480, "Metro Agro Distributors"),
            ("Toor Dal", 9, 20, "kg", 2640, "Mahalaxmi Pulses"),
            ("Sugar", 11, 30, "kg", 1170, "Sahyadri Foods"),
            ("Masala Chai Spice", 5, 16, "pack", 992, "Konkan Spice Hub"),
        ]:
            conn.execute(
                """
                INSERT INTO reorder_items (business_id, product_id, product_name, current_qty, suggested_qty, unit, estimated_cost, supplier_name, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (retail_id, prod_ids[low_name], low_name, cur_q, sug_q, unit, est_cost, sup),
            )

        # --- Retail Customers ---
        retail_customers = [
            ("Ramesh Verma", "9820112233", "ramesh.v@example.in", "Lane 3, Karve Nagar", 3450, "Regular monthly ration account"),
            ("Sunita Deshmukh", "9820445566", "", "Flat 204, Parihar Chowk", 1280, "Pays weekly on Sundays"),
            ("Vikram Patel", "9820778899", "", "Paud Road, Pune", 2100, "Bulk tea & oil buyer"),
            ("Meena Joshi", "9820334455", "", "Bhandarkar Road", 0, "Always UPI cash"),
            ("Arvind Nair", "9820667788", "", "Aundh Phase 2", 890, "Office pantry orders"),
        ]
        cust_ids = {}
        for name, phone, email, addr, bal, notes in retail_customers:
            c = conn.execute(
                """
                INSERT INTO customers (business_id, name, phone, email, address, balance_due, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (retail_id, name, phone, email, addr, bal, notes),
            )
            cust_ids[name] = c.lastrowid

        # --- Retail 14-day realistic transactions ---
        tx_templates = [
            (13, "sale", 2400, 2400, 0, "Meena Joshi", "Basmati Rice", 20, "kg", 120, "upi", "Retail Sale", "Morning grocery order — Meena Joshi"),
            (12, "sale", 1680, 1680, 0, "Vikram Patel", "Sunflower Oil", 10, "L", 168, "cash", "Retail Sale", "10 L Sunflower Oil — Vikram Patel"),
            (11, "purchase", 6400, 6400, 0, "", "Wheat Atta", 145, "kg", 44, "bank", "Stock Purchase", "Mill restock — Wheat Atta"),
            (10, "sale", 1850, 850, 1000, "Ramesh Verma", "Toor Dal", 10, "kg", 160, "credit", "Retail Sale", "Monthly ration on credit — Ramesh Verma"),
            (9, "expense", 1200, 1200, 0, "", "", 0, "", 0, "cash", "Utilities", "Electricity & refrigeration bill"),
            (8, "sale", 2900, 2900, 0, "Meena Joshi", "Assam Tea Pack", 20, "pack", 145, "upi", "Retail Sale", "Bulk tea packs — Meena Joshi"),
            (7, "sale", 2160, 1160, 1000, "Sunita Deshmukh", "Wheat Atta", 40, "kg", 54, "upi", "Retail Sale", "Family atta order — Sunita Deshmukh"),
            (6, "payment", 1500, 1500, -1500, "Vikram Patel", "", 0, "", 0, "upi", "Payment", "Partial dues payment — Vikram Patel"),
            (5, "sale", 3240, 3240, 0, "Arvind Nair", "Bath Soap Box", 18, "box", 180, "card", "Retail Sale", "Office pantry supply — Arvind Nair"),
            (4, "expense", 950, 950, 0, "", "", 0, "", 0, "cash", "Delivery", "Tempo freight & unloading"),
            (3, "sale", 2520, 2520, 0, "Meena Joshi", "Basmati Rice", 21, "kg", 120, "upi", "Retail Sale", "Basmati Rice — Meena Joshi"),
            (2, "sale", 1920, 470, 1450, "Ramesh Verma", "Basmati Rice", 16, "kg", 120, "credit", "Retail Sale", "Credit order — Ramesh Verma"),
            (1, "sale", 2840, 2840, 0, "Arvind Nair", "Assam Tea Pack", 12, "pack", 145, "upi", "Retail Sale", "Pantry tea & snacks — Arvind Nair"),
            (0, "sale", 1440, 1440, 0, "Meena Joshi", "Basmati Rice", 12, "kg", 120, "upi", "Retail Sale", "Morning counter sale — Basmati Rice"),
            (0, "sale", 840, 840, 0, "Vikram Patel", "Sunflower Oil", 5, "L", 168, "cash", "Retail Sale", "5 L Sunflower Oil — Vikram Patel"),
            (0, "expense", 420, 420, 0, "", "", 0, "", 0, "cash", "Packaging", "Paper bags & twine rolls"),
        ]
        for days_ago, t_type, amt, paid, bal_imp, cname, pname, qty, unit, uprice, method, cat, desc in tx_templates:
            d = (today - timedelta(days=days_ago)).isoformat()
            conn.execute(
                """
                INSERT INTO transactions (
                    business_id, tx_type, amount, paid_amount, balance_impact,
                    customer_id, customer_name, product_id, product_name,
                    quantity, unit, unit_price, payment_method, status,
                    category, description, source, tx_date, meta_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, 'seed', ?, '{}')
                """,
                (
                    retail_id, t_type, amt, paid, bal_imp,
                    cust_ids.get(cname), cname, prod_ids.get(pname), pname,
                    qty, unit, uprice, method, cat, desc, d,
                ),
            )

        write_audit_log(
            conn,
            business_id=retail_id,
            user_id=user_id,
            entity_type="business",
            entity_id=retail_id,
            action="seed_initialized",
            summary="Loaded demo inventory, customers, and 14-day sales ledger for Shree Lakshmi Kirana",
            source="system",
        )

        # --- Dairy Products ---
        dairy_products = [
            ("Full Cream Milk", "MLK-FC", "Milk", "L", 68, 56, 110, 35),
            ("Toned Milk", "MLK-TN", "Milk", "L", 56, 46, 140, 40),
            ("Buffalo Milk", "MLK-BF", "Milk", "L", 78, 64, 24, 30),
            ("Fresh Curd", "CRD-01", "Cultured", "kg", 92, 70, 18, 12),
            ("Malai Paneer", "PNR-01", "Paneer", "kg", 380, 305, 5, 8),
            ("Desi Cow Ghee", "GHE-01", "Ghee", "kg", 690, 560, 12, 6),
            ("Masala Buttermilk", "BTM-01", "Beverages", "L", 40, 26, 30, 15),
        ]
        d_prod_ids = {}
        for name, sku, cat, unit, price, cost, qty, reorder in dairy_products:
            c = conn.execute(
                """
                INSERT INTO products (business_id, name, sku, category, unit, unit_price, cost_price, stock_qty, reorder_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (dairy_id, name, sku, cat, unit, price, cost, qty, reorder),
            )
            d_prod_ids[name] = c.lastrowid

        # --- Dairy Customers (monthly accounts) ---
        dairy_customers = [
            ("Sharma Family", "9898112201", "Block A-12", 2040, "Full Cream Milk", 2.0, 4080),
            ("Dr. Kavita Rao", "9898112202", "Green Park 5", 1680, "Toned Milk", 1.5, 2520),
            ("Cafe Saffron", "9898112203", "Station Road", 4250, "Buffalo Milk", 5.0, 11700),
            ("Ramesh Verma", "9898112204", "Tulsi Apartments", 920, "Full Cream Milk", 1.0, 2040),
        ]
        d_cust_ids = {}
        for name, phone, addr, bal, item, qty, rate in dairy_customers:
            c = conn.execute(
                """
                INSERT INTO customers (business_id, name, phone, address, balance_due, daily_supply_item, daily_supply_qty, monthly_billing_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (dairy_id, name, phone, addr, bal, item, qty, rate),
            )
            d_cust_ids[name] = c.lastrowid

        # Daily dairy supply entries (last 7 days)
        for days_ago in range(6, -1, -1):
            d = (today - timedelta(days=days_ago)).isoformat()
            for cname, item, qty, rate in [
                ("Sharma Family", "Full Cream Milk", 2.0, 68),
                ("Dr. Kavita Rao", "Toned Milk", 1.5, 56),
                ("Cafe Saffron", "Buffalo Milk", 5.0, 78),
            ]:
                tot = round(qty * rate, 2)
                txc = conn.execute(
                    """
                    INSERT INTO transactions (
                        business_id, tx_type, amount, paid_amount, balance_impact,
                        customer_id, customer_name, product_id, product_name,
                        quantity, unit, unit_price, payment_method, status,
                        category, description, source, tx_date, meta_json
                    )
                    VALUES (?, 'dairy_supply', ?, 0, ?, ?, ?, ?, ?, ?, 'L', ?, 'monthly_bill', 'completed', 'Daily Supply', ?, 'seed', ?, '{}')
                    """,
                    (
                        dairy_id, tot, tot, d_cust_ids[cname], cname, d_prod_ids[item], item,
                        qty, rate, f"Daily supply: {qty:g} L {item} — {cname}", d,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO dairy_supplies (
                        business_id, customer_id, product_id, product_name, quantity, unit,
                        rate, total_amount, supply_date, billing_month, status, transaction_id
                    )
                    VALUES (?, ?, ?, ?, ?, 'L', ?, ?, ?, ?, 'delivered', ?)
                    """,
                    (dairy_id, d_cust_ids[cname], d_prod_ids[item], item, qty, rate, tot, d, month_str, txc.lastrowid),
                )

        # Extra dairy counter sale & expense
        conn.execute(
            """
            INSERT INTO transactions (
                business_id, tx_type, amount, paid_amount, balance_impact,
                product_id, product_name, quantity, unit, unit_price, payment_method, status,
                category, description, source, tx_date, meta_json
            )
            VALUES (?, 'sale', 1380, 1380, 0, ?, 'Desi Cow Ghee', 2, 'kg', 690, 'upi', 'completed', 'Counter Sale', '2 kg Desi Cow Ghee counter sale', 'seed', ?, '{}')
            """,
            (dairy_id, d_prod_ids["Desi Cow Ghee"], today.isoformat()),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                business_id, tx_type, amount, paid_amount, balance_impact,
                payment_method, status, category, description, source, tx_date, meta_json
            )
            VALUES (?, 'expense', 1400, 1400, 0, 'cash', 'completed', 'Cold Chain', 'Chiller power & ice packs', 'seed', ?, '{}')
            """,
            (dairy_id, (today - timedelta(days=2)).isoformat()),
        )

        write_audit_log(
            conn,
            business_id=dairy_id,
            user_id=user_id,
            entity_type="business",
            entity_id=dairy_id,
            action="seed_initialized",
            summary="Loaded demo daily milk supply, monthly accounts, and dairy catalog for Gokul Fresh Dairy",
            source="system",
        )
