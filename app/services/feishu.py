"""飞书自定义机器人 Webhook：交互卡片 + 签名校验 + 失败重试。

卡片的元素数量与单块文本长度都有上限，长复盘会按段落切块，
避免"内容超长"被飞书静默丢弃。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.services.review import ReviewResult

logger = logging.getLogger(__name__)

MAX_ELEMENT_CHARS = 3000
#: 卡片正文 element 数量上限（飞书上限约 50，留出余量）
MAX_ELEMENTS = 20


class FeishuError(RuntimeError):
    pass


def gen_sign(secret: str, timestamp: int | None = None) -> tuple[str, str]:
    """飞书签名：以 "{timestamp}\\n{secret}" 为密钥，对空串做 HMAC-SHA256 再 base64。"""
    ts = str(timestamp or int(time.time()))
    string_to_sign = f"{ts}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return ts, base64.b64encode(digest).decode("utf-8")


def _chunk(text: str, size: int = MAX_ELEMENT_CHARS) -> list[str]:
    """按行切分长文本，尽量不切断语义。"""
    if len(text) <= size:
        return [text]
    chunks, buffer = [], ""
    for line in text.splitlines(keepends=True):
        if len(buffer) + len(line) > size and buffer:
            chunks.append(buffer)
            buffer = ""
        buffer += line
    if buffer:
        chunks.append(buffer)
    return chunks


def build_card(result: ReviewResult, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = result.payload
    template = {"强势": "green", "弱势": "red", "震荡": "blue"}.get(payload.market_tone, "blue")

    elements: list[dict[str, Any]] = []
    for chunk in _chunk(result.markdown)[:MAX_ELEMENTS - 2]:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": chunk}})

    elements.append({"tag": "hr"})

    meta_bits = [f"模型 `{result.model}`"]
    if stats:
        overview = stats.get("overview", {})
        meta_bits.append(f"近30日 {overview.get('trade_count', 0)} 笔")
        meta_bits.append(f"已实现 {overview.get('realized_pnl', 0)}")
    if result.degraded:
        meta_bits.append("**降级摘要**（模型不可用）")
    elements.append({
        "tag": "note",
        "elements": [{"tag": "plain_text", "content": " · ".join(meta_bits)}],
    })

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": f"收盘复盘 · {result.trade_date}"},
            },
            "elements": elements[:MAX_ELEMENTS],
        },
    }


def build_text(result: ReviewResult) -> dict[str, Any]:
    return {"msg_type": "text", "content": {"text": f"收盘复盘 {result.trade_date}\n{result.markdown}"}}


def _post(payload: dict[str, Any], settings: Settings) -> dict[str, Any]:
    if not settings.feishu_webhook_url:
        raise FeishuError("未配置 FEISHU_WEBHOOK_URL")

    body = dict(payload)
    if settings.feishu_webhook_secret:
        timestamp, sign = gen_sign(settings.feishu_webhook_secret)
        body["timestamp"] = timestamp
        body["sign"] = sign

    with httpx.Client(timeout=settings.feishu_timeout) as client:
        response = client.post(settings.feishu_webhook_url, json=body)

    if response.status_code >= 400:
        raise FeishuError(f"HTTP {response.status_code}: {response.text[:300]}")

    try:
        data = response.json()
    except ValueError as exc:
        raise FeishuError(f"响应不是 JSON: {response.text[:300]}") from exc

    code = data.get("code", data.get("StatusCode", 0))
    if code not in (0, None):
        raise FeishuError(f"飞书返回错误 code={code}: {data.get('msg') or data.get('StatusMessage')}")
    return data


def notify_review(result: ReviewResult, settings: Settings, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """优先发卡片，卡片失败降级为纯文本，两次都失败才抛错。"""
    try:
        return _post(build_card(result, stats), settings)
    except (httpx.HTTPError, FeishuError) as exc:
        logger.warning("卡片发送失败，降级为纯文本: %s", exc)
        return _post(build_text(result), settings)


def send_text(text: str, settings: Settings) -> dict[str, Any]:
    return _post({"msg_type": "text", "content": {"text": text}}, settings)
