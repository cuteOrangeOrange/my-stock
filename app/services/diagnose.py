"""AI 行情诊断：读最近 N 根日线 -> 现算量价指标 -> 调大模型 -> 结构化结论。

与收盘复盘的分工
----------------
- 复盘看"今天整体发生了什么"；诊断只盯**一只**标的的量价结构。
- 上下文 = 量价（K 线 + MA + 量能 + 区间位置）+ **我自己的账本**：这只票在
  `trade_log` 里的成交、FIFO 出来的持仓均价、最近一次填的止损/目标/逻辑与情绪。
  加账本是为了让结论能落到"我这一笔怎么办"，但**不给**基本面与消息面：模型拿不到
  的消息它就会编，索性不给。
- 结论仍然是"趋势 / 关键位 / 量价配合"三件事，外加一段绑定当前持仓的
  `position_view`（原逻辑是否还成立、止损位与结构的关系、条件式动作）。

缓存口径
--------
同一 `(symbol, trade_date, model)` 只算一次，落 `stock_diagnosis` 表。
- 交易日不变时重复点按钮走缓存，不重复烧 token；
- `refresh=True` 强制重算；
- 降级结果用 `fallback(rule-based)` 作为 model 键，等配好 LLM_API_KEY 后
  键不同会自动重算，不会把降级结论永久当缓存。
- 结论现在依赖持仓，所以缓存还要比 `context_hash`（成交笔数 + 最新成交时间 +
  持仓股数 + 成本的四舍五入值）。当天新记了一笔成交，指纹变了就重算，不会拿
  昨天的「空仓结构判断」回答今天的「已建仓怎么办」。
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings
from app.services import quotes
from app.services.review import (
    ReviewError,
    _extract_json,
    call_llm_with_provider,
    iter_providers,
)
from app.services.trades import _now

logger = logging.getLogger(__name__)

# 诊断窗口：一年（约 244 个交易日）。
# 早期取 180，但模型看到的不是逐根 K 线而是浓缩指标，真正决定"视野"的是
# 最长周期的均线与区间——180 根最长只到 MA60（约 3 个月），半年线 / 年线 /
# 一年高低点这些中长线关键位全都算不出来，支撑压力就只剩短线级别。
DEFAULT_LOOKBACK = 250
MIN_BARS = 20               # 少于 20 根连 MA20 都没有，直接判数据不足
FALLBACK_MODEL = "fallback(rule-based)"

# 均线窗口：短 / 中 / 长（半年线、年线）
# MA10 是「浮盈保护位」的常用上移目标，所以单独算一条
MA_WINDOWS = (5, 10, 20, 60, 120, 250)

#: 浮盈超过这个百分比，就提示把退出线上移（保本 / MA10）
PROTECT_THRESHOLD = 3.0


class InsufficientData(RuntimeError):
    """该标的日线不足以做诊断。"""

    def __init__(self, symbol: str, available: int):
        super().__init__(f"{symbol} 仅有 {available} 根日线，至少需要 {MIN_BARS} 根，请先同步行情")
        self.symbol = symbol
        self.available = available


# --------------------------------------------------------------------------- #
# 模型输出的结构约束（字段全部给了默认值，模型少说一句不至于整体作废）
# --------------------------------------------------------------------------- #

class Level(BaseModel):
    model_config = ConfigDict(extra="ignore")
    price: float | None = None
    label: str = ""
    reason: str = ""


class TrendBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str = "趋势不明"
    strength: str = ""
    reasons: list[str] = Field(default_factory=list)


class LevelsBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    support: list[Level] = Field(default_factory=list)
    resistance: list[Level] = Field(default_factory=list)


class VolumePriceBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    verdict: str = ""
    comment: str = ""


class PositionView(BaseModel):
    """绑定当前持仓的那一段结论。没有账本数据时全部留空，前端自动隐藏。"""

    model_config = ConfigDict(extra="ignore")
    verdict: str = ""            # 逻辑仍成立 / 逻辑部分失效 / 逻辑已失效 / 无持仓
    cost_comment: str = ""       # 成本与浮盈亏的位置
    stop_note: str = ""          # 止损/目标价与结构支撑压力的关系
    advice: list[str] = Field(default_factory=list)


class DiagnosisPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    symbol: str = ""
    name: str | None = None
    trade_date: str = ""
    trend: TrendBlock = Field(default_factory=TrendBlock)
    levels: LevelsBlock = Field(default_factory=LevelsBlock)
    volume_price: VolumePriceBlock = Field(default_factory=VolumePriceBlock)
    position_view: PositionView = Field(default_factory=PositionView)
    risk: list[str] = Field(default_factory=list)
    watch: list[str] = Field(default_factory=list)
    one_line: str = ""
    disclaimer: str = ""


SYSTEM_PROMPT = """你是一名严谨的 A 股技术面分析师，为会自己看盘的散户解读单只个股的**量价结构**，
并结合他本人的持仓与买卖记录给出针对性判断。
你只做三件事：判断趋势、指出关键支撑与压力、评价量价配合；如果给了持仓，再补一段「这笔仓位怎么办」。

硬性要求：
1. 只使用给定数据（收盘、均线、成交量、区间高低点，以及【我的持仓与买卖记录】）。**不要**编造消息面、基本面、板块、主力资金或任何数据里没有的数字；
2. 关键位必须来自数据中的真实价格（MA5/20/60/120/250、20/60/120/250 日区间高低点，整数关口需说明依据），最多支撑 3 个、压力 3 个，长短周期各取其一更能说明结构；
3. 数据不足或指标互相矛盾时，直说"趋势不明"或"数据不足以判断"，不要硬下结论；
4. 不给不带条件的"买入/卖出/加仓/减仓"指令；需要动作时只能写成**条件式**（"若收盘跌破 X 且量能放大，则原逻辑失效"），并给出触发价与依据；
5. 语气克制、具体，禁止"注意风险""密切关注"这类空话；
6. 只输出一个 JSON 对象，不要 Markdown 代码块、不要解释、不要 JSON 以外的任何字符。

