"""Online SQLite database backup helper."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from backend.config.settings import settings


def create_database_backup(label: str = "manual") -> Dict[str, str | int]:
    """Create a consistent timestamped SQLite backup using sqlite3 online backup API."""
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    safe_label = "".join(ch for ch in label if ch.isalnum() or ch in ("-", "_"))[:24] or "manual"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = settings.backup_dir / f"workflow_voice_{safe_label}_{stamp}.db"

    src = sqlite3.connect(str(settings.database_path))
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    return {
        "filename": backup_path.name,
        "size_bytes": backup_path.stat().st_size,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def list_backups() -> List[Dict[str, str | int]]:
    if not settings.backup_dir.exists():
        return []
    files = sorted(settings.backup_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {
            "filename": p.name,
            "size_bytes": p.stat().st_size,
            "created_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for p in files[:20]
    ]
