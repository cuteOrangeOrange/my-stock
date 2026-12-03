"""行情同步：复用 fetch_a_share_daily.py 的抓取与 UPSERT，避免两套写库逻辑。"""

from __future__ import annotations

import logging
import sys
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fetch_a_share_daily as fetcher  # noqa: E402

from app.config import Settings  # noqa: E402

logger = logging.getLogger(__name__)

#: akshare 部分数据源（新浪日历、cninfo 系）内部用 py_mini_racer 跑 V8，
#: 多线程同时初始化会让进程直接 abort（libmini_racer FATAL）。
#: 同步一律串行：并发进来的请求排队，不会同时打上游。
_SYNC_LOCK = threading.Lock()


def sync_symbols(
    settings: Settings,
    symbols: Sequence[str],
    *,
    adjust: str | None = None,
    full: bool = False,
    start_date: str | None = None,
    sleep: float = 1.0,
) -> dict[str, Any]:
    """逐只同步，单只失败不影响其余；返回可直接给 API 的汇总。"""
    if not symbols:
        return {"results": [], "ok": 0, "error": 0, "rows": 0}

    cfg = fetcher.SyncConfig(
        db_path=Path(settings.db_path),
        adjust=settings.sync_adjust if adjust is None else adjust,
        start_date=start_date or fetcher.DEFAULT_START_DATE,
        end_date=datetime.now().strftime("%Y%m%d"),
        retries=4,
        base_delay=1.0,
        max_delay=30.0,
        sleep_between=sleep,
        full_refresh=full,
        sources=tuple(settings.sync_sources),
        allow_intraday=settings.allow_intraday_sync,
        intraday_cutoff=settings.sync_cutoff,
    )

    import time

    results = []
    with _SYNC_LOCK:
        conn = fetcher.connect(cfg.db_path)
        try:
            for index, symbol in enumerate(symbols, start=1):
                logger.info("同步 (%d/%d) %s", index, len(symbols), symbol)
                try:
                    results.append(fetcher.sync_symbol(conn, symbol, cfg))
                except Exception as exc:  # noqa: BLE001 - 单只异常不阻断批任务
                    logger.exception("[%s] 同步异常", symbol)
                    results.append(fetcher.SyncResult(symbol, "error", 0, "", "", str(exc)))
                if index < len(symbols) and sleep > 0:
                    time.sleep(sleep)
        finally:
            conn.close()

    return {
        "results": [
            {"symbol": r.symbol, "status": r.status, "rows": r.rows,
             "start": r.start, "end": r.end, "error": r.error,
             "source": r.source}
            for r in results
        ],
        "ok": sum(1 for r in results if r.status == "ok"),
        "error": sum(1 for r in results if r.status == "error"),
        "rows": sum(r.rows for r in results),
    }


#: akshare 1.20.45 起把交易日历接口改了名，新旧都兼容
CALENDAR_CANDIDATES = ("calendar_trade_date_hist_sina", "tool_trade_date_hist_sina")


def _load_calendar(conn) -> list[str] | None:
    """拉取并缓存开市日列表；失败返回 None 让调用方降级。"""
    try:
        import akshare as ak

        func = next(
            (getattr(ak, name) for name in CALENDAR_CANDIDATES
             if callable(getattr(ak, name, None))),
            None,
        )
        if func is None:
            raise AttributeError(f"akshare 无 {' / '.join(CALENDAR_CANDIDATES)}")
        frame = func()
    except Exception as exc:  # noqa: BLE001 - 网络/接口异常都不该让任务中断
        logger.warning("交易日历获取失败，退化为工作日判断: %s", exc)
        return None

    column = "trade_date" if "trade_date" in frame.columns else frame.columns[0]
    values = sorted({str(item)[:10] for item in frame[column].tolist()})
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO trade_calendar (trade_date, is_open) VALUES (?, 1)",
            [(item,) for item in values],
        )
    return values


