"""按「买入逻辑标签」拆战绩：哪套战法真的赚钱。

为什么要单独一个模块，而不是在 `analytics.summarize` 里加一段：
`fifo_match()` 只关心「这笔卖出赚了多少」，配对完就把买入批次丢了；
要按标签归因，必须在 FIFO 里**记住每个买入批次带着哪些标签**，
卖出时把盈亏按成本比例摊回这些批次。这是两套数据结构，硬塞进 summarise 会互相拖累。

口径：
- 只按**买入侧**的标签归因。卖出时勾的标签不参与（一笔卖出可能同时平掉多个标签的仓位，
  拿卖出标签归因会把不同战法混在一起）。
- 一笔卖出如果吃了好几个买入批次，先按「卖出 × 标签」合并再计数，
  所以「交易次数」是**平仓次数**，不是买入批次数；否则一次减仓会被数成好几笔。
- 一笔买入可以打多个标签（如「放量突破 + 跟随趋势」），这笔盈亏会**同时计入每个标签**，
  各标签的盈亏相加不等于账户总盈亏——看板里会写明，不做假平账。
- 未平仓的买入只统计「笔数 / 成本」，浮动盈亏不计入胜率。
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict, deque
from datetime import date
from typing import Any, Iterable

#: 少于这个平仓样本数，胜率只能当参考（看板里标灰）
MIN_SAMPLE = 5

#: 没打标签的买入归到这一组
UNTAGGED = "未打标签"


def _days_between(start: str, end: str) -> int | None:
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def fifo_with_tags(
    trades: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """FIFO 配对，并把买入标签带到平仓结果上。

    返回 `(closed, open_lots)`：
    - `closed`：每段「卖出 × 买入批次」，带 `tags` / `pnl` / `pnl_pct` / `hold_days`；
    - `open_lots`：还没卖掉的买入批次（带标签与成本），用来算未平仓的笔数。
    """
    lots: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    closed: list[dict[str, Any]] = []

    ordered = sorted(
        trades,
        key=lambda t: (t["symbol"], t["trade_date"], t.get("trade_time") or "", t["id"]),
    )
    for trade in ordered:
        symbol = trade["symbol"]
        quantity = int(trade["quantity"])
        price = float(trade["price"])
        fee = float(trade.get("fee") or 0)
        bucket = lots[symbol]

        if trade["side"] == "buy":
            unit_fee = fee / quantity if quantity else 0.0
            bucket.append(
                {
                    "symbol": symbol,
                    "quantity": quantity,
                    "unit_cost": price + unit_fee,
                    "buy_id": trade["id"],
                    "buy_date": trade["trade_date"],
                    "tags": [str(tag) for tag in (trade.get("tags") or [])],
                }
            )
            continue

        remaining = quantity
        matched = 0
        total_cost = 0.0
        portions: list[tuple[dict[str, Any], int, float]] = []
        while remaining > 0 and bucket:
            lot = bucket[0]
            take = min(remaining, lot["quantity"])
            cost = take * lot["unit_cost"]
            portions.append((lot, take, cost))
            total_cost += cost
            matched += take
            lot["quantity"] -= take
            remaining -= take
            if lot["quantity"] <= 0:
                bucket.popleft()

        # 卖空 / 数据不全（卖了但没有对应买入）时不做假设，直接跳过
        if matched == 0:
            continue

        matched_fee = fee * (matched / quantity)
        for lot, take, cost in portions:
            # 逐股结算：这笔卖出分到该批次 take 股，按「卖价 - 该批成本」算，
            # 手续费按股数摊。不能按成本占比分收入——那会把便宜批次的利润
            # 摊给贵批次，归因出来的战法盈亏就失真了。
            fee_share = matched_fee * (take / matched) if matched else 0.0
            portion_pnl = take * price - cost - fee_share
            closed.append(
                {
                    "symbol": symbol,
                    "sell_id": trade["id"],
                    "sell_date": trade["trade_date"],
                    "buy_id": lot["buy_id"],
                    "buy_date": lot["buy_date"],
                    "quantity": take,
                    "cost": round(cost, 2),
                    "pnl": round(portion_pnl, 2),
                    "pnl_pct": round((price / lot["unit_cost"] - 1) * 100, 2),
                    "hold_days": _days_between(lot["buy_date"], trade["trade_date"]),
                    "tags": lot["tags"],
                }
            )

    open_lots = [lot for bucket in lots.values() for lot in bucket if lot["quantity"] > 0]
    return closed, open_lots


def _merge_by_sell_tag(closed: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按「卖出 × 标签」合并平仓段，得到每个标签的独立战绩。"""
    buckets: dict[str, dict[tuple[int, str], dict[str, Any]]] = defaultdict(dict)
    for item in closed:
        tags = item["tags"] or [UNTAGGED]
        for tag in tags:
            key = (item["sell_id"], tag)
            row = buckets[tag].get(key)
            if row is None:
                row = {
                    "tag": tag,
                    "sell_id": item["sell_id"],
                    "sell_date": item["sell_date"],
                    "symbol": item["symbol"],
                    "pnl": 0.0,
                    "cost": 0.0,
                    "quantity": 0,
                    "hold_days": item["hold_days"],
                }
                buckets[tag][key] = row
            row["pnl"] += item["pnl"]
            row["cost"] += item["cost"]
            row["quantity"] += item["quantity"]
    return {tag: list(rows.values()) for tag, rows in buckets.items()}