如果给了【我的持仓与买卖记录】，`position_view` 这一段最重要，按顺序回答：
- `verdict` 只能是「逻辑仍成立 | 逻辑部分失效 | 逻辑已失效 | 无持仓」之一。先拿「我当时的买入逻辑/计划」对照现在的量价结构，再下这个判断，不要只看浮盈亏；
- `cost_comment`：现价相对我的成本在什么位置（浮盈/浮亏多少、处在区间什么分位），以及这个位置在结构上意味着什么；
- `stop_note`：把数据里给的止损价、目标价与上面的支撑压力逐一对照——是否已经被跌破、是否贴在支撑上（一点缓冲都没有）、离成本多远。没填止损就直说"当时没设止损"；
- `advice`：1~3 条条件式动作，每条都要带触发价和依据（例如"若日线收盘跌破止损 11.90 且量比 > 1.5，原突破逻辑失效"）。没有持仓就把 advice 写成后续观察条件，不给建仓建议。
两条额外要求：
- **止损要标来源**：数据里写 `[预设止损]` 的，才能说"你的止损 X"；写 `[未设止损]` 的，必须明说"这笔当时没设止损"，
  并把「系统参考位」表述为结构参照（例如"MA20 9.83 是下方最近的结构参照，不是你设的止损"），不要混为一谈；
- **浮盈保护**：如果给了「浮盈保护」这一行（浮盈 ≥ 3%），必须在 `advice` 里给一条把止损/退出线上移到该价位
  （成本价或 MA10）的建议，并说明触发条件（例如"收盘跌破 12.05 就止盈离场，保住这段浮盈"）。

没有给持仓数据时，`position_view` 全部留空字符串/空数组。

