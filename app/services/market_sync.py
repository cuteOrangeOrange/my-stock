"""行情同步：复用 fetch_a_share_daily.py 的抓取与 UPSERT，避免两套写库逻辑。"""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fetch_a_share_daily as fetcher  # noqa: E402

from app.config import Settings  # noqa: E402

logger = logging.getLogger(__name__)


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
