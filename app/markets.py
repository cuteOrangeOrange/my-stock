"""市场判定：A 股 6 位数字代码，港股 5 位数字代码。

放在这里而不是散在 routers/services 各写一遍，是因为「代码长度 = 市场」
这条约定被 quotes / trades / diagnose / watchlist / 采集器同时依赖，
改一处漏一处就会出现「能加自选但拉不到行情」这类不一致。
"""

from __future__ import annotations

A_SHARE = "cn"
HONG_KONG = "hk"


def normalize_code(value: object) -> str:
    """只保留数字：'hk00700' / '00700.HK' / 700 -> '00700'，'600519' 原样。"""
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits


def is_hk(value: object) -> bool:
    return len(normalize_code(value)) == 5


def is_a_share(value: object) -> bool:
    return len(normalize_code(value)) == 6


def market_of(value: object) -> str | None:
    """5 位 -> 港股，6 位 -> A 股，其余 None（非法代码）。"""
    code = normalize_code(value)
    if len(code) == 5:
        return HONG_KONG
    if len(code) == 6:
        return A_SHARE
    return None


def label(value: object) -> str:
    market = market_of(value)
    return "港股" if market == HONG_KONG else ("A股" if market == A_SHARE else "未知")