JSON 结构：
{
  "trend": {"label": "上升趋势 | 震荡整理 | 下降趋势 | 趋势不明", "strength": "强 | 中 | 弱", "reasons": ["用数据说明，例如 收盘 44.23 站上 MA20 41.80"]},
  "levels": {
    "support": [{"price": 41.8, "label": "MA20", "reason": "近 20 日均线，回调首看位置"}],
    "resistance": [{"price": 53.38, "label": "20 日高点", "reason": "8 月以来的区间上沿"}]
  },
  "volume_price": {"verdict": "量价齐升 | 放量滞涨 | 缩量回调 | 放量下跌 | 缩量整理 | 量价背离", "comment": "结合量比与价格位置说明"},
  "position_view": {
    "verdict": "逻辑仍成立 | 逻辑部分失效 | 逻辑已失效 | 无持仓",
    "cost_comment": "现价 12.30 低于我的成本 12.66 约 2.8%，位于 20 日区间 38% 分位",
    "stop_note": "我设的止损 11.90 在 MA60 12.05 下方，留了 1.3% 缓冲；目标 13.80 正好压在 60 日高点",
    "advice": ["若收盘跌破 11.90（我设的止损）且量比 > 1.5，原逻辑失效"]
  },
  "risk": ["结构上的风险点，最多 3 条"],
  "watch": ["后续需要盯的信号，最多 3 条"],
  "one_line": "一句话结论，不超过 40 字"
}"""


# --------------------------------------------------------------------------- #
# 指标计算 + 上下文组装
# --------------------------------------------------------------------------- #

def _mean(values: Sequence[float]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return round(sum(clean) / len(clean), 4) if clean else None


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return round((a / b - 1) * 100, 2)


def build_metrics(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """从日线算出给模型看的指标快照（全部可复核，避免模型自己算错）。"""
    quotes.add_moving_averages(bars, MA_WINDOWS)

    latest = bars[-1]
    closes = [bar["close"] for bar in bars if bar["close"] is not None]
    volumes = [bar["volume"] for bar in bars if bar["volume"] is not None]
    amps = [bar["amplitude"] for bar in bars if bar.get("amplitude") is not None]

    close = latest["close"]
    ma = {window: latest.get(f"ma{window}") for window in MA_WINDOWS}

    def window_high(lowest: bool, span: int) -> float | None:
        chunk = bars[-span:] if len(bars) >= span else bars
        key = "low" if lowest else "high"
        values = [bar[key] for bar in chunk if bar.get(key) is not None]
        if not values:
            return None
        return min(values) if lowest else max(values)

    high20, low20 = window_high(False, 20), window_high(True, 20)
    high60, low60 = window_high(False, 60), window_high(True, 60)
    high120, low120 = window_high(False, 120), window_high(True, 120)
    high250, low250 = window_high(False, 250), window_high(True, 250)

    def ret(span: int) -> float | None:
        """区间涨跌幅。

        窗口刚好等于 span 根时（例如 250 根窗口算「近 250 日」），
        差一根才凑得满，就直接用窗口首根到最新一根，误差不超过 1 个交易日。
        """
        if len(closes) > span:
            return _pct(closes[-1], closes[-1 - span])
        if len(closes) >= 2:
            return _pct(closes[-1], closes[0])
        return None

    last_volume = latest.get("volume")
    prev5 = volumes[-6:-1] if len(volumes) >= 6 else volumes[:-1]
    volume_ratio = round(last_volume / _mean(prev5), 2) if last_volume and _mean(prev5) else None
    vol_ma5, vol_ma20 = _mean(volumes[-5:]), _mean(volumes[-20:])
    volume_trend = round(vol_ma5 / vol_ma20, 2) if vol_ma5 and vol_ma20 else None

    def position_of(high: float | None, low: float | None) -> float | None:
        if high is None or low is None or high <= low or close is None:
            return None
        return round((close - low) / (high - low) * 100, 1)

    position = position_of(high20, low20)

    # 一年内最大回撤：从区间内任意高点到其后的低点，衡量这只票自己的波动幅度
    drawdown = None
    peak: float | None = None
    for value in closes:
        if peak is None or value > peak:
            peak = value
        if peak:
            drop = (value / peak - 1) * 100
            drawdown = drop if drawdown is None else min(drawdown, drop)
    drawdown = round(drawdown, 2) if drawdown is not None else None

    return {
        "bars": len(bars),
        "start_date": bars[0]["trade_date"],
        "trade_date": latest["trade_date"],
        "close": close,
        "open": latest.get("open"),
        "high": latest.get("high"),
        "low": latest.get("low"),
        "pct_change": latest.get("pct_change"),
        "ma5": ma[5],
        "ma10": ma[10],
        "ma20": ma[20],
        "ma60": ma[60],
        "ma120": ma[120],
        "ma250": ma[250],
        "above_ma5": bool(close and ma[5] and close > ma[5]),
        "above_ma10": bool(close and ma[10] and close > ma[10]),
        "above_ma20": bool(close and ma[20] and close > ma[20]),
        "above_ma60": bool(close and ma[60] and close > ma[60]),
        "above_ma120": bool(close and ma[120] and close > ma[120]),
        "above_ma250": bool(close and ma[250] and close > ma[250]),
        "ma5_over_ma20": _pct(ma[5], ma[20]),
        "ma20_over_ma60": _pct(ma[20], ma[60]),
        "ma60_over_ma120": _pct(ma[60], ma[120]),
        "ma120_over_ma250": _pct(ma[120], ma[250]),
        "ret_5": ret(5),
        "ret_10": ret(10),
        "ret_20": ret(20),
        "ret_60": ret(60),
        "ret_120": ret(120),
        "ret_250": ret(250),
        "high_20": high20,
        "low_20": low20,
        "high_60": high60,
        "low_60": low60,
        "high_120": high120,
        "low_120": low120,
        "high_250": high250,
        "low_250": low250,
        "from_high_20": _pct(close, high20),
        "from_low_20": _pct(close, low20),
        "from_high_250": _pct(close, high250),
        "from_low_250": _pct(close, low250),
        "range_position_20": position,
        "range_position_120": position_of(high120, low120),
        "range_position_250": position_of(high250, low250),
        "max_drawdown": drawdown,
        "volume": last_volume,
        "volume_ratio": volume_ratio,
        "volume_ma5": vol_ma5,
        "volume_ma20": vol_ma20,
        "volume_trend": volume_trend,
        "amplitude_ma20": _mean(amps[-20:]) if amps else None,
        "turnover": latest.get("turnover"),
    }


def render_metrics_text(metrics: dict[str, Any], name: str | None) -> str:
    """压成给模型的紧凑文本：字段带中文标签，减少误读。"""

    def num(value: Any, suffix: str = "") -> str:
        if value is None:
            return "无"
        if isinstance(value, float):
            return f"{value:.2f}{suffix}"
        return f"{value}{suffix}"

    lines = [
        f"标的: {metrics['symbol']} {name or ''}".strip(),
        f"数据区间: {metrics['start_date']} ~ {metrics['trade_date']}，共 {metrics['bars']} 根日线（不复权）",
        "",
        "【最新一根】",
        f"收盘 {num(metrics['close'])}，当日涨跌 {num(metrics['pct_change'], '%')}，"
        f"开 {num(metrics['open'])} 高 {num(metrics['high'])} 低 {num(metrics['low'])}，"
        f"换手率 {num(metrics['turnover'], '%')}，振幅 {num(metrics['amplitude_ma20'], '%')}（近 20 日均值）",
        "",
        "【均线】",
        f"MA5 {num(metrics['ma5'])} / MA10 {num(metrics['ma10'])} / MA20 {num(metrics['ma20'])} / MA60 {num(metrics['ma60'])} / "
        f"MA120 {num(metrics['ma120'])} / MA250 {num(metrics['ma250'])}",
        f"收盘站上 MA5: {'是' if metrics['above_ma5'] else '否'}，"
        f"站上 MA10: {'是' if metrics['above_ma10'] else '否'}，"
        f"站上 MA20: {'是' if metrics['above_ma20'] else '否'}，"
        f"站上 MA60: {'是' if metrics['above_ma60'] else '否'}，"
        f"站上 MA120: {'是' if metrics['above_ma120'] else '否'}，"
        f"站上 MA250（年线）: {'是' if metrics['above_ma250'] else '否'}",
        f"MA5 相对 MA20 {num(metrics['ma5_over_ma20'], '%')}，MA20 相对 MA60 {num(metrics['ma20_over_ma60'], '%')}，"
        f"MA60 相对 MA120 {num(metrics['ma60_over_ma120'], '%')}，MA120 相对 MA250 {num(metrics['ma120_over_ma250'], '%')}",
        "",
        "【区间与涨跌】",
        f"近 5 日 {num(metrics['ret_5'], '%')}，近 10 日 {num(metrics['ret_10'], '%')}，"
        f"近 20 日 {num(metrics['ret_20'], '%')}，近 60 日 {num(metrics['ret_60'], '%')}，"
        f"近 120 日 {num(metrics['ret_120'], '%')}，近 250 日 {num(metrics['ret_250'], '%')}",
        f"20 日区间 {num(metrics['low_20'])} ~ {num(metrics['high_20'])}，"
        f"当前位置 {num(metrics['range_position_20'], '%')} 分位，"
        f"距 20 日高点 {num(metrics['from_high_20'], '%')}、距 20 日低点 {num(metrics['from_low_20'], '%')}",
        f"60 日区间 {num(metrics['low_60'])} ~ {num(metrics['high_60'])}",
        f"120 日区间 {num(metrics['low_120'])} ~ {num(metrics['high_120'])}，"
        f"当前位置 {num(metrics['range_position_120'], '%')} 分位",
        f"250 日区间（近一年）{num(metrics['low_250'])} ~ {num(metrics['high_250'])}，"
        f"当前位置 {num(metrics['range_position_250'], '%')} 分位，"
        f"距一年高点 {num(metrics['from_high_250'], '%')}、距一年低点 {num(metrics['from_low_250'], '%')}",
        f"窗口内最大回撤 {num(metrics['max_drawdown'], '%')}",
        "",
        "【量能】",
        f"最新成交量 {num(metrics['volume'])}（手），量比（对前 5 日均量）{num(metrics['volume_ratio'])}，"
        f"5 日均量 / 20 日均量 = {num(metrics['volume_trend'])}",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 我的账本：这只票的成交、FIFO 持仓均价、最近填的止损/逻辑
# --------------------------------------------------------------------------- #

#: 打进 prompt 的最近成交条数（再多会把量价数据淹没，模型反而抓不住重点）
POSITION_TRADE_LIMIT = 8
#: 单个文本字段喂给模型的长度上限，避免一条长备注挤占整个上下文
TEXT_LIMIT = 80

VERDICT_UNAVAILABLE = ""          # 没账本数据时留空，前端按空隐藏
VERDICT_FLAT = "无持仓"


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ("-" if value < 0 else "")
    return f"{sign}{abs(value):,.2f}"


def _pct_text(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}%"


def _clip(text: str | None) -> str | None:
    """把用户写的备注压成一行：换行会破坏 prompt 里的条目结构。"""
    if not text:
        return None
    flat = " ".join(str(text).split())
    return flat[:TEXT_LIMIT] + ("…" if len(flat) > TEXT_LIMIT else "")


def _days_between(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def _trade_brief(trade: dict[str, Any], pnl: float | None = None) -> dict[str, Any]:
    return {
        "id": trade["id"],
        "side": trade["side"],
        "trade_date": trade["trade_date"],
        "trade_time": trade.get("trade_time"),
        "price": float(trade["price"]),
        "quantity": int(trade["quantity"]),
        "fee": float(trade.get("fee") or 0),
        "tags": [str(tag) for tag in (trade.get("tags") or [])],
        "emotion": trade.get("emotion"),
        "reason": _clip(trade.get("reason")),
        "plan": _clip(trade.get("plan")),
        "stop_loss": trade.get("stop_loss"),
        "target_price": trade.get("target_price"),
        "pnl": pnl,
    }


def _reference_stop(metrics: dict[str, Any], close: float | None) -> dict[str, Any] | None:
    """没设止损时给一个「系统参考位」：MA20 与 20 日低点里离现价最近的那个。

    只作结构参照，绝不写进 `stop_loss` —— 历史成交的「未设止损」是真实状态，
    补一个数字进去会污染「有纪律 / 无纪律」的归因统计。
    """
    if not close:
        return None
    candidates: list[tuple[str, float]] = []
    for label, value in (("MA20", metrics.get("ma20")), ("20 日低点", metrics.get("low_20"))):
        if value:
            candidates.append((label, float(value)))
    if not candidates:
        return None
    below = [item for item in candidates if item[1] < float(close)]
    label, price = max(below or candidates, key=lambda item: item[1])
    return {
        "price": round(price, 3),
        "label": label,
        "from_close_pct": round((price / float(close) - 1) * 100, 2),
        "below_close": price < float(close),
    }


def _protect_plan(position: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    """浮盈保护：赚了 3% 以上还让利润裸奔，等于把纪律交给运气。

    给出一个可执行的「退出线上移」目标：成本价（保本）与 MA10 里更高的那个。
    只提建议，不动任何已存数据。
    """
    pct = position.get("unrealized_pct")
    plan: dict[str, Any] = {
        "active": False,
        "threshold": PROTECT_THRESHOLD,
        "unrealized_pct": pct,
        "suggest_price": None,
        "basis": None,
        "breakeven": position.get("avg_cost"),
        "ma10": metrics.get("ma10"),
        "note": "",
    }
    if not position.get("has_position") or pct is None:
        return plan
    if pct < PROTECT_THRESHOLD:
        plan["note"] = f"浮盈 {pct:+.2f}%，未达到 {PROTECT_THRESHOLD:.0f}% 的保护阈值。"
        return plan

    cost = position.get("avg_cost")
    candidates: list[tuple[str, float]] = []
    if cost:
        candidates.append(("成本价", float(cost)))
    if metrics.get("ma10"):
        candidates.append(("MA10", float(metrics["ma10"])))
    if not candidates:
        return plan

    basis, price = max(candidates, key=lambda item: item[1])
    plan.update(
        active=True,
        suggest_price=round(price, 3),
        basis=basis,
        note=(
            f"浮盈 {pct:+.2f}% 已超过 {PROTECT_THRESHOLD:.0f}%，"
            f"建议把退出线上移到 {price:.2f}（{basis}"
            + (f"，高于成本 {cost:.3f}" if basis == "MA10" and cost else "")
            + "）"
        ),
    )
    return plan


def build_position(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    close: float | None,
    trade_date: str,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把这只票在账本里的状态整理成结构化上下文（同时给模型和前端复用）。

    一次 FIFO 拿到三样东西：未平仓批次（股数 / 成本 / 建仓日）、已平仓切段
    （已实现盈亏 / 胜率）、以及各批次随身带的标签与情绪。这里只做挑选与
    可读化，统计口径仍归 `analytics.fifo_segments()`，不另算一套。
    """
    from app.services.analytics import fifo_segments
    from app.services.trades import trades_for_symbol

    trades = trades_for_symbol(conn, symbol)
    position: dict[str, Any] = {
        "has_trades": bool(trades),
        "has_position": False,
        "trade_count": len(trades),
        "quantity": 0,
        "avg_cost": None,
        "cost_basis": None,
        "close": close,
        "unrealized_pnl": None,
        "unrealized_pct": None,
        "hold_days": None,
        "first_buy_date": None,
        "realized_pnl": 0.0,
        "closed_count": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": None,
        "stop_loss": None,
        "stop_loss_date": None,
        "stop_source": "none",          # manual = 我自己填过；none = 未设止损
        "reference_stop": None,         # 未设止损时的系统参考位（只读，不落库）
        "protect": {"active": False, "threshold": PROTECT_THRESHOLD},
        "stop_from_close_pct": None,
        "stop_from_cost_pct": None,
        "target_price": None,
        "target_date": None,
        "target_from_close_pct": None,
        "reason": None,
        "reason_date": None,
        "plan": None,
        "emotion": None,
        "tags": [],
        "last_buy": None,
        "last_sell": None,
        "recent": [],
        "context_hash": "",
    }

    if not trades:
        position["context_hash"] = "no-trades"
        if metrics:
            position["reference_stop"] = _reference_stop(metrics, close)
            position["protect"] = _protect_plan(position, metrics)
        return position

    closed, open_lots = fifo_segments(trades)

    # --- 持仓（FIFO 未平仓批次） ---
    quantity = sum(int(lot["quantity"]) for lot in open_lots)
    cost_basis = sum(int(lot["quantity"]) * float(lot["unit_cost"]) for lot in open_lots)
    if quantity > 0:
        position["has_position"] = True
        position["quantity"] = quantity
        position["cost_basis"] = round(cost_basis, 2)
        position["avg_cost"] = round(cost_basis / quantity, 4)
        first_buy = min(lot["buy_date"] for lot in open_lots)
        position["first_buy_date"] = first_buy
        position["hold_days"] = _days_between(first_buy, trade_date)
        if close:
            position["unrealized_pnl"] = round(quantity * close - cost_basis, 2)
            position["unrealized_pct"] = round((close / position["avg_cost"] - 1) * 100, 2)

    # --- 已实现（按卖出笔数算胜率，和 stats 面板一个口径） ---
    by_sell: dict[int, float] = {}
    for item in closed:
        by_sell[item["sell_id"]] = by_sell.get(item["sell_id"], 0.0) + float(item["pnl"])
    position["realized_pnl"] = round(sum(by_sell.values()), 2)
    position["closed_count"] = len(by_sell)
    position["wins"] = sum(1 for value in by_sell.values() if value > 0)
    position["losses"] = sum(1 for value in by_sell.values() if value < 0)
    if position["closed_count"]:
        position["win_rate"] = round(position["wins"] / position["closed_count"], 4)

    # --- 最近一次填写的止损 / 目标 / 逻辑 / 情绪 ---
    for trade in reversed(trades):
        if position["stop_loss"] is None and trade.get("stop_loss"):
            position["stop_loss"] = float(trade["stop_loss"])
            position["stop_loss_date"] = trade["trade_date"]
        if position["target_price"] is None and trade.get("target_price"):
            position["target_price"] = float(trade["target_price"])
            position["target_date"] = trade["trade_date"]
        if position["reason"] is None and _clip(trade.get("reason")):
            position["reason"] = _clip(trade.get("reason"))
            position["reason_date"] = trade["trade_date"]
        if position["plan"] is None and _clip(trade.get("plan")):
            position["plan"] = _clip(trade.get("plan"))
        if position["emotion"] is None and trade.get("emotion"):
            position["emotion"] = trade["emotion"]
        if position["tags"] == [] and trade.get("tags"):
            position["tags"] = [str(tag) for tag in trade["tags"]]

    if close:
        if position["stop_loss"]:
            position["stop_from_close_pct"] = round((position["stop_loss"] / close - 1) * 100, 2)
        if position["target_price"]:
            position["target_from_close_pct"] = round((position["target_price"] / close - 1) * 100, 2)
    if position["stop_loss"] and position["avg_cost"]:
        position["stop_from_cost_pct"] = round(position["stop_loss"] / position["avg_cost"] * 100 - 100, 2)

    position["stop_source"] = "manual" if position["stop_loss"] else "none"
    if metrics:
        position["reference_stop"] = _reference_stop(metrics, close)
        position["protect"] = _protect_plan(position, metrics)

    buys = [trade for trade in trades if trade["side"] == "buy"]
    sells = [trade for trade in trades if trade["side"] == "sell"]
    if buys:
        position["last_buy"] = _trade_brief(buys[-1])
    if sells:
        position["last_sell"] = _trade_brief(sells[-1], by_sell.get(sells[-1]["id"]))

    for trade in reversed(trades[-POSITION_TRADE_LIMIT:]):
        position["recent"].append(_trade_brief(trade, by_sell.get(trade["id"])))

    # 指纹：成交笔数 + 最新修改时间 + 持仓股数 + 成本，任何一项变了缓存就失效
    fingerprint = "|".join(
        [
            symbol,
            str(len(trades)),
            str(trades[-1].get("updated_at") or ""),
            str(quantity),
            f"{round(cost_basis, 2):.2f}",
        ]
    )
    position["context_hash"] = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]
    return position