def is_trading_day(conn, day: date) -> bool:
    """优先用缓存/akshare 的交易日历；拿不到日历时退化为"工作日"判断。"""
    key = day.isoformat()
    row = conn.execute("SELECT is_open FROM trade_calendar WHERE trade_date = ?", (key,)).fetchone()
    if row is not None:
        return bool(row["is_open"])

    values = _load_calendar(conn)
    if values is None:
        return day.weekday() < 5

    is_open = key in set(values)
    # 查询日落在日历覆盖区间内时，把"休市"也缓存下来，避免每次都重新拉日历
    if values and values[0] <= key <= values[-1]:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO trade_calendar (trade_date, is_open) VALUES (?, ?)",
                (key, 1 if is_open else 0),
            )
    return is_open


#: 港股 16:00 收盘，比 A 股晚一小时（与采集器的 HK_CUTOFF 保持一致）
HK_CUTOFF = "16:10"


def freshness(
    conn,
    *,
    cutoff: str = "15:05",
    adjust: str = "",
    symbols: Sequence[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """判断库里的行情是否落后于「此刻应该有的最近交易日」。

    规则：只有**交易日 + 已过收盘界线**才要求当天数据。
    - 盘中不催：日线还没走完，写进去是半根；
    - 非交易日不催；
    - 传了 symbols 就逐个比（避免某只票先同步到今天就掩盖其余标的落后）。
    """
    now = now or datetime.now()
    today = now.date()
    try:
        cutoff_time = datetime.strptime(cutoff, "%H:%M").time()
    except ValueError:
        cutoff_time = datetime.strptime(fetcher.DEFAULT_CUTOFF, "%H:%M").time()

    latest_by_symbol: dict[str, str | None] = {}
    if symbols:
        placeholders = ",".join("?" * len(symbols))
        rows = conn.execute(
            f"SELECT symbol, MAX(trade_date) AS end FROM stock_daily "  # noqa: S608 - 占位符由长度生成
            f"WHERE adjust = ? AND symbol IN ({placeholders}) GROUP BY symbol",
            (adjust, *symbols),
        ).fetchall()
        latest_by_symbol = {row["symbol"]: row["end"] for row in rows}
        latest = max((v for v in latest_by_symbol.values() if v), default=None)
    else:
        row = conn.execute(
            "SELECT MAX(trade_date) AS end FROM stock_daily WHERE adjust = ?", (adjust,)
        ).fetchone()
        latest = row["end"] if row else None

    calendar_row = conn.execute(
        "SELECT is_open FROM trade_calendar WHERE trade_date = ?", (today.isoformat(),)
    ).fetchone()
    if calendar_row is not None:
        trading = bool(calendar_row["is_open"])
    else:
        # 日历还没缓存时先按工作日粗判，别让每次刷新页面都去联网拉日历
        trading = today.weekday() < 5

    closed = now.time() >= cutoff_time
    expected = today.isoformat() if (trading and closed) else None

    # 库里一行都没有的标的（新加自选、截图导入自动入池）：
    # 跟收盘没关系，任何时候都该补一次历史，否则 K 线是空的。
    empty_symbols = [s for s in (symbols or []) if latest_by_symbol.get(s) is None]

    stale_symbols: list[str] = []
    if expected:
        if symbols:
            # 港股 16:00 才收盘（另有 10 分钟落库缓冲），A 股的 15:05 界线对港股偏早，
            # 会误判港股整天"落后"。这里按标的所属市场分别给界线。
            hk_cutoff_time = datetime.strptime(HK_CUTOFF, "%H:%M").time()
            for item in symbols:
                latest_day = latest_by_symbol.get(item) or ""
                if len(item) == 5:
                    if now.time() >= hk_cutoff_time and latest_day < expected:
                        stale_symbols.append(item)
                elif latest_day < expected:
                    stale_symbols.append(item)
        elif latest is None or latest < expected:
            stale_symbols = list(symbols or [])

    return {
        "today": today.isoformat(),
        "now": now.strftime("%H:%M"),
        "cutoff": cutoff_time.strftime("%H:%M"),
        "market_closed": closed,
        "is_trading_day": trading,
        "calendar_cached": calendar_row is not None,
        "expected_date": expected,
        "latest_date": latest,
        "stale_symbols": stale_symbols,
        "empty_symbols": empty_symbols,
        "needs_sync": (
            bool(stale_symbols or empty_symbols)
            if symbols
            else bool(expected and (latest is None or latest < expected))
        ),
    }
