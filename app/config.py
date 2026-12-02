"""配置：全部来自环境变量 / .env，测试时可通过 create_app(settings=...) 注入。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

TRUE_VALUES = {"1", "true", "yes", "y", "on"}


def load_dotenv(path: Path | None = None) -> None:
    """极简 .env 解析：只支持 KEY=VALUE 与 # 注释，不覆盖已存在的环境变量。"""
    env_file = path or (BASE_DIR / ".env")
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _get(key: str, default: str | None = None) -> str | None:
    value = os.environ.get(key)
    return value if value not in (None, "") else default


def _get_int(key: str, default: int) -> int:
    try:
        return int(_get(key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _get_float(key: str, default: float) -> float:
    try:
        return float(_get(key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _get_bool(key: str, default: bool = False) -> bool:
    raw = _get(key)
    if raw is None:
        return default
    return raw.strip().lower() in TRUE_VALUES


def _parse_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.replace("，", ",").split(",") if item.strip()]


def _parse_symbols(raw: str | None) -> list[str]:
    if not raw:
        return []
    out = []
    for chunk in raw.replace("，", ",").split(","):
        token = chunk.strip()
        if not token:
            continue
        digits = "".join(ch for ch in token if ch.isdigit())
        if len(digits) == 6:
            out.append(digits)
    return out


@dataclass(frozen=True)
class Settings:
    # 基础
    db_path: Path = BASE_DIR / "data" / "ashare.db"
    app_name: str = "my-stock API"
    timezone: str = "Asia/Shanghai"
    api_token: str | None = None          # 设置后写接口需带 X-API-Token

    # 大模型（OpenAI 兼容协议）。支持多源兜底：首选失败自动切备用。
    llm_provider: str = "primary"
    llm_api_key: str | None = None
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model: str = "openai/gpt-4o-mini"
    llm_timeout: float = 90.0
    llm_temperature: float = 0.3
    llm_max_tokens: int = 4000
    llm_thinking: str = "auto"      # auto / disabled：混元 hy3、hy4 默认带思考过程
    llm_max_retries: int = 3

    # 备用模型（密钥留空 = 不启用兜底，只用首选）
    llm_fallback_provider: str = "fallback"
    llm_fallback_api_key: str | None = None
    llm_fallback_base_url: str | None = None
    llm_fallback_model: str | None = None

    # 飞书自定义机器人
    feishu_webhook_url: str | None = None
    feishu_webhook_secret: str | None = None
    feishu_timeout: float = 10.0

    # 调度
    scheduler_enabled: bool = False
    sync_hour: int = 15
    sync_minute: int = 35
    review_enabled: bool = True

    # 股票池兜底（watchlist 为空时使用）
    symbols: list[str] = field(default_factory=list)
    review_lookback_days: int = 5
    sync_adjust: str = ""                 # '' / 'qfq' / 'hfq'
    sync_sources: tuple[str, ...] = ("em", "sina", "tx")   # 取数源降级顺序
    sync_cutoff: str = "15:05"            # 此时刻前同步会跳过当天（不写盘中半根日线）
    allow_intraday_sync: bool = False     # True = 允许写入盘中数据

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            db_path=Path(_get("DB_PATH", str(BASE_DIR / "data" / "ashare.db"))).expanduser(),
            app_name=_get("APP_NAME", "my-stock API") or "my-stock API",
            timezone=_get("TZ_NAME", "Asia/Shanghai") or "Asia/Shanghai",
            api_token=_get("API_TOKEN"),
            llm_provider=_get("LLM_PROVIDER", "primary") or "primary",
            llm_api_key=_get("LLM_API_KEY"),
            llm_base_url=_get("LLM_BASE_URL", "https://openrouter.ai/api/v1") or "",
            llm_model=_get("LLM_MODEL", "openai/gpt-4o-mini") or "openai/gpt-4o-mini",
            llm_timeout=_get_float("LLM_TIMEOUT", 90.0),
            llm_temperature=_get_float("LLM_TEMPERATURE", 0.3),
            llm_max_tokens=_get_int("LLM_MAX_TOKENS", 4000),
            llm_thinking=(_get("LLM_THINKING", "auto") or "auto").lower(),
            llm_max_retries=_get_int("LLM_MAX_RETRIES", 3),
            llm_fallback_provider=_get("LLM_FALLBACK_PROVIDER", "fallback") or "fallback",
            llm_fallback_api_key=_get("LLM_FALLBACK_API_KEY"),
            llm_fallback_base_url=_get("LLM_FALLBACK_BASE_URL"),
            llm_fallback_model=_get("LLM_FALLBACK_MODEL"),
            feishu_webhook_url=_get("FEISHU_WEBHOOK_URL"),
            feishu_webhook_secret=_get("FEISHU_WEBHOOK_SECRET"),
            feishu_timeout=_get_float("FEISHU_TIMEOUT", 10.0),
            scheduler_enabled=_get_bool("SCHEDULER_ENABLED", False),
            sync_hour=_get_int("SYNC_HOUR", 15),
            sync_minute=_get_int("SYNC_MINUTE", 35),
            review_enabled=_get_bool("REVIEW_ENABLED", True),
            symbols=_parse_symbols(_get("SYMBOLS")),
            review_lookback_days=_get_int("REVIEW_LOOKBACK_DAYS", 5),
            sync_adjust=_get("SYNC_ADJUST", "") or "",
            sync_sources=tuple(_parse_list(_get("SYNC_SOURCES", "em,sina,tx")))
            or ("em", "sina", "tx"),
            sync_cutoff=_get("SYNC_CUTOFF", "15:05") or "15:05",
            allow_intraday_sync=_get_bool("ALLOW_INTRADAY_SYNC", False),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