def render_position_text(position: dict[str, Any]) -> str:
    """把持仓上下文压成给模型看的条目文本（数字全部已算好，禁止模型自己推）。"""
    if not position.get("has_trades"):
        return (
            "【我的持仓与买卖记录】\n"
            "该标的在我的交易账本里没有任何成交（还没建过仓）。"
            "不要假设我持有它，也不要给建仓建议；position_view 留空。"
        )

    lines: list[str] = ["【我的持仓与买卖记录】（来自本地交易账本，非行情数据）"]

    if position.get("has_position"):
        lines.append(
            f"持仓：{position['quantity']} 股，成本 {position['avg_cost']:.3f}（含买入手续费），"
            f"现价 {position['close']} → 浮动 {_money(position['unrealized_pnl'])} 元"
            f"（{_pct_text(position['unrealized_pct'])}），"
            f"最早建仓 {position['first_buy_date']}，持有 {position['hold_days']} 天"
        )
    else:
        lines.append(
            f"持仓：当前空仓（该标的已清仓，累计 {position['trade_count']} 笔成交）"
        )

    if position.get("closed_count"):
        lines.append(
            f"已实现：平仓 {position['closed_count']} 次（{position['wins']} 胜 "
            f"{position['losses']} 负，胜率 {round((position['win_rate'] or 0) * 100)}%），"
            f"累计 {_money(position['realized_pnl'])} 元"
        )
    else:
        lines.append("已实现：该标的还没有平仓记录")

    if position.get("stop_loss"):
        extra = []
        if position.get("stop_from_close_pct") is not None:
            extra.append(f"距现价 {_pct_text(position['stop_from_close_pct'])}")
        if position.get("stop_from_cost_pct") is not None:
            extra.append(f"距成本 {_pct_text(position['stop_from_cost_pct'])}")
        lines.append(
            f"止损价：[预设止损] {position['stop_loss']:.2f}"
            f"（{position['stop_loss_date']} 我自己填的"
            + ("，" + "，".join(extra) if extra else "")
            + "）"
        )
    else:
        reference = position.get("reference_stop")
        if reference:
            lines.append(
                f"止损价：[未设止损] 我自己没填；系统参考位 {reference['label']} "
                f"{reference['price']:.2f}（距现价 {_pct_text(reference['from_close_pct'])}）"
                "—— 这只是结构参照，**不是**我设的止损，别把它当成我的纪律线。"
            )
        else:
            lines.append("止损价：[未设止损] 我自己没填，也找不到可用的结构参考位。")

    if position.get("target_price"):
        lines.append(
            f"目标价：{position['target_price']:.2f}（{position['target_date']} 填写，"
            f"距现价 {_pct_text(position['target_from_close_pct'])}）"
        )
    else:
        lines.append("目标价：未填写")

    protect = position.get("protect") or {}
    if protect.get("active"):
        lines.append(
            f"浮盈保护：{protect['note']}；上移后这笔仓位至少不会亏"
            f"（成本 {protect['breakeven']:.3f}）。"
        )
    elif protect.get("note"):
        lines.append(f"浮盈保护：{protect['note']}")

    context_bits = []
    if position.get("reason"):
        context_bits.append(f"当时写的买入逻辑（{position['reason_date']}）：「{position['reason']}」")
    if position.get("plan"):
        context_bits.append(f"当时的计划：「{position['plan']}」")
    if position.get("tags"):
        context_bits.append(f"标签「{'、'.join(position['tags'])}」")
    if position.get("emotion"):
        context_bits.append(f"情绪「{position['emotion']}」")
    if context_bits:
        lines.append("；".join(context_bits))

    last_buy, last_sell = position.get("last_buy"), position.get("last_sell")
    if last_buy:
        lines.append(
            f"最近一次买入：{last_buy['trade_date']} {last_buy['price']} × {last_buy['quantity']} 股"
        )
    if last_sell:
        pnl = f"，该笔 {_money(last_sell['pnl'])} 元" if last_sell.get("pnl") is not None else ""
        lines.append(
            f"最近一次卖出：{last_sell['trade_date']} {last_sell['price']} × {last_sell['quantity']} 股{pnl}"
        )

    if position.get("recent"):
        lines.append(f"最近成交（新→旧，最多 {POSITION_TRADE_LIMIT} 笔）：")
        for item in position["recent"]:
            tag = f"，{'/'.join(item['tags'])}" if item["tags"] else ""
            pnl = f"，平仓 {_money(item['pnl'])}" if item["pnl"] is not None else ""
            note = f"，备注：{item['reason']}" if item["reason"] else ""
            lines.append(
                f"- {item['trade_date']} {'买入' if item['side'] == 'buy' else '卖出'} "
                f"{item['price']} × {item['quantity']} 股{tag}{pnl}{note}"
            )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 降级诊断：没有大模型也给出可核对的结构结论
