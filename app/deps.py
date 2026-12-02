"""FastAPI 依赖：配置、数据库连接、可选鉴权。"""

from __future__ import annotations

import sqlite3
from typing import Iterator

from fastapi import Header, HTTPException, Request

from app.config import Settings
from app.db import connect


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """每请求一条连接。

    这里不做只读连接（mode=ro）：WAL 库在只读句柄下遇到 -wal 需要恢复时会报
    "attempt to write a readonly database"，本服务读多写少，用普通连接 + 只发 SELECT 更稳。
    """
    conn = connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_token(request: Request, x_api_token: str | None = Header(default=None, alias="X-API-Token")) -> None:
    """只在配置了 API_TOKEN 时校验写接口，本地开发默认放行。"""
    expected = request.app.state.settings.api_token
    if not expected:
        return
    if x_api_token != expected:
        raise HTTPException(status_code=401, detail="无效的 X-API-Token")
