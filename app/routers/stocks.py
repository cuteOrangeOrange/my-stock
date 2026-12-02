"""股票检索接口：给「加自选」输入框做中文名/代码联想。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.deps import get_conn, require_token
from app.services import stock_names

router = APIRouter(prefix="/api/stocks", tags=["stocks"])


@router.get("/search", summary="按中文名或代码搜索股票")
def search_stocks(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    q: Annotated[str, Query(min_length=1, max_length=20, description="中文名片段或 6 位代码/前缀")],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> dict[str, Any]:
    catalog = stock_names.ensure_loaded(conn)
    items = stock_names.search(conn, q, limit)
    return {"count": len(items), "items": items, "catalog_size": catalog}


@router.post(
    "/refresh",
    summary="强制刷新股票名称库（首次中文搜索会自动触发一次）",
    dependencies=[Depends(require_token)],
)
def refresh_catalog(conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    return {"catalog_size": stock_names.ensure_loaded(conn, force=True)}