# --------------------------------------------------------------------------- #

def _dedupe_levels(levels: Sequence[Level], limit: int = 3) -> list[Level]:
    """按价格去重（20 日高点与 60 日高点常常是同一个数），保留先出现的标签。"""
    seen: set[float] = set()
    out: list[Level] = []
    for level in levels:
        if level.price is None:
            continue
        key = round(float(level.price), 2)
        if key in seen:
            continue
        seen.add(key)
        out.append(level)
        if len(out) >= limit:
            break
    return out


def build_position_view(
    metrics: dict[str, Any], position: dict[str, Any], reason: str
) -> PositionView:
    """降级模式下的持仓判断：只做事实陈述与机械对照，不冒充分析。

    规则版不能像模型那样读「逻辑是否失效」，但能把三件可核对的事说清楚：
    现价相对成本在哪、止损与最近支撑谁高谁低、离止损还有多少缓冲。
    """
    if not position.get("has_trades"):
        return PositionView()
    if not position.get("has_position"):
        last = position.get("last_sell") or position.get("last_buy") or {}
        return PositionView(
            verdict=VERDICT_FLAT,
            cost_comment=(
                f"该标的已清仓，累计 {position['closed_count']} 次平仓、"
                f"已实现 {_money(position['realized_pnl'])} 元"
                + (f"，最近一次卖出 {last.get('trade_date')} @{last.get('price')}" if last else "")
            ),
            stop_note="空仓状态下止损/目标价不生效。",
            advice=[f"规则降级模式（{reason}）不生成持仓动作，只做数据核对。"],
        )

    close = metrics.get("close") or position.get("close")
    avg = position.get("avg_cost")
    stop = position.get("stop_loss")
    target = position.get("target_price")
    flow = position.get("unrealized_pnl")
    pct = position.get("unrealized_pct")

    supports = [
        (name, value)
        for name, value in (
            ("MA5", metrics.get("ma5")),
            ("MA20", metrics.get("ma20")),
            ("MA60", metrics.get("ma60")),
            ("MA120", metrics.get("ma120")),
            ("MA250", metrics.get("ma250")),
            ("20 日低点", metrics.get("low_20")),
        )
        if value and close and float(value) < float(close)
    ]
    supports.sort(key=lambda item: float(item[1]), reverse=True)
    nearest = supports[0] if supports else None

    if stop and close and float(close) <= float(stop):
        verdict = "逻辑已失效"
    elif close and avg and float(close) < float(avg) and not metrics.get("above_ma20"):
        verdict = "逻辑部分失效"
    else:
        verdict = "逻辑仍成立"

    cost_comment = (
        f"现价 {close} 相对成本 {avg:.3f} {_pct_text(pct)}（{_money(flow)} 元），"
        f"位于 20 日区间 {metrics.get('range_position_20')}% 分位"
        if close and avg
        else "没有可用的成本或现价，无法横向比较。"
    )

    if not stop:
        reference = position.get("reference_stop") or {}
        if reference:
            stop_note = (
                f"[未设止损] 这笔仓位当时没填止损价；系统参考位 {reference['label']} "
                f"{float(reference['price']):.2f}（距现价 {_pct_text(reference.get('from_close_pct'))}）"
                "只作结构参照，不是我的纪律线。"
            )
            advice = [
                f"若收盘跌破 {float(reference['price']):.2f}（{reference['label']}），"
                "当前持仓就失去结构参照，届时该减仓或离场。"
            ]
        else:
            stop_note = "[未设止损] 这笔仓位当时没填止损价，下方也没有明确的均线或区间低点可参照。"
            advice = ["未设止损且无可参照支撑，先按仓位上限管理风险，别加仓摊薄。"]
    else:
        if nearest and float(nearest[1]) < float(stop):
            buffer_pct = round((float(stop) / float(nearest[1]) - 1) * 100, 2)
            stop_note = (
                f"止损 {float(stop):.2f} 位于最近支撑 {nearest[0]} {float(nearest[1]):.2f} 之上 "
                f"{buffer_pct:+.2f}%，支撑先被打到、止损可能还没触及。"
            )
        elif nearest:
            buffer_pct = round((float(nearest[1]) / float(stop) - 1) * 100, 2)
            stop_note = (
                f"止损 {float(stop):.2f} 低于最近支撑 {nearest[0]} {float(nearest[1]):.2f} "
                f"{buffer_pct:.2f}%，留了缓冲，但跌破支撑后基本没有二次参照。"
            )
        else:
            stop_note = f"止损 {float(stop):.2f}，下方没有可对照的均线或区间低点。"
        advice = [
            f"若日线收盘跌破 {float(stop):.2f}（你的止损），视为原买入逻辑失效。"
            + (f"目标 {float(target):.2f} 未到时先按止损纪律执行。" if target else "")
        ]

    protect = position.get("protect") or {}
    if protect.get("active") and protect.get("suggest_price"):
        advice.insert(
            0,
            f"浮盈 {_pct_text(protect.get('unrealized_pct'))} 已超过 {PROTECT_THRESHOLD:.0f}%："
            f"把退出线上移到 {float(protect['suggest_price']):.2f}（{protect['basis']}），"
            "收盘跌破就走，别把这段浮盈还回去。",
        )

    if target and close:
        advice.append(
            f"目标 {float(target):.2f}（距现价 {_pct_text(position.get('target_from_close_pct'))}）："
            "到位后先按计划处理，不要因为当天放量就临时上移预期。"
        )
    return PositionView(
        verdict=verdict,
        cost_comment=cost_comment,
        stop_note=stop_note,
        advice=advice,
    )


