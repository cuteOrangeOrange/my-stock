#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A 股历史日线采集器：akshare -> 本地 SQLite

特性
----
1. 指定股票列表（命令行 / 文件 / 脚本内常量）批量抓取日线；
2. 指数退避 + 随机抖动的重试机制，单只股票失败不影响其余；
3. 主键 (symbol, trade_date, adjust) + UPSERT，重复抓取不会产生脏数据，
   并带有 updated_at 单调守卫，避免并发/回补时旧数据覆盖新数据；
4. 增量同步：不复权数据只拉取本地最新日期之后的部分；
   前复权/后复权数据因除权除息会导致历史价格整体变化，默认整段重拉校验；
5. 失效重试、空结果判定、限速休眠、SQLite WAL 与批量事务。

用法
----
    # 1) 用脚本内的 DEFAULT_STOCK_LIST
    python fetch_a_share_daily.py

    # 2) 指定股票与区间（不复权，便于增量）
    python fetch_a_share_daily.py -s 600519,000001,300750 --start 20180101

    # 3) 从文件读取代码 + 前复权 + 自定义库路径
    python fetch_a_share_daily.py -f symbols.txt --adjust qfq --db ./data/market.db

    # 4) 强制整段重拉（忽略本地断点）
    python fetch_a_share_daily.py -s 600519 --full

依赖
----
    pip install akshare pandas

说明
----
akshare 的数据来自公开行情接口（东财等），接口字段随版本可能小幅变化，
脚本做了列名归一化与缺失列容错；若上游改版报错，优先升级 akshare 版本。
"""

from __future__ import annotations

import argparse
import logging
import random
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import pandas as pd

__version__ = "1.0.0"

# --------------------------------------------------------------------------- #
# 默认配置
# --------------------------------------------------------------------------- #

#: 默认股票池（可直接改这里，或用 -s / -f 覆盖）
DEFAULT_STOCK_LIST: list[str] = [
    "600519",  # 贵州茅台
    "000001",  # 平安银行
    "300750",  # 宁德时代
    "601318",  # 中国平安
    "000858",  # 五粮液
]

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "ashare.db"
DEFAULT_START_DATE = "19900101"  # 早于任何 A 股上市日，等价于"从头拉"
FULL_START_DATE = "19900101"

#: 复权方式 -> 是否每次都整段重拉
#: qfq/hfq 的复权因子会随新的除权除息而变化，历史数据必须整体刷新才自洽
ADJUST_FULL_REFRESH = {"qfq", "hfq"}

#: akshare 不同版本/接口的列名差异，统一归一化
COLUMN_ALIASES: dict[str, str] = {
    "日期": "trade_date", "时间": "trade_date", "date": "trade_date",
    "股票代码": "code", "代码": "code", "symbol": "code", "code": "code",
    "开盘": "open", "open": "open",
    "收盘": "close", "close": "close",
    "最高": "high", "high": "high",
    "最低": "low", "low": "low",
    "成交量": "volume", "volume": "volume",
    "成交额": "amount", "amount": "amount",
    "振幅": "amplitude", "amplitude": "amplitude",
    "涨跌幅": "pct_change", "pct_change": "pct_change",
    "涨跌额": "change", "change": "change",
    "换手率": "turnover", "turnover": "turnover",
}

NUMERIC_FIELDS = (
    "open", "high", "low", "close", "volume",
    "amount", "amplitude", "pct_change", "change", "turnover",
)

logger = logging.getLogger("ashare")

# --------------------------------------------------------------------------- #
# 数据库
# --------------------------------------------------------------------------- #

DDL = """
CREATE TABLE IF NOT EXISTS stock_daily (
    symbol      TEXT    NOT NULL,             -- 6 位 A 股 / 5 位港股
    trade_date  TEXT    NOT NULL,             -- YYYY-MM-DD
    adjust      TEXT    NOT NULL DEFAULT '',  -- '' / 'qfq' / 'hfq'
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    volume      INTEGER,                      -- 成交量（手）
    amount      REAL,                         -- 成交额（元）
    amplitude   REAL,                         -- 振幅（%）
    pct_change  REAL,                         -- 涨跌幅（%）
    change      REAL,                         -- 涨跌额（元）
    turnover    REAL,                         -- 换手率（%）
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (symbol, trade_date, adjust)
);

CREATE INDEX IF NOT EXISTS idx_stock_daily_date ON stock_daily (trade_date);

