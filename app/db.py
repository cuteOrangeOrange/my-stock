"""SQLite 访问层：连接工厂、表结构、依赖注入。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

SCHEMA = """
-- 交易日志
CREATE TABLE IF NOT EXISTS trade_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol      TEXT    NOT NULL,
    name        TEXT,
    side        TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    trade_date  TEXT    NOT NULL,                 -- YYYY-MM-DD
    trade_time  TEXT,                             -- HH:MM(:SS)，可空
    price       REAL    NOT NULL CHECK (price > 0),
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    fee         REAL    NOT NULL DEFAULT 0 CHECK (fee >= 0),
    reason      TEXT,
    plan        TEXT,
    stop_loss   REAL    CHECK (stop_loss IS NULL OR stop_loss > 0),   -- 计划止损价
    target_price REAL   CHECK (target_price IS NULL OR target_price > 0), -- 计划目标价
    emotion     TEXT,
    tags        TEXT    NOT NULL DEFAULT '[]',    -- JSON 数组
    note        TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT                              -- 软删除
);
CREATE INDEX IF NOT EXISTS idx_trade_symbol_date ON trade_log (symbol, trade_date);
CREATE INDEX IF NOT EXISTS idx_trade_date ON trade_log (trade_date);

-- 自选股
CREATE TABLE IF NOT EXISTS watchlist (
    symbol     TEXT PRIMARY KEY,
    name       TEXT,
    note       TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- 每日复盘存档
CREATE TABLE IF NOT EXISTS daily_review (
    trade_date TEXT PRIMARY KEY,
    headline   TEXT,
    structured TEXT NOT NULL,                     -- 大模型输出的 JSON
    markdown   TEXT NOT NULL,
    model      TEXT,
    created_at TEXT NOT NULL
);

-- 股票名称库（首次按中文名搜索时从 akshare 拉全量，7 天后过期刷新）
CREATE TABLE IF NOT EXISTS stock_name (
    symbol     TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'akshare',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_name_name ON stock_name (name);

-- 港股通（南向）标的名单：用于按名称搜港股、给自选打「港股通」标记
CREATE TABLE IF NOT EXISTS hk_connect (
    symbol     TEXT PRIMARY KEY,              -- 5 位港股代码
    name       TEXT,
    updated_at TEXT NOT NULL
);

-- 交易日历（缓存 akshare 的交易日，避免每次判交易日都请求网络）
CREATE TABLE IF NOT EXISTS trade_calendar (
    trade_date TEXT PRIMARY KEY,
    is_open    INTEGER NOT NULL
);

-- AI 诊断缓存：同一 (标的, 交易日, 模型) 只算一次，避免重复烧 token
CREATE TABLE IF NOT EXISTS stock_diagnosis (
    symbol     TEXT    NOT NULL,
    trade_date TEXT    NOT NULL,                   -- 诊断所依据的最后一根 K 线日期
    model      TEXT    NOT NULL,
    structured TEXT    NOT NULL,                   -- 模型输出的 JSON
    bars       INTEGER NOT NULL DEFAULT 0,         -- 参与诊断的日线根数
    context_hash TEXT,                            -- 喂给模型的持仓/成交上下文指纹
    degraded   INTEGER NOT NULL DEFAULT 0,         -- 1 = 规则降级结论
    created_at TEXT    NOT NULL,
    PRIMARY KEY (symbol, trade_date, model)
);
CREATE INDEX IF NOT EXISTS idx_diagnosis_symbol ON stock_diagnosis (symbol, trade_date);
"""


def connect(db_path: Path, readonly: bool = False) -> sqlite3.Connection:
    """每次调用返回新连接。

    check_same_thread=False 是必须的：FastAPI 会把同步依赖和同步端点分别丢进
    线程池，二者未必是同一个线程；每请求独立连接 + 串行使用，关掉该检查是安全的。
    否则会偶发 "SQLite objects created in a thread can only be used in that same thread"。
    """
    path = Path(db_path)
    if readonly:
        uri = f"file:{path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15.0, check_same_thread=False)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=15.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 10000")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


#: 后加的列：老库（trade_log 已存在）靠 ALTER TABLE 补上，不用重建表
TRADE_LOG_MIGRATIONS = (
    ("stop_loss", "ALTER TABLE trade_log ADD COLUMN stop_loss REAL"),
    ("target_price", "ALTER TABLE trade_log ADD COLUMN target_price REAL"),
)


DIAGNOSIS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("context_hash", "ALTER TABLE stock_diagnosis ADD COLUMN context_hash TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    """给已存在的表补新列（幂等）。

    SQLite 的 `ADD COLUMN` 很快、不重写数据，直接按 PRAGMA 的列名判断就行；
    老库里的历史成交这两列保持 NULL —— 「当时没定止损」和「止损为 0」是两件事。
    `stock_diagnosis.context_hash` 是后加的：老缓存这一列为 NULL，读到时按「指纹
    不一致」处理，等于自动重算一次——那时的结论本来也没结合持仓。
    """
    for table, migrations in (
        ("trade_log", TRADE_LOG_MIGRATIONS),
        ("stock_diagnosis", DIAGNOSIS_MIGRATIONS),
    ):
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in migrations:
            if column not in columns:
                conn.execute(ddl)


def init_db(db_path: Path) -> None:
    """建表（幂等）。行情表由采集器负责创建，这里只保证本服务的表存在。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # 行情表：与 fetch_a_share_daily.py 共用同一个文件时通常已存在，
    # 首次单独启动服务时也保证表结构可用（DDL 与采集器保持一致）
    from fetch_a_share_daily import DDL as QUOTE_DDL  # 延迟导入，避免循环依赖

    conn = connect(path)
    try:
        with conn:
            conn.executescript(QUOTE_DDL)
            conn.executescript(SCHEMA)
            _migrate(conn)
    finally:
        conn.close()


def db_dependency(db_path: Path, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path, readonly=readonly)
    try:
        yield conn
    finally:
        conn.close()