def build_fallback(
    metrics: dict[str, Any], reason: str, position: dict[str, Any] | None = None
) -> DiagnosisPayload:
    close = metrics.get("close")
    ma5, ma20, ma60 = metrics.get("ma5"), metrics.get("ma20"), metrics.get("ma60")

    ma120, ma250 = metrics.get("ma120"), metrics.get("ma250")
    pairs = (
        ("MA5", ma5), ("MA10", metrics.get("ma10")), ("MA20", ma20), ("MA60", ma60),
        ("MA120", ma120), ("MA250", ma250),
    )
    above = [name for name, value in pairs if close and value and close > value]
    below = [name for name, value in pairs if close and value and close <= value]

    if len(above) == len(pairs):
        label, strength = "上升趋势", "强"
    elif len(below) == len(pairs):
        label, strength = "下降趋势", "强"
    elif len(above) >= 3:
        label, strength = "上升趋势", "中"
    elif len(below) >= 3:
        label, strength = "下降趋势", "中"
    elif metrics.get("ret_20") is not None and abs(metrics["ret_20"]) < 3:
        label, strength = "震荡整理", "弱"
    else:
        label, strength = "趋势不明", "弱"

    reasons = [
        f"收盘 {close} 位于 {'、'.join(above) or '所有均线'} 之上，{'、'.join(below) or '无均线'} 之下"
        if above else f"收盘 {close} 跌破 {'、'.join(below)}",
        f"近 20 日涨跌 {metrics.get('ret_20')}%，位于 20 日区间 {metrics.get('range_position_20')}% 分位",
    ]
    if metrics.get("ma5_over_ma20") is not None:
        reasons.append(f"MA5 相对 MA20 {metrics['ma5_over_ma20']:+.2f}%")

    support = [
        Level(price=value, label=name, reason="均线支撑")
        for name, value in (("MA20", ma20), ("MA5", ma5), ("MA60", ma60), ("MA120", ma120), ("MA250", ma250))
        if value and close and value < close
    ][:3]
    if metrics.get("low_20"):
        support.append(Level(price=metrics["low_20"], label="20 日低点", reason="近期区间下沿"))
    if metrics.get("low_250"):
        support.append(Level(price=metrics["low_250"], label="一年低点", reason="一年区间下沿"))
    resistance = [
        Level(price=value, label=name, reason="均线压力")
        for name, value in (("MA20", ma20), ("MA60", ma60), ("MA120", ma120), ("MA250", ma250))
        if value and close and value > close
    ][:3]
    if metrics.get("high_20"):
        resistance.append(Level(price=metrics["high_20"], label="20 日高点", reason="近期区间上沿"))
    if metrics.get("high_60"):
        resistance.append(Level(price=metrics["high_60"], label="60 日高点", reason="中期区间上沿"))
    if metrics.get("high_250"):
        resistance.append(Level(price=metrics["high_250"], label="一年高点", reason="一年区间上沿"))

    ratio = metrics.get("volume_ratio")
    if ratio is None:
        verdict, comment = "数据不足", "缺少成交量数据，无法判断量价关系。"
    elif ratio >= 1.5:
        verdict = "放量"
        comment = f"成交量为前 5 日均量的 {ratio:.2f} 倍，属放量；方向需结合当日涨跌与位置判断。"
    elif ratio <= 0.7:
        verdict = "缩量"
        comment = f"成交量仅为前 5 日均量的 {ratio:.2f} 倍，属缩量，参与度下降。"
    else:
        verdict = "量能平稳"
        comment = f"成交量为前 5 日均量的 {ratio:.2f} 倍，量能与近期接近。"

    return DiagnosisPayload(
        symbol=metrics.get("symbol", ""),
        name=metrics.get("name"),
        trade_date=metrics.get("trade_date", ""),
        trend=TrendBlock(label=label, strength=strength, reasons=reasons),
        levels=LevelsBlock(
            support=_dedupe_levels(support),
            resistance=_dedupe_levels(resistance),
        ),
        volume_price=VolumePriceBlock(verdict=verdict, comment=comment),
        position_view=build_position_view(metrics, position or {}, reason),
        risk=[f"大模型不可用（{reason}），本结论由规则按均线与量能生成，仅供数据核对。"],
        watch=["补齐 LLM_API_KEY 后可获得完整的结构解读与关键位论证。"],
        one_line=f"{label}（规则生成）：收盘 {close}，近 20 日 {metrics.get('ret_20')}%",
        disclaimer="以上为规则生成的机械结论，不构成投资建议。",
    )


