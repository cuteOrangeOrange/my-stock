"""股票名称库：让「加自选」支持输入中文名。

akshare 的 `stock_info_a_code_name()` 一次返回全市场 5000+ 条代码/名称，
耗时数秒且要翻十几页，所以不放在请求路径上反复拉：
第一次用到时抓一次写进 `stock_name` 表，之后按 TTL 过期才刷新。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: 名称库多久算过期（A 股改名/上市不频繁，7 天足够）
TTL_DAYS = 7

#: 冷启动时多个请求同时到达，只让一个去抓，其余等它抓完
_load_lock = threading.Lock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM stock_name").fetchone()[0]


def _is_stale(conn: sqlite3.Connection, ttl_days: int = TTL_DAYS) -> bool:
    row = conn.execute("SELECT MAX(updated_at) FROM stock_name").fetchone()
    if not row or not row[0]:
        return True
    try:
        latest = datetime.fromisoformat(row[0])
    except ValueError:
        return True
    return datetime.now() - latest > timedelta(days=ttl_days)


def _refresh_a_share(conn: sqlite3.Connection) -> int:
    import akshare as ak

    frame = ak.stock_info_a_code_name()
    if frame is None or frame.empty:
        raise RuntimeError("akshare 返回空的 A 股名称列表")

    code_col = "code" if "code" in frame.columns else frame.columns[0]
    name_col = "name" if "name" in frame.columns else frame.columns[1]
    now = _now()

    rows: list[tuple[str, str, str]] = []
    for code, name in zip(frame[code_col].tolist(), frame[name_col].tolist()):
        digits = "".join(ch for ch in str(code) if ch.isdigit())
        label = str(name).strip()
        if len(digits) == 6 and label:
            rows.append((digits, label, now))

    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_name (symbol, name, source, updated_at) VALUES (?, ?, 'akshare', ?)",
            rows,
        )
    return len(rows)


def _refresh_hk(conn: sqlite3.Connection) -> int:
    """港股名称：新浪全市场快照（约 2800 只，翻 99 页，20~30 秒）。

    东财的港股快照同样吃 push2 限流，所以走新浪。
    """
    import akshare as ak

    frame = ak.stock_hk_spot_sina()
    if frame is None or frame.empty:
        raise RuntimeError("akshare 返回空的港股名称列表")

    code_col = "代码" if "代码" in frame.columns else frame.columns[1]
    name_col = "中文名称" if "中文名称" in frame.columns else frame.columns[2]
    now = _now()

    rows: list[tuple[str, str, str]] = []
    for code, name in zip(frame[code_col].tolist(), frame[name_col].tolist()):
        digits = "".join(ch for ch in str(code) if ch.isdigit())
        label = str(name).strip()
        if len(digits) == 5 and label:      # 港股 5 位，左补 0 已由源侧保证
            rows.append((digits.zfill(5), label, now))

    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_name (symbol, name, source, updated_at) VALUES (?, ?, 'akshare-hk', ?)",
            rows,
        )
    return len(rows)


def refresh(conn: sqlite3.Connection) -> int:
    """从 akshare 拉全量代码/名称并覆盖写入；返回库内总条数。

    A 股与港股分开抓、分开兜底：一边挂了不该让另一边白抓一次。
    """
    for label, func in (("A 股", _refresh_a_share), ("港股", _refresh_hk)):
        try:
            written = func(conn)
            logger.info("%s名称库已刷新：%d 条", label, written)
        except Exception as exc:  # noqa: BLE001 - 单个市场失败不影响另一个
            logger.warning("%s名称库刷新失败: %s", label, exc)
    return count(conn)


def ensure_loaded(conn: sqlite3.Connection, *, force: bool = False, ttl_days: int = TTL_DAYS) -> int:
    """库里空/过期就抓一次；抓取失败不抛错，退化成"只能按代码搜"。"""
    if not force and count(conn) > 0 and not _is_stale(conn, ttl_days):
        return count(conn)

    with _load_lock:
        # 拿到锁后再判一次：等锁期间可能已经被别的请求灌好了
        if not force and count(conn) > 0 and not _is_stale(conn, ttl_days):
            return count(conn)
        try:
            return refresh(conn)
        except Exception as exc:  # noqa: BLE001 - 名称库拿不到不该阻断加自选
            logger.warning("股票名称库刷新失败，暂时只能按代码搜索: %s", exc)
            return count(conn)


def search(conn: sqlite3.Connection, query: str, limit: int = 10) -> list[dict[str, Any]]:
    """按 6 位代码前缀 或 中文名包含 搜索，代码/前缀命中优先。"""
    text = query.strip()
    if not text:
        return []

    limit = max(1, min(limit, 50))
    if text.isdigit():
        rows = conn.execute(
            "SELECT symbol, name FROM stock_name WHERE symbol LIKE ? ORDER BY symbol LIMIT ?",
            (f"{text}%", limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT symbol, name FROM stock_name WHERE name LIKE ? LIMIT ?",
            (f"%{text}%", limit * 4),
        ).fetchall()
        # 名字以关键词开头的排前面（「茅台」-> 贵州茅台 排在 茅台酱香 之后也没关系，主要保证短名优先）
        rows.sort(key=lambda row: (not row[1].startswith(text), len(row[1]), row[0]))
        rows = rows[:limit]

    items = [(row[0], row[1]) for row in rows]

    # 港股通名单单独存一张表（不依赖港股名称库有没有抓成功），这里并进来一起搜：
    # 名单里的票一定是能买的，命中优先级排在名称库之后、去重即可。
    seen = {symbol for symbol, _ in items}
    if len(items) < limit:
        if text.isdigit():
            extra = conn.execute(
                "SELECT symbol, name FROM hk_connect WHERE symbol LIKE ? ORDER BY symbol LIMIT ?",
                (f"{text}%", limit),
            ).fetchall()
        else:
            extra = conn.execute(
                "SELECT symbol, name FROM hk_connect WHERE name LIKE ? ORDER BY symbol LIMIT ?",
                (f"%{text}%", limit),
            ).fetchall()
        for symbol, name in extra:
            if symbol in seen:
                continue
            items.append((symbol, name))
            seen.add(symbol)
            if len(items) >= limit:
                break

    return [
        {"symbol": symbol, "name": name, "market": "hk" if len(symbol) == 5 else "cn"}
        for symbol, name in items
    ]


#: 港股名后的投票权 / 人民币柜台等标记：小米集团-W、XX-SW、XX-R
_NAME_SUFFIX = re.compile(r"[-－]?(?:SW|W|S|B|R|U|WR)$")


def normalize_name(text: str) -> str:
    """名称归一：全角转半角（小米集团－Ｗ → 小米集团-W）+ 去空格 + 大写。

    券商截图里是半角 `-W`，库里存的是全角 `－Ｗ`，不归一化永远匹配不上。
    """
    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", cleaned).upper()


def find_by_name(conn: sqlite3.Connection, name: str, limit: int = 5) -> list[dict[str, Any]]:
    """按名称反查代码，给「截图里没读到代码、只读到名称」兜底。

    两轮匹配：先全名精确（归一化后），再去掉 -W/-SW 这类后缀匹配。
    名称库加港股通一共不到一万行，本地扫一遍是毫秒级，不值得为它建索引。
    """
    target = normalize_name(name)
    if not target:
        return []

    rows = conn.execute("SELECT symbol, name FROM stock_name").fetchall()
    rows += conn.execute("SELECT symbol, name FROM hk_connect").fetchall()

    base = _NAME_SUFFIX.sub("", target)
    exact: list[tuple[str, str]] = []
    loose: list[tuple[str, str]] = []
    seen: set[str] = set()
    for symbol, raw_name in rows:
        if symbol in seen:
            continue
        candidate = normalize_name(raw_name)
        if candidate == target:
            exact.append((symbol, raw_name))
            seen.add(symbol)
        elif base and _NAME_SUFFIX.sub("", candidate) == base:
            loose.append((symbol, raw_name))
            seen.add(symbol)

    picked = exact + loose
    return [
        {"symbol": symbol, "name": raw_name, "market": "hk" if len(symbol) == 5 else "cn"}
        for symbol, raw_name in picked[: max(1, limit)]
    ]


def lookup(conn: sqlite3.Connection, symbol: str) -> str | None:
    row = conn.execute("SELECT name FROM stock_name WHERE symbol = ?", (symbol,)).fetchone()
    return row[0] if row else None
