"""Dashboard summary, reports, and audit trail routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.auth.dependencies import require_business_access
from backend.database.connection import db_session
from backend.services.analytics import get_dashboard_summary
from backend.services.business_config import get_business_module_config

router = APIRouter(prefix="/api/businesses/{business_id}", tags=["dashboard"])


@router.get("/dashboard")
def dashboard(biz: dict = Depends(require_business_access)):
    data = get_dashboard_summary(biz["id"])
    data["business"] = {**biz, "module_config": get_business_module_config(biz["business_type"])}
    return data


@router.get("/activity")
def activity_log(limit: int = 50, biz: dict = Depends(require_business_access)):
    safe_limit = max(1, min(limit, 200))
    with db_session() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM audit_logs WHERE business_id = ? ORDER BY id DESC LIMIT ?",
                (biz["id"], safe_limit),
            ).fetchall()
        ]
    return {"items": rows}
