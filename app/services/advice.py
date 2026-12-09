"""买卖点建议：把统计数字翻译成「今天能执行的那一步」。

三块东西：

1. `tag_advice()` —— 单个战法给一个结论词（重点跟踪 / 低效慎用 / 样本不足需观察…），
   带一句能核对的理由（笔数、胜率、盈亏比、累计盈亏）。
2. `action_summary()` —— 归因面板顶部的 2~3 条行动建议：先看标签覆盖率够不够，
   再点最赚钱 / 最亏钱的战法与情绪坑，最后补一句持仓纪律（几笔还没设止损）。
3. `build_plan()` —— 单只标的的买卖点建议，三块内容：
   「买点条件 / 观察位」「卖点 / 止盈止损位」「今日纪律红线」，
   把持仓成本、预设/参考止损、MA 与区间指标拼成**带价格的条件句**。

为什么不用大模型：这三块要能随手刷新、每个数字都对得上账，规则版就够了；
`diagnose` 负责「这段走势在讲什么」，这里负责「所以我今天做什么」，两者不互相替代。
"""

from __future__ import annotations

import sqlite3
from typing import Any

#: 少于这个平仓样本数，胜率只能当参考。attribution / tag_stats 也都用这个数
MIN_SAMPLE = 5

#: 覆盖率低于这个值，归因结论基本是在猜（分组里混了太多「投机」默认组）
MIN_COVERAGE = 0.6

#: 浮盈到这个比例才谈「上移保护位」（和 diagnose.PROTECT_THRESHOLD 一个口径）
PROTECT_THRESHOLD = 3.0

#: 空值兜底组：不参与「暂停 / 沿用」评选，只用来解释覆盖率
PLACEHOLDER_LABELS = {"投机", "未记情绪"}

#: 结论词 → 前端配色语气。avoid/sample 是「别这么做」，track 是「可以沿用」
LEVEL_TONE = {
    "track": "up",
    "hold": "ink",
    "watch": "warn",
    "avoid": "down",
    "sample": "muted",
    "pending": "muted",
}


# --------------------------------------------------------------------------- #
# 1. 单条战法的结论
# --------------------------------------------------------------------------- #

def tag_advice(row: dict[str, Any], *, min_sample: int = MIN_SAMPLE) -> dict[str, Any]:
    """给一行 tag_stats 下一个结论。

    判定顺序很关键：**先看样本量，再看胜负**。3 笔全胜的胜率是 100%，
    但它不能推出「这套战法行」——所以样本不足时一律不给正面结论。
    """
    closed = int(row.get("closed_count") or 0)
    wins = int(row.get("wins") or 0)
    losses = int(row.get("losses") or 0)
    win_rate = row.get("win_rate")
    pnl = float(row.get("total_pnl") or 0.0)
    payoff = row.get("payoff_ratio")
    pf = row.get("profit_factor")
    open_count = int(row.get("open_count") or 0)

    if closed == 0:
        if open_count:
            return {
                "level": "pending",
                "label": "持仓待验证",
                "reason": f"{open_count} 笔买入还在手上，没平仓就不算战绩；先按止损纪律拿着。",
            }
        return {
            "level": "sample",
            "label": "样本不足需观察",
            "reason": "买入过但还没平仓，胜率与盈亏比都还空白。",
        }

    def _num(value: Any, unit: str = "") -> str:
        if value is None:
            return "—"
        return f"{value}{unit}" if unit else f"{value}"

    facts = (
        f"{closed} 次平仓 {wins} 胜 {losses} 负，"
        f"胜率 {round((win_rate or 0) * 100)}%，盈亏比 {_num(payoff)}，累计 {pnl:+,.0f}"
    )

    if closed < min_sample:
        return {
            "level": "sample",
            "label": "样本不足需观察",
            "reason": f"{facts}；不到 {min_sample} 笔，这个胜率还不能当结论。",
        }

    if pnl < 0:
        # 亏钱的战法不给「再试几笔」的台阶：先停，把触发条件写清楚再开
        weak = (win_rate is not None and win_rate < 0.4) or (pf is not None and pf < 1)
        return {
            "level": "avoid" if weak else "watch",
            "label": "低效慎用" if weak else "谨慎观察",
            "reason": facts + ("；赢面小、总账还在漏，先停这类买点。" if weak else "；总账为负，只留最像样的那几次。"),
        }

    if win_rate is not None and win_rate >= 0.5 and (payoff or 0) >= 1.5:
        return {
            "level": "track",
            "label": "重点跟踪",
            "reason": facts + "；胜率过半且赚的比亏的多，是能复用的形态。",
        }

    if win_rate is not None and win_rate < 0.5:
        return {
            "level": "hold",
            "label": "靠盈亏比撑着",
            "reason": facts + "；胜率不到一半，全靠平均赚 > 平均亏，别把仓位放大到输不起。",
        }

    return {"level": "hold", "label": "可跟踪", "reason": facts + "；赢面还行，但盈亏比没优势，别加码。"}