def _summarize_rows(rows: list[dict[str, Any]], tag: str) -> dict[str, Any]:
    wins = [row for row in rows if row["pnl"] > 0]
    losses = [row for row in rows if row["pnl"] < 0]
    closed = len(wins) + len(losses)
    gross_win = sum(row["pnl"] for row in wins)
    gross_loss = sum(row["pnl"] for row in losses)
    avg_win = gross_win / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    holds = [row["hold_days"] for row in rows if row["hold_days"] is not None]
    pcts = [row["pnl"] / row["cost"] * 100 for row in rows if row["cost"]]

    return {
        "tag": tag,
        "closed_count": closed,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / closed, 4) if closed else None,
        "total_pnl": round(sum(row["pnl"] for row in rows), 2),
        "avg_pnl": round(sum(row["pnl"] for row in rows) / closed, 2) if closed else None,
        "avg_pnl_pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        # 盈亏比：平均赚 / 平均亏（看板主列）；profit_factor 是总赚 / 总亏，两者别混
        "payoff_ratio": round(avg_win / abs(avg_loss), 2) if avg_win and avg_loss else None,
        "profit_factor": round(gross_win / abs(gross_loss), 2) if gross_loss else None,
        "best": round(max(rows, key=lambda row: row["pnl"])["pnl"], 2) if rows else None,
        "worst": round(min(rows, key=lambda row: row["pnl"])["pnl"], 2) if rows else None,
        "avg_hold_days": round(sum(holds) / len(holds), 1) if holds else None,
        "small_sample": 0 < closed < MIN_SAMPLE,
        "last_sell_date": max((row["sell_date"] for row in rows), default=None),
    }


def summarize(conn: sqlite3.Connection, start: str | None = None, end: str | None = None) -> dict[str, Any]:
    """按买入标签汇总战绩，返回结构直接给 `/api/trades/tag-stats` 与 CLI 脚本共用。"""
    from app.services.trades import all_trades_for_stats

    trades = all_trades_for_stats(conn, start=start, end=end)
    closed, open_lots = fifo_with_tags(trades)

    buys = [trade for trade in trades if trade["side"] == "buy"]
    buy_by_tag: dict[str, int] = defaultdict(int)
    tagged_buy_count = 0
    for trade in buys:
        tags = [str(tag) for tag in (trade.get("tags") or [])]
        if tags:
            tagged_buy_count += 1
        for tag in tags or [UNTAGGED]:
            buy_by_tag[tag] += 1

    open_by_tag: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "cost": 0.0})
    for lot in open_lots:
        tags = lot["tags"] or [UNTAGGED]
        for tag in tags:
            open_by_tag[tag]["count"] += 1
            open_by_tag[tag]["cost"] += lot["quantity"] * lot["unit_cost"]

    merged = _merge_by_sell_tag(closed)
    scores: list[dict[str, Any]] = []
    for tag in set(buy_by_tag) | set(merged):
        rows = merged.get(tag, [])
        score = _summarize_rows(rows, tag)
        score["buy_count"] = buy_by_tag.get(tag, 0)
        score["open_count"] = open_by_tag.get(tag, {}).get("count", 0)
        score["open_cost"] = round(open_by_tag.get(tag, {}).get("cost", 0.0), 2)
        scores.append(score)

    scores.sort(
        key=lambda item: (item["closed_count"], item["buy_count"], item["total_pnl"]),
        reverse=True,
    )
    tags = [item for item in scores if item["tag"] != UNTAGGED]
    untagged = next((item for item in scores if item["tag"] == UNTAGGED), None)

    return {
        "range": {"start": start, "end": end},
        "params": {
            "min_sample": MIN_SAMPLE,
            "note": (
                "按买入时勾的标签归因；一笔卖出平掉多个买入批次时按「卖出×标签」合并计 1 次；"
                "一笔买入带多个标签时会在多个战法里各算一次，因此各标签盈亏相加不等于账户总盈亏；"
                "未平仓只计笔数与成本，不参与胜率"
            ),
        },
        "overview": {
            "buy_count": len(buys),
            "tagged_buy_count": tagged_buy_count,
            "tag_coverage": round(tagged_buy_count / len(buys), 4) if buys else None,
            "tag_count": len(tags),
            # 平仓次数（按卖出笔数去重，不是「卖出×标签」的组合数）
            "closed_count": len({item["sell_id"] for item in closed}),
            # 其中买入了标签、能归因到某个战法的卖出笔数
            "tagged_closed_count": len(
                {item["sell_id"] for item in closed if item["tags"]}
            ),
        },
        "tags": tags,
        "untagged": untagged,
    }