-- 每只股票的同步状态，便于排查"哪只挂了、上次跑到哪"
CREATE TABLE IF NOT EXISTS sync_log (
    symbol      TEXT NOT NULL,
    adjust      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,                -- ok / error / skipped
    rows_written INTEGER NOT NULL DEFAULT 0,
    last_date   TEXT,
    message     TEXT,
    synced_at   TEXT NOT NULL,
    PRIMARY KEY (symbol, adjust)
);
"""

#: 冲突即更新；updated_at 单调守卫防止旧快照覆盖新快照
UPSERT_SQL = """
INSERT INTO stock_daily (
    symbol, trade_date, adjust, open, high, low, close,
    volume, amount, amplitude, pct_change, change, turnover, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (symbol, trade_date, adjust) DO UPDATE SET
    open       = excluded.open,
    high       = excluded.high,
    low        = excluded.low,
    close      = excluded.close,
    volume     = excluded.volume,
    amount     = excluded.amount,
    amplitude  = excluded.amplitude,
    pct_change = excluded.pct_change,
    change     = excluded.change,
    turnover   = excluded.turnover,
    updated_at = excluded.updated_at
WHERE excluded.updated_at >= stock_daily.updated_at
"""

SYNC_LOG_SQL = """
INSERT INTO sync_log (symbol, adjust, status, rows_written, last_date, message, synced_at)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (symbol, adjust) DO UPDATE SET
    status       = excluded.status,
    rows_written = excluded.rows_written,
    last_date    = excluded.last_date,
    message      = excluded.message,
    synced_at    = excluded.synced_at
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """打开数据库并套用适合批量写入的 pragma。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA journal_mode = WAL")       # 读写不互斥
    conn.execute("PRAGMA synchronous = NORMAL")     # WAL 下足够安全，写入快
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.executescript(DDL)
    conn.commit()
    return conn


def get_last_date(conn: sqlite3.Connection, symbol: str, adjust: str) -> str | None:
    row = conn.execute(
        "SELECT MAX(trade_date) FROM stock_daily WHERE symbol = ? AND adjust = ?",
        (symbol, adjust),
    ).fetchone()
    return row[0] if row and row[0] else None


def upsert_rows(conn: sqlite3.Connection, rows: Sequence[tuple[Any, ...]]) -> int:
    """批量 UPSERT，单事务提交；返回实际写入（新增+更新）行数。"""
    if not rows:
        return 0
    before = conn.total_changes
    with conn:  # 自动 commit / rollback
        cursor = conn.cursor()
        for i in range(0, len(rows), 1000):          # 分块，避免超长语句
            cursor.executemany(UPSERT_SQL, rows[i:i + 1000])
    return conn.total_changes - before


def write_sync_log(
    conn: sqlite3.Connection,
    symbol: str,
    adjust: str,
    status: str,
    rows_written: int = 0,
    last_date: str | None = None,
    message: str = "",
) -> None:
    with conn:
        conn.execute(
            SYNC_LOG_SQL,
            (symbol, adjust, status, rows_written, last_date,
             message[:500], datetime.now().isoformat(timespec="seconds")),
        )


# --------------------------------------------------------------------------- #
# 数据抓取与清洗
# --------------------------------------------------------------------------- #

class RetryableError(Exception):
    """显式标记为"值得重试"的错误（例如上游返回空结果）。"""


def call_with_retry(
    func: Callable[[], Any],
    *,
    retries: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    logger_: logging.Logger = logger,
    label: str = "request",
) -> Any:
    """指数退避 + 抖动的重试包装。

    - retries 为总尝试次数（>=1）；
    - 捕获所有 Exception（akshare 内部会抛各种非标准异常），
      KeyboardInterrupt / SystemExit 直接透传；
    - 抖动避免批量任务在同一时刻集中重试被限流。
    """
    retries = max(1, retries)
    last_exc: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            return func()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:                    # noqa: BLE001 - 上游异常类型不可控
            last_exc = exc
            if attempt >= retries:
                break
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            delay *= random.uniform(0.7, 1.3)
            logger_.warning(
                "%s 第 %d/%d 次失败 [%s: %s]，%.1fs 后重试",
                label, attempt, retries, type(exc).__name__, exc, delay,
            )
            time.sleep(delay)

    raise RuntimeError(f"{label} 重试 {retries} 次后仍失败: {last_exc}") from last_exc


def normalize_symbol(raw: Any) -> str:
    """把 sh600519 / 600519.SH / 600519 / '00700.HK' / 700 统一成纯数字代码。

    A 股 6 位、港股 5 位，长度即市场；港股不足 5 位时左补 0（700 -> 00700）。
    """
    text = str(raw).strip().strip('"').strip("'")
    match = re.search(r"\d{6}|\d{5}|\d{4}|\d{1,5}", text)
    if not match:
        raise ValueError(f"无法识别的股票代码: {raw!r}")
    digits = match.group(0)
    if len(digits) == 6:
        return digits
    return digits.zfill(5)


def is_hk_symbol(symbol: Any) -> bool:
    """5 位 -> 港股。与 app/markets.py 的判断保持一致。"""
    return len(normalize_symbol(symbol)) == 5


def normalize_symbols(items: Iterable[Any]) -> list[str]:
    """去重并保持原始顺序。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        symbol = normalize_symbol(item)
        if symbol not in seen:
            seen.add(symbol)
            result.append(symbol)
    return result


def load_symbols_from_file(path: Path) -> list[str]:
    raw = path.read_text(encoding="utf-8").splitlines()
    items = [line.split("#", 1)[0].strip() for line in raw]
    return [item for item in items if item]


#: akshare 1.20.46 起把 stock_zh_a_hist 改名为 stock_zh_a_hist_em，
#: 新旧版本都兼容，按优先级找到第一个存在的函数
AK_HIST_CANDIDATES = ("stock_zh_a_hist_em", "stock_zh_a_hist")


def _resolve_hist_func(ak: Any) -> Callable[..., pd.DataFrame]:
    for name in AK_HIST_CANDIDATES:
        func = getattr(ak, name, None)
        if callable(func):
            return func
    raise AttributeError(
        f"当前 akshare({getattr(ak, '__version__', '?')}) 未提供 "
        f"{' / '.join(AK_HIST_CANDIDATES)}，请升级 akshare：pip install -U akshare"
    )


#: 数据源优先级。东财(push2)有限流，新浪/腾讯抗限流更好，
#: 前一个源失败自动降级到下一个，靠 --sources 可改顺序或只用某一个
DEFAULT_SOURCES: tuple[str, ...] = ("em", "sina", "tx")
SOURCE_LABELS = {"em": "东财", "sina": "新浪", "tx": "腾讯"}

#: 新浪：1.20.46 起 stock_zh_a_daily 改名为 stock_zh_a_hist_sina
SINA_HIST_CANDIDATES = ("stock_zh_a_hist_sina", "stock_zh_a_daily")


#: ETF / LOF 的代码段：沪市 5 开头（510/511/512/513/515/516/518/560/562/588…），
#: 深市 15/16/18 开头（159 创业板 ETF、160/161 LOF、184 等）。
#: 漏判会掉到 bj 前缀，新浪/腾讯直接报「没有 bj588210 的历史行情」。
SH_FUND_PREFIXES = ("5",)
SZ_FUND_PREFIXES = ("15", "16", "18")


def is_fund(symbol: str) -> bool:
    code = normalize_symbol(symbol)
    return len(code) == 6 and (
        code.startswith(SH_FUND_PREFIXES) or code.startswith(SZ_FUND_PREFIXES)
    )


def symbol_with_prefix(symbol: str) -> str:
    """600519 -> sh600519；000001 -> sz000001；588210 -> sh588210；830799 -> bj830799。"""
    code = normalize_symbol(symbol)
    if code.startswith(("60", "68", "90")):        # 沪市主板 / 科创板 / B 股
        return "sh" + code
    if code.startswith(("00", "30", "20")):        # 深市主板 / 创业板 / B 股
        return "sz" + code
    if code.startswith(SH_FUND_PREFIXES):          # 沪市 ETF / LOF
        return "sh" + code
    if code.startswith(SZ_FUND_PREFIXES):          # 深市 ETF / LOF
        return "sz" + code
    return "bj" + code                              # 北交所 4xx / 8xx / 92x


def _resolve_sina_func(ak: Any) -> Callable[..., pd.DataFrame]:
    for name in SINA_HIST_CANDIDATES:
        func = getattr(ak, name, None)
        if callable(func):
            return func
    raise AttributeError(
        f"当前 akshare({getattr(ak, '__version__', '?')}) 未提供 "
        f"{' / '.join(SINA_HIST_CANDIDATES)}"
    )


def to_canonical(
    df: pd.DataFrame,
    *,
    volume_in_shares: bool = True,
    turnover_is_ratio: bool = True,
) -> pd.DataFrame:
    """把新浪/腾讯的英文列整成东财同口径的规范列。

    三个源的口径差异必须在这里抹平，否则同一张表里会混着不同单位的数：
    - 成交量：新浪/腾讯是「股」，东财是「手」 -> /100；
    - 换手率：新浪/腾讯是小数（0.0031），东财是百分数（0.31） -> *100；
    - 涨跌额/涨跌幅/振幅：两个源都不给，用收盘价序列现算（窗口首行为 NaN）。
    """
    if df is None or df.empty:
        return df

    frame = df.rename(columns={c: COLUMN_ALIASES.get(str(c).strip(), str(c).strip()) for c in df.columns})
    if "trade_date" not in frame.columns:
        raise ValueError(f"返回数据缺少日期列，实际列: {list(df.columns)}")

    frame = frame.assign(trade_date=pd.to_datetime(frame["trade_date"].astype(str), errors="coerce"))
    frame = frame.dropna(subset=["trade_date"]).sort_values("trade_date")
    frame = frame.drop_duplicates(subset=["trade_date"], keep="last")

    for column in ("open", "high", "low", "close", "volume", "amount", "turnover"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

    # 新浪港股给的是 float32 味的数（359.20001），统一收敛到 3 位，A 股本来就 2 位不受影响
    price_columns = [c for c in ("open", "high", "low", "close") if c in frame.columns]
    if price_columns:
        frame[price_columns] = frame[price_columns].round(3)

    if volume_in_shares and "volume" in frame.columns:
        frame["volume"] = frame["volume"] / 100.0
    if turnover_is_ratio and "turnover" in frame.columns:
        frame["turnover"] = frame["turnover"] * 100.0

    if "close" in frame.columns:
        prev = frame["close"].shift(1)
        valid = prev.where(prev != 0)          # 首行/除零 -> NaN，不写 0
        frame["change"] = (frame["close"] - prev).round(3)
        frame["pct_change"] = ((frame["close"] - prev) / valid * 100).round(3)
        if "high" in frame.columns and "low" in frame.columns:
            frame["amplitude"] = ((frame["high"] - frame["low"]) / valid * 100).round(3)

    frame["trade_date"] = frame["trade_date"].dt.strftime("%Y-%m-%d")
    return frame


def clip_to_range(df: pd.DataFrame, start_date: str, end_date: str) -> pd.DataFrame:
    """把结果裁到 [start_date, end_date]（闭区间，参数是 YYYYMMDD）。

    防御性兜底：当前版本的 akshare（1.20.73）里新浪/腾讯都认区间参数，
    但非东财源的这类参数历史上改过名、也有过被静默忽略的版本（旧名
    stock_zh_a_daily 与 stock_zh_a_hist_sina 的签名就不一致）。一旦某个源
    开始整段返回全历史，「只补最后一天」就会变成把几千行重写一遍：白等、
    白写库，还更容易触发上游风控。本地裁一次成本只有几毫秒，值这个保险。

    裁剪发生在涨跌幅现算之后，所以窗口首行的 pct_change 仍是拿真实的昨收算出来的。
    """
    if df is None or df.empty or "trade_date" not in df.columns:
        return df
    try:
        lo = pd.to_datetime(start_date, format="%Y%m%d").strftime("%Y-%m-%d")
        hi = pd.to_datetime(end_date, format="%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return df
    clipped = df[(df["trade_date"] >= lo) & (df["trade_date"] <= hi)]
    if len(clipped) != len(df):
        logger.info("按请求区间裁剪 %d -> %d 行（%s ~ %s）", len(df), len(clipped), lo, hi)
    return clipped.copy()


#: 收盘后留 5 分钟给数据源补全最后一根日线；盘中同步会把 end_date 截到昨天，
#: 避免把没收盘的半根 K 线当成完整日线写进库
DEFAULT_CUTOFF = "15:05"
#: 港股收盘 16:00（与内地同时区），收盘后要再留几分钟给源侧结算
HK_CUTOFF = "16:10"


def effective_end_date(
    requested: str,
    *,
    now: datetime | None = None,
    cutoff: str = DEFAULT_CUTOFF,
    allow_intraday: bool = False,
) -> str:
    """盘中把结束日期截到昨天；显式指定历史区间或允许盘中数据时原样返回。

    >>> 10:00 请求到今天 -> 昨天（不写盘中半根）
    >>> 15:06 请求到今天 -> 今天（收盘数据已完整）
    >>> 请求到 2024-01-10（历史区间）-> 不动
    """
    now = now or datetime.now()
    today = now.strftime("%Y%m%d")
    if allow_intraday or requested < today:
        return requested
    try:
        cutoff_time = datetime.strptime(cutoff, "%H:%M").time()
    except ValueError:
        cutoff_time = datetime.strptime(DEFAULT_CUTOFF, "%H:%M").time()
    if now.time() >= cutoff_time:
        return requested
    return (now.date() - timedelta(days=1)).strftime("%Y%m%d")


def _fetch_em(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    """东财（push2），原生提供振幅/涨跌幅/涨跌额，列名是中文。"""
    import akshare as ak

    func = _resolve_hist_func(ak)
    return func(
        symbol=symbol,
        period=period,
        start_date=start_date,
        end_date=end_date,
        adjust=adjust,
    )


def _fetch_sina(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    """新浪：代码必须带 sh/sz/bj 前缀。"""
    import akshare as ak

    func = _resolve_sina_func(ak)
    raw = func(
        symbol=symbol_with_prefix(symbol),
        period=period,
        start_date=start_date,
        end_date=end_date,
        adjust=adjust,
    )
    canonical = to_canonical(raw, volume_in_shares=True, turnover_is_ratio=True)
    return clip_to_range(canonical, start_date, end_date)


def _fetch_tx(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    """腾讯：只提供日线，且代码同样要带前缀。"""
    if period != "daily":
        raise NotImplementedError(f"腾讯源仅支持日线，不提供 {period}")

    import akshare as ak

    raw = ak.stock_zh_a_hist_tx(
        symbol=symbol_with_prefix(symbol),
        start_date=start_date,
        end_date=end_date,
        adjust=adjust,
    )
    canonical = to_canonical(raw, volume_in_shares=True, turnover_is_ratio=True)
    return clip_to_range(canonical, start_date, end_date)


#: 名称 -> 取数实现；测试里可直接替换字典项来模拟某个源挂掉
SOURCE_FETCHERS: dict[str, Callable[..., pd.DataFrame]] = {
    "em": _fetch_em,
    "sina": _fetch_sina,
    "tx": _fetch_tx,
}


# -------------------------------- 港股 ------------------------------------- #

def _fetch_hk_sina(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    """港股新浪源：整段返回全历史，本地按区间裁。

    akshare 只有 stock_hk_hist_sina（无区间参数），列是
    date/open/high/low/close/volume/amount，成交量单位已经是「股」；
    港股没有统一「手」的概念（每手股数因股而异），所以不做 /100。
    """
    import akshare as ak

    raw = ak.stock_hk_hist_sina(symbol=normalize_symbol(symbol), period=period, adjust=adjust)
    canonical = to_canonical(raw, volume_in_shares=False, turnover_is_ratio=False)
    return clip_to_range(canonical, start_date, end_date)


def _fetch_hk_em(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    """港股东财源：原生带振幅/涨跌幅，但 push2 容易限流，作为备用源。"""
    import akshare as ak

    raw = ak.stock_hk_hist_em(
        symbol=normalize_symbol(symbol),
        period=period,
        start_date=start_date,
        end_date=end_date,
        adjust=adjust,
    )
    return clip_to_range(raw, start_date, end_date)


def _fetch_hk_tx(symbol: str, start_date: str, end_date: str, adjust: str, period: str) -> pd.DataFrame:
    raise NotImplementedError("腾讯源不提供港股日线")


#: 港股默认源顺序：新浪在前（东财 push2 对港股同样限流严重）
HK_SOURCE_FETCHERS: dict[str, Callable[..., pd.DataFrame]] = {
    "sina": _fetch_hk_sina,
    "em": _fetch_hk_em,
    "tx": _fetch_hk_tx,
}
HK_DEFAULT_SOURCES: tuple[str, ...] = ("sina", "em")


#: 东财 push2 一旦限流，同一批同步里剩下的标的再撞它只会拖慢整体、并延长限流；
#: 命中后整源冷却，直接走后面的新浪/腾讯
SOURCE_COOLDOWN_SECONDS = 180.0
_source_blocked_until: dict[str, float] = {}


def _is_rate_limited(exc: BaseException) -> bool:
    """按异常类型判定限流：akshare 抛 Push2RateLimitError(RateLimitError)。

    只看类型不看文案——模拟测试里也会构造带「限流」字样的 RuntimeError。
    """
    return any("ratelimit" in cls.__name__.lower() for cls in type(exc).__mro__)


def _realtime_bar(trade_date: str, open_: float, high: float, low: float, close: float,
                  prev_close: float, volume: float, amount: float) -> dict[str, Any]:
    """把实时快照拼成一根日线；涨跌额/幅/振幅都按昨收现算，口径与日线接口一致。"""
    change = close - prev_close if prev_close else None
    return {
        "trade_date": trade_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "amount": amount,
        "change": round(change, 3) if change is not None else None,
        "pct_change": round(change / prev_close * 100, 4) if change is not None and prev_close else None,
        "amplitude": round((high - low) / prev_close * 100, 4) if prev_close else None,
    }


def _parse_sina_realtime_a(symbol: str, text: str) -> dict[str, Any] | None:
    """新浪 A 股快照：名字,今开,昨收,现价,最高,最低,...,成交量(股),成交额(元),...,日期,时间。"""
    payload = text.split('"')[1] if '"' in text else ""
    parts = payload.split(",")
    if len(parts) < 32:
        return None
    try:
        open_, prev, close, high, low = (float(parts[i]) for i in (1, 2, 3, 4, 5))
        volume_shares = float(parts[8] or 0)
        amount = float(parts[9] or 0)
    except ValueError:
        return None
    # 停牌/未开盘时现价为 0，不能写成一根 0 元日线
    if close <= 0 or prev <= 0:
        return None
    return _realtime_bar(parts[30], open_, high, low, close, prev, int(volume_shares // 100), amount)


def _parse_tx_realtime(symbol: str, text: str, *, hk: bool) -> dict[str, Any] | None:
    """腾讯快照：3=现价 4=昨收 5=今开 33=最高 34=最低 30=行情时间。

    A 股 6/36 是成交量（手）、35 是 "价/量/额"；港股 36 是成交量（股）、37 是成交额（元）。
    """
    payload = text.split('"')[1] if '"' in text else ""
    parts = payload.split("~")
    if len(parts) < 38:
        return None
    try:
        close, prev, open_, high, low = (float(parts[i]) for i in (3, 4, 5, 33, 34))
    except ValueError:
        return None
    if close <= 0 or prev <= 0:
        return None
    if hk:
        volume, amount = float(parts[36] or 0), float(parts[37] or 0)
    else:
        volume, amount = float(parts[6] or 0), 0.0
        tri = (parts[35] or "").split("/")
        if len(tri) == 3:
            try:
                volume, amount = float(tri[1] or 0), float(tri[2] or 0)
            except ValueError:
                pass
    stamp = parts[30] or ""
    digits = re.sub(r"\D", "", stamp)[:8]
    if len(digits) != 8:
        return None
    return _realtime_bar(f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}",
                         open_, high, low, close, prev, int(volume), amount)


def _realtime_text(url: str) -> str:
    import requests

    resp = requests.get(
        url,
        timeout=8,
        headers={
            "Referer": "https://finance.sina.com.cn",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        },
    )
    resp.encoding = "gbk"
    return resp.text


def fetch_realtime_bar(symbol: str) -> dict[str, Any] | None:
    """用收盘后的实时快照拼出「当天」这根日线。

    日线接口（新浪 / 腾讯 / 东财）通常在收盘后还要滞后一段时间才补上当天，
    只靠它们的话，收盘后刷新会一直停在昨天。这里拿实时行情兜底，
    等日线接口放出当天数据后，UPSERT 会用更权威的数值覆盖掉。
    """
    code = normalize_symbol(symbol)
    hk = is_hk_symbol(symbol)
    attempts: list[tuple[str, Callable[[], dict[str, Any] | None]]] = []
    if hk:
        # 港股走腾讯：字段和 A 股同一套，新浪 rt_hk 的字段顺序各版本还不统一
        attempts.append(("腾讯", lambda: _parse_tx_realtime(
            code, _realtime_text(f"https://qt.gtimg.cn/q=hk{code}"), hk=True)))
    else:
        prefixed = symbol_with_prefix(code)
        attempts.append(("新浪", lambda: _parse_sina_realtime_a(
            code, _realtime_text(f"https://hq.sinajs.cn/list={prefixed}"))))
        attempts.append(("腾讯", lambda: _parse_tx_realtime(
            code, _realtime_text(f"https://qt.gtimg.cn/q={prefixed}"), hk=False)))

    for label, run in attempts:
        try:
            bar = run()
        except Exception as exc:                    # noqa: BLE001 - 兜底源失败不影响主流程
            logger.warning("[%s] %s 实时快照失败（%s: %s）", symbol, label,
                           type(exc).__name__, str(exc)[:100])
            continue
        if bar:
            logger.info("[%s] 用%s实时快照补当天日线 %s 收 %s", symbol, label,
                        bar["trade_date"], bar["close"])
            return bar
    return None


def patch_today_bar(conn: sqlite3.Connection, symbol: str, adjust: str,
                    end_date: str, now_iso: str) -> int:
    """日线接口没今天的数据时，补一根实时收盘日线；返回写入行数。"""
    try:
        target = datetime.strptime(end_date, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return 0
    exists = conn.execute(
        "SELECT 1 FROM stock_daily WHERE symbol = ? AND trade_date = ? AND adjust = ?",
        (symbol, target, adjust),
    ).fetchone()
    if exists:
        return 0
    bar = fetch_realtime_bar(symbol)
    if not bar or bar.get("trade_date") != target:
        return 0
    rows = normalize_frame(pd.DataFrame([bar]), symbol, adjust, now_iso)
    return upsert_rows(conn, rows) if rows else 0


def fetch_daily(
    symbol: str,
    start_date: str,
    end_date: str,
    adjust: str = "",
    period: str = "daily",
    sources: Sequence[str] | None = None,
) -> pd.DataFrame:
    """按 sources 顺序取日线，前一个源失败自动降级；不做重试（重试在外层）。

    返回的 DataFrame 在 ``attrs['source']`` 里记录实际生效的源，便于排查。
    """
    hk = is_hk_symbol(symbol)
    table = HK_SOURCE_FETCHERS if hk else SOURCE_FETCHERS
    order = tuple(sources) if sources else (HK_DEFAULT_SOURCES if hk else DEFAULT_SOURCES)
    errors: list[str] = []
    saw_empty: str | None = None

    for source in order:
        fetcher = table.get(source)
        if fetcher is None:
            raise ValueError(f"未知数据源 {source!r}，可选: {', '.join(table)}")

        blocked = _source_blocked_until.get(source, 0.0) - time.monotonic()
        if blocked > 0:
            logger.debug("[%s] 跳过 %s 源（限流冷却中，还剩 %.0fs）", symbol, source, blocked)
            errors.append(f"{source}: 限流冷却中（{blocked:.0f}s）")
            continue

        label = SOURCE_LABELS.get(source, source)
        try:
            df = fetcher(symbol, start_date, end_date, adjust, period)
        except NotImplementedError as exc:
            logger.debug("[%s] 跳过 %s 源: %s", symbol, label, exc)
            errors.append(f"{source}: {exc}")
            continue
        except Exception as exc:                    # noqa: BLE001 - 上游异常类型不可控
            if _is_rate_limited(exc):
                _source_blocked_until[source] = time.monotonic() + SOURCE_COOLDOWN_SECONDS
                logger.warning(
                    "[%s] %s 源被限流，后续 %d 秒内跳过该源",
                    symbol, label, SOURCE_COOLDOWN_SECONDS,
                )
            logger.warning(
                "[%s] %s 源失败（%s: %s），尝试下一个源",
                symbol, label, type(exc).__name__, str(exc)[:120],
            )
            errors.append(f"{source}: {exc}")
            continue

        if df is None or df.empty:
            saw_empty = saw_empty or source
            errors.append(f"{source}: 空结果")
            continue

        if source != order[0]:
            logger.info("[%s] 已降级到 %s 源（%s 失败）", symbol, label, order[0])
        df.attrs["source"] = source
        return df

    # 各源都"跑通了但没数据"（区间内没有交易日）与"全挂了"要分开处理，
    # 否则周末跑增量会被记成 error
    if saw_empty:
        logger.info("[%s] %s 各源均无新数据（区间 %s~%s）", symbol, "/".join(order), start_date, end_date)
        empty = pd.DataFrame()
        empty.attrs["source"] = saw_empty
        return empty

    raise RuntimeError(f"{symbol} 所有数据源均失败 -> " + " | ".join(errors))


def normalize_frame(df: pd.DataFrame, symbol: str, adjust: str, now_iso: str) -> list[tuple]:
    """列名归一化 -> 数值/日期清洗 -> 生成可直接 upsert 的元组列表。"""
    if df is None or df.empty:
        return []

    frame = df.rename(columns={c: COLUMN_ALIASES.get(str(c).strip(), str(c).strip()) for c in df.columns})

    # 日期：兼容 datetime / date / 'YYYY-MM-DD' / 'YYYYMMDD'
    if "trade_date" not in frame.columns:
        raise ValueError(f"{symbol} 返回数据缺少日期列，实际列: {list(df.columns)}")
    dates = pd.to_datetime(frame["trade_date"].astype(str), errors="coerce")
    frame = frame.assign(trade_date=dates.dt.strftime("%Y-%m-%d"))

    for column in NUMERIC_FIELDS:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

    # 关键字段缺失的行直接丢弃，避免半条脏数据入库
    frame = frame.dropna(subset=["trade_date", "close"])

    rows: list[tuple] = []
    for record in frame.to_dict("records"):
        volume = record.get("volume")
        if volume is not None and not pd.isna(volume):
            volume = int(volume)
        else:
            volume = None
        rows.append((
            symbol,
            record["trade_date"],
            adjust,
            _clean(record.get("open")),
            _clean(record.get("high")),
            _clean(record.get("low")),
            _clean(record.get("close")),
            volume,
            _clean(record.get("amount")),
            _clean(record.get("amplitude")),
            _clean(record.get("pct_change")),
            _clean(record.get("change")),
            _clean(record.get("turnover")),
            now_iso,
        ))
    return rows


def _clean(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# 同步单只股票
# --------------------------------------------------------------------------- #

@dataclass
class SyncConfig:
    db_path: Path = DEFAULT_DB_PATH
    adjust: str = ""
    start_date: str = DEFAULT_START_DATE
    end_date: str = date.today().strftime("%Y%m%d")
    retries: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0
    sleep_between: float = 1.0     # 每只股票之间的间隔，降低被限流概率
    full_refresh: bool = False
    period: str = "daily"
    sources: tuple[str, ...] = DEFAULT_SOURCES  # 数据源优先级，可在 CLI 用 --sources 覆盖
    allow_intraday: bool = False   # True = 允许把当天未收盘的半根 K 线写进去
    intraday_cutoff: str = DEFAULT_CUTOFF   # HH:MM，之后视为收盘数据完整


@dataclass
class SyncResult:
    symbol: str
    status: str                  # ok / empty / error / skipped
    rows: int = 0
    start: str = ""
    end: str = ""
    error: str = ""
    source: str = ""             # 实际取数用的源：em / sina / tx


def sync_symbol(conn: sqlite3.Connection, symbol: str, cfg: SyncConfig) -> SyncResult:
    """同步单只股票：决定增量起点 -> 拉取 -> 清洗 -> UPSERT。"""
    adjust = cfg.adjust
    last_date = get_last_date(conn, symbol, adjust)

    # 复权数据或 --full：整段重拉，否则按本地断点增量
    if cfg.full_refresh or adjust in ADJUST_FULL_REFRESH:
        start_date = cfg.start_date
    elif last_date:
        start_date = (date.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y%m%d")
    else:
        start_date = cfg.start_date

    # 盘中（未到 cutoff）不碰当天，避免把没收盘的半根日线写进库。
    # 港股 16:00 才收盘，用 A 股的 15:05 会把当天的半根线写进来。
    hk = is_hk_symbol(symbol)
    cutoff = HK_CUTOFF if hk else cfg.intraday_cutoff
    end_date = effective_end_date(
        cfg.end_date,
        cutoff=cutoff,
        allow_intraday=cfg.allow_intraday,
    )
    if end_date != cfg.end_date:
        logger.info("[%s] 盘中同步（未到 %s），结束日期截到 %s",
                    symbol, cutoff, end_date)

    if start_date > end_date:
        logger.info("[%s] 本地已是最新（%s），跳过", symbol, last_date)
        write_sync_log(conn, symbol, adjust, "skipped", 0, last_date, "已是最新")
        return SyncResult(symbol, "skipped", 0, last_date or "", last_date or "")

    mode = "整段" if (cfg.full_refresh or adjust in ADJUST_FULL_REFRESH) else "增量"
    logger.info("[%s] %s抓取 %s ~ %s (adjust=%r)", symbol, mode, start_date, end_date, adjust or "不复权")

    # 港股走新浪优先；调用方没显式指定源（还是默认那三个）时不把 A 股顺序传下去
    sources = None if (hk and tuple(cfg.sources) == tuple(DEFAULT_SOURCES)) else cfg.sources

    def _job() -> pd.DataFrame:
        df = fetch_daily(symbol, start_date, end_date, adjust=adjust, period=cfg.period,
                        sources=sources)
        # 首次全量却拿到空表，多半是上游抖动，交给重试
        if (df is None or df.empty) and start_date == cfg.start_date and not last_date:
            raise RetryableError("上游返回空数据")
        return df

    try:
        df = call_with_retry(
            _job,
            retries=cfg.retries,
            base_delay=cfg.base_delay,
            max_delay=cfg.max_delay,
            label=f"{symbol} {cfg.period}/{adjust or 'raw'}",
        )
    except Exception as exc:                        # noqa: BLE001
        logger.error("[%s] 抓取失败: %s", symbol, exc)
        write_sync_log(conn, symbol, adjust, "error", 0, last_date, str(exc))
        return SyncResult(symbol, "error", 0, "", "", str(exc))

    rows = normalize_frame(df, symbol, adjust, datetime.now().isoformat(timespec="seconds"))
    if not rows:
        logger.info("[%s] 区间内无新数据（已是最新或停牌）", symbol)
        patched = patch_today_bar(conn, symbol, adjust, end_date,
                                  datetime.now().isoformat(timespec="seconds"))
        if patched:
            target = datetime.strptime(end_date, "%Y%m%d").strftime("%Y-%m-%d")
            write_sync_log(conn, symbol, adjust, "ok", patched, target,
                           "日线接口未放出当天，用实时快照补收盘")
            return SyncResult(symbol, "ok", patched, target, target, "", "realtime")
        write_sync_log(conn, symbol, adjust, "empty", 0, last_date, "无新数据")
        return SyncResult(symbol, "empty", 0, last_date or "", last_date or "")

    written = upsert_rows(conn, rows)
    new_last = max(r[1] for r in rows)
    dates = sorted({r[1] for r in rows})

    # 日线接口只到昨天、但今天已经收盘：补一根实时收盘线，别让页面停在昨天
    patched = patch_today_bar(conn, symbol, adjust, end_date,
                              datetime.now().isoformat(timespec="seconds"))
    if patched:
        new_last = max(new_last, datetime.strptime(end_date, "%Y%m%d").strftime("%Y-%m-%d"))
        dates = sorted(set(dates) | {new_last})
        written += patched

    write_sync_log(conn, symbol, adjust, "ok", written, new_last, f"{written} 行")
    logger.info("[%s] 完成：收到 %d 行，写入 %d 行，最新日期 %s", symbol, len(rows), written, new_last)
    return SyncResult(symbol, "ok", written, dates[0], dates[-1], "", df.attrs.get("source", ""))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="用 akshare 抓取 A 股日线并写入 SQLite（重试 + UPSERT）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例: python fetch_a_share_daily.py -s 600519,000001 --start 20200101 --adjust qfq",
    )
    parser.add_argument("-s", "--symbols", help="逗号分隔的股票代码，如 600519,000001")
    parser.add_argument("-f", "--symbols-file", type=Path, help="股票代码文件，每行一个，# 为注释")
    parser.add_argument("--start", default=DEFAULT_START_DATE, help="起始日期 YYYYMMDD（默认 19900101）")
    parser.add_argument("--end", default=date.today().strftime("%Y%m%d"), help="结束日期 YYYYMMDD（默认今天）")
    parser.add_argument("--adjust", default="", choices=["", "qfq", "hfq"], help="复权：空=不复权(默认) / qfq / hfq")
    parser.add_argument("--period", default="daily", choices=["daily", "weekly", "monthly"], help="周期（默认 daily）")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help=f"SQLite 路径（默认 {DEFAULT_DB_PATH}）")
    parser.add_argument("--retries", type=int, default=4, help="单只股票最大尝试次数（默认 4）")
    parser.add_argument("--base-delay", type=float, default=1.0, help="首次重试等待秒数（默认 1.0，指数退避）")
    parser.add_argument("--max-delay", type=float, default=30.0, help="单次重试最长等待秒数（默认 30）")
    parser.add_argument("--sleep", type=float, default=1.0, help="每只股票之间的间隔秒数（默认 1.0）")
    parser.add_argument("--full", action="store_true", help="忽略本地断点，整段重拉并覆盖")
    parser.add_argument(
        "--allow-intraday",
        action="store_true",
        help=f"允许把当天未收盘的半根日线也写进库（默认 {DEFAULT_CUTOFF} 前会跳过当天）",
    )
    parser.add_argument(
        "--cutoff",
        default=DEFAULT_CUTOFF,
        help=f"HH:MM，到这个时间之后才认为当天收盘数据完整（默认 {DEFAULT_CUTOFF}）",
    )
    parser.add_argument("--log-file", type=Path, help="同时写入日志文件")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出 DEBUG 级日志")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def setup_logging(verbose: bool, log_file: Path | None) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    root.addHandler(console)

    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        root.addHandler(file_handler)


def parse_sources(raw: str | Sequence[str]) -> tuple[str, ...]:
    """'em,sina,tx' -> ('em','sina','tx')；去重保序，非法名字直接报错。"""
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    result: list[str] = []
    for item in items:
        name = item.strip().lower()
        if not name or name in result:
            continue
        if name not in SOURCE_FETCHERS:
            raise ValueError(f"未知数据源 {name!r}，可选: {', '.join(SOURCE_FETCHERS)}")
        result.append(name)
    return tuple(result) or DEFAULT_SOURCES


def resolve_symbols(args: argparse.Namespace) -> list[str]:
    if args.symbols:
        return normalize_symbols(args.symbols.split(","))
    if args.symbols_file:
        return normalize_symbols(load_symbols_from_file(args.symbols_file))
    return normalize_symbols(DEFAULT_STOCK_LIST)


def print_summary(conn: sqlite3.Connection, cfg: SyncConfig, results: Sequence[SyncResult]) -> None:
    total = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT symbol), MIN(trade_date), MAX(trade_date) "
        "FROM stock_daily WHERE adjust = ?",
        (cfg.adjust,),
    ).fetchone()

    print("\n" + "=" * 66)
    print(f"数据库: {cfg.db_path}")
    print(f"复权口径: {cfg.adjust or '不复权'}   "
          f"库内合计 {total[0]} 行 / {total[1]} 只  区间 {total[2] or '-'} ~ {total[3] or '-'}")
    print("-" * 66)
    print(f"{'代码':<8}{'状态':<10}{'来源':<7}{'写入':>7}  区间")
    for item in results:
        span = f"{item.start} ~ {item.end}" if item.start else (item.error[:40] or "-")
        source = SOURCE_LABELS.get(item.source, item.source) or "-"
        print(f"{item.symbol:<8}{item.status:<10}{source:<7}{item.rows:>7}  {span}")
    print("=" * 66)

    failed = [r for r in results if r.status == "error"]
    if failed:
        print(f"失败 {len(failed)} 只: {', '.join(r.symbol for r in failed)}")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose, args.log_file)

    try:
        symbols = resolve_symbols(args)
    except (ValueError, OSError) as exc:
        logger.error("股票列表解析失败: %s", exc)
        return 2

    if not symbols:
        logger.error("股票列表为空")
        return 2

    cfg = SyncConfig(
        db_path=args.db.expanduser().resolve(),
        adjust=args.adjust,
        start_date=args.start,
        end_date=args.end,
        retries=args.retries,
        base_delay=args.base_delay,
        max_delay=args.max_delay,
        sleep_between=args.sleep,
        full_refresh=args.full,
        period=args.period,
        sources=parse_sources(args.sources),
        allow_intraday=args.allow_intraday,
        intraday_cutoff=args.cutoff,
    )

    logger.info("开始同步 %d 只股票 -> %s", len(symbols), cfg.db_path)
    results: list[SyncResult] = []

    conn = connect(cfg.db_path)
    try:
        for index, symbol in enumerate(symbols, start=1):
            logger.info("(%d/%d) %s", index, len(symbols), symbol)
            try:
                results.append(sync_symbol(conn, symbol, cfg))
            except Exception as exc:                # noqa: BLE001 - 单只异常不阻断批任务
                logger.exception("[%s] 未预期异常", symbol)
                results.append(SyncResult(symbol, "error", 0, "", "", str(exc)))
            if index < len(symbols) and cfg.sleep_between > 0:
                time.sleep(cfg.sleep_between)
        print_summary(conn, cfg, results)
    finally:
        conn.close()

    return 1 if any(r.status == "error" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
