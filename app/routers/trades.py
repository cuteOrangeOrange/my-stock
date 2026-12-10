"""交易日志接口：增删改查 + 统计。"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
    status,
)

from app.config import Settings
from app.deps import get_conn, get_settings, require_token
from app.schemas import ScreenshotImport, TradeCreate, TradeOut, TradeUpdate
from app.services import screenshot as screenshot_service
from app.services import analytics, attribution, stock_names, tag_stats, trades as trade_service

router = APIRouter(prefix="/api/trades", tags=["trades"])

TradeId = Annotated[int, Path(ge=1, description="交易日志 ID")]


@router.get("/pairs", summary="FIFO 买卖配对（K 线连线与点选定位用）")
def get_pairs(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    symbol: str = Query(pattern=r"^\d{5,6}$", description="6 位 A 股 / 5 位港股代码"),
) -> dict[str, Any]:
    return analytics.pair_trades(conn, symbol)


@router.get("/stats", summary="交易统计（FIFO 已实现盈亏、胜率、持仓）")
def get_stats(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
) -> dict[str, Any]:
    return analytics.summarize(conn, start=start, end=end)


@router.get("/attribution", summary="买卖点归因：按买入逻辑 / 当时情绪分组的笔数、胜率与已实现盈亏")
def get_attribution(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
) -> dict[str, Any]:
    return attribution.summarize(conn, start=start, end=end)


@router.get("/tag-stats", summary="按买入逻辑标签统计胜率与盈亏比")
def get_tag_stats(
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    start: str | None = Query(default=None, description="YYYY-MM-DD，含"),
    end: str | None = Query(default=None, description="YYYY-MM-DD，含"),
) -> dict[str, Any]:
    return tag_stats.summarize(conn, start=start, end=end)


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
    symbol: str | None = Query(default=None, pattern=r"^\d{5,6}$"),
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


@router.post(
    "/parse-image",
    summary="识别交割单截图（只解析，不落库）",
    dependencies=[Depends(require_token)],
)
async def parse_image(
    file: Annotated[UploadFile, File(description="券商 App 成交 / 交割单截图")],
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """上传截图 → 返回股票信息与多笔成交，交给前端勾选确认后再导入。"""
    raw = await file.read()
    mime = (file.content_type or "").split(";")[0].strip().lower()
    try:
        result = screenshot_service.parse_screenshot(raw, mime or "image/png", settings)
    except screenshot_service.ScreenshotError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 截图里只读到名称、没读到代码时（港股 HK1810 这类很容易被模型漏掉），用名称反查兜底
    for trade in result["trades"]:
        if trade.get("symbol") or not trade.get("name"):
            continue
        candidates = stock_names.find_by_name(conn, trade["name"])
        if candidates:
            trade["symbol"] = candidates[0]["symbol"]
            if len(candidates) > 1:
                others = "、".join(
                    f"{item['symbol']} {item['name']}" for item in candidates[1:]
                )
                result["warnings"].append(
                    f"名称「{trade['name']}」匹配到多只，先按 {trade['symbol']} 处理；"
                    f"如果不对，可选：{others}"
                )
            else:
                result["warnings"].append(
                    f"截图里没读到代码，已按名称「{trade['name']}」匹配到 {trade['symbol']}"
                )

    missing = [trade for trade in result["trades"] if not trade.get("symbol")]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=(
                f"有 {len(missing)} 笔成交没读到股票代码"
                "（名称也没在名称库里匹配到）；请把带「证券代码」列的部分一起截进来"
            ),
        )

    # 一张交割单可能横跨多只股票：逐笔按自己的代码判重，再按代码汇总给前端
    trades = screenshot_service.annotate_duplicates(conn, result["symbol"], result["trades"])
    duplicates = sum(1 for item in trades if item.get("duplicate_of"))

    watch_symbols = {row["symbol"] for row in trade_service.list_watch(conn)}
    grouped: dict[str, dict[str, Any]] = {}
    for item in trades:
        code = item["symbol"]
        group = grouped.setdefault(
            code,
            {
                "symbol": code,
                "name": "",
                "count": 0,
                "duplicates": 0,
                "in_watchlist": code in watch_symbols,
            },
        )
        group["count"] += 1
        if item.get("duplicate_of"):
            group["duplicates"] += 1
        if not group["name"]:
            group["name"] = (item.get("name") or "").strip() or stock_names.lookup(conn, code)
    for item in grouped.values():
        if not item["name"]:
            item["name"] = stock_names.lookup(conn, item["symbol"])

    symbols = [grouped[key] for key in sorted(grouped)]
    single = symbols[0] if len(symbols) == 1 else None
    return {
        **result,
        "trades": trades,
        "duplicates": duplicates,
        "symbols": symbols,
        "symbol": single["symbol"] if single else "",
        "name": single["name"] if single else None,
        "in_watchlist": bool(single and single["in_watchlist"]),
    }


@router.post(
    "/import",
    summary="批量导入截图识别出的成交（不在自选池会自动加入）",
    dependencies=[Depends(require_token)],
)
def import_trades(
    payload: ScreenshotImport,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> dict[str, Any]:
    try:
        return screenshot_service.import_trades(
            conn,
            symbol=payload.symbol,
            name=payload.name,
            trades=[item.model_dump() for item in payload.trades],
            add_to_watchlist=payload.add_to_watchlist,
            skip_duplicates=payload.skip_duplicates,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
