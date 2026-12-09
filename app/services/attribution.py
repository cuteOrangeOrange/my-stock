"""买卖点归因：按「买入逻辑」和「当时情绪」两条线，看哪类交易在赚钱、哪类在亏钱。

和 `tag_stats` 的关系：那段代码回答的是「哪种战法（标签）赚钱」，本模块把同一套
FIFO 切片再按第二个维度（情绪）切一刀，并给出两个维度共用的「笔数 / 胜率 / 已实现盈亏」
口径，供前端底部「买卖点归因分析」面板直接渲染。

口径（和 tag_stats 保持一致，别的地方别再造一套）：
- 只按**买入侧**的属性归因：卖出时勾的标签、卖出时记的情绪都不参与；
- 一笔卖出如果平掉多个买入批次，先按「卖出 × 分组」合并成一条，再计数 ——
  所以「笔数」是**平仓次数**，一次减仓不会被数成好几笔；
- 一笔买入带多个标签时，这笔盈亏会在每个标签下各算一次，各标签相加 ≠ 账户总盈亏；
- 未平仓的买入只计笔数与成本，不进胜率。
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any, Iterable

from app.services.advice import MIN_SAMPLE, action_summary

#: MIN_SAMPLE 来自 `advice`：样本门槛只有一处定义，建议词和面板才不会被改成两个数

#: 没打标签的买入统一归到「投机」（不是兜底组，是用户定的默认口径）
UNTAGGED = "投机"
NO_EMOTION = "未记情绪"


def _keys(item: dict[str, Any], field: str, empty_label: str) -> list[str]:
    """取一条平仓切段的分组键：tags 是列表，emotion 是字符串。"""
    raw = item.get(field)
    if field == "tags":
        values = [str(tag) for tag in (raw or []) if str(tag).strip()]
        return values or [empty_label]
    value = str(raw).strip() if raw else ""
    return [value or empty_label]


def _bucket(closed: Iterable[dict[str, Any]], field: str, empty_label: str) -> dict[str, list[dict[str, Any]]]:
    """按「卖出 × 分组」合并平仓切段，避免同一笔卖出在同一组里被数成多次。"""
    buckets: dict[str, dict[tuple[int, str], dict[str, Any]]] = defaultdict(dict)
    for item in closed:
        for key in _keys(item, field, empty_label):
            row = buckets[key].get((item["sell_id"], key))
            if row is None:
                row = {
                    "label": key,
                    "sell_id": item["sell_id"],
                    "sell_date": item["sell_date"],
                    "pnl": 0.0,
                    "cost": 0.0,
                    "quantity": 0,
                }
                buckets[key][(item["sell_id"], key)] = row
            row["pnl"] += item["pnl"]
            row["cost"] += item["cost"]
            row["quantity"] += item["quantity"]
    return {key: list(rows.values()) for key, rows in buckets.items()}


def _row(label: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    wins = [row for row in rows if row["pnl"] > 0]
    losses = [row for row in rows if row["pnl"] < 0]
    flat = len(rows) - len(wins) - len(losses)
    closed = len(wins) + len(losses)
    total = sum(row["pnl"] for row in rows)
    return {
        "label": label,
        "closed_count": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        # 持平（扣完手续费正好打平）既不算赢也不算输，但要让人看得见
        "flat": flat,
        "win_rate": round(len(wins) / closed, 4) if closed else None,
        "realized_pnl": round(total, 2),
        "avg_pnl": round(total / closed, 2) if closed else None,
        "avg_win": round(sum(row["pnl"] for row in wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(row["pnl"] for row in losses) / len(losses), 2) if losses else None,
        "small_sample": 0 < len(rows) < MIN_SAMPLE,
        "last_sell_date": max((row["sell_date"] for row in rows), default=None),
    }


def _dimension(
    closed: list[dict[str, Any]],
    open_lots: list[dict[str, Any]],
    field: str,
    empty_label: str,
) -> list[dict[str, Any]]:
    merged = _bucket(closed, field, empty_label)

    # 未平仓：只报笔数，不参与胜率（浮盈浮亏还没落地）
    open_count: dict[str, int] = defaultdict(int)
    for lot in open_lots:
        for key in _keys(lot, field, empty_label):
            open_count[key] += 1

    rows = []
    for label in set(merged) | set(open_count):
        row = _row(label, merged.get(label, []))
        row["open_count"] = open_count.get(label, 0)
        rows.append(row)

    # 赚钱的排最前，亏最多的沉到底：一眼就能分清「贡献利润」和「制造亏损」。
    # 只持仓、还没平仓的组（realized_pnl 恒为 0）一律压在最后——
    # 否则它们会排在亏钱的组前面，看起来像「不赚不亏，比亏钱好」。
    rows.sort(
        key=lambda item: (
            1 if item["closed_count"] else 0,
            item["realized_pnl"],
            item["closed_count"],
        ),
        reverse=True,
    )
    return rows


def _coverage(trades: list[dict[str, Any]], field: str) -> dict[str, Any]:
    buys = [trade for trade in trades if trade["side"] == "buy"]
    covered = [
        trade
        for trade in buys
        if (trade.get("tags") if field == "tags" else trade.get("emotion"))
    ]
    return {
        "buy_count": len(buys),
        "covered_count": len(covered),
        "coverage": round(len(covered) / len(buys), 4) if buys else None,
    }


def summarize(
    conn: sqlite3.Connection, *, start: str | None = None, end: str | None = None
) -> dict[str, Any]:
    """两个维度的归因结果，直接给 `/api/trades/attribution` 与前端面板共用。"""
    from app.services.analytics import fifo_segments
    from app.services.trades import all_trades_for_stats

    trades = all_trades_for_stats(conn, start=start, end=end)
    closed, open_lots = fifo_segments(trades)

    tags = _dimension(closed, open_lots, "tags", UNTAGGED)
    emotions = _dimension(closed, open_lots, "emotion", NO_EMOTION)

    # 未平仓批次里有多少笔没填止损：这是「纪律」维度，比任何胜率都该先处理，
    # 所以跟归因一起算出来，交给 action_summary 出一句提醒。
    stop_by_buy = {trade["id"]: trade.get("stop_loss") for trade in trades}
    unset_stop_lots = sum(
        1 for lot in open_lots if not stop_by_buy.get(lot.get("buy_id"))
    )

    # 账户口径：一笔卖出只算一次（不按标签重复计）
    by_sell: dict[int, float] = defaultdict(float)
    for item in closed:
        by_sell[item["sell_id"]] += item["pnl"]
    realized = sum(by_sell.values())

    payload = {
        "range": {"start": start, "end": end},
        "params": {
            "min_sample": MIN_SAMPLE,
            "note": (
                "按买入侧的逻辑标签 / 情绪归因；一笔卖出平掉多个买入批次时合并计 1 次；"
                "一笔买入带多个标签会在每个标签下各算一次，各标签盈亏相加不等于账户总盈亏；"
                "未平仓只计笔数，不参与胜率"
            ),
        },
        "summary": {
            "closed_count": len(by_sell),
            "realized_pnl": round(realized, 2),
            "buy_count": len([trade for trade in trades if trade["side"] == "buy"]),
            "open_count": len(open_lots),
            "tag_coverage": _coverage(trades, "tags")["coverage"],
            "emotion_coverage": _coverage(trades, "emotion")["coverage"],
        },
        "tags": tags,
        "emotions": emotions,
    }
    payload["actions"] = action_summary(
        payload,
        unset_stop_lots=unset_stop_lots,
        open_lots=len(open_lots),
    )
    return payload