# --------------------------------------------------------------------------- #
# 2. 归因面板顶部的行动建议
# --------------------------------------------------------------------------- #

def _item(tone: str, title: str, text: str, metric: str | None = None) -> dict[str, Any]:
    return {"tone": tone, "title": title, "text": text, "metric": metric}


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{abs(value):,.0f}"


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{round(value * 100)}%"


def action_summary(
    data: dict[str, Any],
    *,
    min_sample: int = MIN_SAMPLE,
    min_coverage: float = MIN_COVERAGE,
    unset_stop_lots: int = 0,
    open_lots: int = 0,
) -> list[dict[str, Any]]:
    """按紧迫度生成 2~3 条建议（最多 3 条）。

    优先级：标签覆盖率 → 没设止损的持仓 → 该停的战法 → 情绪坑 → 该沿用的战法
    → 「一个战法都还没够样本」→ 账户整体。

    「投机」「未记情绪」是空值兜底组，不是战法，也不参与「暂停 / 沿用」的评选 ——
    否则会得出「暂停投机」这种废话式结论。
    """
    summary = data.get("summary") or {}
    tags = data.get("tags") or []
    emotions = data.get("emotions") or []
    buy_count = int(summary.get("buy_count") or 0)
    coverage = summary.get("tag_coverage")
    realized = summary.get("realized_pnl")
    closed = int(summary.get("closed_count") or 0)

    if buy_count == 0:
        return [
            _item(
                "info",
                "还没有可归因的成交",
                "先在右侧「交易复盘记录」里记一笔买入，并在开单前勾上买入逻辑标签；平仓后这里才会出胜率与盈亏比。",
            )
        ]

    real_tags = [row for row in tags if row.get("label") not in PLACEHOLDER_LABELS]
    real_emotions = [row for row in emotions if row.get("label") not in PLACEHOLDER_LABELS]

    # (紧迫度, 建议)；数字越小越靠前
    cands: list[tuple[int, dict[str, Any]]] = []

    # ① 覆盖率：低于 60% 时，后面的结论都掺了水，先说这个
    if (coverage or 0) < min_coverage:
        defaulted = buy_count - int(round((coverage or 0) * buy_count))
        cands.append(
            (
                10,
                _item(
                    "warn",
                    "先补标签，归因才可信",
                    f"买入标签只覆盖 {_pct(coverage)}（{defaulted} 笔按「投机」默认归组），"
                    f"这些混在一起的交易会把真正赚钱的战法摊平。至少把最近 10 笔的买入逻辑补上，再看下面的胜率。",
                    f"覆盖 {_pct(coverage)}",
                ),
            )
        )

    # ② 纪律：没设止损的持仓，比任何战法结论都更该先处理
    if unset_stop_lots > 0:
        cands.append(
            (
                20,
                _item(
                    "warn",
                    f"{unset_stop_lots} 笔持仓还没设止损",
                    f"当前 {open_lots} 个未平仓批次里有 {unset_stop_lots} 个没填止损，"
                    f"等于没有认错标准：先给它们各写一条线（跌到哪减半），再谈止盈。",
                    f"{unset_stop_lots}/{open_lots}",
                ),
            )
        )

    # ③ 该停的战法：够样本、亏得最多的那个
    losers = [
        row
        for row in real_tags
        if row.get("closed_count", 0) >= min_sample and (row.get("realized_pnl") or 0) < 0
    ]
    losers.sort(key=lambda row: row.get("realized_pnl") or 0)
    if losers:
        worst = losers[0]
        cands.append(
            (
                30,
                _item(
                    "down",
                    f"暂停「{worst['label']}」",
                    f"{worst['closed_count']} 次平仓、胜率 {_pct(worst.get('win_rate'))}、"
                    f"累计 {_money(worst.get('realized_pnl'))}；这类买点目前是净漏损，"
                    f"先停手，把「什么情况下才算成立」写成一条条件再开。",
                    _money(worst.get("realized_pnl")),
                ),
            )
        )

    # ④ 情绪坑：亏得最多的那种情绪（样本门槛放到 3，情绪本来就记得少）
    bad_emotions = [
        row
        for row in real_emotions
        if row.get("closed_count", 0) >= 3
        and (row.get("realized_pnl") or 0) < 0
        and (row.get("win_rate") or 1) < 0.5
    ]
    bad_emotions.sort(key=lambda row: row.get("realized_pnl") or 0)
    if bad_emotions:
        worst = bad_emotions[0]
        cands.append(
            (
                40,
                _item(
                    "warn",
                    f"情绪「{worst['label']}」要设卡",
                    f"在这个状态下开的 {worst['closed_count']} 笔平仓累计 {_money(worst.get('realized_pnl'))}、"
                    f"胜率 {_pct(worst.get('win_rate'))}。下次情绪上来先停 10 分钟，"
                    f"写不出「什么价格算错」就不开。",
                    _money(worst.get("realized_pnl")),
                ),
            )
        )

    # ⑤ 该沿用的战法：够样本、赚钱、胜率过半
    winners = [
        row
        for row in real_tags
        if row.get("closed_count", 0) >= min_sample
        and (row.get("realized_pnl") or 0) > 0
        and (row.get("win_rate") or 0) >= 0.5
    ]
    winners.sort(key=lambda row: row.get("realized_pnl") or 0, reverse=True)
    if winners:
        best = winners[0]
        cands.append(
            (
                50,
                _item(
                    "up",
                    f"「{best['label']}」可以沿用",
                    f"{best['closed_count']} 次平仓、胜率 {_pct(best.get('win_rate'))}、"
                    f"累计 {_money(best.get('realized_pnl'))}；这是目前「赢面 + 赔率」都站得住的形态，"
                    f"新仓优先往这类机会上找。",
                    _money(best.get("realized_pnl")),
                ),
            )
        )

    # ⑥ 一个战法都还没够样本时，明确说「还测不出来」，别硬挑一个当结论
    if not losers and not winners and real_tags:
        biggest = max(real_tags, key=lambda row: row.get("closed_count") or 0)
        cands.append(
            (
                60,
                _item(
                    "info",
                    "还没有够样本的战法",
                    f"打得最多的「{biggest['label']}」也只平仓 {biggest.get('closed_count') or 0} 笔"
                    f"（门槛 {min_sample} 笔），现在评胜率等于给随机性贴标签。先按纪律做，攒够样本再说。",
                    f"{biggest.get('closed_count') or 0}/{min_sample}",
                ),
            )
        )

    # ⑦ 兜底：只剩一条时补账户口径，摘要不能比正文还空
    if closed:
        cands.append(
            (
                90,
                _item(
                    "down" if (realized or 0) < 0 else "up",
                    "账户整体还亏着" if (realized or 0) < 0 else "账户整体是正的",
                    f"已平仓 {closed} 次、累计 {_money(realized)}；"
                    + (
                        "先把「不亏大钱」做到，再谈提高胜率。"
                        if (realized or 0) < 0
                        else "看清楚这份利润由哪个战法贡献，别归功于运气。"
                    ),
                    _money(realized),
                ),
            )
        )

    cands.sort(key=lambda pair: pair[0])
    picked = [item for _, item in cands[:3]]
    # 只有一条时从剩下的候选里再补一条，保证「摘要」有两个角度
    if len(picked) == 1:
        picked += [item for _, item in cands[1:2]]
    return picked


