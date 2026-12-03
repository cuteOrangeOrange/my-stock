"""港股相关接口：港股通标的名单。"""

from __future__ import annotations

import logging
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.deps import get_conn, require_token
from app.services import hk_connect

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hk", tags=["hk"])


@router.get("/connect", summary="港股通标的名单（可从本地缓存读，不联网）")
def list_connect(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    query: str | None = Query(default=None, description="按代码前缀或名称过滤"),
    limit: int = Query(default=200, ge=1, le=800),
) -> dict[str, Any]:
    items = hk_connect.list_items(conn, query, limit)
    return {
        "count": len(items),
        "total": hk_connect.count(conn),
        "updated_at": hk_connect.last_updated(conn),
        "stale": hk_connect.is_stale(conn),
        "items": items,
    }


@router.post(
    "/connect/refresh",
    summary="重新拉取港股通名单（东财限流时会失败，库里旧名单保留）",
    dependencies=[Depends(require_token)],
)
def refresh_connect(conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    try:
        written = hk_connect.refresh(conn)
    except Exception as exc:  # noqa: BLE001 - 上游限流/解析失败都要给前端一句人话
        logger.warning("港股通名单刷新失败: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=f"港股通名单刷新失败（{type(exc).__name__}）：{str(exc)[:160]}，库内旧名单仍然可用",
        ) from exc
    return {"count": written, "updated_at": hk_connect.last_updated(conn)}
