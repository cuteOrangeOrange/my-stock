"""收盘复盘：组装上下文 -> 调大模型 -> 解析结构化 JSON -> 渲染 Markdown。

设计取舍
--------
- 用 OpenAI 兼容协议（OpenRouter / DeepSeek / 火山方舟都兼容），换供应商只改 base_url + model；
- 强制 JSON 输出但**不信任**模型一定给 JSON：做围栏剥离 + 花括号截取 + Pydantic 校验三级兜底；
- 大模型不可用时降级为纯统计复盘，保证定时任务不会因为外部依赖挂掉而静默失败。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Sequence

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings

logger = logging.getLogger(__name__)


class ReviewError(RuntimeError):
    """复盘生成失败（网络、鉴权、响应不可解析等）。"""


class _FatalLLMError(ReviewError):
    """不可重试的失败：key 无效、模型名不存在、参数被拒（4xx）。"""


# --------------------------------------------------------------------------- #
# 模型输出的结构约束（字段尽量宽松，避免模型多说一句就整体作废）
# --------------------------------------------------------------------------- #

class WatchNote(BaseModel):
    model_config = ConfigDict(extra="ignore")
    symbol: str = ""
    name: str | None = None
    pct_change: float | None = None
    comment: str = ""


class TradesBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    total: int | None = None
    buy_count: int | None = None
    sell_count: int | None = None
    realized_pnl: float | None = None
    win_rate: float | None = None
    good: list[str] = Field(default_factory=list)
    mistakes: list[str] = Field(default_factory=list)


class PlanBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    focus: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    risk_control: list[str] = Field(default_factory=list)


class ReviewPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    trade_date: str = ""
    market_tone: str = ""
    market_summary: str = ""
    watchlist: list[WatchNote] = Field(default_factory=list)
    trades: TradesBlock = Field(default_factory=TradesBlock)
    risks: list[str] = Field(default_factory=list)
    plan: PlanBlock = Field(default_factory=PlanBlock)
    one_line: str = ""


SYSTEM_PROMPT = """你是一名严肃的 A 股交易复盘助手，服务对象是会自己看盘的散户交易者。
你的任务不是推荐买卖，而是基于给定数据把"今天发生了什么、我做对/做错了什么、明天盯什么"讲清楚。

硬性要求：
1. 只使用用户提供的数据，不要编造行情、板块、消息或个股基本面；
2. 数据不足时直接说"数据不足"，不要猜测；
3. 不做收益承诺，不给具体买卖点位建议，给的是观察点和纪律；
4. 语气克制、具体，避免"保持谨慎""密切关注"这类空话；
5. 只输出一个 JSON 对象，不要输出 Markdown 代码块、解释或任何 JSON 以外的字符。

