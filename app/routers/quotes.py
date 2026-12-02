"""行情相关接口。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app.config import Settings
from app.deps import get_conn, get_settings, require_token
from app.schemas import QuoteSeries, SyncRequest
from app.services import market_sync, quotes
from app.services.trades import symbols_for_sync

router = APIRouter(prefix="/api/quotes", tags=["quotes"])

SymbolPath = Annotated[str, Path(pattern=r"^\d{6}$", description="6 位股票代码")]


@router.get("/coverage", summary="库内行情覆盖情况")
def get_coverage(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    adjust: str = Query(default="", description="'' / qfq / hfq"),
) -> dict[str, Any]:
    return quotes.coverage(conn, adjust)


@router.get("/freshness", summary="库里行情是否已更新到最近收盘日")
def get_freshness(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
    symbols: str | None = Query(default=None, description="逗号分隔；不传则看全库"),
    adjust: str = Query(default="", description="'' / qfq / hfq"),
) -> dict[str, Any]:
    wanted = [item.strip() for item in (symbols or "").split(",") if item.strip()] or None
    return market_sync.freshness(
        conn, cutoff=settings.sync_cutoff, adjust=adjust, symbols=wanted,
    )


@router.get("", summary="多只股票的最新快照")
def get_snapshot(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    symbols: str | None = Query(default=None, description="逗号分隔，不传则查全部"),
    adjust: str = Query(default=""),
) -> dict[str, Any]:
    parsed = None
    if symbols:
        parsed = [item.strip() for item in symbols.split(",") if item.strip()]
    items = quotes.latest_snapshot(conn, parsed, adjust)
    return {"count": len(items), "items": items}


@router.get("/{symbol}", summary="某只股票的日线")
def get_bars(
    symbol: SymbolPath,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    limit: int | None = Query(default=None, ge=1, le=5000, description="最近 N 条"),
    adjust: str = Query(default=""),
    ma: str | None = Query(default=None, description="移动均线，如 5,10,20"),
) -> QuoteSeries:
    bars = quotes.list_bars(conn, symbol, start=start, end=end, adjust=adjust, limit=limit)
    if not bars:
        raise HTTPException(status_code=404, detail=f"{symbol} 无行情数据（adjust={adjust!r}），请先同步")
    if ma:
        windows = []
        for token in ma.split(","):
            token = token.strip()
            if token.isdigit() and 1 <= int(token) <= 250:
                windows.append(int(token))
        if windows:
            quotes.add_moving_averages(bars, windows)
    return QuoteSeries(
        symbol=symbol,
        adjust=adjust,
        count=len(bars),
        start=bars[0]["trade_date"],
        end=bars[-1]["trade_date"],
        bars=bars,
    )


@router.get("/{symbol}/latest", summary="某只股票最新一根 K 线")
def get_latest(
    symbol: SymbolPath,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    adjust: str = Query(default=""),
) -> dict[str, Any]:
    bar = quotes.latest_bar(conn, symbol, adjust)
    if not bar:
        raise HTTPException(status_code=404, detail=f"{symbol} 无行情数据")
    return {"symbol": symbol, "adjust": adjust, **bar}


@router.post("/sync", summary="触发行情同步（同步执行，阻塞到完成）", dependencies=[Depends(require_token)])
def sync_quotes(
    payload: SyncRequest,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    symbols = payload.symbols or symbols_for_sync(conn, settings.symbols)
    if not symbols:
        raise HTTPException(status_code=400, detail="股票池为空，请先添加自选股或传 symbols")
    return market_sync.sync_symbols(
        settings,
        symbols,
        adjust=payload.adjust,
        full=payload.full,
        start_date=payload.start_date,
    )