# --------------------------------------------------------------------------- #
# 缓存
# --------------------------------------------------------------------------- #

def load_cached(conn: sqlite3.Connection, symbol: str, trade_date: str, model: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM stock_diagnosis WHERE symbol = ? AND trade_date = ? AND model = ?",
        (symbol, trade_date, model),
    ).fetchone()
    if not row:
        return None
    keys = row.keys()
    return {
        "structured": json.loads(row["structured"]),
        "model": row["model"],
        "degraded": bool(row["degraded"]),
        "created_at": row["created_at"],
        "bars": row["bars"],
        "context_hash": row["context_hash"] if "context_hash" in keys else None,
    }


def save_diagnosis(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    trade_date: str,
    model: str,
    payload: DiagnosisPayload,
    bars: int,
    degraded: bool,
    context_hash: str,
) -> str:
    created_at = _now()
    with conn:
        conn.execute(
            """
            INSERT INTO stock_diagnosis
                (symbol, trade_date, model, structured, bars, context_hash, degraded, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (symbol, trade_date, model) DO UPDATE SET
                structured = excluded.structured,
                bars = excluded.bars,
                context_hash = excluded.context_hash,
                degraded = excluded.degraded,
                created_at = excluded.created_at
            """,
            (symbol, trade_date, model, json.dumps(payload.model_dump(), ensure_ascii=False),
             bars, context_hash, 1 if degraded else 0, created_at),
        )
    return created_at


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

