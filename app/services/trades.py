"""交易日志 + 自选股的读写。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Iterable

from app.schemas import TradeCreate, TradeUpdate

TRADE_FIELDS = (
    "id", "symbol", "name", "side", "trade_date", "trade_time",
    "price", "quantity", "fee", "stop_loss", "target_price", "reason", "plan", "emotion",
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
                stop_loss, target_price,
                reason, plan, emotion, tags, note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.symbol, payload.name, payload.side, payload.trade_date,
                payload.trade_time, payload.price, payload.quantity, payload.fee,
                payload.stop_loss, payload.target_price,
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


# 价格比较容差：截图识别出来的价格可能带 0.001 级误差，不能用等号
PRICE_EPS = 0.005


def find_duplicate(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    side: str,
    trade_date: str,
    trade_time: str | None,
    price: float,
    quantity: int,
) -> tuple[dict[str, Any] | None, str]:
    """找库中「同一笔成交」。

    判重口径 = 股票 + 买卖方向 + 成交日期 + 成交时间 + 成交价（±0.005）+ 数量。
    - 时间对得上 → `exact`，几乎肯定是同一笔（重复导入同一张截图就是这种）；
    - 两边有一边没记时间（手工补录过、或截图把时间裁掉了）→ 退化成
      「同标的同日同方向同价同量」也算重复，记为 `time-missing`。
    手续费不参与判定：券商费用有最低 5 元、按成交额比例等差异，拿来比会漏判。
    """
    rows = conn.execute(
        """
        SELECT * FROM trade_log
        WHERE deleted_at IS NULL AND symbol = ? AND side = ? AND trade_date = ?
          AND quantity = ? AND ABS(price - ?) < ?
        """,
        (symbol, side, trade_date, int(quantity), float(price), PRICE_EPS),
    ).fetchall()
    if not rows:
        return None, ""

    for row in rows:
        if (row["trade_time"] or "") == (trade_time or ""):
            return row_to_dict(row), "exact"

    for row in rows:
        # 只有「至少一边没时间」才降级匹配，避免同一价位同量的两笔真实成交被误判
        if not row["trade_time"] or not trade_time:
            return row_to_dict(row), "time-missing"

    return None, ""


SPLIT_WINDOW_SECONDS = 300


def _clock_seconds(value: str | None) -> int | None:
    """`13:24:09` -> 48249；解析不了就当没时间。"""
    if not value:
        return None
    parts = str(value).strip().split(":")
    if len(parts) < 2:
        return None
    try:
        numbers = [int(item) for item in parts[:3]]
    except ValueError:
        return None
    while len(numbers) < 3:
        numbers.append(0)
    return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]


def find_split_duplicates(
    conn: sqlite3.Connection, trades: Iterable[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """券商拆单/并单造成的「看起来不一样、其实是同一批成交」。

    实际场景：交割单里同一价位拆成两笔（100 股 + 100 股，时间差 1 秒），
    而库里当时是手工按合计录了一条（200 股）。逐笔精确判重会漏掉，
    重复导入就把仓位算成两倍。

    口径：股票 + 方向 + 日期 + 价格（±0.005）分桶，桶内时间跨度 ≤ 5 分钟，
    且截图合计股数 == 库里同价位合计股数时，整桶判为库里已有成交。
    两边股数对不上就不动，交给用户自己判断。
    """
    buckets: dict[tuple, list[int]] = {}
    items = list(trades)
    for index, item in enumerate(items):
        code = (item.get("symbol") or "").strip()
        if not code:
            continue
        key = (
            code,
            item["side"],
            item["trade_date"],
            round(float(item["price"]), 3),
        )
        buckets.setdefault(key, []).append(index)

    found: dict[int, dict[str, Any]] = {}
    for (code, side, trade_date, price), indexes in buckets.items():
        if len(indexes) < 2:
            continue  # 单笔的走精确判重就够了，这里只管拆单
        clocks = [_clock_seconds(items[index].get("trade_time")) for index in indexes]
        if any(item is None for item in clocks):
            continue
        if max(clocks) - min(clocks) > SPLIT_WINDOW_SECONDS:
            continue
        parsed_quantity = sum(int(items[index]["quantity"]) for index in indexes)

        rows = conn.execute(
            """
            SELECT * FROM trade_log
            WHERE deleted_at IS NULL AND symbol = ? AND side = ? AND trade_date = ?
              AND ABS(price - ?) < ?
            """,
            (code, side, trade_date, float(price), PRICE_EPS),
        ).fetchall()
        nearby = []
        for row in rows:
            clock = _clock_seconds(row["trade_time"])
            if clock is None:
                nearby.append(row)          # 手工补录常常只有日期
            elif min(clocks) - SPLIT_WINDOW_SECONDS <= clock <= max(clocks) + SPLIT_WINDOW_SECONDS:
                nearby.append(row)
        if not nearby:
            continue
        if sum(int(row["quantity"]) for row in nearby) != parsed_quantity:
            continue
        target = row_to_dict(nearby[0])
        for index in indexes:
            found[index] = target
    return found


def trades_for_symbol(conn: sqlite3.Connection, symbol: str) -> list[dict[str, Any]]:
    """某只标的的全部成交（含已软删除之外的），按时间正序。

    FIFO 配对必须吃全量：只取窗口内的成交，窗口前买的仓会被当成
    「卖了却没有对应买入」，K 线上的连线就断了。
    """
    rows = conn.execute(
        "SELECT * FROM trade_log WHERE deleted_at IS NULL AND symbol = ? "
        "ORDER BY trade_date ASC, COALESCE(trade_time, '') ASC, id ASC",
        (symbol,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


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
    # 港股 5 位 / A 股 6 位；再标一下是不是港股通标的，前端好打徽标
    hk_symbols = {
        row[0] for row in conn.execute("SELECT symbol FROM hk_connect").fetchall()
    }
    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["market"] = "hk" if len(str(row["symbol"])) == 5 else "cn"
        item["hk_connect"] = row["symbol"] in hk_symbols
        items.append(item)
    return items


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
