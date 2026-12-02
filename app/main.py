"""FastAPI 应用入口：装配路由、生命周期、定时器。"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.db import connect, init_db
from app.routers import jobs, stocks, trades, watchlist
from app.routers import quotes as quotes_router
from app.scheduler import describe_jobs
from app.services.quotes import coverage as quote_coverage

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    scheduler = None
    if settings.scheduler_enabled:
        from app.scheduler import build_scheduler

        scheduler = build_scheduler(settings)
        scheduler.start()
        logger.info("定时任务已启动：%s", describe_jobs(scheduler))
    app.state.scheduler = scheduler
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
            logger.info("定时任务已停止")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    init_db(settings.db_path)

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description="A 股行情查询 + 交易日志 + 收盘复盘推送",
        lifespan=_lifespan,
    )
    app.state.settings = settings
    app.state.scheduler = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],          # 本地自用，前端起来就能连
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(quotes_router.router)
    app.include_router(trades.router)
    app.include_router(watchlist.router)
    app.include_router(stocks.router)
    app.include_router(jobs.router)

    @app.exception_handler(sqlite3.OperationalError)
    async def _sqlite_error(request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        logger.exception("数据库错误")
        return JSONResponse(status_code=503, content={"detail": f"数据库不可用: {exc}"})

    @app.get("/", include_in_schema=False)
    def index() -> dict[str, Any]:
        return {
            "service": settings.app_name,
            "docs": "/docs",
            "endpoints": [
                "GET  /health",
                "GET  /api/quotes/{symbol}",
                "GET  /api/quotes/{symbol}/latest",
                "GET  /api/quotes",
                "GET  /api/quotes/coverage",
                "POST /api/quotes/sync",
                "GET  /api/trades",
                "POST /api/trades",
                "GET  /api/trades/stats",
                "PATCH/DELETE /api/trades/{id}",
                "GET  /api/watchlist",
                "POST /api/watchlist",
                "DELETE /api/watchlist/{symbol}",
                "GET  /api/stocks/search?q=",
                "POST /api/stocks/refresh",
                "POST /api/jobs/close-review",
                "GET  /api/jobs",
                "GET  /api/reviews",
                "GET  /api/reviews/{date}",
            ],
        }

    @app.get("/health", summary="健康检查")
    def health(request: Request) -> dict[str, Any]:
        conn = connect(settings.db_path)
        try:
            coverage = quote_coverage(conn)
        finally:
            conn.close()
        return {
            "status": "ok",
            "db": str(settings.db_path),
            "coverage": coverage,
            "llm_configured": bool(settings.llm_api_key),
            "llm_model": settings.llm_model if settings.llm_api_key else None,
            "feishu_configured": bool(settings.feishu_webhook_url),
            "scheduler_enabled": settings.scheduler_enabled,
            "scheduled_jobs": describe_jobs(getattr(request.app.state, "scheduler", None)),
        }

    return app


app = create_app()
