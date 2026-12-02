"""定时任务与复盘存档接口。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from app.config import Settings
from app.deps import get_conn, get_settings, require_token
from app.schemas import JobRunRequest, ReviewOut
from app.services import jobs, review
from app.scheduler import describe_jobs

router = APIRouter(prefix="/api", tags=["jobs"])


@router.post(
    "/jobs/close-review",
    summary="手动执行收盘任务（同步行情 + 生成复盘 + 推送飞书）",
    dependencies=[Depends(require_token)],
)
def run_close_job(
    payload: JobRunRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    result = jobs.run_close_job(
        settings,
        trade_date=payload.trade_date,
        force=payload.force,
        send_feishu=payload.send_feishu,
        sync_first=payload.sync_first,
    )
    if result.get("status") == "error":
        raise HTTPException(status_code=500, detail=result)
    return result


@router.get("/jobs", summary="查看定时任务与下次运行时间")
def list_jobs(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    scheduler = getattr(request.app.state, "scheduler", None)
    return {
        "scheduler_enabled": settings.scheduler_enabled,
        "cron": f"{settings.sync_hour:02d}:{settings.sync_minute:02d} (mon-fri, {settings.timezone})",
        "jobs": describe_jobs(scheduler),
    }


@router.get("/reviews", summary="复盘存档列表")
def list_reviews(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT trade_date, headline, model, created_at FROM daily_review "
        "ORDER BY trade_date DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return {"count": len(rows), "items": [dict(row) for row in rows]}


@router.get("/reviews/{trade_date}", response_model=ReviewOut, summary="某日复盘详情")
def get_review(
    trade_date: Annotated[str, Path(pattern=r"^\d{4}-\d{2}-\d{2}$")],
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> dict[str, Any]:
    data = review.load_review(conn, trade_date)
    if not data:
        raise HTTPException(status_code=404, detail=f"{trade_date} 暂无复盘")
    return data
