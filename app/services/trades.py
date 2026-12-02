"""交易日志 + 自选股的读写。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Iterable

from app.schemas import TradeCreate, TradeUpdate

TRADE_FIELDS = (
    "id", "symbol", "name", "side", "trade_date", "trade_time",
    "price", "quantity", "fee", "reason", "plan", "emotion",
    "tags", "note", "created_at", "updated_at", "deleted_at",
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _parse_tags(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return [str(item) for item in value] if isinstance(value, list) else []
    except (TypeError, ValueError):
        return [chunk.strip() for chunk in str(raw).split(",") if chunk.strip()]


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = {key: row[key] for key in TRADE_FIELDS if key in row.keys()}
    data["tags"] = _parse_tags(data.get("tags"))
    data["amount"] = round(float(row["price"]) * int(row["quantity"]), 2)
    data.pop("deleted_at", None)
    return data


def create_trade(conn: sqlite3.Connection, payload: TradeCreate) -> dict[str, Any]:
    now = _now()
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO trade_log (
                symbol, name, side, trade_date, trade_time, price, quantity, fee,
                reason, plan, emotion, tags, note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.symbol, payload.name, payload.side, payload.trade_date,
                payload.trade_time, payload.price, payload.quantity, payload.fee,
                payload.reason, payload.plan, payload.emotion,
                json.dumps(payload.tags, ensure_ascii=False), payload.note,
                now, now,
            ),
        )
        trade_id = cursor.lastrowid
    return get_trade(conn, trade_id)  # type: ignore[return-value]


def get_trade(conn: sqlite3.Connection, trade_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM trade_log WHERE id = ? AND deleted_at IS NULL", (trade_id,)
    ).fetchone()
    return row_to_dict(row) if row else None


def list_trades(
    conn: sqlite3.Connection,
    *,
    symbol: str | None = None,
    side: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["deleted_at IS NULL"]
    params: list[Any] = []
    if symbol:
        where.append("symbol = ?")
        params.append(symbol)
    if side:
        where.append("side = ?")
        params.append(side)
    if start:
        where.append("trade_date >= ?")
        params.append(start)
    if end:
        where.append("trade_date <= ?")
        params.append(end)

    sql = (
        f"SELECT * FROM trade_log WHERE {' AND '.join(where)} "
        "ORDER BY trade_date DESC, COALESCE(trade_time, '') DESC, id DESC LIMIT ? OFFSET ?"
    )
    params.extend([limit, offset])
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


def count_trades(conn: sqlite3.Connection, **filters: Any) -> int:
    where = ["deleted_at IS NULL"]
    params: list[Any] = []
    for key in ("symbol", "side", "start", "end"):
        value = filters.get(key)
        if not value:
            continue
        column = "trade_date" if key in ("start", "end") else key
        operator = ">=" if key == "start" else ("<=" if key == "end" else "=")
        where.append(f"{column} {operator} ?")
        params.append(value)
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM trade_log WHERE {' AND '.join(where)}", params
    ).fetchone()
    return int(row["n"]) if row else 0


def update_trade(conn: sqlite3.Connection, trade_id: int, payload: TradeUpdate) -> dict[str, Any] | None:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        return get_trade(conn, trade_id)

    if "tags" in changes and changes["tags"] is not None:
        changes["tags"] = json.dumps(changes["tags"], ensure_ascii=False)
    changes["updated_at"] = _now()

    assignments = ", ".join(f"{key} = ?" for key in changes)
    values = list(changes.values()) + [trade_id]
    with conn:
        cursor = conn.execute(
            f"UPDATE trade_log SET {assignments} WHERE id = ? AND deleted_at IS NULL", values
        )
    if cursor.rowcount == 0:
        return None
    return get_trade(conn, trade_id)


def delete_trade(conn: sqlite3.Connection, trade_id: int) -> bool:
    """软删除：交易日志属于审计材料，不物理删除，便于回看错误决策。"""
    with conn:
        cursor = conn.execute(
            "UPDATE trade_log SET deleted_at = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
            (_now(), _now(), trade_id),
        )
    return cursor.rowcount > 0


def all_trades_for_stats(
    conn: sqlite3.Connection, *, start: str | None = None, end: str | None = None
) -> list[dict[str, Any]]:
    where = ["deleted_at IS NULL"]
    params: list[Any] = []
    if start:
        where.append("trade_date >= ?")
        params.append(start)
    if end:
        where.append("trade_date <= ?")
        params.append(end)
    sql = (
        f"SELECT * FROM trade_log WHERE {' AND '.join(where)} "
        "ORDER BY symbol, trade_date ASC, COALESCE(trade_time, '') ASC, id ASC"
    )
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


# --------------------------------------------------------------------------- #
# 自选股
# --------------------------------------------------------------------------- #

def add_watch(conn: sqlite3.Connection, symbol: str, name: str | None, note: str | None) -> dict[str, Any]:
    with conn:
        conn.execute(
            """
            INSERT INTO watchlist (symbol, name, note, sort_order, created_at)
            VALUES (?, ?, ?, COALESCE((SELECT MIN(sort_order) - 1 FROM watchlist), 0), ?)
            ON CONFLICT (symbol) DO UPDATE SET
                name = COALESCE(excluded.name, watchlist.name),
                note = COALESCE(excluded.note, watchlist.note)
            """,
            (symbol, name, note, _now()),
        )
    row = conn.execute("SELECT * FROM watchlist WHERE symbol = ?", (symbol,)).fetchone()
    return dict(row)


def list_watch(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """按 sort_order 升序返回，也就是「最新加的在最前面」。

    add_watch 插入时取 MIN(sort_order) - 1，所以新标的永远排第一；
    已存在的标的被再次 POST 只会更新名称/备注，不会挪动位置。
    """
    rows = conn.execute("SELECT * FROM watchlist ORDER BY sort_order, symbol").fetchall()
    return [dict(row) for row in rows]


def remove_watch(conn: sqlite3.Connection, symbol: str) -> bool:
    with conn:
        cursor = conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))
    return cursor.rowcount > 0


def symbols_for_sync(conn: sqlite3.Connection, fallback: Iterable[str] = ()) -> list[str]:
    """同步标的：自选股优先，其次配置里的 SYMBOLS，最后是采集器的默认池。"""
    symbols = [item["symbol"] for item in list_watch(conn)]
    if symbols:
        return symbols
    fallback_list = list(fallback)
    if fallback_list:
        return fallback_list
    import fetch_a_share_daily as fetcher

    return list(fetcher.DEFAULT_STOCK_LIST)
