"""Phase B8 security, data integrity, rollback, session expiry, and deployment readiness tests.

Runs completely offline against isolated temporary SQLite databases.
Zero live Gemini, Voqalize, or Cortex calls. Never touches the existing database.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.auth.security import iso_utc, utc_now
from backend.config.settings import settings
from backend.database.connection import atomic_transaction, db_session, init_db
from backend.main import app
from backend.services.transactions import TransactionError, record_transaction
from backend.voice.confirmation import stamp_pending_confirmation, validate_pending_confirmation
from backend.voice.tickets import VoiceTicketError, consume_voice_ticket, issue_voice_ticket


class PhaseB8TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_wfv_b8.db"
        self._orig = (
            settings.database_path,
            settings.seed_demo_data,
            settings.llm_enabled,
            settings.app_env,
        )
        settings.database_path = self._db_path
        settings.seed_demo_data = False
        settings.llm_enabled = False
        settings.app_env = "development"
        init_db()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.client.close()
        settings.database_path, settings.seed_demo_data, settings.llm_enabled, settings.app_env = self._orig
        self._tmpdir.cleanup()

    def _signup(self, email: str = "sec@b8.test", phone: str = "9876560001", biz_type: str = "retail"):
        r = self.client.post(
            "/api/auth/signup",
            json={
                "full_name": "Security User",
                "business_name": "Sec Store",
                "email": email,
                "phone": phone,
                "password": "Password123!",
                "confirm_password": "Password123!",
                "business_type": biz_type,
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["user"], data["businesses"][0]

    def test_expired_session_and_logout_invalidate_access(self) -> None:
        self._signup()
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)

        # Force session expiry in SQLite
        expired = iso_utc(utc_now() - timedelta(minutes=5))
        with atomic_transaction() as conn:
            conn.execute("UPDATE sessions SET expires_at = ?", (expired,))
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        # Login again and logout invalidates cookie session
        self.assertEqual(
            self.client.post("/api/auth/login", json={"identifier": "sec@b8.test", "password": "Password123!"}).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_forgot_password_hides_token_in_production_and_resets_sessions(self) -> None:
        self._signup()
        # In production mode, reset token MUST NOT be echoed in API response
        settings.app_env = "production"
        prod_fp = self.client.post("/api/auth/forgot-password", json={"identifier": "sec@b8.test"})
        self.assertEqual(prod_fp.status_code, 200)
        self.assertIsNone(prod_fp.json().get("prototype_reset_token"))

        # In dev mode, token works once and invalidates existing sessions
        settings.app_env = "development"
        dev_fp = self.client.post("/api/auth/forgot-password", json={"identifier": "sec@b8.test"})
        token = dev_fp.json()["prototype_reset_token"]
        self.assertTrue(token)
        rr = self.client.post(
            "/api/auth/reset-password",
            json={"token": token, "new_password": "NewPassword456!", "confirm_password": "NewPassword456!"},
        )
        self.assertEqual(rr.status_code, 200)
        # Reusing token fails
        self.assertEqual(
            self.client.post(
                "/api/auth/reset-password",
                json={"token": token, "new_password": "NewPassword789!", "confirm_password": "NewPassword789!"},
            ).status_code,
            400,
        )
        # Old session invalidated
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_voice_ticket_expiry_and_cross_business_rejection(self) -> None:
        user, biz = self._signup()
        other_user_id = None
        with atomic_transaction() as conn:
            other_user_id = conn.execute(
                "INSERT INTO users (full_name, email, phone, password_hash) VALUES ('Other', 'other@b8.test', '9876560099', 'hash')"
            ).lastrowid
        # Cannot issue ticket for a business owned by someone else
        with self.assertRaises(VoiceTicketError):
            issue_voice_ticket(user_id=other_user_id, business_id=biz["id"])

        # Expired ticket is rejected
        t = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])["ticket"]
        with atomic_transaction() as conn:
            conn.execute("UPDATE voice_connect_tickets SET expires_at = ?", (iso_utc(utc_now() - timedelta(minutes=1)),))
        with self.assertRaises(VoiceTicketError):
            consume_voice_ticket(t)

        # Valid ticket consumed once, second attempt rejected
        t2 = issue_voice_ticket(user_id=user["id"], business_id=biz["id"])["ticket"]
        u_out, b_out = consume_voice_ticket(t2)
        self.assertEqual(u_out["id"], user["id"])
        self.assertEqual(b_out["id"], biz["id"])
        with self.assertRaises(VoiceTicketError):
            consume_voice_ticket(t2)

    def test_transaction_rollback_on_insufficient_stock_preserves_state(self) -> None:
        user, biz = self._signup()
        prod = self.client.post(
            f"/api/businesses/{biz['id']}/products",
            json={"name": "Oil", "unit": "L", "unit_price": 150, "stock_qty": 3, "reorder_level": 1},
        ).json()
        cust = self.client.post(f"/api/businesses/{biz['id']}/customers", json={"name": "Ramesh", "balance_due": 100}).json()

        with self.assertRaises(TransactionError):
            record_transaction(
                business_id=biz["id"],
                user_id=user["id"],
                tx_type="sale",
                product_id=prod["id"],
                customer_id=cust["id"],
                quantity=10,
                payment_method="credit",
            )
        with db_session() as conn:
            self.assertEqual(conn.execute("SELECT stock_qty FROM products WHERE id = ?", (prod["id"],)).fetchone()["stock_qty"], 3)
            self.assertEqual(conn.execute("SELECT balance_due FROM customers WHERE id = ?", (cust["id"],)).fetchone()["balance_due"], 100)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions WHERE business_id = ?", (biz["id"],)).fetchone()[0], 0)

    def test_confirmation_binding_rejects_tampered_user_or_business(self) -> None:
        stamped = stamp_pending_confirmation({"action": "delete_product", "product_id": 42}, user_id=1, business_id=10)
        self.assertTrue(validate_pending_confirmation(stamped, user_id=1, business_id=10)[0])
        self.assertFalse(validate_pending_confirmation(stamped, user_id=2, business_id=10)[0])
        self.assertFalse(validate_pending_confirmation(stamped, user_id=1, business_id=11)[0])
        # Expired
        expired = dict(stamped, expires_at=1)
        self.assertFalse(validate_pending_confirmation(expired, user_id=1, business_id=10)[0])

    def test_backup_error_does_not_leak_filesystem_paths(self) -> None:
        _, biz = self._signup()
        with patch("backend.routes.business_routes.create_database_backup", side_effect=OSError(r"C:\secret\path\fail.db")):
            r = self.client.post(f"/api/businesses/{biz['id']}/backups")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("secret", r.json()["detail"].lower())
        self.assertNotIn("c:\\", r.json()["detail"].lower())

    def test_security_headers_and_start_sh_integrity(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("x-frame-options"), "SAMEORIGIN")
        self.assertEqual(r.headers.get("referrer-policy"), "strict-origin-when-cross-origin")

        start_sh = (Path(__file__).resolve().parent.parent / "start.sh").read_text(encoding="utf-8")
        self.assertIn("backend.voice.agent_brain", start_sh)
        self.assertIn("uvicorn backend.main:app", start_sh)
        self.assertIn("SIGTERM", start_sh)
        self.assertNotIn("GEMINI_API_KEY=", start_sh)


if __name__ == "__main__":
    unittest.main()
