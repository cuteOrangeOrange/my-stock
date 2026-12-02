"""交易统计：FIFO 配对计算已实现盈亏、胜率、持仓与月度分布。

为什么用 FIFO 而不是简单加权平均：
A 股同一标的会多次加仓/减仓，加权平均法无法回答"哪一笔卖出赚了"，
而复盘最需要的恰恰是逐笔结果与胜率。
"""

from __future__ import annotations

from collections import defaultdict, deque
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


def summarize(conn, start: str | None = None, end: str | None = None) -> dict[str, Any]:
    """汇总交易表现。返回结构直接给 API 与复盘 Prompt 共用。"""
    from app.services.trades import all_trades_for_stats

    trades = all_trades_for_stats(conn, start=start, end=end)
    matched = fifo_match(trades)

    buy_amount = sum(float(t["price"]) * int(t["quantity"]) for t in trades if t["side"] == "buy")
    sell_amount = sum(float(t["price"]) * int(t["quantity"]) for t in trades if t["side"] == "sell")
    total_fee = sum(float(t.get("fee") or 0) for t in trades)

    wins = [item for item in matched if item["pnl"] > 0]
    losses = [item for item in matched if item["pnl"] < 0]
    realized = sum(item["pnl"] for item in matched)
    closed = len(wins) + len(losses)

    # 持仓：FIFO 后剩余买入批次（成本含买入手续费分摊，与已实现盈亏口径保持一致）
    lots: dict[str, deque[list[float]]] = defaultdict(deque)
    for trade in sorted(trades, key=lambda t: (t["symbol"], t["trade_date"], t.get("trade_time") or "", t["id"])):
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
