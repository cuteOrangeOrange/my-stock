"""行情查询服务：读 stock_daily，支持区间、条数上限、移动均线与最新快照。"""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Sequence

BAR_COLUMNS = (
    "trade_date", "open", "high", "low", "close",
    "volume", "amount", "amplitude", "pct_change", "change", "turnover",
)


def _rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [{key: row[key] for key in BAR_COLUMNS} for row in rows]


def list_bars(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    start: str | None = None,
    end: str | None = None,
    adjust: str = "",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """按时间升序返回 K 线。

    limit 取的是"最近 N 条"：先倒序取 N 条再翻回升序，
    这样 limit=30 拿到的一定是最新 30 个交易日，而不是最早 30 个。
    """
    where = ["symbol = ?", "adjust = ?"]
    params: list[Any] = [symbol, adjust]
    if start:
        where.append("trade_date >= ?")
        params.append(start)
    if end:
        where.append("trade_date <= ?")
        params.append(end)

    clause = " AND ".join(where)
    if limit:
        # 子查询保证"最近 N 条"，外层再按日期升序
        sql = (
            f"SELECT * FROM (SELECT {', '.join(BAR_COLUMNS)} FROM stock_daily "
            f"WHERE {clause} ORDER BY trade_date DESC LIMIT ?) ORDER BY trade_date ASC"
        )
        params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
    else:
        sql = (
            f"SELECT {', '.join(BAR_COLUMNS)} FROM stock_daily "
            f"WHERE {clause} ORDER BY trade_date ASC"
        )
        rows = conn.execute(sql, params).fetchall()
    bars = _rows_to_dicts(rows)
    return fill_series(conn, bars, adjust, symbol=symbol)


def fill_series(
    conn: sqlite3.Connection,
    bars: list[dict[str, Any]],
    adjust: str = "",
    symbol: str | None = None,
) -> list[dict[str, Any]]:
    """给序列里缺涨跌额的 bar 补上前收盘。

    落库时可能因为上游只给 OHLCV（新浪/腾讯）、或者早期数据没补，
    出现 pct_change 为空，前端「涨跌幅」就会显示成「—」。
    这里统一按前一根收盘（序列首根回库查）补齐。
    """
    prev: float | None = None
    for bar in bars:
        if prev is None:
            prev = _prev_close(
                conn, symbol or bar.get("symbol") or "", bar["trade_date"], adjust,
            )
        if prev and (
            bar.get("pct_change") is None or bar.get("change") is None
            or bar.get("amplitude") is None
        ):
            close = bar.get("close")
            if close is not None:
                if bar.get("change") is None:
                    bar["change"] = round(float(close) - prev, 4)
                if bar.get("pct_change") is None:
                    bar["pct_change"] = round((float(close) - prev) / prev * 100, 4)
                if bar.get("amplitude") is None and bar.get("high") is not None and bar.get("low") is not None:
                    bar["amplitude"] = round((float(bar["high"]) - float(bar["low"])) / prev * 100, 4)
        if bar.get("close") is not None:
            prev = float(bar["close"])
    return bars


def _prev_close(conn: sqlite3.Connection, symbol: str, trade_date: str, adjust: str) -> float | None:
    row = conn.execute(
        "SELECT close FROM stock_daily WHERE symbol = ? AND adjust = ? AND trade_date < ? "
        "ORDER BY trade_date DESC LIMIT 1",
        (symbol, adjust, trade_date),
    ).fetchone()
    return float(row["close"]) if row and row["close"] is not None else None


def _fill_derived(conn: sqlite3.Connection, bar: dict[str, Any], adjust: str) -> dict[str, Any]:
    """上游缺字段时用前收盘补齐涨跌额/涨跌幅/振幅。

    新浪、腾讯日线只给 OHLCV，不含 pct_change；东财才有。
    多源降级后如果不补，前端表里的「涨跌幅」会变成「—」。
    """
    close = bar.get("close")
    if close is None:
        return bar
    empty = any(bar.get(key) is None for key in ("change", "pct_change", "amplitude"))
    if not empty:
        return bar
    prev = _prev_close(conn, bar["symbol"], bar["trade_date"], adjust)
    if not prev:
        return bar
    if bar.get("change") is None:
        bar["change"] = round(float(close) - prev, 4)
    if bar.get("pct_change") is None:
        bar["pct_change"] = round((float(close) - prev) / prev * 100, 4)
    if bar.get("amplitude") is None and bar.get("high") is not None and bar.get("low") is not None:
        bar["amplitude"] = round((float(bar["high"]) - float(bar["low"])) / prev * 100, 4)
    return bar


def latest_bar(conn: sqlite3.Connection, symbol: str, adjust: str = "") -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {', '.join(BAR_COLUMNS)} FROM stock_daily "
        "WHERE symbol = ? AND adjust = ? ORDER BY trade_date DESC LIMIT 1",
        (symbol, adjust),
    ).fetchone()
    if not row:
        return None
    return _fill_derived(conn, {key: row[key] for key in BAR_COLUMNS}, adjust)


def latest_snapshot(
    conn: sqlite3.Connection,
    symbols: Sequence[str] | None = None,
    adjust: str = "",
) -> list[dict[str, Any]]:
    """多只股票的最新一根 K 线（用窗口函数一次查完，避免 N 次查询）。"""
    sql = """
        SELECT symbol, trade_date, open, high, low, close, volume, amount,
               amplitude, pct_change, change, turnover
        FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn
            FROM stock_daily WHERE adjust = ?
        ) WHERE rn = 1
    """
    params: list[Any] = [adjust]
    if symbols:
        placeholders = ",".join("?" for _ in symbols)
        sql = f"SELECT * FROM ({sql}) WHERE symbol IN ({placeholders})"
        params.extend(symbols)
    sql += " ORDER BY symbol"
    rows = conn.execute(sql, params).fetchall()
    return [
        _fill_derived(conn, {key: row[key] for key in ("symbol",) + BAR_COLUMNS}, adjust)
        for row in rows
    ]


def add_moving_averages(bars: list[dict[str, Any]], windows: Sequence[int]) -> list[dict[str, Any]]:
    """就地补 MA 字段。

    注意：MA 只能基于当前拿到的窗口计算，若 limit 小于最大 window，
    前几根的 MA 会是 None —— 这是正确行为，不要用 0 或短窗口均值填充。
    """
    for window in windows:
        if window <= 0:
            continue
        queue: list[float] = []
        key = f"ma{window}"
        for bar in bars:
            close = bar.get("close")
            queue.append(float(close) if close is not None else float("nan"))
            if len(queue) > window:
                queue.pop(0)
            if len(queue) == window and all(value == value for value in queue):  # 无 NaN
                bar[key] = round(sum(queue) / window, 4)
            else:
                bar[key] = None
    return bars


def coverage(conn: sqlite3.Connection, adjust: str = "") -> dict[str, Any]:
    row = conn.execute(
        "SELECT COUNT(*) AS rows, COUNT(DISTINCT symbol) AS symbols, "
        "MIN(trade_date) AS start, MAX(trade_date) AS end "
        "FROM stock_daily WHERE adjust = ?",
        (adjust,),
    ).fetchone()
    return dict(row) if row else {"rows": 0, "symbols": 0, "start": None, "end": None}
