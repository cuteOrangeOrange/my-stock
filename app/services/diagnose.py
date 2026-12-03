"""AI 行情诊断：读最近 N 根日线 -> 现算量价指标 -> 调大模型 -> 结构化结论。

与收盘复盘的分工
----------------
- 复盘看"今天整体发生了什么"；诊断只盯**一只**标的的量价结构。
- 因此上下文是纯量价（K 线 + MA + 量能 + 区间位置），不掺基本面与消息面：
  模型拿不到的消息它就会编，索性不给。
- 结论里禁止买卖建议，只给"趋势判断 / 关键位 / 量价配合"三件事。

缓存口径
--------
同一 `(symbol, trade_date, model)` 只算一次，落 `stock_diagnosis` 表。
- 交易日不变时重复点按钮走缓存，不重复烧 token；
- `refresh=True` 强制重算；
- 降级结果用 `fallback(rule-based)` 作为 model 键，等配好 LLM_API_KEY 后
  键不同会自动重算，不会把降级结论永久当缓存。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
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
MA_WINDOWS = (5, 20, 60, 120, 250)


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


class DiagnosisPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    symbol: str = ""
    name: str | None = None
    trade_date: str = ""
    trend: TrendBlock = Field(default_factory=TrendBlock)
    levels: LevelsBlock = Field(default_factory=LevelsBlock)
    volume_price: VolumePriceBlock = Field(default_factory=VolumePriceBlock)
    risk: list[str] = Field(default_factory=list)
    watch: list[str] = Field(default_factory=list)
    one_line: str = ""
    disclaimer: str = ""


SYSTEM_PROMPT = """你是一名严谨的 A 股技术面分析师，为会自己看盘的散户解读单只个股的**量价结构**。
你只做三件事：判断趋势、指出关键支撑与压力、评价量价配合。不预测点位，不推荐买卖。

硬性要求：
1. 只使用给定数据（收盘、均线、成交量、区间高低点）。**不要**编造消息面、基本面、板块、主力资金或任何数据里没有的数字；
2. 关键位必须来自数据中的真实价格（MA5/20/60/120/250、20/60/120/250 日区间高低点，整数关口需说明依据），最多支撑 3 个、压力 3 个，长短周期各取其一更能说明结构；
3. 数据不足或指标互相矛盾时，直说"趋势不明"或"数据不足以判断"，不要硬下结论；
4. 不给"买入/卖出/加仓/减仓"这类操作指令，只描述结构特征与需要观察的信号；
5. 语气克制、具体，禁止"注意风险""密切关注"这类空话；
6. 只输出一个 JSON 对象，不要 Markdown 代码块、不要解释、不要 JSON 以外的任何字符。

JSON 结构：
{
  "trend": {"label": "上升趋势 | 震荡整理 | 下降趋势 | 趋势不明", "strength": "强 | 中 | 弱", "reasons": ["用数据说明，例如 收盘 44.23 站上 MA20 41.80"]},
  "levels": {
    "support": [{"price": 41.8, "label": "MA20", "reason": "近 20 日均线，回调首看位置"}],
    "resistance": [{"price": 53.38, "label": "20 日高点", "reason": "8 月以来的区间上沿"}]
  },
  "volume_price": {"verdict": "量价齐升 | 放量滞涨 | 缩量回调 | 放量下跌 | 缩量整理 | 量价背离", "comment": "结合量比与价格位置说明"},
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
        "ma20": ma[20],
        "ma60": ma[60],
        "ma120": ma[120],
        "ma250": ma[250],
        "above_ma5": bool(close and ma[5] and close > ma[5]),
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
        f"MA5 {num(metrics['ma5'])} / MA20 {num(metrics['ma20'])} / MA60 {num(metrics['ma60'])} / "
        f"MA120 {num(metrics['ma120'])} / MA250 {num(metrics['ma250'])}",
        f"收盘站上 MA5: {'是' if metrics['above_ma5'] else '否'}，"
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


def build_fallback(metrics: dict[str, Any], reason: str) -> DiagnosisPayload:
    close = metrics.get("close")
    ma5, ma20, ma60 = metrics.get("ma5"), metrics.get("ma20"), metrics.get("ma60")

    ma120, ma250 = metrics.get("ma120"), metrics.get("ma250")
    pairs = (
        ("MA5", ma5), ("MA20", ma20), ("MA60", ma60),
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
    return {
        "structured": json.loads(row["structured"]),
        "model": row["model"],
        "degraded": bool(row["degraded"]),
        "created_at": row["created_at"],
        "bars": row["bars"],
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
) -> str:
    created_at = _now()
    with conn:
        conn.execute(
            """
            INSERT INTO stock_diagnosis (symbol, trade_date, model, structured, bars, degraded, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (symbol, trade_date, model) DO UPDATE SET
                structured = excluded.structured,
                bars = excluded.bars,
                degraded = excluded.degraded,
                created_at = excluded.created_at
            """,
            (symbol, trade_date, model, json.dumps(payload.model_dump(), ensure_ascii=False),
             bars, 1 if degraded else 0, created_at),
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
    # 模型链上每个模型的缓存都查一遍：混元算过就用混元那行，混元不可用
    # 落到 DeepSeek 时用 DeepSeek 那行，互不覆盖（缓存键含 model）。
    providers = iter_providers(settings)
    cache_models = [p.model for p in providers] or [FALLBACK_MODEL]

    if not refresh:
        for candidate_model in cache_models:
            cached = load_cached(conn, symbol, trade_date, candidate_model)
            # 缓存是用多少根日线算的，必须和这次窗口一致；
            # 否则改了 lookback 还继续返回按旧窗口算出的结论。
            if not cached or cached.get("bars") != metrics["bars"]:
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
            {"role": "user", "content": render_metrics_text(metrics, name)},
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
            payload = build_fallback(metrics, error_note)
    else:
        degraded = True
        used_model = FALLBACK_MODEL
        used_provider = None
        error_note = "未配置 LLM_API_KEY"
        payload = build_fallback(metrics, error_note)

    created_at = save_diagnosis(
        conn,
        symbol=symbol,
        trade_date=trade_date,
        model=used_model,
        payload=payload,
        bars=metrics["bars"],
        degraded=degraded,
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
        "result": result.payload.model_dump(),
        "meta": result.meta,
    }
