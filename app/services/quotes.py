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
    return _rows_to_dicts(rows)


def latest_bar(conn: sqlite3.Connection, symbol: str, adjust: str = "") -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {', '.join(BAR_COLUMNS)} FROM stock_daily "
        "WHERE symbol = ? AND adjust = ? ORDER BY trade_date DESC LIMIT 1",
        (symbol, adjust),
    ).fetchone()
    return {key: row[key] for key in BAR_COLUMNS} if row else None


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
        {key: row[key] for key in ("symbol",) + BAR_COLUMNS}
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
