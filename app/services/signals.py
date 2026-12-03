"""均线金叉战法：MA5 上穿 MA20 买入、下穿卖出，并统计历史胜率。

为什么放在后端算：
- 前端的 K 线窗口是「最近 N 根」，而信号与胜率要按**全量历史**算才有意义；
  窗口切换（3 月 / 3 年 / 全部）不该让胜率跟着跳。
- pandas 的 rolling 比手写循环干净，且这里本来就依赖 akshare → pandas。

口径说明（写进接口返回，避免误读）：
- 信号在**当日收盘**确认（MA5 与 MA20 都只用收盘价），成交价按当日收盘价记；
- 一笔完整交易 = 一个买入信号 → 其后最近的卖出信号；没有对应卖出的最后一笔算「持仓中」，
  用最新收盘价算浮动盈亏，**不计入胜率**；
- 不含手续费、印花税与滑点，所以真实收益会比这里略低。
"""

from __future__ import annotations

from typing import Any, Sequence

import pandas as pd

#: 默认参数：5 日线上穿 20 日线
DEFAULT_FAST = 5
DEFAULT_SLOW = 20
#: 慢线至少要有这么多根才算得出来
MIN_BARS = 2


def _round(value: Any, digits: int = 4) -> float | None:
    if value is None or pd.isna(value):
        return None
    return round(float(value), digits)


