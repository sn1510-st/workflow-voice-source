"""Shared persistent Tasks service reused by REST routes and Gemini voice tools."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.database.connection import atomic_transaction, db_session
from backend.services.transactions import TransactionError, write_audit_log

VALID_TASK_STATUSES = {"pending", "completed"}


def list_tasks(
    business_id: int,
    *,
    status: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    if status is not None and status not in VALID_TASK_STATUSES:
        raise TransactionError("Status filter must be 'pending' or 'completed'.", status_code=400)
    safe_limit = max(1, min(int(limit or 50), 200))
    with db_session() as conn:
        if status:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE business_id = ? AND status = ?
                ORDER BY id DESC LIMIT ?
                """,
                (business_id, status, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE business_id = ?
                ORDER BY CASE status WHEN 'pending' THEN 1 ELSE 2 END, id DESC LIMIT ?
                """,
                (business_id, safe_limit),
            ).fetchall()
    return [dict(r) for r in rows]


def create_task(
    *,
    business_id: int,
    user_id: Optional[int],
    title: str,
    description: str = "",
    source: str = "ui",
) -> Dict[str, Any]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise TransactionError("Task title cannot be empty.", status_code=400)
    if len(clean_title) > 200:
        raise TransactionError("Task title must be 200 characters or fewer.", status_code=400)
    clean_desc = (description or "").strip()[:1000]
    with atomic_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks (business_id, title, description, status)
            VALUES (?, ?, ?, 'pending')
            """,
            (business_id, clean_title, clean_desc),
        )
        tid = cur.lastrowid
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="task",
            entity_id=tid,
            action="create_task",
            summary=f"Created task: {clean_title}",
            source=source,
        )
        row = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())
    return row


def update_task(
    *,
    business_id: int,
    user_id: Optional[int],
    task_id: int,
    updates: Dict[str, Any],
    source: str = "ui",
) -> Dict[str, Any]:
    clean_updates = dict(updates or {})
    if not clean_updates:
        raise TransactionError("No fields supplied to update.", status_code=400)
    if "title" in clean_updates:
        cleaned_title = (clean_updates["title"] or "").strip()
        if not cleaned_title:
            raise TransactionError("Task title cannot be empty.", status_code=400)
        clean_updates["title"] = cleaned_title[:200]
    if "description" in clean_updates and isinstance(clean_updates["description"], str):
        clean_updates["description"] = clean_updates["description"].strip()[:1000]
    if "status" in clean_updates and clean_updates["status"] not in VALID_TASK_STATUSES:
        raise TransactionError("Status must be 'pending' or 'completed'.", status_code=400)

    allowed = {"title", "description", "status"}
    invalid = set(clean_updates.keys()) - allowed
    if invalid:
        raise TransactionError(f"Unsupported task field(s): {', '.join(sorted(invalid))}", status_code=400)

    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND business_id = ?",
            (task_id, business_id),
        ).fetchone()
        if not existing:
            raise TransactionError("Task not found.", status_code=404)

        set_parts = [f"{k} = ?" for k in clean_updates.keys()]
        values = list(clean_updates.values())
        if "status" in clean_updates:
            if clean_updates["status"] == "completed":
                set_parts.append("completed_at = COALESCE(completed_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))")
            else:
                set_parts.append("completed_at = NULL")
        set_parts.append("updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')")
        values.extend([task_id, business_id])
        conn.execute(
            f"UPDATE tasks SET {', '.join(set_parts)} WHERE id = ? AND business_id = ?",
            values,
        )
        after = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="task",
            entity_id=task_id,
            action="update_task",
            summary=f"Updated task: {after['title']} ({after['status']})",
            before=dict(existing),
            after=after,
            source=source,
        )
    return after


def complete_task(
    *,
    business_id: int,
    user_id: Optional[int],
    task_id: int,
    source: str = "ui",
) -> Dict[str, Any]:
    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND business_id = ?",
            (task_id, business_id),
        ).fetchone()
        if not existing:
            raise TransactionError("Task not found.", status_code=404)
        conn.execute(
            """
            UPDATE tasks
            SET status = 'completed',
                completed_at = COALESCE(completed_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ? AND business_id = ?
            """,
            (task_id, business_id),
        )
        after = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="task",
            entity_id=task_id,
            action="complete_task",
            summary=f"Completed task: {after['title']}",
            before=dict(existing),
            after=after,
            source=source,
        )
    return after


def reopen_task(
    *,
    business_id: int,
    user_id: Optional[int],
    task_id: int,
    source: str = "ui",
) -> Dict[str, Any]:
    with atomic_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND business_id = ?",
            (task_id, business_id),
        ).fetchone()
        if not existing:
            raise TransactionError("Task not found.", status_code=404)
        conn.execute(
            """
            UPDATE tasks
            SET status = 'pending',
                completed_at = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ? AND business_id = ?
            """,
            (task_id, business_id),
        )
        after = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
        write_audit_log(
            conn,
            business_id=business_id,
            user_id=user_id,
            entity_type="task",
            entity_id=task_id,
            action="reopen_task",
            summary=f"Reopened task: {after['title']}",
            before=dict(existing),
            after=after,
            source=source,
        )
    return after
