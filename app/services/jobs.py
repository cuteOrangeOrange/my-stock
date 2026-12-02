"""收盘后任务编排：同步行情 -> 生成复盘 -> 存档 -> 推送飞书。

任务用非阻塞锁保护：定时触发与手动 API 同时打进来时，后来的直接返回 skipped，
不会出现两个进程同时写库、同时给飞书发两条卡片。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.db import connect
from app.services import analytics, feishu, market_sync, review, trades as trade_service

logger = logging.getLogger(__name__)

_lock = threading.Lock()


def _today(settings: Settings) -> date:
    return datetime.now(ZoneInfo(settings.timezone)).date()


def run_close_job(
    settings: Settings,
    *,
    trade_date: str | None = None,
    force: bool = False,
    send_feishu: bool = True,
    sync_first: bool = True,
) -> dict[str, Any]:
    if not _lock.acquire(blocking=False):
        logger.warning("已有复盘任务在运行，本次跳过")
        return {"status": "skipped", "reason": "任务已在运行中"}

    started = time.monotonic()
    day = trade_date or _today(settings).isoformat()
    steps: list[dict[str, Any]] = []
    conn = None

    try:
        conn = connect(settings.db_path)

        # 1. 交易日判断（force 可绕过，便于节假日补跑历史）
        if not force:
            if not market_sync.is_trading_day(conn, date.fromisoformat(day)):
                steps.append({"step": "trading_day", "status": "skipped", "detail": "非交易日"})
                return {"status": "skipped", "trade_date": day, "reason": "非交易日", "steps": steps}
        steps.append({"step": "trading_day", "status": "ok", "detail": day})

        # 2. 同步行情
        symbols = trade_service.symbols_for_sync(conn, settings.symbols)
        if sync_first and symbols:
            sync_result = market_sync.sync_symbols(settings, symbols)
            steps.append({
                "step": "sync",
                "status": "ok" if sync_result["error"] == 0 else "partial",
                "detail": f"{sync_result['ok']} 只成功 / {sync_result['error']} 只失败，写入 {sync_result['rows']} 行",
            })
        else:
            steps.append({"step": "sync", "status": "skipped", "detail": "未启用或股票池为空"})

        # 3. 数据是否到位：没有当日 K 线就说明没收盘/未更新，别生成错误复盘
        has_today = False
        for symbol in symbols:
            row = conn.execute(
                "SELECT 1 FROM stock_daily WHERE symbol = ? AND trade_date = ? LIMIT 1",
                (symbol, day),
            ).fetchone()
            if row:
                has_today = True
                break
        if not has_today and not force:
            steps.append({"step": "data_check", "status": "skipped", "detail": "当日无行情数据"})
            return {"status": "skipped", "trade_date": day, "reason": "当日无行情数据（未收盘或未同步）", "steps": steps}
        steps.append({"step": "data_check", "status": "ok", "detail": f"股票池 {len(symbols)} 只"})

        # 4. 已存在复盘则不重复生成（force 覆盖）
        existing = review.load_review(conn, day)
        if existing and not force:
            steps.append({"step": "review", "status": "skipped", "detail": "当日复盘已存在"})
            return {"status": "skipped", "trade_date": day, "reason": "当日复盘已存在", "steps": steps,
                    "review": existing}

        # 5. 生成复盘
        context = review.build_context(
            conn, trade_date=day, symbols=symbols, lookback=settings.review_lookback_days
        )
        result = review.generate_review(context, settings)
        review.save_review(conn, result)
        steps.append({
            "step": "review",
            "status": "degraded" if result.degraded else "ok",
            "detail": f"model={result.model}",
        })

        # 6. 推送飞书
        feishu_result: dict[str, Any]
        if send_feishu and settings.feishu_webhook_url:
            try:
                stats = analytics.summarize(conn, end=day)
                response = feishu.notify_review(result, settings, stats=stats)
                feishu_result = {"status": "ok", "response": response}
                steps.append({"step": "feishu", "status": "ok", "detail": "已推送"})
            except Exception as exc:  # noqa: BLE001 - 推送失败不应回滚已生成的复盘
                logger.exception("飞书推送失败")
                feishu_result = {"status": "error", "error": str(exc)}
                steps.append({"step": "feishu", "status": "error", "detail": str(exc)[:200]})
        else:
            feishu_result = {"status": "skipped", "reason": "未配置 webhook 或本次未要求推送"}
            steps.append({"step": "feishu", "status": "skipped", "detail": "未配置 webhook"})

        return {
            "status": "ok" if not result.degraded else "degraded",
            "trade_date": day,
            "symbols": symbols,
            "steps": steps,
            "review": {
                "trade_date": result.trade_date,
                "headline": result.payload.one_line,
                "model": result.model,
                "markdown": result.markdown,
                "structured": result.structured(),
            },
            "feishu": feishu_result,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - 任务级兜底，保证定时器不会因异常静默死掉
        logger.exception("收盘任务失败")
        return {
            "status": "error",
            "trade_date": day,
            "error": str(exc),
            "steps": steps,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    finally:
        if conn is not None:
            conn.close()
        _lock.release()


def scheduled_job(settings: Settings) -> None:
    """给调度器用的瘦包装：只负责记日志。"""
    logger.info("定时任务触发：收盘复盘")
    result = run_close_job(settings, send_feishu=True, sync_first=True)
    logger.info("定时任务结束：status=%s reason=%s", result.get("status"), result.get("reason", ""))