def ma_cross_signals(
    bars: Sequence[dict[str, Any]],
    *,
    fast: int = DEFAULT_FAST,
    slow: int = DEFAULT_SLOW,
) -> dict[str, Any]:
    """返回 {"params", "points", "stats"}。

    points: 每个交叉点一条 {trade_date, side, price, ma_fast, ma_slow, label}
    stats:  配对后的胜率、平均收益、最大回撤等
    """
    fast = max(2, int(fast))
    slow = max(fast + 1, int(slow))
    params = {
        "kind": "ma_cross",
        "fast": fast,
        "slow": slow,
        "label": f"MA{fast} × MA{slow}",
        "note": "收盘价确认、收盘价成交，不含手续费与滑点",
    }

    empty_stats: dict[str, Any] = {
        **params,
        "bars": len(bars),
        "signal_count": 0,
        "buy_count": 0,
        "sell_count": 0,
        "closed_trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": None,
        "avg_return": None,
        "avg_win": None,
        "avg_loss": None,
        "best": None,
        "worst": None,
        "profit_factor": None,
        "avg_hold_bars": None,
        "buy_hold_return": None,
        "excess_return": None,
        "open_position": None,
        "span_start": None,
        "span_end": None,
    }

    if len(bars) < slow + 1:
        return {"params": params, "points": [], "stats": empty_stats}

    frame = pd.DataFrame(
        {
            "trade_date": [bar["trade_date"] for bar in bars],
            "close": pd.to_numeric([bar.get("close") for bar in bars], errors="coerce"),
            "high": pd.to_numeric([bar.get("high") for bar in bars], errors="coerce"),
            "low": pd.to_numeric([bar.get("low") for bar in bars], errors="coerce"),
        }
    )
    frame = frame.dropna(subset=["close"]).reset_index(drop=True)
    if len(frame) < slow + 1:
        return {"params": params, "points": [], "stats": empty_stats}

    frame["ma_fast"] = frame["close"].rolling(fast).mean()
    frame["ma_slow"] = frame["close"].rolling(slow).mean()

    diff = frame["ma_fast"] - frame["ma_slow"]
    prev_diff = diff.shift(1)
    cross_up = (diff > 0) & (prev_diff <= 0) & prev_diff.notna()
    cross_down = (diff < 0) & (prev_diff >= 0) & prev_diff.notna()

    points: list[dict[str, Any]] = []
    for index in frame.index[cross_up | cross_down]:
        row = frame.loc[index]
        side = "buy" if bool(cross_up.loc[index]) else "sell"
        points.append(
            {
                "trade_date": row["trade_date"],
                "side": side,
                "price": _round(row["close"], 3),
                "ma_fast": _round(row["ma_fast"], 3),
                "ma_slow": _round(row["ma_slow"], 3),
                "label": f"MA{fast}{'上穿' if side == 'buy' else '下穿'}MA{slow}",
            }
        )

    # ---- 按 buy -> sell 配对，算每笔收益 ----
    trades: list[dict[str, Any]] = []
    open_entry: dict[str, Any] | None = None
    open_index: int | None = None
    index_by_date = {row["trade_date"]: i for i, row in frame.iterrows()}

    for point in points:
        if point["side"] == "buy":
            # 理论上不会连续出现两个 buy，兜底覆盖
            open_entry = point
            open_index = index_by_date.get(point["trade_date"])
        elif open_entry is not None:
            entry_price = float(open_entry["price"] or 0)
            exit_price = float(point["price"] or 0)
            hold = (
                int(index_by_date.get(point["trade_date"]) - open_index)
                if open_index is not None and index_by_date.get(point["trade_date"]) is not None
                else None
            )
            ret = (exit_price - entry_price) / entry_price * 100 if entry_price else None
            trades.append(
                {
                    "entry_date": open_entry["trade_date"],
                    "entry_price": entry_price,
                    "exit_date": point["trade_date"],
                    "exit_price": exit_price,
                    "return_pct": _round(ret, 2),
                    "hold_bars": hold,
                }
            )
            open_entry = None
            open_index = None

    closed = [trade for trade in trades if trade["return_pct"] is not None]
    returns = [float(trade["return_pct"]) for trade in closed]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    holds = [trade["hold_bars"] for trade in closed if trade["hold_bars"] is not None]

    latest_close = float(frame["close"].iloc[-1])
    open_position = None
    if open_entry is not None:
        entry_price = float(open_entry["price"] or 0)
        floating = (latest_close - entry_price) / entry_price * 100 if entry_price else None
        open_position = {
            "entry_date": open_entry["trade_date"],
            "entry_price": entry_price,
            "latest_close": round(latest_close, 3),
            "return_pct": _round(floating, 2),
            "hold_bars": (
                int(len(frame) - 1 - open_index) if open_index is not None else None
            ),
        }

    first_close = float(frame["close"].iloc[0])
    buy_hold = (latest_close - first_close) / first_close * 100 if first_close else None
    strategy_total = None
    if returns:
        # 逐笔复利：把每笔收益连乘，等价于满仓做这一套信号
        compounded = 1.0
        for value in returns:
            compounded *= 1 + value / 100
        strategy_total = (compounded - 1) * 100

    stats: dict[str, Any] = {
        **params,
        "bars": int(len(frame)),
        "signal_count": len(points),
        "buy_count": sum(1 for point in points if point["side"] == "buy"),
        "sell_count": sum(1 for point in points if point["side"] == "sell"),
        "closed_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": _round(len(wins) / len(closed) * 100, 2) if closed else None,
        "avg_return": _round(sum(returns) / len(returns), 2) if returns else None,
        "avg_win": _round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": _round(sum(losses) / len(losses), 2) if losses else None,
        "best": _round(max(returns), 2) if returns else None,
        "worst": _round(min(returns), 2) if returns else None,
        "profit_factor": _round(gross_win / gross_loss, 2) if gross_loss else None,
        "avg_hold_bars": _round(sum(holds) / len(holds), 1) if holds else None,
        "total_return": _round(strategy_total, 2) if strategy_total is not None else None,
        "buy_hold_return": _round(buy_hold, 2),
        "excess_return": (
            _round(strategy_total - buy_hold, 2)
            if strategy_total is not None and buy_hold is not None
            else None
        ),
        "open_position": open_position,
        "span_start": str(frame["trade_date"].iloc[0]),
        "span_end": str(frame["trade_date"].iloc[-1]),
        "trades": closed[-20:],  # 最近 20 笔，够前端在 tooltip / 抽屉里列
    }
    return {"params": params, "points": points, "stats": stats}