JSON 结构：
{
  "trade_date": "YYYY-MM-DD",
  "market_tone": "强势 | 震荡 | 弱势 之一",
  "market_summary": "3-5 句，概括当日自选股整体表现与资金情绪",
  "watchlist": [{"symbol": "600519", "name": "贵州茅台", "pct_change": -1.23, "comment": "一句话点评"}],
  "trades": {
    "total": 0, "buy_count": 0, "sell_count": 0, "realized_pnl": 0.0, "win_rate": 0.0,
    "good": ["做对的地方，没有就留空数组"],
    "mistakes": ["做错的地方，要具体到某笔交易或某个动作"]
  },
  "risks": ["明天需要警惕的风险点"],
  "plan": {"focus": ["明天重点盯的标的或位置"], "actions": ["要执行的纪律"], "risk_control": ["仓位/止损约束"]},
  "one_line": "一句话总结今天"
}"""


# --------------------------------------------------------------------------- #
# 上下文组装
# --------------------------------------------------------------------------- #

def _latest_bars(conn, symbols: Sequence[str], lookback: int) -> dict[str, list[dict[str, Any]]]:
    from app.services.quotes import list_bars

    out: dict[str, list[dict[str, Any]]] = {}
    for symbol in symbols:
        bars = list_bars(conn, symbol, limit=max(lookback, 2))
        if bars:
            out[symbol] = bars
    return out


def build_context(
    conn,
    *,
    trade_date: str,
    symbols: Sequence[str],
    lookback: int = 5,
) -> dict[str, Any]:
    """把复盘需要的现状一次性取齐：行情、交易、统计、持仓。"""
    from app.services import analytics, trades as trade_service

    bars_by_symbol = _latest_bars(conn, symbols, lookback)
    watch: list[dict[str, Any]] = []
    for symbol, bars in bars_by_symbol.items():
        last = bars[-1]
        closes = [bar["close"] for bar in bars if bar["close"] is not None]
        ret = None
        if len(closes) >= 2 and closes[0]:
            ret = round((closes[-1] / closes[0] - 1) * 100, 2)
        volumes = [bar["volume"] for bar in bars[:-1] if bar["volume"]]
        vol_ratio = None
        if volumes and last.get("volume"):
            avg = sum(volumes) / len(volumes)
            vol_ratio = round(last["volume"] / avg, 2) if avg else None
        watch.append({
            "symbol": symbol,
            "trade_date": last["trade_date"],
            "close": last["close"],
            "pct_change": last["pct_change"],
            "range_pct": ret,
            "volume_ratio": vol_ratio,
            "high": last["high"],
            "low": last["low"],
        })

    day_trades = trade_service.list_trades(conn, start=trade_date, end=trade_date, limit=200)
    stats_30d = analytics.summarize(
        conn,
        start=(date.fromisoformat(trade_date) - timedelta(days=30)).isoformat(),
        end=trade_date,
    )

    return {
        "trade_date": trade_date,
        "lookback": lookback,
        "watchlist": watch,
        "trades_today": [
            {key: trade[key] for key in
             ("id", "symbol", "name", "side", "price", "quantity", "fee", "amount", "reason", "plan", "emotion")}
            for trade in day_trades
        ],
        "stats_30d": stats_30d["overview"],
        "positions": stats_30d["positions"],
        "monthly_pnl": stats_30d["monthly_pnl"][-3:],
    }


def render_context_text(context: dict[str, Any]) -> str:
    """把上下文压成给模型的紧凑文本，避免 token 浪费。"""
    lines: list[str] = [f"交易日: {context['trade_date']}"]

    lines.append("\n【自选股行情】")
    if context["watchlist"]:
        for item in context["watchlist"]:
            lines.append(
                f"- {item['symbol']}: 收盘 {item['close']}, 当日 {item['pct_change']}%, "
                f"近{context['lookback']}日 {item['range_pct']}%, "
                f"量比(对前几日均量) {item['volume_ratio']}, 最高 {item['high']}, 最低 {item['low']}"
            )
    else:
        lines.append("- 无行情数据")

    lines.append("\n【今日交易】")
    if context["trades_today"]:
        for trade in context["trades_today"]:
            side = "买入" if trade["side"] == "buy" else "卖出"
            lines.append(
                f"- {side} {trade['symbol']} {trade['quantity']}股 @ {trade['price']} "
                f"(费用 {trade['fee']}), 理由: {trade['reason'] or '未填'}, "
                f"计划: {trade['plan'] or '未填'}, 情绪: {trade['emotion'] or '未填'}"
            )
    else:
        lines.append("- 今日无交易记录")

    stats = context["stats_30d"]
    lines.append("\n【近30日统计】")
    lines.append(
        f"- 交易 {stats['trade_count']} 笔（买 {stats['buy_count']} / 卖 {stats['sell_count']}），"
        f"已实现盈亏 {stats['realized_pnl']}，平仓 {stats['closed_count']} 笔，"
        f"胜率 {stats['win_rate']}，盈亏比 {stats['profit_factor']}"
    )

    lines.append("\n【当前持仓】")
    if context["positions"]:
        for pos in context["positions"]:
            lines.append(f"- {pos['symbol']}: {pos['quantity']}股，成本 {pos['avg_cost']}")
    else:
        lines.append("- 空仓")

    if context["monthly_pnl"]:
        lines.append("\n【近三个月已实现盈亏】")
        for item in context["monthly_pnl"]:
            lines.append(f"- {item['month']}: {item['pnl']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 大模型调用
# --------------------------------------------------------------------------- #

def _extract_json(text: str) -> dict[str, Any]:
    """三级兜底：直接解析 -> 去 ``` 围栏 -> 截取最外层花括号。"""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1).strip())
        except json.JSONDecodeError:
            pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start:end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # 处理尾随逗号这类模型常见小毛病
            cleaned = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise ReviewError(f"模型返回的 JSON 无法解析: {exc}") from exc
    raise ReviewError("模型返回中找不到 JSON 对象")


# --------------------------------------------------------------------------- #
# 模型调用：多源兜底（首选失败自动切备用）
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class LLMProvider:
    """一个 OpenAI 兼容端点。name 只用于日志 / 健康检查展示，不参与请求。"""

    name: str
    api_key: str
    base_url: str
    model: str

    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    @property
    def label(self) -> str:
        return f"{self.name}({self.model})"


def iter_providers(settings: Settings) -> list[LLMProvider]:
    """按优先级返回已配置的端点：首选在前、备用在后；没填密钥的直接跳过。"""
    chain: list[LLMProvider] = []
    if settings.llm_api_key:
        chain.append(
            LLMProvider(
                name=settings.llm_provider or "primary",
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                model=settings.llm_model,
            )
        )
    if settings.llm_fallback_api_key and settings.llm_fallback_model:
        fallback = LLMProvider(
            name=settings.llm_fallback_provider or "fallback",
            api_key=settings.llm_fallback_api_key,
            base_url=settings.llm_fallback_base_url or settings.llm_base_url,
            model=settings.llm_fallback_model,
        )
        # 首选备用配成同一个端点同一个模型时，不要再试一遍
        if not any(p.base_url == fallback.base_url and p.model == fallback.model for p in chain):
            chain.append(fallback)
    return chain


# 混元系（含腾讯 TokenHub）的 hy3 / hy4 默认输出思考过程
HUNYUAN_HOSTS = ("tokenhub.tencentmaas.com", "api.hunyuan.cloud.tencent.com")


def build_payload(
    provider: LLMProvider,
    messages: list[dict[str, str]],
    settings: Settings,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": provider.model,
        "messages": messages,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
    }
    # hy3 / hy4 默认先写几千字推理再给正文，小 max_tokens 会只剩空 content；
    # 关掉思考后同一 prompt 从 28s 降到 4s，结论质量无明显差别。
    if settings.llm_thinking == "disabled" and any(h in provider.base_url for h in HUNYUAN_HOSTS):
        payload["thinking"] = {"type": "disabled"}
    return payload


def _call_provider(
    provider: LLMProvider,
    messages: list[dict[str, str]],
    settings: Settings,
) -> str:
    """对单个端点发一次请求，带指数退避重试；4xx 属配置问题，不重试。"""
    headers = {
        "Authorization": f"Bearer {provider.api_key}",
        "Content-Type": "application/json",
    }
    if "openrouter" in provider.base_url:
        headers["HTTP-Referer"] = "http://localhost"
        headers["X-Title"] = "my-stock review"

    payload = build_payload(provider, messages, settings)
    url = provider.endpoint()
    last_error: Exception | None = None
    for attempt in range(1, max(1, settings.llm_max_retries) + 1):
        try:
            with httpx.Client(timeout=settings.llm_timeout) as client:
                response = client.post(url, headers=headers, json=payload)
            if response.status_code in (429, 500, 502, 503, 504):
                raise ReviewError(f"模型服务返回 {response.status_code}: {response.text[:200]}")
            if response.status_code >= 400:
                # 鉴权 / 模型名 / 参数类错误，重试只是浪费 3 秒
                raise _FatalLLMError(f"模型调用失败 {response.status_code}: {response.text[:300]}")
            data = response.json()
            choices = data.get("choices") or []
            if not choices:
                raise ReviewError(f"模型返回结构异常: {str(data)[:200]}")
            return choices[0].get("message", {}).get("content", "") or ""
        except _FatalLLMError as exc:
            # 4xx 不重试，直接交给上一层切备用
            last_error = exc
            break
        except (httpx.HTTPError, ReviewError) as exc:
            last_error = exc
            if attempt >= settings.llm_max_retries:
                break
            delay = min(30.0, 2 ** (attempt - 1))
            logger.warning("%s 第 %d/%d 次调用失败: %s，%.0fs 后重试",
                           provider.label, attempt, settings.llm_max_retries, exc, delay)
            time.sleep(delay)

    raise ReviewError(f"重试 {settings.llm_max_retries} 次后仍失败: {last_error}")


def call_llm_with_provider(
    messages: list[dict[str, str]],
    settings: Settings,
) -> tuple[str, LLMProvider]:
    """按链依次尝试，返回 (回复文本, 真正成功的端点)。

    首选返回 401/404（key 或模型名不对）、429（限流）、超时、空回复时，
    都会自动落到备用端点；只有全部失败才抛 ReviewError。
    """
    providers = iter_providers(settings)
    if not providers:
        raise ReviewError("未配置任何大模型（LLM_API_KEY 为空）")

    failures: list[str] = []
    for index, provider in enumerate(providers):
        try:
            text = _call_provider(provider, messages, settings)
        except ReviewError as exc:
            failures.append(f"{provider.label}: {exc}")
            if index + 1 < len(providers):
                logger.warning("模型 %s 失败，切换到备用 %s", provider.label, providers[index + 1].label)
            continue
        if not text.strip():
            failures.append(f"{provider.label}: 返回内容为空")
            if index + 1 < len(providers):
                logger.warning("模型 %s 返回空内容，切换到备用 %s", provider.label, providers[index + 1].label)
            continue
        if index > 0:
            logger.info("首选模型不可用，已由备用 %s 完成调用", provider.label)
        return text, provider

    raise ReviewError("所有模型均不可用 —— " + "；".join(failures))


def call_llm(messages: list[dict[str, str]], settings: Settings) -> str:
    """兼容旧调用（只关心文本，不关心是谁答的）。"""
    text, _ = call_llm_with_provider(messages, settings)
    return text


# --------------------------------------------------------------------------- #
# 降级复盘（无模型也能出结论）
# --------------------------------------------------------------------------- #

def build_fallback_review(context: dict[str, Any], reason: str) -> ReviewPayload:
    watch = context["watchlist"]
    ups = [item for item in watch if (item.get("pct_change") or 0) > 0]
    downs = [item for item in watch if (item.get("pct_change") or 0) < 0]
    stats = context["stats_30d"]

    if not watch:
        tone = "震荡"
        summary = "今日无可用行情数据（可能未同步或非交易日），以下仅为交易侧统计。"
    else:
        avg = sum(item.get("pct_change") or 0 for item in watch) / len(watch)
        tone = "强势" if avg > 1 else ("弱势" if avg < -1 else "震荡")
        summary = (
            f"自选股 {len(watch)} 只，{len(ups)} 涨 {len(downs)} 跌，平均涨跌幅 {avg:.2f}%。"
            f"{'普涨但需防冲高回落' if avg > 1 else ('普跌，注意控制仓位' if avg < -1 else '涨跌分化，缺乏主线')}。"
        )

    return ReviewPayload(
        trade_date=context["trade_date"],
        market_tone=tone,
        market_summary=summary,
        watchlist=[
            WatchNote(symbol=item["symbol"], name=None,
                      pct_change=item.get("pct_change"),
                      comment=f"近{context['lookback']}日 {item.get('range_pct')}%，量比 {item.get('volume_ratio')}")
            for item in watch
        ],
        trades=TradesBlock(
            total=len(context["trades_today"]),
            buy_count=sum(1 for t in context["trades_today"] if t["side"] == "buy"),
            sell_count=sum(1 for t in context["trades_today"] if t["side"] == "sell"),
            realized_pnl=stats.get("realized_pnl"),
            win_rate=stats.get("win_rate"),
            good=[],
            mistakes=[],
        ),
        risks=[f"大模型不可用（{reason}），本摘要由规则生成，仅供数据核对。"],
        plan=PlanBlock(focus=[item["symbol"] for item in watch[:5]],
                       actions=["补齐 LLM_API_KEY 后可获得完整复盘"], risk_control=[]),
        one_line=f"{tone}：{len(ups)}涨{len(downs)}跌，今日成交 {len(context['trades_today'])} 笔。",
    )


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def render_markdown(payload: ReviewPayload) -> str:
    parts: list[str] = [f"**基调：{payload.market_tone or '未判定'}**", payload.market_summary or ""]

    if payload.watchlist:
        parts.append("\n**自选股**")
        for item in payload.watchlist:
            pct = item.pct_change
            arrow = "▲" if (pct or 0) > 0 else ("▼" if (pct or 0) < 0 else "—")
            pct_text = f"{pct:+.2f}%" if pct is not None else "—"
            parts.append(f"{arrow} `{item.symbol}` {pct_text} {item.comment}".rstrip())

    trades = payload.trades
    if any([trades.total, trades.good, trades.mistakes]):
        parts.append("\n**交易复盘**")
        parts.append(
            f"共 {trades.total or 0} 笔（买 {trades.buy_count or 0} / 卖 {trades.sell_count or 0}），"
            f"已实现 {trades.realized_pnl if trades.realized_pnl is not None else '—'}，"
            f"胜率 {f'{trades.win_rate:.0%}' if isinstance(trades.win_rate, float) and 0 <= trades.win_rate <= 1 else trades.win_rate if trades.win_rate is not None else '—'}"
        )
        for item in trades.good:
            parts.append(f"✅ {item}")
        for item in trades.mistakes:
            parts.append(f"⚠️ {item}")

    if payload.risks:
        parts.append("\n**风险点**")
        parts.extend(f"· {item}" for item in payload.risks)

    plan = payload.plan
    if plan.focus or plan.actions or plan.risk_control:
        parts.append("\n**明日计划**")
        if plan.focus:
            parts.append("盯盘：" + "、".join(plan.focus))
        for item in plan.actions:
            parts.append(f"· {item}")
        for item in plan.risk_control:
            parts.append(f"🛡 {item}")

    if payload.one_line:
        parts.append(f"\n> {payload.one_line}")
    return "\n".join(part for part in parts if part)


@dataclass
class ReviewResult:
    trade_date: str
    payload: ReviewPayload
    markdown: str
    model: str
    degraded: bool = False
    raw_text: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def structured(self) -> dict[str, Any]:
        return self.payload.model_dump()


def generate_review(context: dict[str, Any], settings: Settings) -> ReviewResult:
    """生成复盘；模型不可用时返回降级版本而不是抛错。"""
    context_text = render_context_text(context)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": context_text},
    ]

    try:
        raw, provider = call_llm_with_provider(messages, settings)
    except ReviewError as exc:
        logger.error("大模型复盘失败，降级为规则摘要: %s", exc)
        payload = build_fallback_review(context, str(exc))
        return ReviewResult(
            trade_date=context["trade_date"],
            payload=payload,
            markdown=render_markdown(payload),
            model="fallback(rule-based)",
            degraded=True,
            meta={"error": str(exc)},
        )

    try:
        data = _extract_json(raw)
        payload = ReviewPayload(**data)
        if not payload.trade_date:
            payload.trade_date = context["trade_date"]
        degraded = False
    except (ReviewError, ValidationError, TypeError) as exc:
        logger.error("模型输出结构不合规，降级为规则摘要: %s", exc)
        payload = build_fallback_review(context, f"模型输出无法解析: {exc}")
        degraded = True

    return ReviewResult(
        trade_date=context["trade_date"],
        payload=payload,
        markdown=render_markdown(payload),
        # 记真实答话的模型名，备用顶上时不会冒充首选
        model=provider.model if not degraded else "fallback(rule-based)",
        degraded=degraded,
        raw_text=raw,
        meta={"raw_length": len(raw), "provider": provider.name},
    )


def save_review(conn, result: ReviewResult) -> None:
    from app.services.trades import _now

    with conn:
        conn.execute(
            """
            INSERT INTO daily_review (trade_date, headline, structured, markdown, model, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (trade_date) DO UPDATE SET
                headline = excluded.headline,
                structured = excluded.structured,
                markdown = excluded.markdown,
                model = excluded.model,
                created_at = excluded.created_at
            """,
            (
                result.trade_date,
                result.payload.one_line,
                json.dumps(result.structured(), ensure_ascii=False),
                result.markdown,
                result.model,
                _now(),
            ),
        )


def load_review(conn, trade_date: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM daily_review WHERE trade_date = ?", (trade_date,)).fetchone()
    if not row:
        return None
    return {
        "trade_date": row["trade_date"],
        "headline": row["headline"],
        "structured": json.loads(row["structured"]),
        "markdown": row["markdown"],
        "model": row["model"],
        "created_at": row["created_at"],
    }
