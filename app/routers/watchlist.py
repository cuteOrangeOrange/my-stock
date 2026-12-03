"""自选股接口：同步与复盘都以这里为准。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status

from app.deps import get_conn, require_token
from app.schemas import WatchItem, WatchItemCreate
from app.services import trades as trade_service

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


@router.get("", summary="自选股列表")
def list_watch(conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    items = trade_service.list_watch(conn)
    return {"count": len(items), "items": items}


@router.post(
    "",
    response_model=WatchItem,
    status_code=status.HTTP_201_CREATED,
    summary="添加自选股（已存在则更新名称/备注）",
    dependencies=[Depends(require_token)],
)
def add_watch(payload: WatchItemCreate, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    return trade_service.add_watch(conn, payload.symbol, payload.name, payload.note)


@router.delete(
    "/{symbol}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="移除自选股",
    dependencies=[Depends(require_token)],
)
def remove_watch(
    symbol: Annotated[str, Path(pattern=r"^\d{5,6}$")],
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> Response:
    if not trade_service.remove_watch(conn, symbol):
        raise HTTPException(status_code=404, detail=f"{symbol} 不在自选股中")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
