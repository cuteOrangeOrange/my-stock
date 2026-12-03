"""港股通（南向）标的名单。

用途有两个：
1. 「加自选」时能按名称搜港股通标的，不用记 5 位代码；
2. 自选表里给港股打上「港股通」标记，一眼看出这只票能不能走沪深港通买。

数据源按可用性排序，前一个失败就退下一个：

1. **深交所「港股通标的证券名单」**（首选，官方口径，约 700 条，每页 20 条要翻 36 页）。
   这是港交所页面上指向的两个官方名单之一，和上交所那份是同一份全集。
2. 东财 push2 的港股通成份股（一次请求 700 条）。东财对同一 IP 限流很凶，
   而且只认 HTTP/2，requests 会直接断连，所以只当备用。
3. akshare 的 ``stock_hk_ggt_components_em``（内部也是走东财，翻页更容易被限）。

三者都挂掉时保留库里的旧名单，并把错误抛给上层提示。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: 名单多久算过期（港股通调进调出按月度生效，1 天已经足够保守）
TTL_DAYS = 1

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

#: 深交所港股通标的证券名单（JSON 分页接口，官方）
_SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
_SZSE_PARAMS = {"SHOWTYPE": "JSON", "CATALOGID": "SGT_GGTBDQD", "TABKEY": "tab1"}
_SZSE_REFERER = "https://www.szse.cn/szhk/hkbussiness/underlylist/index.html"
_SZSE_MAX_PAGES = 60

#: 东财港股通成份股（b:DLMK0146 深港通 / b:DLMK0144 沪港通）
_EM_URL = "https://{host}.eastmoney.com/api/qt/clist/get"
_EM_HOSTS = ("33.push2", "1.push2", "82.push2", "push2", "48.push2")
_EM_PARAMS = {
    "pn": "1",
    "pz": "1000",
    "po": "1",
    "np": "1",
    "ut": "bd1d9ddb04089700cf9c27f6f7426281",
    "fltt": "2",
    "fid": "f12",
    "fs": "b:DLMK0146,b:DLMK0144",
    "fields": "f12,f14",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM hk_connect").fetchone()[0]


def last_updated(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(updated_at) FROM hk_connect").fetchone()
    return row[0] if row and row[0] else None


def is_stale(conn: sqlite3.Connection, ttl_days: int = TTL_DAYS) -> bool:
    latest = last_updated(conn)
    if not latest:
        return True
    try:
        return datetime.now() - datetime.fromisoformat(latest) > timedelta(days=ttl_days)
    except ValueError:
        return True


def _fetch_szse() -> list[tuple[str, str]]:
    """深交所分页拉全量；返回 [(5 位代码, 中文简称)]。"""
    import requests

    rows: dict[str, str] = {}
    session = requests.Session()
    session.headers.update({"User-Agent": _UA, "Referer": _SZSE_REFERER})

    pagecount = 1
    for pageno in range(1, _SZSE_MAX_PAGES + 1):
        resp = session.get(
            _SZSE_URL,
            params={**_SZSE_PARAMS, "PAGENO": str(pageno)},
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        block = (payload[0] if isinstance(payload, list) and payload else {}) or {}
        meta = block.get("metadata") or {}
        pagecount = int(meta.get("pagecount") or 1)
        for item in block.get("data") or []:
            code = str(item.get("zqdm") or "").strip()
            name = str(item.get("zqjc") or "").strip()
            if len(code) == 5 and code.isdigit() and name:
                rows[code] = name
        if pageno >= pagecount:
            break
        time.sleep(0.2)

    if not rows:
        raise RuntimeError("深交所港股通名单为空")
    logger.info("港股通名单取自深交所，共 %d 只 / %d 页", len(rows), pagecount)
    return sorted(rows.items())


def _fetch_em() -> list[tuple[str, str]]:
    """东财直连，逐个镜像域名试。"""
    import requests

    last_error: Exception | None = None
    for host in _EM_HOSTS:
        try:
            resp = requests.get(
                _EM_URL.format(host=host),
                params=_EM_PARAMS,
                headers={"Referer": "https://quote.eastmoney.com/", "User-Agent": _UA},
                timeout=20,
            )
            resp.raise_for_status()
            diff = ((resp.json() or {}).get("data") or {}).get("diff") or []
            rows = [
                (str(item.get("f12") or "").strip(), str(item.get("f14") or "").strip())
                for item in diff
            ]
            rows = [(c, n) for c, n in rows if len(c) == 5 and c.isdigit() and n]
            if rows:
                logger.info("港股通名单取自 %s，共 %d 只", host, len(rows))
                return rows
            last_error = RuntimeError(f"{host} 返回空列表")
        except Exception as exc:  # noqa: BLE001 - 换下一个域名继续试
            last_error = exc
            logger.warning("港股通名单抓取失败(%s): %s", host, exc)
    raise RuntimeError(f"东财港股通名单全部域名失败：{last_error}")


def _fetch_akshare() -> list[tuple[str, str]]:
    import akshare as ak

    frame = ak.stock_hk_ggt_components_em()
    if frame is None or frame.empty:
        raise RuntimeError("akshare 返回空的港股通名单")
    code_col = next((c for c in ("代码", "证券代码", "code") if c in frame.columns), frame.columns[0])
    name_col = next((c for c in ("名称", "证券名称", "name") if c in frame.columns), frame.columns[1])
    rows: list[tuple[str, str]] = []
    for code, name in zip(frame[code_col].tolist(), frame[name_col].tolist()):
        digits = "".join(ch for ch in str(code) if ch.isdigit())
        label = str(name).strip()
        if len(digits) == 5 and label:
            rows.append((digits.zfill(5), label))
    if not rows:
        raise RuntimeError(f"港股通名单解析为空，实际列: {list(frame.columns)}")
    return rows


def refresh(conn: sqlite3.Connection) -> int:
    """拉全量港股通标的并覆盖写库；三个源头都失败时抛错，由调用方决定怎么提示。"""
    errors: list[str] = []
    rows: list[tuple[str, str]] = []
    for name, loader in (("szse", _fetch_szse), ("em", _fetch_em), ("akshare", _fetch_akshare)):
        try:
            rows = loader()
            if rows:
                break
        except Exception as exc:  # noqa: BLE001 - 依次降级
            errors.append(f"{name}: {type(exc).__name__} {str(exc)[:80]}")
            logger.warning("港股通名单源 %s 失败：%s", name, exc)
    if not rows:
        raise RuntimeError("；".join(errors) or "港股通名单抓取失败")

    now = _now()
    payload = [(symbol, label, now) for symbol, label in rows]
    with conn:
        conn.execute("DELETE FROM hk_connect")
        conn.executemany(
            "INSERT OR REPLACE INTO hk_connect (symbol, name, updated_at) VALUES (?, ?, ?)",
            payload,
        )
    logger.info("港股通名单已刷新：%d 只", len(payload))
    return len(payload)


def list_items(
    conn: sqlite3.Connection,
    query: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """按代码/名称过滤，代码升序（港股通里同一板块的票代码常相邻）。"""
    limit = max(1, min(limit, 800))
    text = (query or "").strip()

    if text:
        rows = conn.execute(
            "SELECT symbol, name FROM hk_connect "
            "WHERE symbol LIKE ? OR name LIKE ? ORDER BY symbol LIMIT ?",
            (f"{text}%", f"%{text}%", limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT symbol, name FROM hk_connect ORDER BY symbol LIMIT ?", (limit,),
        ).fetchall()

    return [{"symbol": row[0], "name": row[1], "market": "hk"} for row in rows]


def symbols(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT symbol FROM hk_connect").fetchall()}