# --------------------------------------------------------------------------- #
# 3. 单只标的的买卖点建议
# --------------------------------------------------------------------------- #

def _px(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _from(price: float | None, base: float | None) -> str:
    """「距现价 +2.3%」这种相对量，缺数据返回空串。"""
    if not price or not base:
        return ""
    return f"（距现价 {(price / base - 1) * 100:+.2f}%）"


def _entry_block(metrics: dict[str, Any]) -> dict[str, Any]:
    close = metrics.get("close")
    ma5, ma10, ma20 = metrics.get("ma5"), metrics.get("ma10"), metrics.get("ma20")
    low20, high20 = metrics.get("low_20"), metrics.get("high_20")
    gap = metrics.get("ma5_over_ma20")
    pos20 = metrics.get("range_position_20")
    items: list[dict[str, Any]] = []

    if ma20 and close:
        if close >= ma20:
            items.append(
                {
                    "kind": "zone",
                    "price": ma20,
                    "text": f"回踩 MA20 {_px(ma20)}{_from(ma20, close)}不破、且当日量比 < 0.8（缩量回调），"
                    f"才是加/接的位置；放量跌穿就不接。",
                }
            )
        else:
            items.append(
                {
                    "kind": "trigger",
                    "price": ma20,
                    "text": f"先等收盘站回 MA20 {_px(ma20)}{_from(ma20, close)}，盘中上穿不算；"
                    f"站不回去就只是反弹。",
                }
            )

    if high20 and close:
        items.append(
            {
                "kind": "trigger",
                "price": high20,
                "text": f"收盘突破 20 日高点 {_px(high20)}{_from(high20, close)}且量比 > 1.5，"
                f"才算有效突破；否则按假突破处理，不追。",
            }
        )

    if low20 and close:
        items.append(
            {
                "kind": "zone",
                "price": low20,
                "text": f"20 日低点 {_px(low20)}{_from(low20, close)}是最后一道结构支撑："
                f"缩量到附近止跌可以小仓试探，放量破位不接。",
            }
        )

    if gap is not None:
        trend = (
            f"MA5 在 MA20 之上（乖离 {gap:+.2f}%），是回踩不破才买的结构，不是追涨的理由"
            if gap > 0
            else f"MA5 仍在 MA20 之下（乖离 {gap:+.2f}%），趋势没转强，反弹只当反弹做"
        )
        items.append({"kind": "note", "price": None, "text": trend + "。"})

    if pos20 is not None:
        items.append(
            {
                "kind": "note",
                "price": None,
                "text": f"现价在 20 日区间 {pos20:.1f}% 分位"
                + ("；区间下半部只接支撑，不接中位反弹。" if pos20 < 40 else "；不在底部了，加仓等于追。")
                + ("" if (pos20 or 0) < 85 else " 已在区间顶部，别在这里建新仓。"),
            }
        )

    return {
        "title": "买点条件 / 观察位",
        "items": items[:4],
        "note": "全部写成「收盘确认 + 量能」的条件句：盘中触发不算，量不配合不算。",
    }


def _exit_block(position: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    close = metrics.get("close")
    items: list[dict[str, Any]] = []
    stop = position.get("stop_loss")
    ref = position.get("reference_stop") or {}
    protect = position.get("protect") or {}

    if stop:
        items.append(
            {
                "kind": "stop",
                "price": stop,
                "text": f"[预设止损] {_px(stop)}{_from(stop, close)}：收盘跌破就减半，"
                f"不盘中猜、不隔夜拖。",
            }
        )
    elif ref:
        items.append(
            {
                "kind": "stop",
                "price": ref.get("price"),
                "text": f"[未设止损] 系统参考 {ref.get('label')} {_px(ref.get('price'))}"
                f"{_from(ref.get('price'), close)} —— 这只是结构位，不是你设的线；"
                f"今天把它写成具体的止损价，才算有纪律。",
            }
        )

    if protect.get("active"):
        items.append(
            {
                "kind": "protect",
                "price": protect.get("suggest_price"),
                "text": f"浮盈 {protect.get('unrealized_pct'):+.2f}% 已超 {PROTECT_THRESHOLD:.0f}%："
                f"退出线上移到 {_px(protect.get('suggest_price'))}（{protect.get('basis')}），"
                f"收盘跌破就走，保住这段利润。",
            }
        )

    target = position.get("target_price")
    if target:
        items.append(
            {
                "kind": "target",
                "price": target,
                "text": f"目标 {_px(target)}{_from(target, close)}：到了先减半，剩下用移动止损跟。",
            }
        )
    else:
        # 没填目标价就用上方最近的压力位顶着，别让「涨到哪算够」没有答案
        candidates = [
            (metrics.get("ma10"), "MA10"),
            (metrics.get("ma20"), "MA20"),
            (metrics.get("ma60"), "MA60"),
            (metrics.get("high_20"), "20 日高点"),
            (metrics.get("high_60"), "60 日高点"),
            (metrics.get("ma120"), "MA120"),
            (metrics.get("ma250"), "MA250"),
        ]
        above = [(price, label) for price, label in candidates if price and close and price > close]
        above.sort(key=lambda pair: pair[0])
        if above:
            price, label = above[0]
            items.append(
                {
                    "kind": "target",
                    "price": price,
                    "text": f"目标价没填，先拿上方最近的压力 {label} {_px(price)}{_from(price, close)} 当止盈参照："
                    f"到那里减半，别等它自己跌回来。",
                }
            )

    # 风险金额：有持仓、有止损才算得出来，这是「这一笔最多亏多少」的硬数字
    quantity = position.get("quantity") or 0
    risk_price = stop or ref.get("price")
    if quantity and risk_price and close:
        risk = quantity * (close - risk_price)
        ratio = abs(risk) / (quantity * close) * 100 if close else 0
        if risk > 0:
            items.append(
                {
                    "kind": "risk",
                    "price": None,
                    "text": f"按现在 {quantity} 股算，跌到 {_px(risk_price)} 要亏 ¥{risk:,.0f}"
                    f"（占持仓市值 {ratio:.1f}%）；先确认这个数字你受得了，再决定要不要减仓。",
                }
            )

    return {
        "title": "卖点 / 止盈止损位",
        "items": items[:4],
        "note": "止损写来源：预设的才是你的纪律线，系统参考位只是结构参照。",
    }


def _discipline_block(position: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    close = metrics.get("close")
    ma5, ma10 = metrics.get("ma5"), metrics.get("ma10")
    pos20 = metrics.get("range_position_20")
    stop = position.get("stop_loss")
    ref = (position.get("reference_stop") or {}).get("price")
    items: list[dict[str, Any]] = []

    if stop:
        items.append(
            {
                "kind": "rule",
                "price": stop,
                "text": f"收盘跌破 {_px(stop)} 就减半，当天不找理由；"
                f"「跌得不多」不是继续拿的依据。",
            }
        )
    else:
        items.append(
            {
                "kind": "rule",
                "price": ref,
                "text": "今天先把止损填成一个具体价格（预设），系统参考位不算纪律线；"
                "不填就等于这笔交易没有认错标准。",
            }
        )

    if ma5 and close and close > ma5 * 1.05:
        items.append(
            {
                "kind": "rule",
                "price": ma5,
                "text": f"现价已高于 MA5 {((close / ma5 - 1) * 100):.1f}%，今天不追高；"
                f"等回踩 MA5/MA10 再看。",
            }
        )
    elif pos20 is not None and pos20 >= 85:
        items.append(
            {
                "kind": "rule",
                "price": None,
                "text": f"已在 20 日区间 {pos20:.0f}% 分位，今天不加仓，只考虑减。",
            }
        )

    if position.get("has_position"):
        items.append(
            {
                "kind": "rule",
                "price": None,
                "text": "单笔风险上限按可用资金 2% 算；按现在的仓位，这一笔的亏损额必须能装进这个预算。",
            }
        )
    else:
        items.append(
            {
                "kind": "rule",
                "price": None,
                "text": "这笔还没建仓：先定止损价再算股数，把「最多亏多少」写在前面，而不是买完再想。",
            }
        )

    tags = position.get("tags") or []
    if not tags:
        items.append(
            {
                "kind": "rule",
                "price": None,
                "text": (
                    "这笔持仓没有买入逻辑标签，补上（否则归因里只会算成「投机」默认组）。"
                    if position.get("has_position")
                    else "开单前必须勾一个买入逻辑标签（突破买入 / 回踩支撑…），否则这笔进不了战法归因。"
                ),
            }
        )

    emotion = position.get("emotion")
    if emotion in {"急躁", "恐惧", "贪婪"}:
        items.append(
            {
                "kind": "rule",
                "price": None,
                "text": f"这笔当时是在「{emotion}」下开的：同样的情绪再出现，先停 10 分钟，写不出「什么价格算错」就不开。",
            }
        )

    return {
        "title": "今日纪律红线",
        "items": items[:4],
        "note": "这一块不讲收益，只讲不能破的线。",
    }


def _symbol_name(conn: sqlite3.Connection, symbol: str) -> str | None:
    row = conn.execute("SELECT name FROM watchlist WHERE symbol = ?", (symbol,)).fetchone()
    if row and row["name"]:
        return row["name"]
    row = conn.execute("SELECT name FROM stock_name WHERE symbol = ?", (symbol,)).fetchone()
    return row["name"] if row else None


def build_plan(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    adjust: str = "",
    lookback: int = 250,
) -> dict[str, Any]:
    """单只标的的买卖点建议（规则版，零 LLM 调用，可随手刷新）。"""
    from app.services import diagnose as diagnose_service
    from app.services import quotes as quote_service

    bars = quote_service.list_bars(
        conn, symbol, adjust=adjust, limit=max(diagnose_service.MIN_BARS, lookback)
    )
    if len(bars) < diagnose_service.MIN_BARS:
        raise diagnose_service.InsufficientData(symbol, len(bars))

    metrics = diagnose_service.build_metrics(bars)
    name = _symbol_name(conn, symbol)
    position = diagnose_service.build_position(
        conn,
        symbol,
        close=metrics.get("close"),
        trade_date=metrics["trade_date"],
        metrics=metrics,
    )

    return {
        "symbol": symbol,
        "name": name,
        "trade_date": metrics["trade_date"],
        "close": metrics.get("close"),
        "pct_change": metrics.get("pct_change"),
        "meta": {
            "bars": metrics["bars"],
            "rule_based": True,
            "note": "规则生成，全部用库里日线与账本数据算出，可逐条核对；不构成投资建议。",
        },
        "position": {
            "has_position": position.get("has_position"),
            "quantity": position.get("quantity"),
            "avg_cost": position.get("avg_cost"),
            "unrealized_pct": position.get("unrealized_pct"),
            "stop_loss": position.get("stop_loss"),
            "stop_source": position.get("stop_source"),
            "reference_stop": position.get("reference_stop"),
            "protect": position.get("protect"),
            "target_price": position.get("target_price"),
            "tags": position.get("tags"),
            "emotion": position.get("emotion"),
        },
        "entry": _entry_block(metrics),
        "exit": _exit_block(position, metrics),
        "discipline": _discipline_block(position, metrics),
    }