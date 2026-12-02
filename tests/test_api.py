"""API 与任务链路的集成测试。

全部离线：行情用种子数据，大模型与飞书 webhook 均打桩。
    python -m pytest tests -q
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# 必须在 import app.main 之前指到临时库，否则模块级 create_app() 会在项目里建库
os.environ.setdefault("DB_PATH", str(Path(tempfile.gettempdir()) / "ashare_import_guard.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import feishu, review  # noqa: E402

DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]


def seed_bars(db_path: Path, symbol: str = "600519", adjust: str = "") -> None:
    init_db(db_path)
    conn = connect(db_path)
    rows = []
    for index, day in enumerate(DATES):
        close = 100.0 + index * 2  # 100, 102, 104, 106
        rows.append((
            symbol, day, adjust, close - 1, close + 1, close - 2, close,
            1000 + index * 100, (close * 1000), 1.5, 2.0, 2.0, 0.8,
            "2024-01-05T16:00:00",
        ))
    with conn:
        conn.executemany(
            """INSERT INTO stock_daily (symbol, trade_date, adjust, open, high, low, close,
               volume, amount, amplitude, pct_change, change, turnover, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (symbol, trade_date, adjust) DO UPDATE SET close = excluded.close""",
            rows,
        )
    conn.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(
        Settings(),
        db_path=tmp_path / "test.db",
        api_token=None,
        llm_api_key="test-key",
        llm_model="test-model",
        feishu_webhook_url="https://example.invalid/hook",
        scheduler_enabled=False,
        symbols=["600519"],
    )


@pytest.fixture
def client(settings: Settings):
    seed_bars(settings.db_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------------------- #
# 行情
# --------------------------------------------------------------------------- #

def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["coverage"]["rows"] == 4
    assert body["coverage"]["symbols"] == 1
    assert body["llm_configured"] is True
    assert body["feishu_configured"] is True


def test_bars_with_ma(client):
    response = client.get("/api/quotes/600519", params={"limit": 3, "ma": "2"})
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 3
    assert [bar["trade_date"] for bar in body["bars"]] == DATES[1:]
    # limit 取的是"最近 3 条"，再按升序返回
    assert body["start"] == "2024-01-03" and body["end"] == "2024-01-05"
    assert body["bars"][0]["ma2"] is None          # 窗口不足时不做填充
    assert body["bars"][-1]["ma2"] == pytest.approx(105.0)


def test_bars_range_and_latest(client):
    body = client.get("/api/quotes/600519", params={"start": "2024-01-03", "end": "2024-01-04"}).json()
    assert body["count"] == 2
    latest = client.get("/api/quotes/600519/latest").json()
    assert latest["trade_date"] == "2024-01-05"
    assert latest["close"] == 106.0


def test_bars_missing_symbol_returns_404(client):
    assert client.get("/api/quotes/000001").status_code == 404


def test_snapshot_and_coverage(client):
    snapshot = client.get("/api/quotes", params={"symbols": "600519"}).json()
    assert snapshot["count"] == 1
    assert snapshot["items"][0]["symbol"] == "600519"
    coverage = client.get("/api/quotes/coverage").json()
    assert coverage["rows"] == 4 and coverage["end"] == "2024-01-05"


def test_invalid_symbol_rejected(client):
    assert client.get("/api/quotes/abc").status_code == 422


# --------------------------------------------------------------------------- #
# 交易日志
# --------------------------------------------------------------------------- #

def _post_trade(client, **overrides):
    payload = {
        "symbol": "600519", "side": "buy", "trade_date": "2024-01-02",
        "price": 100.0, "quantity": 100, "fee": 5.0,
        "reason": "突破买入", "plan": "跌破 95 止损", "emotion": "冷静",
        "tags": ["试探仓"],
    }
    payload.update(overrides)
    return client.post("/api/trades", json=payload)


def test_trade_crud(client):
    created = _post_trade(client)
    assert created.status_code == 201, created.text
    trade = created.json()
    assert trade["amount"] == 10000.0
    assert trade["tags"] == ["试探仓"]

    listing = client.get("/api/trades").json()
    assert listing["total"] == 1

    patched = client.patch(f"/api/trades/{trade['id']}", json={"note": "回看：追高了"}).json()
    assert patched["note"] == "回看：追高了"
    assert patched["price"] == 100.0            # 未传字段保持不变

    assert client.delete(f"/api/trades/{trade['id']}").status_code == 204
    assert client.get(f"/api/trades/{trade['id']}").status_code == 404
    assert client.get("/api/trades").json()["total"] == 0   # 软删除后不计入


@pytest.mark.parametrize("overrides", [
    {"symbol": "60051"},          # 5 位
    {"price": 0},                 # 价格非法
    {"quantity": -1},
    {"side": "hold"},
    {"trade_date": "2024/01/02"},
    {"unknown_field": 1},         # extra=forbid
])
def test_trade_validation(client, overrides):
    assert _post_trade(client, **overrides).status_code == 422


def test_fifo_stats(client):
    # 买 100@10(费5) + 买 100@12(费5)，卖 150@13(费7.5)
    _post_trade(client, trade_date="2024-01-02", price=10.0, quantity=100, fee=5.0)
    _post_trade(client, trade_date="2024-01-03", price=12.0, quantity=100, fee=5.0)
    _post_trade(client, side="sell", trade_date="2024-01-04", price=13.0, quantity=150, fee=7.5)

    stats = client.get("/api/trades/stats").json()
    # 成本 = 100*10.05 + 50*12.05 = 1607.5；收入 = 150*13 - 7.5 = 1942.5
    assert stats["overview"]["realized_pnl"] == pytest.approx(335.0, abs=0.01)
    assert stats["overview"]["win_rate"] == 1.0
    assert stats["overview"]["closed_count"] == 1
    assert stats["positions"][0]["quantity"] == 50
    assert stats["positions"][0]["avg_cost"] == pytest.approx(12.05, abs=0.01)
    assert stats["closed_trades"][0]["pnl_pct"] == pytest.approx(21.31, abs=0.01)


def test_api_token_guards_writes(tmp_path):
    guarded = replace(Settings(), db_path=tmp_path / "guarded.db", api_token="s3cret")
    init_db(guarded.db_path)
    with TestClient(create_app(guarded)) as client:
        assert _post_trade(client).status_code == 401
        assert client.post("/api/trades", json={
            "symbol": "600519", "side": "buy", "trade_date": "2024-01-02",
            "price": 100.0, "quantity": 100,
        }).status_code == 401
        ok = client.post("/api/trades", headers={"X-API-Token": "s3cret"}, json={
            "symbol": "600519", "side": "buy", "trade_date": "2024-01-02",
            "price": 100.0, "quantity": 100,
        })
        assert ok.status_code == 201


# --------------------------------------------------------------------------- #
# 自选股
# --------------------------------------------------------------------------- #

def test_watchlist_flow(client):
    assert client.post("/api/watchlist", json={"symbol": "sh600519", "name": "贵州茅台"}).status_code == 201
    body = client.get("/api/watchlist").json()
    assert body["count"] == 1 and body["items"][0]["symbol"] == "600519"
    assert client.delete("/api/watchlist/600519").status_code == 204
    assert client.get("/api/watchlist").json()["count"] == 0


def test_sync_endpoint_uses_watchlist(client, monkeypatch):
    from app.services import market_sync

    captured: dict = {}

    def fake_sync(settings, symbols, **kwargs):
        captured["symbols"] = list(symbols)
        captured["kwargs"] = kwargs
        return {"results": [], "ok": 0, "error": 0, "rows": 0}

    monkeypatch.setattr(market_sync, "sync_symbols", fake_sync)
    client.post("/api/watchlist", json={"symbol": "000001"})

    response = client.post("/api/quotes/sync", json={"adjust": "qfq", "full": True})
    assert response.status_code == 200
    assert captured["symbols"] == ["000001"]          # 未显式传 symbols 时用自选股
    assert captured["kwargs"]["adjust"] == "qfq"
    assert captured["kwargs"]["full"] is True


# --------------------------------------------------------------------------- #
# 复盘任务链路
# --------------------------------------------------------------------------- #

VALID_LLM_JSON = json.dumps({
    "trade_date": "2024-01-05",
    "market_tone": "强势",
    "market_summary": "自选股放量上行，情绪偏暖。",
    "watchlist": [{"symbol": "600519", "name": "贵州茅台", "pct_change": 2.0, "comment": "量能配合"}],
    "trades": {"total": 3, "buy_count": 2, "sell_count": 1, "realized_pnl": 335.0,
               "win_rate": 1.0, "good": ["按计划止盈"], "mistakes": ["第二笔加仓过快"]},
    "risks": ["量能未持续放大"],
    "plan": {"focus": ["600519 的 5 日线"], "actions": ["不追高"], "risk_control": ["单票不超 3 成"]},
    "one_line": "强势但不宜追高。",
}, ensure_ascii=False)


def test_close_job_end_to_end(client, monkeypatch):
    captured: dict = {}

    def fake_post(payload, settings):
        captured.update(payload)
        return {"code": 0, "msg": "success"}

    monkeypatch.setattr(review, "call_llm", lambda messages, settings: VALID_LLM_JSON)
    monkeypatch.setattr(feishu, "_post", fake_post)

    response = client.post("/api/jobs/close-review", json={
        "trade_date": "2024-01-05", "force": True, "sync_first": False, "send_feishu": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["review"]["structured"]["market_tone"] == "强势"
    assert body["steps"][-1]["step"] == "feishu"

    # 飞书卡片：交互卡片 + 标题带日期 + 正文包含模型结论
    assert captured["msg_type"] == "interactive"
    assert "2024-01-05" in captured["card"]["header"]["title"]["content"]
    text = json.dumps(captured["card"]["elements"], ensure_ascii=False)
    assert "强势但不宜追高" in text

    saved = client.get("/api/reviews/2024-01-05").json()
    assert saved["model"] == "test-model"
    assert "强势" in saved["markdown"]
    assert client.get("/api/reviews").json()["count"] == 1


def test_close_job_degrades_when_llm_fails(client, monkeypatch):
    sent: dict = {}
    monkeypatch.setattr(review, "call_llm",
                        lambda *a, **kw: (_ for _ in ()).throw(review.ReviewError("模拟 429")))
    monkeypatch.setattr(feishu, "_post", lambda payload, settings: sent.update(payload) or {"code": 0})

    body = client.post("/api/jobs/close-review", json={
        "trade_date": "2024-01-05", "force": True, "sync_first": False,
    }).json()

    assert body["status"] == "degraded"
    assert body["review"]["model"] == "fallback(rule-based)"
    assert "降级" in json.dumps(sent["card"], ensure_ascii=False)
    assert client.get("/api/reviews/2024-01-05").status_code == 200


def test_close_job_skips_non_trading_day(client, monkeypatch):
    from app.services import market_sync
    monkeypatch.setattr(market_sync, "is_trading_day", lambda conn, day: False)

    body = client.post("/api/jobs/close-review", json={
        "trade_date": "2024-01-06", "sync_first": False,
    }).json()
    assert body["status"] == "skipped"
    assert body["reason"] == "非交易日"


def test_close_job_skips_when_no_bar(client):
    body = client.post("/api/jobs/close-review", json={
        "trade_date": "2024-02-01", "force": False, "sync_first": False,
    }).json()
    assert body["status"] == "skipped"
    assert "无行情数据" in body["reason"]


# --------------------------------------------------------------------------- #
# 单元级：JSON 解析兜底 / 飞书签名
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("raw", [
    VALID_LLM_JSON,
    f"```json\n{VALID_LLM_JSON}\n```",
    f"下面是复盘结果：\n{VALID_LLM_JSON}\n以上。",
    VALID_LLM_JSON.replace('"强势但不宜追高。"', '"强势但不宜追高。",'),  # 尾随逗号
])
def test_extract_json_variants(raw):
    assert review._extract_json(raw)["trade_date"] == "2024-01-05"


def test_extract_json_garbage_raises():
    with pytest.raises(review.ReviewError):
        review._extract_json("模型今天不想输出 JSON")


def test_feishu_sign_is_stable_and_correct():
    import base64
    import hashlib
    import hmac

    ts, sign = feishu.gen_sign("secret-key", timestamp=1700000000)
    expected = base64.b64encode(
        hmac.new(b"1700000000\nsecret-key", digestmod=hashlib.sha256).digest()
    ).decode()
    assert ts == "1700000000"
    assert sign == expected


def test_fifo_matching_ignores_oversell():
    from app.services.analytics import fifo_match

    trades = [
        {"id": 1, "symbol": "600519", "name": None, "side": "buy", "trade_date": "2024-01-02",
         "trade_time": None, "price": 10.0, "quantity": 100, "fee": 0.0},
        {"id": 2, "symbol": "600519", "name": None, "side": "sell", "trade_date": "2024-01-03",
         "trade_time": None, "price": 12.0, "quantity": 300, "fee": 0.0},
    ]
    matched = fifo_match(trades)
    assert len(matched) == 1
    assert matched[0]["matched_quantity"] == 100     # 只结算有持仓的部分
    assert matched[0]["pnl"] == 200.0


def test_schema_created_idempotently(tmp_path):
    db = tmp_path / "idem.db"
    init_db(db)
    init_db(db)                                     # 重复初始化不应报错
    conn = sqlite3.connect(db)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"stock_daily", "trade_log", "watchlist", "daily_review", "trade_calendar"} <= tables


def test_connection_survives_thread_switch(tmp_path):
    """回归测试：FastAPI 的同步依赖与端点可能落在不同线程。

    sqlite3 默认 check_same_thread=True，会在真实并发下抛
    "SQLite objects created in a thread can only be used in that same thread"。
    """
    import threading

    db = tmp_path / "threads.db"
    init_db(db)
    conn = connect(db)                              # 在主线程创建

    errors: list[Exception] = []

    def worker():
        try:
            conn.execute("SELECT COUNT(*) FROM trade_log").fetchone()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    conn.close()
    assert not errors, errors


# --------------------------------------------------------------------------- #
# 股票名称检索（「加自选」支持输入中文）
# --------------------------------------------------------------------------- #

def seed_names(db_path: Path, pairs: dict[str, str] | None = None) -> None:
    """直接灌名称库，避免测试里去拉 akshare 全市场列表。"""
    init_db(db_path)
    data = pairs or {
        "600519": "贵州茅台",
        "000001": "平安银行",
        "600036": "招商银行",
        "002379": "宏桥控股",
        "002594": "比亚迪",
    }
    now = datetime.now().isoformat(timespec="seconds")
    conn = connect(db_path)
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_name (symbol, name, source, updated_at) VALUES (?, ?, 'test', ?)",
            [(symbol, name, now) for symbol, name in data.items()],
        )
    conn.close()


def test_search_by_code_prefix(client, settings):
    seed_names(settings.db_path)
    body = client.get("/api/stocks/search", params={"q": "6005"}).json()
    assert [item["symbol"] for item in body["items"]] == ["600519"]
    assert body["catalog_size"] == 5


def test_search_by_chinese_name(client, settings):
    seed_names(settings.db_path)
    body = client.get("/api/stocks/search", params={"q": "银行"}).json()
    assert {item["name"] for item in body["items"]} == {"平安银行", "招商银行"}
    # limit 生效
    assert client.get("/api/stocks/search", params={"q": "银行", "limit": 1}).json()["count"] == 1


def test_search_prefers_name_starting_with_query(client, settings):
    seed_names(settings.db_path, {"600001": "XX银行股份", "600002": "银行龙头", "600003": "银行"})
    names = [item["name"] for item in client.get("/api/stocks/search", params={"q": "银行"}).json()["items"]]
    assert names[0] == "银行"                  # 名字最短的排最前
    assert names.index("银行龙头") < names.index("XX银行股份")   # 以关键词开头的优先


def test_search_empty_query_rejected(client, settings):
    seed_names(settings.db_path)
    assert client.get("/api/stocks/search", params={"q": ""}).status_code == 422


def test_search_degrades_when_catalog_unavailable(client, monkeypatch):
    """名称库拿不到时不能把「加自选」一起拖死：返回空结果而不是 500。"""
    from app.services import stock_names

    def boom(conn, **kwargs):
        raise RuntimeError("akshare 拉名称库失败")

    monkeypatch.setattr(stock_names, "refresh", boom)
    response = client.get("/api/stocks/search", params={"q": "茅台"})
    assert response.status_code == 200
    assert response.json()["count"] == 0
    assert response.json()["catalog_size"] == 0


def test_watchlist_keeps_name_from_search(client, settings):
    """联想选中后前端把 symbol + name 一起提交，自选表要存住中文名。"""
    seed_names(settings.db_path)
    item = client.get("/api/stocks/search", params={"q": "比亚迪"}).json()["items"][0]
    assert client.post("/api/watchlist", json=item).status_code == 201
    stored = client.get("/api/watchlist").json()["items"][0]
    assert (stored["symbol"], stored["name"]) == ("002594", "比亚迪")
