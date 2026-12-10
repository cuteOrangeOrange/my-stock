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
from app.services import diagnose, feishu, review  # noqa: E402

DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]


def _provider(model: str = "test-model", name: str = "test") -> review.LLMProvider:
    """测试用端点：模型名与 settings.llm_model 对齐，才能命中缓存键。"""
    return review.LLMProvider(
        name=name,
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model=model,
    )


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
    {"symbol": "6005"},           # 4 位（5 位现在是合法的港股代码）
    {"symbol": "6005199"},        # 7 位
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


def test_trade_keeps_stop_loss_and_target(client):
    """止损价 / 目标价随买入一起落库，老数据这两列是 NULL。"""
    created = _post_trade(client, stop_loss=95.0, target_price=120.0).json()
    assert created["stop_loss"] == 95.0
    assert created["target_price"] == 120.0

    detail = client.get(f"/api/trades/{created['id']}").json()
    assert detail["stop_loss"] == 95.0
    assert detail["target_price"] == 120.0

    # 不传这两个字段的老客户端不受影响：默认 NULL，不是 0
    plain = _post_trade(client, trade_date="2024-01-03").json()
    assert plain["stop_loss"] is None
    assert plain["target_price"] is None

    # PATCH 能单独改其中一个，另一个保持不变
    patched = client.patch(
        f"/api/trades/{created['id']}", json={"target_price": 130.0}
    ).json()
    assert patched["target_price"] == 130.0
    assert patched["stop_loss"] == 95.0


@pytest.mark.parametrize("overrides", [
    {"stop_loss": 0},
    {"stop_loss": -3},
    {"target_price": 0},
])
def test_stop_loss_validation(client, overrides):
    assert _post_trade(client, **overrides).status_code == 422


