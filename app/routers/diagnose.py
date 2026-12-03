"""AI 行情诊断接口。"""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app.config import Settings
from app.deps import get_conn, get_settings
from app.services import diagnose as diagnose_service

router = APIRouter(prefix="/api/analyze", tags=["analyze"])

SymbolPath = Annotated[str, Path(pattern=r"^\d{5,6}$", description="6 位 A 股 / 5 位港股代码")]


@router.get("/{symbol}", summary="AI 诊断单只标的（趋势 / 关键位 / 量价配合）")
def analyze_symbol(
    symbol: SymbolPath,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
    adjust: str = Query(default="", description="'' / qfq / hfq"),
    lookback: int = Query(default=diagnose_service.DEFAULT_LOOKBACK, ge=20, le=500,
                          description="取最近多少根日线做诊断"),
    refresh: bool = Query(default=False, description="true = 忽略缓存强制重算"),
) -> dict[str, Any]:
    try:
        result = diagnose_service.diagnose(
            conn,
            settings,
            symbol,
            adjust=adjust,
            lookback=lookback,
            refresh=refresh,
        )
    except diagnose_service.InsufficientData as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # 兜底：不让诊断把 500 抛给前端裸文本
        raise HTTPException(status_code=502, detail=f"诊断失败: {exc}") from exc
    return diagnose_service.to_response(result)


@router.get("/{symbol}/history", summary="该标的的历史诊断缓存")
def analyze_history(
    symbol: SymbolPath,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    limit: int = Query(default=10, ge=1, le=60),
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT trade_date, model, degraded, bars, created_at, structured "
        "FROM stock_diagnosis WHERE symbol = ? ORDER BY trade_date DESC, created_at DESC LIMIT ?",
        (symbol, limit),
    ).fetchall()

    items = [
        {
            "trade_date": row["trade_date"],
            "model": row["model"],
            "degraded": bool(row["degraded"]),
            "bars": row["bars"],
            "created_at": row["created_at"],
            "one_line": (json.loads(row["structured"]).get("one_line") or ""),
        }
        for row in rows
    ]
    return {"symbol": symbol, "count": len(items), "items": items}
