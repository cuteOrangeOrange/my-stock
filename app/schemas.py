"""Pydantic 数据模型（请求体 / 响应体）。"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Symbol = Annotated_str = str
SYMBOL_PATTERN = re.compile(r"^\d{5,6}$")  # 6 位 A 股 / 5 位港股
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PATTERN = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")


def _check_symbol(value: str) -> str:
    token = str(value).strip()
    digits = "".join(ch for ch in token if ch.isdigit())
    if len(digits) == 5:                      # 港股：00700
        return digits
    if len(digits) == 6:                      # A 股：600519
        return digits
    raise ValueError("股票代码需为 6 位 A 股（如 600519）或 5 位港股（如 00700）")


class TradeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(description="6 位股票代码")
    name: str | None = Field(default=None, max_length=32)
    side: Literal["buy", "sell"] = Field(description="buy 买入 / sell 卖出")
    trade_date: str = Field(description="成交日期 YYYY-MM-DD")
    trade_time: str | None = Field(default=None, description="成交时间 HH:MM，可空")
    price: float = Field(gt=0, description="成交价")
    quantity: int = Field(gt=0, description="数量（股）")
    fee: float = Field(default=0.0, ge=0, description="手续费合计")
    stop_loss: float | None = Field(
        default=None, gt=0, description="计划止损价（买入时填，用于算潜在亏损与盈亏比）"
    )
    target_price: float | None = Field(default=None, gt=0, description="计划目标价（止盈价）")
    reason: str | None = Field(default=None, max_length=500, description="交易理由")
    plan: str | None = Field(default=None, max_length=500, description="当时计划：止损/止盈/持有条件")
    emotion: str | None = Field(default=None, max_length=32, description="情绪标签，如 急躁/冷静")
    tags: list[str] = Field(default_factory=list, description="自定义标签")
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("symbol")
    @classmethod
    def _symbol(cls, value: str | None) -> str | None:
        return _check_symbol(value) if value else None

    @field_validator("trade_date")
    @classmethod
    def _trade_date(cls, value: str) -> str:
        if not DATE_PATTERN.match(value):
            raise ValueError("trade_date 格式应为 YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"非法日期: {value}") from exc
        return value

    @field_validator("trade_time")
    @classmethod
    def _trade_time(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        if not TIME_PATTERN.match(value):
            raise ValueError("trade_time 格式应为 HH:MM 或 HH:MM:SS")
        return value


class ScreenshotTrade(BaseModel):
    """单笔成交（来自交割单截图，或用户在前端修正后的值）。"""

    model_config = ConfigDict(extra="ignore")

    symbol: str | None = Field(
        default=None, description="这一笔的标的（一张交割单多只股票时逐笔带）"
    )
    name: str | None = Field(default=None, max_length=32)
    side: Literal["buy", "sell"]
    trade_date: str
    trade_time: str | None = None
    price: float = Field(gt=0)
    quantity: int = Field(gt=0)
    fee: float = Field(default=0.0, ge=0)
    amount: float | None = Field(default=None, description="成交金额，仅回显用")
    duplicate_of: int | None = Field(
        default=None, description="命中库里已有成交时，那条记录的 id（仅回显用）"
    )

    @field_validator("symbol")
    @classmethod
    def _trade_symbol(cls, value: str | None) -> str | None:
        return _check_symbol(value) if value else None

    @field_validator("trade_date")
    @classmethod
    def _date(cls, value: str) -> str:
        token = str(value).strip()
        if not DATE_PATTERN.match(token):
            raise ValueError("成交日期需为 YYYY-MM-DD")
        try:
            date.fromisoformat(token)
        except ValueError as exc:
            raise ValueError("成交日期不是合法日期") from exc
        return token

    @field_validator("trade_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        token = str(value).strip()
        if not TIME_PATTERN.match(token):
            raise ValueError("成交时间需为 HH:MM 或 HH:MM:SS")
        return token


class ScreenshotImport(BaseModel):
    """把识别出来的多笔成交一次性入库。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str | None = Field(
        default=None, description="单标的截图的股票代码；多标的时留空，逐笔带 symbol"
    )
    name: str | None = Field(default=None, max_length=32)
    trades: list[ScreenshotTrade] = Field(min_length=1, description="至少一笔成交")
    add_to_watchlist: bool = Field(default=True, description="不在自选池时自动加入")
    skip_duplicates: bool = Field(
        default=True, description="库里已存在的同一笔成交直接跳过，避免重复导入"
    )

    @field_validator("symbol")
    @classmethod
    def _symbol(cls, value: str | None) -> str | None:
        return _check_symbol(value) if value else None


class TradeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=32)
    side: Literal["buy", "sell"] | None = None
    trade_date: str | None = None
    trade_time: str | None = None
    price: float | None = Field(default=None, gt=0)
    quantity: int | None = Field(default=None, gt=0)
    fee: float | None = Field(default=None, ge=0)
    stop_loss: float | None = Field(default=None, gt=0)
    target_price: float | None = Field(default=None, gt=0)
    reason: str | None = Field(default=None, max_length=500)
    plan: str | None = Field(default=None, max_length=500)
    emotion: str | None = Field(default=None, max_length=32)
    tags: list[str] | None = None
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("trade_date")
    @classmethod
    def _trade_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not DATE_PATTERN.match(value):
            raise ValueError("trade_date 格式应为 YYYY-MM-DD")
        return value


class TradeOut(BaseModel):
    id: int
    symbol: str
    name: str | None = None
    side: str
    trade_date: str
    trade_time: str | None = None
    price: float
    quantity: int
    fee: float
    amount: float = Field(description="成交金额 = 价格 × 数量")
    stop_loss: float | None = None
    target_price: float | None = None
    reason: str | None = None
    plan: str | None = None
    emotion: str | None = None
    tags: list[str] = Field(default_factory=list)
    note: str | None = None
    created_at: str
    updated_at: str


class Bar(BaseModel):
    trade_date: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    volume: int | None = None
    amount: float | None = None
    amplitude: float | None = None
    pct_change: float | None = None
    change: float | None = None
    turnover: float | None = None


class QuoteSeries(BaseModel):
    symbol: str
    adjust: str = ""
    count: int
    start: str | None = None
    end: str | None = None
    bars: list[dict[str, Any]]
    #: 战法信号（MA5 上穿 MA20 = 买，下穿 = 卖），按**全量历史**计算
    signals: list[dict[str, Any]] | None = None
    #: 该战法的历史胜率统计（配对收益率、胜率、与买入持有对比等）
    signal_stats: dict[str, Any] | None = None


class WatchItemCreate(BaseModel):
    symbol: str
    name: str | None = None
    note: str | None = None

    @field_validator("symbol")
    @classmethod
    def _symbol(cls, value: str | None) -> str | None:
        return _check_symbol(value) if value else None


class WatchItem(BaseModel):
    symbol: str
    name: str | None = None
    note: str | None = None
    sort_order: int = 0
    created_at: str | None = None


class SyncRequest(BaseModel):
    symbols: list[str] | None = Field(default=None, description="不传则用自选股")
    adjust: str = Field(default="", description="'' / qfq / hfq")
    full: bool = Field(default=False, description="是否整段重拉")
    start_date: str | None = Field(default=None, description="YYYYMMDD")

    @field_validator("symbols")
    @classmethod
    def _symbols(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_check_symbol(item) for item in value]

    @field_validator("adjust")
    @classmethod
    def _adjust(cls, value: str) -> str:
        if value not in ("", "qfq", "hfq"):
            raise ValueError("adjust 只能是 ''、'qfq'、'hfq'")
        return value


class JobRunRequest(BaseModel):
    trade_date: str | None = Field(default=None, description="复盘日期，默认今天")
    force: bool = Field(default=False, description="忽略交易日与已存在复盘的检查")
    send_feishu: bool = Field(default=True)
    sync_first: bool = Field(default=True)


class ReviewOut(BaseModel):
    trade_date: str
    headline: str | None = None
    model: str | None = None
    markdown: str
    structured: dict[str, Any]
    created_at: str | None = None
