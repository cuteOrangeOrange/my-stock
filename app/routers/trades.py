"""交易日志接口：增删改查 + 统计。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status

from app.deps import get_conn, require_token
from app.schemas import TradeCreate, TradeOut, TradeUpdate
from app.services import analytics, trades as trade_service

router = APIRouter(prefix="/api/trades", tags=["trades"])

TradeId = Annotated[int, Path(ge=1, description="交易日志 ID")]


@router.get("/stats", summary="交易统计（FIFO 已实现盈亏、胜率、持仓）")
def get_stats(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
) -> dict[str, Any]:
    return analytics.summarize(conn, start=start, end=end)


@router.post(
    "",
    response_model=TradeOut,
    status_code=status.HTTP_201_CREATED,
    summary="新增一笔交易",
    dependencies=[Depends(require_token)],
)
def create_trade(payload: TradeCreate, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    return trade_service.create_trade(conn, payload)


@router.get("", summary="交易日志列表")
def list_trades(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    symbol: str | None = Query(default=None, pattern=r"^\d{6}$"),
    side: str | None = Query(default=None, pattern="^(buy|sell)$"),
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    items = trade_service.list_trades(
        conn, symbol=symbol, side=side, start=start, end=end, limit=limit, offset=offset
    )
    total = trade_service.count_trades(
        conn, symbol=symbol, side=side, start=start, end=end
    )
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@router.get("/{trade_id}", response_model=TradeOut, summary="交易详情")
def get_trade(trade_id: TradeId, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> dict[str, Any]:
    trade = trade_service.get_trade(conn, trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail=f"交易 {trade_id} 不存在")
    return trade


@router.patch(
    "/{trade_id}",
    response_model=TradeOut,
    summary="修改交易（局部更新）",
    dependencies=[Depends(require_token)],
)
def patch_trade(
    trade_id: TradeId,
    payload: TradeUpdate,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> dict[str, Any]:
    trade = trade_service.update_trade(conn, trade_id, payload)
    if not trade:
        raise HTTPException(status_code=404, detail=f"交易 {trade_id} 不存在")
    return trade


@router.delete(
    "/{trade_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除交易（软删除）",
    dependencies=[Depends(require_token)],
)
def delete_trade(trade_id: TradeId, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> Response:
    if not trade_service.delete_trade(conn, trade_id):
        raise HTTPException(status_code=404, detail=f"交易 {trade_id} 不存在")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