def test_old_trade_log_gets_new_columns(tmp_path):
    """老库（trade_log 里没有这两列）启动时自动 ALTER TABLE 补列，历史行保留。"""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE trade_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, name TEXT, side TEXT NOT NULL,
            trade_date TEXT NOT NULL, trade_time TEXT,
            price REAL NOT NULL, quantity INTEGER NOT NULL, fee REAL NOT NULL DEFAULT 0,
            reason TEXT, plan TEXT, emotion TEXT, tags TEXT NOT NULL DEFAULT '[]',
            note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deleted_at TEXT
        );
        INSERT INTO trade_log
            (symbol, side, trade_date, price, quantity, fee, tags, created_at, updated_at)
        VALUES ('600519', 'buy', '2024-01-02', 100.0, 100, 5.0, '[]', 'x', 'x');
        """
    )
    conn.commit()
    conn.close()

    init_db(db_path)
    init_db(db_path)  # 幂等：第二次不应报错

    check = connect(db_path)
    try:
        columns = {row["name"] for row in check.execute("PRAGMA table_info(trade_log)")}
        assert {"stop_loss", "target_price"} <= columns
        row = check.execute("SELECT stop_loss, target_price FROM trade_log").fetchone()
        assert row["stop_loss"] is None and row["target_price"] is None
    finally:
        check.close()


def test_attribution_groups_by_tag_and_emotion(client):
    """同一份 FIFO 切片按「标签」「情绪」两个维度各切一刀，口径要能对上账。"""
    # 买① 100股@10（突破买入 / 冷静）→ 买② 100股@12（回踩支撑 / 急躁）
    _post_trade(
        client, trade_date="2024-01-02", price=10.0, quantity=100, fee=0.0,
        tags=["突破买入"], emotion="冷静",
    )
    _post_trade(
        client, trade_date="2024-01-03", price=12.0, quantity=100, fee=0.0,
        tags=["回踩支撑"], emotion="急躁",
    )
    # 卖 150股@13 → 打穿两批：100股 +300、50股 +50（手续费 0，便于核对）
    _post_trade(
        client, side="sell", trade_date="2024-01-04", price=13.0, quantity=150, fee=0.0
    )

    data = client.get("/api/trades/attribution").json()
    assert data["summary"]["closed_count"] == 1          # 一笔卖出只算一次
    assert data["summary"]["realized_pnl"] == pytest.approx(350.0)
    assert data["summary"]["open_count"] == 1            # 还剩 50 股没卖
    assert data["summary"]["tag_coverage"] == 1.0
    assert data["summary"]["emotion_coverage"] == 1.0

    tags = {row["label"]: row for row in data["tags"]}
    assert tags["突破买入"]["realized_pnl"] == pytest.approx(300.0)
    assert tags["突破买入"]["closed_count"] == 1
    assert tags["突破买入"]["win_rate"] == 1.0
    assert tags["回踩支撑"]["realized_pnl"] == pytest.approx(50.0)
    # 两批各自的盈亏相加 = 这笔卖出的总盈亏
    assert sum(row["realized_pnl"] for row in data["tags"]) == pytest.approx(350.0)

    emotions = {row["label"]: row for row in data["emotions"]}
    assert emotions["冷静"]["realized_pnl"] == pytest.approx(300.0)
    assert emotions["急躁"]["realized_pnl"] == pytest.approx(50.0)

    # 归因同时给出 1~3 条行动建议：这里还剩 50 股没设止损，纪律那条排在第一位
    assert 1 <= len(data["actions"]) <= 3
    assert data["actions"][0]["title"] == "1 笔持仓还没设止损"
    assert all(item["tone"] in {"warn", "up", "down", "info"} for item in data["actions"])


def test_attribution_sorts_by_pnl_and_fills_empty_groups(client):
    """亏钱的组沉到下面；没打标签 / 没记情绪单独成组，不能和「赚 0」混在一起。"""
    # 赚钱的一笔：600519 买 100@10 → 卖 100@12（+200）
    _post_trade(
        client, trade_date="2024-01-02", price=10.0, quantity=100, fee=0.0,
        tags=["突破买入"], emotion="冷静",
    )
    _post_trade(client, side="sell", trade_date="2024-01-03", price=12.0, quantity=100, fee=0.0)
    # 亏钱的一笔：000001 买 100@10 → 卖 100@8（−200），既没标签也没情绪
    # tags=[] / emotion=None 显式清掉，否则会带上 _post_trade 的默认值
    _post_trade(
        client, symbol="000001", trade_date="2024-01-02", price=10.0, quantity=100, fee=0.0,
        tags=[], emotion=None,
    )
    _post_trade(
        client, symbol="000001", side="sell", trade_date="2024-01-04", price=8.0, quantity=100, fee=0.0
    )

    data = client.get("/api/trades/attribution").json()
    assert [row["label"] for row in data["tags"]][0] == "突破买入"
    assert data["tags"][-1]["label"] == "投机"   # 没打标签的买入按「投机」默认归组
    assert data["tags"][-1]["realized_pnl"] == pytest.approx(-200.0)
    assert [row["label"] for row in data["emotions"]][0] == "冷静"
    assert data["emotions"][-1]["label"] == "未记情绪"
    assert data["summary"]["tag_coverage"] == 0.5        # 4 笔买入里 2 笔带标签
    assert data["summary"]["realized_pnl"] == pytest.approx(0.0)


def test_attribution_empty_db(client):
    data = client.get("/api/trades/attribution").json()
    assert data["tags"] == [] and data["emotions"] == []
    assert data["summary"]["closed_count"] == 0
    assert data["summary"]["tag_coverage"] is None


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


def test_new_watchlist_item_goes_first(client):
    """用户明确要求：最新添加的排在最前面。"""
    for symbol in ("600519", "000001", "300750"):
        assert client.post("/api/watchlist", json={"symbol": symbol}).status_code == 201
    order = [item["symbol"] for item in client.get("/api/watchlist").json()["items"]]
    assert order == ["300750", "000001", "600519"]


def test_readd_existing_keeps_its_position(client):
    """重复 POST 已存在的标的只更新名称，不该把它顶到最前或沉到最后。"""
    client.post("/api/watchlist", json={"symbol": "600519"})
    client.post("/api/watchlist", json={"symbol": "000001"})
    assert client.post("/api/watchlist", json={"symbol": "600519", "name": "贵州茅台"}).status_code == 201
    items = client.get("/api/watchlist").json()["items"]
    assert [item["symbol"] for item in items] == ["000001", "600519"]
    assert items[1]["name"] == "贵州茅台"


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

    monkeypatch.setattr(review, "call_llm_with_provider",
                        lambda messages, settings: (VALID_LLM_JSON, _provider()))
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
    monkeypatch.setattr(review, "call_llm_with_provider",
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


# --------------------------------------------------------------------------- #
# AI 行情诊断
# --------------------------------------------------------------------------- #

DIAGNOSIS_JSON = json.dumps({
    "trend": {"label": "上升趋势", "strength": "中",
              "reasons": ["收盘 106.00 站上 MA5 与 MA20", "近 20 日 +6.00%"]},
    "levels": {
        "support": [{"price": 100.0, "label": "20 日低点", "reason": "区间下沿"}],
        "resistance": [{"price": 110.0, "label": "20 日高点", "reason": "区间上沿"}],
    },
    "volume_price": {"verdict": "量价齐升", "comment": "放量上行，参与度提升。"},
    "risk": ["涨幅已大，注意回踩"],
    "watch": ["能否站稳 MA20"],
    "one_line": "均线多头排列，量价配合良好",
}, ensure_ascii=False)


def seed_long_bars(db_path: Path, symbol: str = "600519", days: int = 40) -> None:
    """诊断至少要 20 根，单独造一段更长的日线。"""
    init_db(db_path)
    conn = connect(db_path)
    rows = []
    for index in range(days):
        close = 100.0 + index * 0.3 + (2.0 if index % 2 else -2.0)
        day = f"2024-03-{index + 1:02d}" if index < 31 else f"2024-04-{index - 30:02d}"
        rows.append((
            symbol, day, "", close - 0.5, close + 1.0, close - 1.0, close,
            1000 + index * 30, close * (1000 + index * 30), 1.5, 1.0, 0.5, 0.8,
            "2024-04-30T16:00:00",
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
def long_client(settings: Settings):
    seed_long_bars(settings.db_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_analyze_needs_enough_bars(client):
    # 默认种子只有 4 根日线，连 MA20 都没有
    response = client.get("/api/analyze/600519")
    assert response.status_code == 422
    assert "至少需要 20 根" in response.json()["detail"]


def test_analyze_calls_model_then_hits_cache(long_client, monkeypatch):
    calls: list[str] = []

    def fake_llm(messages, settings):
        calls.append(messages[-1]["content"])
        return DIAGNOSIS_JSON

    monkeypatch.setattr(diagnose, "call_llm_with_provider",
                        lambda messages, settings: (fake_llm(messages, settings), _provider()))

    first = long_client.get("/api/analyze/600519").json()
    assert first["cached"] is False
    assert first["degraded"] is False
    assert first["model"] == "test-model"
    assert first["result"]["trend"]["label"] == "上升趋势"
    assert first["result"]["levels"]["support"][0]["price"] == 100.0
    # prompt 里带了真实算出来的指标，不是让模型自己算
    assert "MA20" in calls[0] and "量比" in calls[0]
    assert first["metrics"]["bars"] == 40

    second = long_client.get("/api/analyze/600519").json()
    assert second["cached"] is True
    assert len(calls) == 1, "同一交易日同一模型不应重复调用"

    refreshed = long_client.get("/api/analyze/600519", params={"refresh": "true"}).json()
    assert refreshed["cached"] is False
    assert len(calls) == 2


DIAGNOSIS_JSON_WITH_POSITION = json.dumps({
    "trend": {"label": "上升趋势", "strength": "中", "reasons": ["收盘站上 MA20"]},
    "levels": {"support": [{"price": 100.0, "label": "20 日低点", "reason": "区间下沿"}],
               "resistance": [{"price": 110.0, "label": "20 日高点", "reason": "区间上沿"}]},
    "volume_price": {"verdict": "量价齐升", "comment": "放量上行"},
    "position_view": {
        "verdict": "逻辑仍成立",
        "cost_comment": "现价高于成本 6%，位于 20 日区间 82% 分位",
        "stop_note": "止损 95.00 在 MA20 之下，留了缓冲",
        "advice": ["若收盘跌破 95.00（我的止损）则原逻辑失效"],
    },
    "risk": ["涨幅已大"],
    "watch": ["能否站稳 MA20"],
    "one_line": "多头排列，持仓可继续持有观察",
}, ensure_ascii=False)


def test_analyze_passes_my_position_into_prompt(long_client, monkeypatch):
    """诊断必须把这只票的持仓、止损、当时写的逻辑一并喂给模型。"""
    calls: list[str] = []

    def fake_llm(messages, settings):
        calls.append(messages[-1]["content"])
        return DIAGNOSIS_JSON_WITH_POSITION

    monkeypatch.setattr(diagnose, "call_llm_with_provider",
                        lambda messages, settings: (fake_llm(messages, settings), _provider()))

    _post_trade(
        long_client, trade_date="2024-03-02", price=100.0, quantity=100, fee=0.0,
        stop_loss=95.0, target_price=115.0,
        reason="缺口回补后追入", plan="跌破 95 走", tags=["突破买入"], emotion="犹豫",
    )

    body = long_client.get("/api/analyze/600519", params={"refresh": "true"}).json()

    prompt = calls[0]
    assert "【我的持仓与买卖记录】" in prompt
    assert "100 股" in prompt and "成本 100.000" in prompt
    assert "止损价：[预设止损] 95.00" in prompt and "目标价：115.00" in prompt
    assert "缺口回补后追入" in prompt and "跌破 95 走" in prompt

    position = body["position"]
    assert position["has_position"] is True
    assert position["quantity"] == 100
    assert position["avg_cost"] == pytest.approx(100.0)
    assert position["stop_loss"] == pytest.approx(95.0)
    assert position["target_price"] == pytest.approx(115.0)
    assert position["reason"] == "缺口回补后追入"

    # 模型返回的 position_view 要原样透给前端
    assert body["result"]["position_view"]["verdict"] == "逻辑仍成立"
    assert body["result"]["position_view"]["advice"]


def test_analyze_marks_unset_stop_and_protects_profit(long_client, monkeypatch):
    """没填止损要显式标 [未设止损]+系统参考位；浮盈过 3% 要给保本/MA10 提示。"""
    calls: list[str] = []

    def fake_llm(messages, settings):
        calls.append(messages[-1]["content"])
        return DIAGNOSIS_JSON

    monkeypatch.setattr(diagnose, "call_llm_with_provider",
                        lambda messages, settings: (fake_llm(messages, settings), _provider()))

    # 40 根日线收在 109.7 附近，100 买入即约 +10% 浮盈，且没填止损
    _post_trade(
        long_client, trade_date="2024-03-02", price=100.0, quantity=100, fee=0.0,
        tags=["试探仓"], emotion="冷静",
    )
    body = long_client.get("/api/analyze/600519").json()
    position = body["position"]

    assert position["stop_loss"] is None
    assert position["stop_source"] == "none"
    assert position["reference_stop"]["label"] in {"MA20", "20 日低点"}
    assert position["reference_stop"]["price"] > 0
    # 浮盈 ≥ 3%：必须给出上移目标（成本价或 MA10 里更高的那个）
    assert position["protect"]["active"] is True
    assert position["protect"]["suggest_price"] >= position["avg_cost"]
    assert position["protect"]["basis"] in {"成本价", "MA10"}

    prompt = calls[0]
    assert "[未设止损]" in prompt
    assert "系统参考位" in prompt
    assert "浮盈保护" in prompt


def test_analyze_cache_keyed_on_position(long_client, monkeypatch):
    """持仓指纹变了（新记一笔成交）就不能再用旧结论。"""
    calls: list[str] = []

    def fake_llm(messages, settings):
        calls.append(messages[-1]["content"])
        return DIAGNOSIS_JSON

    monkeypatch.setattr(diagnose, "call_llm_with_provider",
                        lambda messages, settings: (fake_llm(messages, settings), _provider()))

    first = long_client.get("/api/analyze/600519").json()
    assert first["cached"] is False
    assert long_client.get("/api/analyze/600519").json()["cached"] is True

    _post_trade(long_client, trade_date="2024-03-05", price=101.0, quantity=200, fee=0.0)

    again = long_client.get("/api/analyze/600519").json()
    assert again["cached"] is False, "当天新增成交后必须重算"
    assert again["position"]["quantity"] == 200
    assert len(calls) == 2


def test_analyze_without_trades_says_no_position(long_client, monkeypatch):
    """账本里没有这只票的成交：prompt 明说空仓，position_view 不硬编。"""
    calls: list[str] = []

    def fake_llm(messages, settings):
        calls.append(messages[-1]["content"])
        return DIAGNOSIS_JSON

    monkeypatch.setattr(diagnose, "call_llm_with_provider",
                        lambda messages, settings: (fake_llm(messages, settings), _provider()))

    body = long_client.get("/api/analyze/600519").json()
    assert "没有任何成交" in calls[0]
    assert body["position"]["has_trades"] is False
    assert body["position"]["has_position"] is False
    assert body["result"]["position_view"] == {
        "verdict": "", "cost_comment": "", "stop_note": "", "advice": [],
    }


def test_analyze_degrades_when_llm_fails(long_client, monkeypatch):
    monkeypatch.setattr(
        diagnose, "call_llm_with_provider",
        lambda *a, **kw: (_ for _ in ()).throw(review.ReviewError("模拟 429")),
    )

    body = long_client.get("/api/analyze/600519").json()
    assert body["degraded"] is True
    assert body["model"] == "fallback(rule-based)"
    assert body["result"]["trend"]["label"] in {"上升趋势", "下降趋势", "震荡整理", "趋势不明"}
    # 降级也要给出可核对的关键位
    assert body["result"]["levels"]["support"] or body["result"]["levels"]["resistance"]
    assert "不构成投资建议" in body["result"]["disclaimer"]


def test_analyze_degrades_without_api_key(long_client, monkeypatch):
    monkeypatch.setattr(long_client.app.state, "settings",
                        replace(long_client.app.state.settings, llm_api_key=None))
    # 依赖注入拿的是 app.state.settings，换成无 key 的实例
    monkeypatch.setattr("app.deps.get_settings", lambda: long_client.app.state.settings)

    body = long_client.get("/api/analyze/600519").json()
    assert body["degraded"] is True
    assert body["model"] == "fallback(rule-based)"
    assert "LLM_API_KEY" in json.dumps(body["result"], ensure_ascii=False)


def test_analyze_history_lists_cache(client, monkeypatch):
    seed_long_bars(client.app.state.settings.db_path)
    # 先跑一次诊断把缓存写进去（打桩成降级，避免真的联网）
    monkeypatch.setattr(
        diagnose, "call_llm_with_provider",
        lambda *a, **kw: (_ for _ in ()).throw(review.ReviewError("离线测试")),
    )
    assert client.get("/api/analyze/600519").status_code == 200
    body = client.get("/api/analyze/600519/history").json()
    assert body["symbol"] == "600519"
    assert body["count"] >= 1
    assert "one_line" in body["items"][0]


# --------------------------------------------------------------------------- #
# 模型链：首选（混元）失败自动切备用（DeepSeek）
# --------------------------------------------------------------------------- #

def _chain_settings(**overrides) -> Settings:
    base = replace(
        Settings(),
        llm_provider="hunyuan",
        llm_api_key="hunyuan-key",
        llm_base_url="https://api.hunyuan.cloud.tencent.com/v1",
        llm_model="hunyuan-turbos-latest",
        llm_fallback_provider="deepseek",
        llm_fallback_api_key="deepseek-key",
        llm_fallback_base_url="https://api.deepseek.com/v1",
        llm_fallback_model="deepseek-chat",
    )
    return replace(base, **overrides) if overrides else base


def test_iter_providers_orders_primary_first():
    chain = review.iter_providers(_chain_settings())
    assert [p.name for p in chain] == ["hunyuan", "deepseek"]
    assert chain[0].endpoint() == "https://api.hunyuan.cloud.tencent.com/v1/chat/completions"


def test_iter_providers_skips_missing_and_duplicate():
    # 首选没填 key 时，链上只剩备用，不会因为首选空着就整体不可用
    only_fallback = _chain_settings(llm_api_key=None)
    assert [p.name for p in review.iter_providers(only_fallback)] == ["deepseek"]

    # 首选和备用配成同一个端点同一个模型，没必要试两遍
    duplicate = _chain_settings(
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-chat",
    )
    assert len(review.iter_providers(duplicate)) == 1

    assert review.iter_providers(_chain_settings(llm_api_key=None, llm_fallback_api_key=None)) == []


def test_llm_chain_uses_primary_when_ok(monkeypatch):
    tried: list[str] = []

    def fake(provider, messages, settings):
        tried.append(provider.name)
        return "ok"

    monkeypatch.setattr(review, "_call_provider", fake)
    text, provider = review.call_llm_with_provider(
        [{"role": "user", "content": "hi"}], _chain_settings()
    )
    assert (text, provider.name) == ("ok", "hunyuan")
    assert tried == ["hunyuan"], "首选成功就不该再去打备用"


def test_llm_chain_falls_back_when_primary_fails(monkeypatch):
    def fake(provider, messages, settings):
        if provider.name == "hunyuan":
            raise review.ReviewError("模型调用失败 401: invalid api key")
        return '{"ok": true}'

    monkeypatch.setattr(review, "_call_provider", fake)
    text, provider = review.call_llm_with_provider(
        [{"role": "user", "content": "hi"}], _chain_settings()
    )
    assert text == '{"ok": true}'
    assert (provider.name, provider.model) == ("deepseek", "deepseek-chat")


def test_llm_chain_treats_empty_reply_as_failure(monkeypatch):
    def fake(provider, messages, settings):
        return "" if provider.name == "hunyuan" else "备用答案"

    monkeypatch.setattr(review, "_call_provider", fake)
    text, provider = review.call_llm_with_provider(
        [{"role": "user", "content": "hi"}], _chain_settings()
    )
    assert (text, provider.name) == ("备用答案", "deepseek")


def test_llm_chain_reports_every_failure(monkeypatch):
    monkeypatch.setattr(
        review, "_call_provider",
        lambda provider, messages, settings: (_ for _ in ()).throw(review.ReviewError("boom")),
    )
    with pytest.raises(review.ReviewError) as excinfo:
        review.call_llm_with_provider([{"role": "user", "content": "hi"}], _chain_settings())
    message = str(excinfo.value)
    assert "hunyuan" in message and "deepseek" in message


def test_analyze_records_which_model_answered(long_client, monkeypatch):
    settings = _chain_settings(db_path=long_client.app.state.settings.db_path)
    monkeypatch.setattr(long_client.app.state, "settings", settings)
    monkeypatch.setattr("app.deps.get_settings", lambda: settings)

    backup = review.LLMProvider(
        name="deepseek",
        api_key="k",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
    )
    monkeypatch.setattr(
        diagnose, "call_llm_with_provider",
        lambda messages, settings: (DIAGNOSIS_JSON, backup),
    )

    body = long_client.get("/api/analyze/600519").json()
    assert body["degraded"] is False
    assert body["model"] == "deepseek-chat", "备用顶上时不能冒充首选模型名"
    assert body["meta"]["provider"] == "deepseek"
    assert body["meta"]["fallback_used"] is True

    # 备用模型的结论单独缓存，再点一次不重复烧 token
    monkeypatch.setattr(
        diagnose, "call_llm_with_provider",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不该再调用模型")),
    )
    again = long_client.get("/api/analyze/600519").json()
    assert again["cached"] is True
    assert again["model"] == "deepseek-chat"


def test_payload_disables_thinking_for_hunyuan():
    hunyuan = review.LLMProvider(
        name="hunyuan", api_key="k",
        base_url="https://tokenhub.tencentmaas.com/v1", model="hy4-flash",
    )
    payload = review.build_payload(
        hunyuan, [{"role": "user", "content": "x"}],
        _chain_settings(llm_thinking="disabled"),
    )
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 4000


def test_payload_keeps_thinking_when_auto_or_non_hunyuan():
    default = review.build_payload(
        _provider(), [{"role": "user", "content": "x"}], _chain_settings(),
    )
    assert "thinking" not in default, "auto 时不能擅自改人家的推理行为"

    deepseek = review.LLMProvider(
        name="deepseek", api_key="k",
        base_url="https://api.deepseek.com/v1", model="deepseek-chat",
    )
    payload = review.build_payload(
        deepseek, [{"role": "user", "content": "x"}], _chain_settings(llm_thinking="disabled"),
    )
    assert "thinking" not in payload, "thinking 参数只对混元系追加"


def test_client_error_is_not_retried(monkeypatch):
    class Response:
        status_code = 401
        text = "invalid api key"

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(review.httpx, "Client", Client)
    monkeypatch.setattr(
        review.time, "sleep",
        lambda *_: (_ for _ in ()).throw(AssertionError("4xx 是配置问题，不该重试")),
    )
    with pytest.raises(review.ReviewError):
        review._call_provider(
            _provider(), [{"role": "user", "content": "hi"}], _chain_settings(),
        )


# --------------------------------------------------------------------------- #
# 行情新鲜度：收盘后自动补当日
# --------------------------------------------------------------------------- #

def test_freshness_flags_stale_symbols_after_close():
    from app.db import connect as _connect
    from app.services import market_sync

    settings = replace(Settings(), db_path=Path(tempfile.mkdtemp()) / "fresh.db")
    seed_bars(settings.db_path)  # 种子数据停在 2024-01-05
    conn = _connect(settings.db_path)

    result = market_sync.freshness(
        conn, cutoff="15:05", symbols=["600519"], now=datetime(2024, 1, 8, 16, 0),
    )
    assert result["market_closed"] is True
    assert result["is_trading_day"] is True
    assert result["expected_date"] == "2024-01-08"
    assert result["stale_symbols"] == ["600519"]
    assert result["needs_sync"] is True


def test_freshness_quiet_before_close_and_on_weekend():
    from app.db import connect as _connect
    from app.services import market_sync

    settings = replace(Settings(), db_path=Path(tempfile.mkdtemp()) / "fresh2.db")
    seed_bars(settings.db_path)
    conn = _connect(settings.db_path)

    # 盘中：日线还没走完，不该催着同步
    intraday = market_sync.freshness(
        conn, cutoff="15:05", symbols=["600519"], now=datetime(2024, 1, 8, 11, 0),
    )
    assert intraday["needs_sync"] is False
    assert intraday["expected_date"] is None

    # 周末：非交易日
    weekend = market_sync.freshness(
        conn, cutoff="15:05", symbols=["600519"], now=datetime(2024, 1, 6, 16, 0),
    )
    assert weekend["is_trading_day"] is False
    assert weekend["needs_sync"] is False


def test_freshness_endpoint(client):
    body = client.get("/api/quotes/freshness", params={"symbols": "600519"}).json()
    assert body["today"]
    assert "needs_sync" in body
    assert isinstance(body["stale_symbols"], list)


# --------------------------------------------------------------------------- #
# 交割单截图识别
# --------------------------------------------------------------------------- #

def test_normalize_cleans_dirty_model_output():
    from app.services.screenshot import normalize

    raw = {
        "symbol": "SH601985",
        "name": " 中国核电 ",
        "trades": [
            {"side": "卖出", "trade_date": "2026/12/02", "trade_time": "9:50:33",
             "price": "9.700", "quantity": "-3200", "fee": "18.93", "amount": "31,040.00"},
            {"side": "买入", "trade_date": "2026-11-30", "trade_time": "14:04:04",
             "price": "9.610", "quantity": 1000, "fee": "1.06", "amount": "9,610.00"},
            # 缺日期：跳过但留 warning
            {"side": "买入", "trade_date": "", "price": 9.6, "quantity": 100},
            # 与上一笔完全相同：去重
            {"side": "买入", "trade_date": "2026-11-30", "trade_time": "14:04:04",
             "price": 9.61, "quantity": 1000, "fee": 1.06},
            # 金额与 价格×数量 差太多：按成交价重算
            {"side": "卖出", "trade_date": "2026-12-02", "price": 9.77, "quantity": 2100,
             "fee": 12.52, "amount": 100},
        ],
    }
    result = normalize(raw)

    assert result["symbol"] == "601985"
    assert result["name"] == "中国核电"
    assert [item["trade_date"] for item in result["trades"]] == [
        "2026-11-30", "2026-12-02", "2026-12-02",
    ]
    by_time = {item["trade_time"]: item for item in result["trades"]}
    sell = by_time["09:50:33"]
    assert sell["side"] == "sell"
    assert sell["quantity"] == 3200          # 负号被归一
    assert by_time[None]["amount"] == round(9.77 * 2100, 2)   # 金额重算
    assert any("日期" in item for item in result["warnings"])
    assert any("重复" in item for item in result["warnings"])
    assert any("金额" in item for item in result["warnings"])


def test_parse_image_endpoint(client, monkeypatch):
    from app.services import screenshot

    payload = {
        "symbol": "601985",
        "name": "中国核电",
        "trades": [{
            "side": "buy", "trade_date": "2026-11-30", "trade_time": "14:04:04",
            "price": 9.61, "quantity": 1000, "fee": 1.06, "amount": 9610.0,
        }],
    }

    def fake_call(messages, settings):
        assert messages[0]["content"][1]["type"] == "image_url"   # 确实把图片发下去了
        return json.dumps(payload, ensure_ascii=False), _provider()

    monkeypatch.setattr(screenshot, "call_llm_with_provider", fake_call)

    response = client.post(
        "/api/trades/parse-image",
        files={"file": ("order.png", b"\x89PNG\r\n\x1a\n fake", "image/png")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["symbol"] == "601985"
    assert body["name"] == "中国核电"
    assert body["trades"][0]["quantity"] == 1000
    assert body["in_watchlist"] is False
    assert body["engine"] == "test(test-model)"


def test_symbol_normalizes_hk_codes():
    from app.services.screenshot import _symbol

    assert _symbol("HK1810") == "01810"      # 同花顺港股标题栏写法
    assert _symbol("1810.HK") == "01810"
    assert _symbol("01810") == "01810"
    assert _symbol("1810") == "01810"        # 4 位左补 0
    assert _symbol("SH601985") == "601985"   # A 股 6 位原样
    assert _symbol("601985") == "601985"
    assert _symbol("") == ""
    assert _symbol("HK") == ""


def test_normalize_hk_amount_uses_hkd_not_cny_column():
    from app.services.screenshot import normalize

    raw = {
        "symbol": "HK1810",
        "name": "小米集团-W",
        "trades": [
            {"side": "买入", "trade_date": "2026-12-02", "trade_time": "10:23:11",
             "price": 25.02, "quantity": 4400, "fee": 115.96, "amount": 93486.72},
            {"side": "卖出", "trade_date": "2026-12-02", "trade_time": "09:49:14",
             "price": 24.98, "quantity": 1800, "fee": 47.07, "amount": 38174.44},
        ],
    }
    result = normalize(raw)

    assert result["symbol"] == "01810"
    assert len(result["trades"]) == 2
    # 截图金额是人民币折算，入库统一成港币价 × 数量
    assert result["trades"][-1]["amount"] == pytest.approx(25.02 * 4400, abs=0.01)
    assert not any("不一致" in item for item in result["warnings"])   # 汇率差不算识别错误
    assert any("人民币" in item for item in result["warnings"])        # 只给一条口径提示


def test_parse_image_resolves_symbol_by_name(client, settings, monkeypatch):
    """港股截图里代码读丢（代码列只有 HK1810）时，用名称反查补上。"""
    from app.services import screenshot

    conn = connect(settings.db_path)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO stock_name (symbol, name, source, updated_at) VALUES (?, ?, ?, ?)",
            ("01810", "小米集团－Ｗ", "akshare", "2026-12-03T00:00:00"),
        )
    conn.close()

    payload = {
        "symbol": "",
        "name": "小米集团-W",
        "trades": [{
            "side": "buy", "trade_date": "2026-12-02", "trade_time": "10:23:11",
            "price": 25.02, "quantity": 4400, "fee": 115.96,
        }],
    }

    def fake_call(messages, settings):
        return json.dumps(payload, ensure_ascii=False), _provider()

    monkeypatch.setattr(screenshot, "call_llm_with_provider", fake_call)

    response = client.post(
        "/api/trades/parse-image",
        files={"file": ("hk.png", b"\x89PNG\r\n\x1a\n fake", "image/png")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["symbol"] == "01810"                       # 5 位 = 港股
    assert body["name"] == "小米集团-W"
    assert any("按名称" in item for item in body["warnings"])


def test_parse_image_multi_symbol_statement(client, monkeypatch):
    """「当日成交」交割单横跨多只股票：逐笔带代码，顶层 symbol 留空也要能解析。"""
    from app.services import screenshot

    payload = {
        "symbol": "",
        "name": "",
        "trades": [
            {"symbol": "000995", "name": "皇台酒业", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "09:40:38", "price": 17.11, "quantity": 300, "fee": 0, "amount": 5133.0},
            {"symbol": "601985", "name": "中国核电", "side": "sell", "trade_date": "2026-12-10",
             "trade_time": "10:54:54", "price": 9.54, "quantity": 2200, "fee": 0, "amount": 20988.0},
            {"symbol": "601985", "name": "中国核电", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "09:43:52", "price": 9.64, "quantity": 2000, "fee": 0, "amount": 19280.0},
        ],
    }

    monkeypatch.setattr(
        screenshot, "call_llm_with_provider",
        lambda messages, settings: (json.dumps(payload, ensure_ascii=False), _provider()),
    )

    response = client.post(
        "/api/trades/parse-image",
        files={"file": ("all.png", b"\x89PNG\r\n\x1a\n fake", "image/png")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["symbol"] == ""                       # 多标的时顶层不给代码
    assert [item["symbol"] for item in body["symbols"]] == ["000995", "601985"]
    counts = {item["symbol"]: item["count"] for item in body["symbols"]}
    assert counts == {"000995": 1, "601985": 2}
    assert {item["symbol"] for item in body["trades"]} == {"000995", "601985"}
    # 排序按成交时间：09:40 / 09:43 / 10:54
    assert [item["trade_time"] for item in body["trades"]] == ["09:40:38", "09:43:52", "10:54:54"]


def test_import_multi_symbol_trades(client):
    """导入接口按逐笔代码分组写库，多只标的都进自选池。"""
    payload = {
        "add_to_watchlist": True,
        "trades": [
            {"symbol": "000995", "name": "皇台酒业", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "09:40:38", "price": 17.11, "quantity": 300, "fee": 0},
            {"symbol": "601579", "name": "会稽山", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "09:45:00", "price": 28.71, "quantity": 100, "fee": 0},
            {"symbol": "601579", "name": "会稽山", "side": "sell", "trade_date": "2026-12-10",
             "trade_time": "11:18:59", "price": 28.4, "quantity": 100, "fee": 0},
        ],
    }
    response = client.post("/api/trades/import", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 3
    assert body["symbol"] == ""                       # 多标的时不指定单只
    per_symbol = {item["symbol"]: item["created"] for item in body["symbols"]}
    assert per_symbol == {"000995": 1, "601579": 2}
    assert set(body["watchlist_added_symbols"]) == {"000995", "601579"}

    watch = {item["symbol"] for item in client.get("/api/watchlist").json()["items"]}
    assert {"000995", "601579"} <= watch
    assert client.get("/api/trades", params={"symbol": "601579"}).json()["total"] == 2
    assert client.get("/api/trades", params={"symbol": "000995"}).json()["total"] == 1


def test_parse_image_detects_split_fill_duplicate(client, monkeypatch):
    """券商拆单：库里按合计录了 200 股，截图拆成两笔 100 股，导入不能重复记账。"""
    from app.services import screenshot

    created = client.post("/api/trades/import", json={
        "symbol": "300750",
        "name": "宁德时代",
        "add_to_watchlist": False,
        "trades": [{"side": "buy", "trade_date": "2026-12-10", "trade_time": "13:24:09",
                    "price": 202.74, "quantity": 200, "fee": 5.0}],
    }).json()
    assert created["created"] == 1
    existing_id = created["ids"][0]

    payload = {
        "symbol": "",
        "trades": [
            {"symbol": "300750", "name": "宁德时代", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "13:24:08", "price": 202.74, "quantity": 100, "fee": 0},
            {"symbol": "300750", "name": "宁德时代", "side": "buy", "trade_date": "2026-12-10",
             "trade_time": "13:24:09", "price": 202.74, "quantity": 100, "fee": 0},
        ],
    }
    monkeypatch.setattr(
        screenshot, "call_llm_with_provider",
        lambda messages, settings: (json.dumps(payload, ensure_ascii=False), _provider()),
    )

    parsed = client.post(
        "/api/trades/parse-image",
        files={"file": ("split.png", b"\x89PNG\r\n\x1a\n fake", "image/png")},
    ).json()
    assert parsed["duplicates"] == 2
    assert all(item["duplicate_match"] == "split" for item in parsed["trades"])
    assert {item["duplicate_of"] for item in parsed["trades"]} == {existing_id}

    # 直接导入也不该多记账：两笔都被判成拆单重复
    again = client.post("/api/trades/import", json={
        "add_to_watchlist": False,
        "trades": payload["trades"],
    }).json()
    assert again["created"] == 0
    assert again["skipped_count"] == 2
    assert all(item["match"] == "split" for item in again["skipped"])
    assert client.get("/api/trades", params={"symbol": "300750"}).json()["total"] == 1


def test_parse_image_rejects_blank_screenshot(client, monkeypatch):
    from app.services import screenshot

    def fake_call(messages, settings):
        return json.dumps({"symbol": "601985", "name": "中国核电", "trades": []}), _provider()

    monkeypatch.setattr(screenshot, "call_llm_with_provider", fake_call)

    response = client.post(
        "/api/trades/parse-image",
        files={"file": ("empty.png", b"\x89PNG", "image/png")},
    )
    assert response.status_code == 422
    assert "成交" in response.json()["detail"]


def _insert_trade(conn, *, symbol, side, day, price, quantity, tags=(), fee=0.0, time=None):
    with conn:
        conn.execute(
            """INSERT INTO trade_log (symbol, name, side, trade_date, trade_time, price,
               quantity, fee, tags, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (symbol, symbol, side, day, time, price, quantity, fee,
             json.dumps(list(tags), ensure_ascii=False), "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
        )


def test_tag_stats_attributes_pnl_to_buy_side_tags(settings):
    """FIFO 把盈亏按成本比例摊回买入批次，再按买入标签归因。"""
    from app.services import tag_stats

    seed_bars(settings.db_path)
    conn = connect(settings.db_path)
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-05", price=10, quantity=100, tags=["突破买入"])
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-06", price=12, quantity=100, tags=["回踩支撑"])
    _insert_trade(conn, symbol="600519", side="sell", day="2026-01-07", price=13, quantity=150)
    result = tag_stats.summarize(conn)
    conn.close()

    by_tag = {item["tag"]: item for item in result["tags"]}
    assert by_tag["突破买入"]["closed_count"] == 1
    assert by_tag["突破买入"]["wins"] == 1
    assert by_tag["突破买入"]["win_rate"] == 1.0
    assert by_tag["突破买入"]["total_pnl"] == pytest.approx(300.0)
    assert by_tag["突破买入"]["open_count"] == 0
    # 回踩支撑那笔被卖了 50 股，剩 50 股还在手上
    assert by_tag["回踩支撑"]["total_pnl"] == pytest.approx(50.0)
    assert by_tag["回踩支撑"]["open_count"] == 1
    assert by_tag["回踩支撑"]["open_cost"] == pytest.approx(600.0)
    # 卖出时没打标签 → 归因只认买入侧
    assert result["overview"]["closed_count"] == 1
    assert result["overview"]["tagged_buy_count"] == 2


def test_tag_stats_multi_tag_counts_once_per_sell(settings):
    """一笔买入带两个标签：两个战法各记一次；同一笔卖出只算 1 次平仓。"""
    from app.services import tag_stats

    seed_bars(settings.db_path)
    conn = connect(settings.db_path)
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-05", price=10, quantity=50, tags=["放量突破", "跟随趋势"])
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-05", price=10, quantity=50, tags=["放量突破"])
    _insert_trade(conn, symbol="600519", side="sell", day="2026-01-06", price=11, quantity=100)
    result = tag_stats.summarize(conn)
    conn.close()

    by_tag = {item["tag"]: item for item in result["tags"]}
    # 两个买入批次都被同一笔卖出平掉，但只算 1 次平仓
    assert by_tag["放量突破"]["closed_count"] == 1
    assert by_tag["放量突破"]["total_pnl"] == pytest.approx(100.0)
    assert by_tag["跟随趋势"]["closed_count"] == 1
    assert by_tag["跟随趋势"]["total_pnl"] == pytest.approx(50.0)
    assert result["overview"]["closed_count"] == 1
    # 未打标签那组不存在（全部有标签）
    assert result["untagged"] is None


def _advice_row(**overrides):
    base = {
        "closed_count": 0, "wins": 0, "losses": 0, "win_rate": None,
        "total_pnl": 0.0, "payoff_ratio": None, "profit_factor": None, "open_count": 0,
    }
    base.update(overrides)
    return base


def test_tag_advice_levels():
    """结论词的判定顺序：先看样本量，再看胜负 —— 3 笔全胜不能推出「重点跟踪」。"""
    from app.services import advice

    assert advice.tag_advice(_advice_row())["label"] == "样本不足需观察"
    assert advice.tag_advice(_advice_row(open_count=2))["label"] == "持仓待验证"
    # 3 笔全胜、胜率 100%，但样本不够 → 仍然只给「样本不足」
    assert advice.tag_advice(_advice_row(
        closed_count=3, wins=3, win_rate=1.0, total_pnl=900.0, payoff_ratio=3.0
    ))["label"] == "样本不足需观察"

    weak = advice.tag_advice(_advice_row(
        closed_count=8, wins=2, losses=6, win_rate=0.25,
        total_pnl=-2000.0, payoff_ratio=0.6, profit_factor=0.5,
    ))
    assert weak["label"] == "低效慎用" and weak["level"] == "avoid"
    assert "8 次平仓 2 胜 6 负" in weak["reason"]

    best = advice.tag_advice(_advice_row(
        closed_count=8, wins=6, losses=2, win_rate=0.75,
        total_pnl=3000.0, payoff_ratio=2.1, profit_factor=3.0,
    ))
    assert best["label"] == "重点跟踪" and best["level"] == "track"

    # 胜率不到一半但靠赔率赚钱：不能算「重点跟踪」，也不能算「低效」
    carried = advice.tag_advice(_advice_row(
        closed_count=8, wins=3, losses=5, win_rate=0.375,
        total_pnl=800.0, payoff_ratio=2.5, profit_factor=1.5,
    ))
    assert carried["label"] == "靠盈亏比撑着" and carried["level"] == "hold"


def test_action_summary_skips_placeholder_groups_and_puts_discipline_first():
    """覆盖率够时，第一条必须是「没设止损」这种能当场做的事；
    兜底组（投机 / 未记情绪）不能被说成「暂停投机」。"""
    from app.services import advice

    data = {
        "summary": {"buy_count": 10, "closed_count": 12, "realized_pnl": -500.0, "tag_coverage": 0.8},
        "tags": [
            {"label": "突破买入", "closed_count": 6, "win_rate": 0.17, "realized_pnl": -3000.0},
            {"label": "回踩支撑", "closed_count": 6, "win_rate": 0.67, "realized_pnl": 2000.0},
            {"label": "投机", "closed_count": 4, "win_rate": 0.0, "realized_pnl": -900.0},
        ],
        "emotions": [
            {"label": "急躁", "closed_count": 4, "win_rate": 0.25, "realized_pnl": -1200.0},
            {"label": "未记情绪", "closed_count": 6, "win_rate": 0.17, "realized_pnl": -900.0},
        ],
    }
    actions = advice.action_summary(data, unset_stop_lots=3, open_lots=4)
    titles = [item["title"] for item in actions]
    assert len(actions) == 3
    assert titles[0] == "3 笔持仓还没设止损"
    assert "暂停「突破买入」" in titles
    assert all("投机" not in title and "未记情绪" not in title for title in titles)
    assert all(item["text"] and item["tone"] for item in actions)


def test_action_summary_marks_low_coverage_and_empty_portfolio():
    from app.services import advice

    empty = advice.action_summary(
        {"summary": {"buy_count": 0, "closed_count": 0, "tag_coverage": None}, "tags": [], "emotions": []}
    )
    assert len(empty) == 1 and "还没有" in empty[0]["title"]

    thin = advice.action_summary(
        {
            "summary": {"buy_count": 6, "closed_count": 2, "realized_pnl": -1500.0, "tag_coverage": 0.17},
            "tags": [
                {"label": "超跌反弹", "closed_count": 2, "win_rate": 0.0, "realized_pnl": -1500.0},
            ],
            "emotions": [],
        },
        unset_stop_lots=0,
        open_lots=4,
    )
    titles = [item["title"] for item in thin]
    assert titles[0] == "先补标签，归因才可信"
    # 2 笔还不够 5 笔门槛：不能挑出来说「暂停」，只能提示还没够样本
    assert any("还没有够样本的战法" in title for title in titles)
    assert not any("暂停" in title for title in titles)


def test_advice_plan_exposes_three_blocks(long_client):
    """买卖点建议三块固定顺序，且每条都落在真实价格上。"""
    body = long_client.get("/api/advice/600519").json()
    assert body["meta"]["rule_based"] is True
    assert [body[key]["title"] for key in ("entry", "exit", "discipline")] == [
        "买点条件 / 观察位", "卖点 / 止盈止损位", "今日纪律红线",
    ]
    assert body["entry"]["items"] and body["exit"]["items"] and body["discipline"]["items"]
    # 空仓：没有持仓成本，但结构参考位和「先定止损再算股数」都要在
    assert body["position"]["has_position"] is False
    assert body["exit"]["items"][0]["kind"] == "stop"
    assert "未设止损" in body["exit"]["items"][0]["text"]
    assert any("没建仓" in item["text"] for item in body["discipline"]["items"])
    # 每个带价格的条目都必须落在真实日线的价格区间里（不是模型/规则编出来的数）
    series = long_client.get(
        "/api/quotes/600519", params={"limit": 500, "signal": "none"}
    ).json()["bars"]
    lowest = min(bar["low"] for bar in series)
    highest = max(bar["high"] for bar in series)
    priced = [
        item for block in ("entry", "exit", "discipline") for item in body[block]["items"]
        if item["price"] is not None
    ]
    assert priced, "三块里至少要有一个可核对的观察价"
    for item in priced:
        assert lowest - 0.01 <= item["price"] <= highest + 0.01


def test_advice_plan_uses_manual_stop(long_client):
    """填过止损就走 [预设止损]，并算出「打到止损要亏多少」。"""
    long_client.post("/api/trades", json={
        "symbol": "600519", "side": "buy", "trade_date": "2024-04-28",
        "price": 100.0, "quantity": 10, "fee": 0.0, "stop_loss": 95.0,
        "emotion": "冷静", "tags": ["突破买入"],
    })
    body = long_client.get("/api/advice/600519").json()
    assert body["position"]["has_position"] is True
    assert body["position"]["stop_source"] == "manual"
    first = body["exit"]["items"][0]
    assert "[预设止损] 95.00" in first["text"]
    assert body["discipline"]["items"][0]["price"] == 95.0
    # 有持仓就不再提示「先定止损再算股数」，改成风险预算提醒
    assert any("可用资金 2%" in item["text"] for item in body["discipline"]["items"])


def test_advice_plan_needs_enough_bars(client):
    response = client.get("/api/advice/600519")
    assert response.status_code == 422
    assert "至少需要 20 根" in response.json()["detail"]


def test_tag_stats_endpoint_and_untagged_group(client, settings):
    conn = connect(settings.db_path)
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-05", price=10, quantity=100)
    _insert_trade(conn, symbol="600519", side="sell", day="2026-01-06", price=9, quantity=100)
    conn.close()

    body = client.get("/api/trades/tag-stats").json()
    assert body["overview"]["buy_count"] == 1
    assert body["overview"]["tagged_buy_count"] == 0
    assert body["overview"]["tag_coverage"] == 0.0
    # 账户平了 1 笔，但这笔的买入没打标签，所以可归因 0 次
    assert body["overview"]["closed_count"] == 1
    assert body["overview"]["tagged_closed_count"] == 0
    assert body["tags"] == []
    untagged = body["untagged"]
    assert untagged["tag"] == "投机"
    assert untagged["closed_count"] == 1
    assert untagged["losses"] == 1
    assert untagged["total_pnl"] == pytest.approx(-100.0)
    # 一笔亏钱的平仓，样本只有 1 笔 → 只能「样本不足需观察」
    assert untagged["advice"]["level"] == "sample"
    assert "1 次平仓" in untagged["advice"]["reason"]


def test_pairs_endpoint_links_buy_lots_to_sell(client):
    """K 线连线用：一笔卖出平掉两个买入批次 → 两段，各带两端价格与收益率。"""
    from app.db import connect

    conn = connect(client.app.state.settings.db_path)
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-05", price=10, quantity=100, fee=0)
    _insert_trade(conn, symbol="600519", side="buy", day="2026-01-06", price=12, quantity=100, fee=0)
    _insert_trade(conn, symbol="601985", side="buy", day="2026-01-06", price=9, quantity=100, fee=0)
    _insert_trade(conn, symbol="600519", side="sell", day="2026-01-07", price=13, quantity=150, fee=0)
    conn.close()

    body = client.get("/api/trades/pairs?symbol=600519").json()
    assert body["symbol"] == "600519"
    assert len(body["pairs"]) == 2
    first, second = body["pairs"]
    # FIFO：先买的批次先被平掉，100 股全部成交
    assert (first["buy_price"], first["quantity"]) == (10, 100)
    assert first["sell_price"] == 13
    assert first["pnl_pct"] == pytest.approx(30.0)
    # 第二批次只被卖了 50 股，剩下 50 股算持仓
    assert (second["buy_price"], second["quantity"]) == (12, 50)
    assert second["pnl_pct"] == pytest.approx(round((13 / 12 - 1) * 100, 2))
    assert body["summary"]["wins"] == 2
    assert body["summary"]["realized_pnl"] == pytest.approx(350.0)
    assert [lot["quantity"] for lot in body["open_lots"]] == [50]
    # 别的标的不会串进来
    assert all(pair["sell_id"] != 0 for pair in body["pairs"])


def test_pairs_endpoint_requires_valid_symbol(client):
    assert client.get("/api/trades/pairs?symbol=abc").status_code == 422
    empty = client.get("/api/trades/pairs?symbol=000001").json()
    assert empty["pairs"] == []
    assert empty["summary"]["closed_count"] == 0
    assert empty["summary"]["win_rate"] is None


def test_import_trades_writes_rows_and_watchlist(client):
    payload = {
        "symbol": "601985",
        "name": "中国核电",
        "add_to_watchlist": True,
        "trades": [
            {"side": "buy", "trade_date": "2026-11-30", "trade_time": "14:04:04",
             "price": 9.61, "quantity": 1000, "fee": 1.06},
            {"side": "sell", "trade_date": "2026-12-02", "trade_time": "10:25:32",
             "price": 9.77, "quantity": 2100, "fee": 12.52},
        ],
    }
    response = client.post("/api/trades/import", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 2
    assert len(body["ids"]) == 2
    assert body["watchlist_added"] is True

    # 交易确实落库；列表接口默认按成交日期倒序
    listed = client.get("/api/trades", params={"symbol": "601985"}).json()
    assert [item["trade_date"] for item in listed["items"]] == ["2026-12-02", "2026-11-30"]

    # 标的不在自选池 -> 自动加入，且带上了名称
    watch = client.get("/api/watchlist").json()["items"]
    added = [item for item in watch if item["symbol"] == "601985"]
    assert added and added[0]["name"] == "中国核电"

    # 再导一次不会重复加自选
    again = client.post("/api/trades/import", json={**payload, "trades": payload["trades"][:1]})
    assert again.json()["watchlist_added"] is False


def test_import_skips_trades_already_in_db(client):
    """同一张交割单重复导入：库里有的必须跳过，不能写第二遍。"""
    payload = {
        "symbol": "600487",
        "add_to_watchlist": False,
        "trades": [
            {"side": "buy", "trade_date": "2026-11-25", "trade_time": "10:12:03",
             "price": 43.23, "quantity": 700, "fee": 5.0},
            {"side": "sell", "trade_date": "2026-11-27", "trade_time": "14:30:11",
             "price": 45.1, "quantity": 300, "fee": 4.2},
        ],
    }
    first = client.post("/api/trades/import", json=payload).json()
    assert first["created"] == 2 and first["skipped_count"] == 0

    before = client.get("/api/trades", params={"symbol": "600487"}).json()["total"]

    # 第二遍：整张图重贴，两笔都该被识别成重复
    second = client.post("/api/trades/import", json=payload).json()
    assert second["created"] == 0
    assert second["skipped_count"] == 2
    assert {item["existing_id"] for item in second["skipped"]} == set(first["ids"])
    assert all(item["match"] == "exact" for item in second["skipped"])

    after = client.get("/api/trades", params={"symbol": "600487"}).json()["total"]
    assert after == before == 2

    # 一笔重复 + 一笔新成交：只写新的那笔
    mixed = client.post(
        "/api/trades/import",
        json={
            **payload,
            "trades": payload["trades"]
            + [{"side": "buy", "trade_date": "2026-11-28", "trade_time": "09:31:00",
                "price": 44.0, "quantity": 200, "fee": 5.0}],
        },
    ).json()
    assert mixed["created"] == 1 and mixed["skipped_count"] == 2
    assert client.get("/api/trades", params={"symbol": "600487"}).json()["total"] == 3

    # 关掉判重（skip_duplicates=False）时允许强制写入
    forced = client.post("/api/trades/import", json={**payload, "skip_duplicates": False}).json()
    assert forced["created"] == 2 and forced["skipped_count"] == 0


def test_find_duplicate_tolerates_price_noise_and_missing_time():
    """识别出的价格常有 0.001 级误差；手工补录可能没时间，这两种都要算重复。"""
    from app.db import connect as _connect, init_db as _init_db
    from app.services import trades as trade_service
    from app.schemas import TradeCreate

    settings = replace(Settings(), db_path=Path(tempfile.mkdtemp()) / "dup.db")
    _init_db(settings.db_path)
    conn = _connect(settings.db_path)
    created = trade_service.create_trade(
        conn,
        TradeCreate(symbol="002379", side="buy", trade_date="2026-11-26",
                    trade_time=None, price=12.99, quantity=1600, fee=5.0),
    )

    # 价格差 0.003 且在容差内 + 两边都没时间 -> 命中
    row, matched = trade_service.find_duplicate(
        conn, symbol="002379", side="buy", trade_date="2026-11-26",
        trade_time=None, price=12.993, quantity=1600,
    )
    assert row and row["id"] == created["id"] and matched == "exact"

    # 一边有时间一边没时间 -> 降级匹配也算重复
    row, matched = trade_service.find_duplicate(
        conn, symbol="002379", side="buy", trade_date="2026-11-26",
        trade_time="09:35:10", price=12.99, quantity=1600,
    )
    assert row and matched == "time-missing"

    # 方向 / 日期 / 数量不同，都不是同一笔
    for kwargs in (
        {"side": "sell", "trade_date": "2026-11-26", "quantity": 1600},
        {"side": "buy", "trade_date": "2026-11-25", "quantity": 1600},
        {"side": "buy", "trade_date": "2026-11-26", "quantity": 1500},
    ):
        row, _ = trade_service.find_duplicate(
            conn, symbol="002379", price=12.99, trade_time=None, **kwargs
        )
        assert row is None


def test_parse_image_flags_duplicates(client, monkeypatch):
    """解析阶段就把重复标出来，前端好在勾选时灰掉。"""
    from app.services import screenshot

    trade = {"side": "buy", "trade_date": "2026-11-20", "trade_time": "10:01:02",
             "price": 9.5, "quantity": 500, "fee": 5.0}
    client.post(
        "/api/trades/import",
        json={"symbol": "688049", "add_to_watchlist": False, "trades": [trade]},
    )

    payload = {
        "symbol": "688049",
        "name": "炬芯科技",
        "trades": [
            dict(trade),                                              # 已在库
            {**trade, "trade_date": "2026-11-21", "price": 9.8},       # 新的一笔
        ],
    }

    def fake_call(messages, settings):
        return json.dumps(payload, ensure_ascii=False), _provider()

    monkeypatch.setattr(screenshot, "call_llm_with_provider", fake_call)

    body = client.post(
        "/api/trades/parse-image",
        files={"file": ("order.png", b"\x89PNG\r\n\x1a\n fake", "image/png")},
    ).json()
    assert body["duplicates"] == 1
    flags = [item["duplicate_of"] for item in body["trades"]]
    assert flags[0] and flags[1] is None


def test_freshness_flags_symbol_without_any_data():
    """新加自选 / 截图导入自动入池的标的库里一行都没有，任何时候都该补。"""
    from app.db import connect as _connect
    from app.services import market_sync

    settings = replace(Settings(), db_path=Path(tempfile.mkdtemp()) / "fresh3.db")
    seed_bars(settings.db_path)  # 只有 600519 有数据
    conn = _connect(settings.db_path)

    # 盘中（没过收盘线）：以前这里会漏判，导致新标的 K 线一直是空的
    intraday = market_sync.freshness(
        conn,
        cutoff="15:05",
        symbols=["600519", "601985"],
        now=datetime(2024, 1, 8, 10, 30),
    )
    assert intraday["market_closed"] is False
    assert intraday["empty_symbols"] == ["601985"]
    assert intraday["needs_sync"] is True
    # 有数据的 600519 盘中不该被催
    assert intraday["stale_symbols"] == []

    # 周末同样要补空标的
    weekend = market_sync.freshness(
        conn, cutoff="15:05", symbols=["601985"], now=datetime(2024, 1, 6, 10, 0),
    )
    assert weekend["is_trading_day"] is False
    assert weekend["empty_symbols"] == ["601985"]
    assert weekend["needs_sync"] is True
