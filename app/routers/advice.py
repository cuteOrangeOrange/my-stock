"""买卖点建议接口：规则生成，不调大模型，随时刷新都能对上库里的数字。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app.deps import get_conn
from app.services import advice as advice_service
from app.services import diagnose as diagnose_service

router = APIRouter(prefix="/api/advice", tags=["advice"])

SymbolPath = Annotated[str, Path(pattern=r"^\d{5,6}$", description="6 位 A 股 / 5 位港股代码")]


@router.get(
    "/{symbol}",
    summary="买卖点建议：买点条件 / 观察位、卖点与止盈止损位、今日纪律红线",
)
def get_plan(
    symbol: SymbolPath,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    adjust: str = Query(default="", description="'' / qfq / hfq"),
    lookback: int = Query(
        default=diagnose_service.DEFAULT_LOOKBACK,
        ge=20,
        le=500,
        description="取最近多少根日线算指标",
    ),
) -> dict[str, Any]:
    try:
        return advice_service.build_plan(conn, symbol, adjust=adjust, lookback=lookback)
    except diagnose_service.InsufficientData as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc