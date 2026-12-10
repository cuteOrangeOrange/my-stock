"""交易统计：FIFO 配对计算已实现盈亏、胜率、持仓与月度分布。

为什么用 FIFO 而不是简单加权平均：
A 股同一标的会多次加仓/减仓，加权平均法无法回答"哪一笔卖出赚了"，
而复盘最需要的恰恰是逐笔结果与胜率。
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date
from typing import Any, Iterable


def fifo_match(trades: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """把卖出与最早买入配对，返回每笔卖出的已实现结果。

    约定：
    - 买入手续费摊进成本单价，卖出手续费从收入里扣；
    - 卖出数量超过持仓时，只对已匹配部分结算，剩余部分忽略（不做卖空假设）。
    """
    lots: dict[str, deque[list[float]]] = defaultdict(deque)
    results: list[dict[str, Any]] = []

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
            bucket.append([quantity, price + unit_fee])
            continue

        remaining = quantity
        cost = 0.0
        matched = 0
        while remaining > 0 and bucket:
            lot = bucket[0]
            take = min(remaining, lot[0])
            cost += take * lot[1]
            lot[0] -= take
            remaining -= take
            matched += take
            if lot[0] <= 0:
                bucket.popleft()

        if matched == 0:
            continue

        matched_fee = fee * (matched / quantity)
        revenue = matched * price - matched_fee
        pnl = revenue - cost
        cost_basis = cost / matched if matched else 0.0
        results.append({
            "id": trade["id"],
            "symbol": symbol,
            "name": trade.get("name"),
            "sell_date": trade["trade_date"],
            "matched_quantity": matched,
            "avg_cost": round(cost_basis, 4),
            "sell_price": price,
            "pnl": round(pnl, 2),
            "pnl_pct": round((price / cost_basis - 1) * 100, 2) if cost_basis else None,
        })
    return results


def fifo_segments(
    trades: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """FIFO 配对，按「卖出 × 买入批次」切片返回，带上两端价格与买入标签。

    和 `fifo_match()` 的区别：`fifo_match()` 只回答「这笔卖出赚了多少」，配对完
    就把买入批次丢了；这里要回答「这笔卖出平掉的是哪几笔买入、各赚多少」——
    K 线要把买卖点连成一条线，必须拿到每一段的两个端点（日期 + 价格）。

    返回 `(closed, open_lots)`：`closed` 每段都带 `buy_id/sell_id` 与 `pnl/pnl_pct`，
    `open_lots` 是还没卖掉的买入批次，用来在图上标「持仓中」。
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
                    "buy_time": trade.get("trade_time"),
                    "buy_price": price,
                    "tags": [str(tag) for tag in (trade.get("tags") or [])],
                    # 归因面板要按「当时情绪」分组，情绪也随身带到平仓切段上
                    "emotion": trade.get("emotion"),
                }
            )
            continue

        remaining = quantity
        matched = 0
        portions: list[tuple[dict[str, Any], int, float]] = []
        while remaining > 0 and bucket:
            lot = bucket[0]
            take = min(remaining, lot["quantity"])
            cost = take * lot["unit_cost"]
            portions.append((lot, take, cost))
            matched += take
            remaining -= take
            lot["quantity"] -= take
            if lot["quantity"] <= 0:
                bucket.popleft()

        # 卖空 / 数据不全（卖了但没有对应买入）时不做假设，直接跳过
        if matched == 0:
            continue

        matched_fee = fee * (matched / quantity) if quantity else 0.0
        for lot, take, cost in portions:
            # 逐股结算：手续费按股数摊。不能按成本占比分收入——那会把便宜批次的
            # 利润摊给贵批次，连线上的收益率就失真了。
            fee_share = matched_fee * (take / matched) if matched else 0.0
            closed.append(
                {
                    "symbol": symbol,
                    "buy_id": lot["buy_id"],
                    "buy_date": lot["buy_date"],
                    "buy_time": lot.get("buy_time"),
                    "buy_price": lot["buy_price"],
                    "sell_id": trade["id"],
                    "sell_date": trade["trade_date"],
                    "sell_time": trade.get("trade_time"),
                    "sell_price": price,
                    "quantity": take,
                    "unit_cost": round(lot["unit_cost"], 4),
                    "cost": round(cost, 2),
                    "pnl": round(take * price - cost - fee_share, 2),
                    "pnl_pct": round((price / lot["unit_cost"] - 1) * 100, 2),
                    "hold_days": _days_between(lot["buy_date"], trade["trade_date"]),
                    "tags": lot["tags"],
                    "emotion": lot.get("emotion"),
                }
            )

    open_lots = [lot for bucket in lots.values() for lot in bucket if lot["quantity"] > 0]
    return closed, open_lots


def _days_between(start: str, end: str) -> int | None:
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def pair_trades(conn, symbol: str) -> dict[str, Any]:
    """某只标的的 FIFO 配对结果，给 K 线连线和点选定位用。

    取的是该标的**全部**成交，不按日期截断：只取窗口内的话，窗口开始前买的仓
    会被当成「卖了却没有对应买入」，连线就断了。
    """
    from app.services.trades import trades_for_symbol

    trades = trades_for_symbol(conn, symbol)
    closed, open_lots = fifo_segments(trades)

    pairs = [
        {
            "buy_id": item["buy_id"],
            "buy_date": item["buy_date"],
            "buy_time": item["buy_time"],
            "buy_price": item["buy_price"],
            "sell_id": item["sell_id"],
            "sell_date": item["sell_date"],
            "sell_time": item["sell_time"],
            "sell_price": item["sell_price"],
            "quantity": item["quantity"],
            "unit_cost": item["unit_cost"],
            "pnl": item["pnl"],
            "pnl_pct": item["pnl_pct"],
            "hold_days": item["hold_days"],
            "tags": item["tags"],
        }
        for item in sorted(closed, key=lambda row: (row["sell_date"], row["buy_date"], row["buy_id"]))
    ]

    wins = [item for item in pairs if item["pnl"] > 0]
    losses = [item for item in pairs if item["pnl"] < 0]
    closed_count = len(wins) + len(losses)
    pcts = [item["pnl_pct"] for item in pairs if item["pnl_pct"] is not None]

    return {
        "symbol": symbol,
        "pairs": pairs,
        "open_lots": [
            {
                "buy_id": lot["buy_id"],
                "buy_date": lot["buy_date"],
                "quantity": lot["quantity"],
                "unit_cost": round(lot["unit_cost"], 4),
                "cost": round(lot["quantity"] * lot["unit_cost"], 2),
                "tags": lot["tags"],
            }
            for lot in sorted(open_lots, key=lambda row: (row["buy_date"], row["buy_id"]))
        ],
        "summary": {
            "closed_count": closed_count,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / closed_count, 4) if closed_count else None,
            "realized_pnl": round(sum(item["pnl"] for item in pairs), 2),
            "avg_pnl_pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
            "best_pct": max(pcts) if pcts else None,
            "worst_pct": min(pcts) if pcts else None,
        },
    }


def summarize(conn, start: str | None = None, end: str | None = None) -> dict[str, Any]:
    """汇总交易表现。返回结构直接给 API 与复盘 Prompt 共用。

    窗口（start/end）只筛「成交笔数」和「已平仓结果」，不影响持仓：
    - 成交按 trade_date 落在窗口内计数；
    - 已实现盈亏按 **卖出日** 落在窗口内统计，但 FIFO 配对永远用全量成交——
      否则窗口外的建仓买不进配对里，卖出会被当成没成本、盈亏直接失真；
    - 持仓是此刻的状态，同理用全量成交还原。
    """
    from app.services.trades import all_trades_for_stats

    everything = all_trades_for_stats(conn)
    windowed = start is not None or end is not None

    def _in_window(day: str | None) -> bool:
        if not windowed:
            return True
        if not day:
            return False
        if start and day < start:
            return False
        if end and day > end:
            return False
        return True

    trades = [t for t in everything if _in_window(t["trade_date"])] if windowed else everything
    matched = [m for m in fifo_match(everything) if _in_window(m["sell_date"])] if windowed \
        else fifo_match(everything)

    buy_amount = sum(float(t["price"]) * int(t["quantity"]) for t in trades if t["side"] == "buy")
    sell_amount = sum(float(t["price"]) * int(t["quantity"]) for t in trades if t["side"] == "sell")
    total_fee = sum(float(t.get("fee") or 0) for t in trades)

    wins = [item for item in matched if item["pnl"] > 0]
    losses = [item for item in matched if item["pnl"] < 0]
    realized = sum(item["pnl"] for item in matched)
    closed = len(wins) + len(losses)

    # 持仓：FIFO 后剩余买入批次（成本含买入手续费分摊，与已实现盈亏口径保持一致）。
    # 持仓是「此刻」的状态，跟统计窗口无关——只拿窗口内的成交做 FIFO 会把持仓算残，
    # 所以这里的批次永远用全量成交还原，窗口只影响上面的成交/盈亏/胜率。
    holdings = everything
    lots: dict[str, deque[list[float]]] = defaultdict(deque)
    for trade in sorted(holdings, key=lambda t: (t["symbol"], t["trade_date"], t.get("trade_time") or "", t["id"])):
        quantity = int(trade["quantity"])
        if trade["side"] == "buy":
            unit_fee = float(trade.get("fee") or 0) / quantity if quantity else 0.0
            lots[trade["symbol"]].append([quantity, float(trade["price"]) + unit_fee])
        else:
            remaining = quantity
            while remaining > 0 and lots[trade["symbol"]]:
                lot = lots[trade["symbol"]][0]
                take = min(remaining, lot[0])
                lot[0] -= take
                remaining -= take
                if lot[0] <= 0:
                    lots[trade["symbol"]].popleft()

    positions = []
    for symbol, bucket in sorted(lots.items()):
        held = sum(lot[0] for lot in bucket)
        if held <= 0:
            continue
        cost = sum(lot[0] * lot[1] for lot in bucket)
        positions.append({
            "symbol": symbol,
            "quantity": held,
            "avg_cost": round(cost / held, 4),
            "cost": round(cost, 2),
        })

    by_month: dict[str, float] = defaultdict(float)
    for item in matched:
        by_month[item["sell_date"][:7]] += item["pnl"]

    return {
        "range": {"start": start, "end": end},
        "overview": {
            "trade_count": len(trades),
            "buy_count": sum(1 for t in trades if t["side"] == "buy"),
            "sell_count": sum(1 for t in trades if t["side"] == "sell"),
            "buy_amount": round(buy_amount, 2),
            "sell_amount": round(sell_amount, 2),
            "net_cash_flow": round(sell_amount - buy_amount, 2),
            "total_fee": round(total_fee, 2),
            "closed_count": closed,
            "realized_pnl": round(realized, 2),
            "win_rate": round(len(wins) / closed, 4) if closed else None,
            "avg_win": round(sum(i["pnl"] for i in wins) / len(wins), 2) if wins else None,
            "avg_loss": round(sum(i["pnl"] for i in losses) / len(losses), 2) if losses else None,
            "profit_factor": (
                round(sum(i["pnl"] for i in wins) / abs(sum(i["pnl"] for i in losses)), 2)
                if losses and sum(i["pnl"] for i in losses) != 0 else None
            ),
        },
        "positions": positions,
        "closed_trades": matched,
        "monthly_pnl": [{"month": month, "pnl": round(pnl, 2)} for month, pnl in sorted(by_month.items())],
    }