@dataclass
class DiagnosisResult:
    symbol: str
    name: str | None
    payload: DiagnosisPayload
    metrics: dict[str, Any]
    model: str
    degraded: bool
    cached: bool
    created_at: str
    bars: int
    position: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


def _symbol_name(conn: sqlite3.Connection, symbol: str) -> str | None:
    row = conn.execute("SELECT name FROM watchlist WHERE symbol = ?", (symbol,)).fetchone()
    if row and row["name"]:
        return row["name"]
    row = conn.execute("SELECT name FROM stock_name WHERE symbol = ?", (symbol,)).fetchone()
    return row["name"] if row else None


def diagnose(
    conn: sqlite3.Connection,
    settings: Settings,
    symbol: str,
    *,
    adjust: str = "",
    lookback: int = DEFAULT_LOOKBACK,
    refresh: bool = False,
) -> DiagnosisResult:
    bars = quotes.list_bars(conn, symbol, adjust=adjust, limit=max(MIN_BARS, lookback))
    if len(bars) < MIN_BARS:
        raise InsufficientData(symbol, len(bars))

    name = _symbol_name(conn, symbol)
    metrics = build_metrics(bars)
    metrics["symbol"] = symbol
    metrics["name"] = name

    trade_date = metrics["trade_date"]
    position = build_position(
        conn, symbol, close=metrics["close"], trade_date=trade_date, metrics=metrics
    )

    # 模型链上每个模型的缓存都查一遍：混元算过就用混元那行，混元不可用
    # 落到 DeepSeek 时用 DeepSeek 那行，互不覆盖（缓存键含 model）。
    providers = iter_providers(settings)
    cache_models = [p.model for p in providers] or [FALLBACK_MODEL]

    if not refresh:
        for candidate_model in cache_models:
            cached = load_cached(conn, symbol, trade_date, candidate_model)
            # 缓存是用多少根日线算的，必须和这次窗口一致；
            # 否则改了 lookback 还继续返回按旧窗口算出的结论。
            # 持仓指纹也要一致：当天补记一笔成交后，旧的「空仓判断」不能再复用。
            if not cached or cached.get("bars") != metrics["bars"]:
                continue
            if cached.get("context_hash") != position["context_hash"]:
                continue
            return DiagnosisResult(
                symbol=symbol,
                name=name,
                payload=DiagnosisPayload(**cached["structured"]),
                metrics=metrics,
                model=cached["model"],
                degraded=cached["degraded"],
                cached=True,
                created_at=cached["created_at"],
                bars=metrics["bars"],
                position=position,
            )

    degraded = False
    used_model = cache_models[0]
    used_provider: str | None = providers[0].name if providers else None
    fallback_used = False
    raw_text = ""
    error_note: str | None = None

    if providers:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": render_metrics_text(metrics, name)
                + "\n\n"
                + render_position_text(position),
            },
        ]
        try:
            raw_text, provider = call_llm_with_provider(messages, settings)
            used_model = provider.model
            used_provider = provider.name
            fallback_used = (provider.name, provider.model) != (
                providers[0].name,
                providers[0].model,
            )
            data = _extract_json(raw_text)
            payload = DiagnosisPayload(**data)
            payload.symbol = payload.symbol or symbol
            payload.name = payload.name or name
            payload.trade_date = payload.trade_date or trade_date
            payload.disclaimer = payload.disclaimer or "以上为技术面结构解读，不构成投资建议。"
            payload.levels = LevelsBlock(
                support=_dedupe_levels(payload.levels.support),
                resistance=_dedupe_levels(payload.levels.resistance),
            )
        except (ReviewError, ValidationError, TypeError) as exc:
            logger.error("%s 诊断失败，降级为规则结论: %s", symbol, exc)
            degraded = True
            used_model = FALLBACK_MODEL
            used_provider = None
            error_note = str(exc)
            payload = build_fallback(metrics, error_note, position)
    else:
        degraded = True
        used_model = FALLBACK_MODEL
        used_provider = None
        error_note = "未配置 LLM_API_KEY"
        payload = build_fallback(metrics, error_note, position)

    created_at = save_diagnosis(
        conn,
        symbol=symbol,
        trade_date=trade_date,
        model=used_model,
        payload=payload,
        bars=metrics["bars"],
        degraded=degraded,
        context_hash=position["context_hash"],
    )

    meta: dict[str, Any] = {
        "provider": used_provider,
        "fallback_used": fallback_used,
        "raw_length": len(raw_text),
    }
    if error_note:
        meta["error"] = error_note

    return DiagnosisResult(
        symbol=symbol,
        name=name,
        payload=payload,
        metrics=metrics,
        model=used_model,
        degraded=degraded,
        cached=False,
        created_at=created_at,
        bars=metrics["bars"],
        position=position,
        meta=meta,
    )


def to_response(result: DiagnosisResult) -> dict[str, Any]:
    return {
        "symbol": result.symbol,
        "name": result.name,
        "trade_date": result.payload.trade_date or result.metrics["trade_date"],
        "bars": result.bars,
        "model": result.model,
        "degraded": result.degraded,
        "cached": result.cached,
        "created_at": result.created_at,
        "metrics": result.metrics,
        "position": result.position,
        "result": result.payload.model_dump(),
        "meta": result.meta,
    }
