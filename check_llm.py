"""大模型连通性自检：把 .env 里配的模型链逐个打一遍，告诉你能不能通、最终会用谁。

用法（在项目根目录）：
    .venv/bin/python check_llm.py

- 按「首选 → 备用」顺序各发一个极小的请求，互不影响；
- 会打印实际请求地址（最常见的坑是 base_url 多写了 /chat/completions）；
- 不写数据库、不影响看板。
"""

from __future__ import annotations

import sys
import time

import httpx

from app.config import Settings
from app.services.review import LLMProvider, iter_providers

HINTS = {
    400: "请求体被拒，多与模型名或参数不兼容有关。",
    401: "key 无效或已过期。去服务商后台重新复制完整 key（注意别漏字符）。",
    402: "余额不足，或该模型未在控制台开通（腾讯 TokenHub 常见）。",
    403: "key 没有该模型的权限，或账号被限制。",
    404: "模型名或地址不对：①base_url 是否写到 /v1 或 /v3 为止；②model 是否是服务商支持的完整名字（火山方舟要填接入点 ID，形如 ep-2024xxxx-xxxxx；混元要填 hunyuan-turbos-latest 这类模型 ID）。",
    422: "参数被服务端拒绝，多为模型名不存在，或该模型不支持 max_tokens 取值。",
    429: "被限流或额度用尽。等一会重试，或换模型 / 换 key。",
    500: "服务商内部错误，稍后重试。",
    502: "服务商网关异常，稍后重试。",
    503: "服务不可用，稍后重试。",
}


def mask(key: str | None) -> str:
    if not key:
        return "（空）"
    return f"{key[:6]}…{key[-4:]}" if len(key) > 12 else "***"


def probe(provider: LLMProvider, settings: Settings) -> tuple[bool, str]:
    """给一个端点发最小请求，返回 (是否可用, 一句话说明)。"""
    base = provider.base_url.rstrip("/")
    url = provider.endpoint()
    print(f"  请求地址: POST {url}")
    if base.endswith("/chat/completions"):
        return False, (
            "base_url 结尾多了 /chat/completions，实际拼成了 "
            f"{url}；请改成到 /v1（方舟是 /v3）为止"
        )

    payload = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": "只回一个字：好"},
            {"role": "user", "content": "连通性测试"},
        ],
        "temperature": 0,
        # 推理型模型（hy3 / R1）会先写思考过程，给 16 个 token 会只拿到空 content
        "max_tokens": 256,
    }
    headers = {
        "Authorization": f"Bearer {provider.api_key}",
        "Content-Type": "application/json",
    }
    if "openrouter" in provider.base_url:
        headers["HTTP-Referer"] = "http://localhost"
        headers["X-Title"] = "my-stock check"

    started = time.time()
    try:
        with httpx.Client(timeout=settings.llm_timeout) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException:
        return False, f"{settings.llm_timeout}s 内无响应：检查网络 / 代理，或把 LLM_TIMEOUT 调大"
    except httpx.HTTPError as exc:
        return False, f"网络层失败：{exc}（检查 base_url 拼写、本机能否访问外网）"

    elapsed = time.time() - started
    print(f"  HTTP {response.status_code} · 耗时 {elapsed:.2f}s")

    if response.status_code >= 400:
        print(f"  响应: {response.text[:300]}")
        return False, f"HTTP {response.status_code} —— {HINTS.get(response.status_code, '对照服务商文档检查 base_url / model')}"

    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        print(f"  响应: {response.text[:300]}")
        return False, "返回结构不是 OpenAI 兼容格式，这个地址不是 /v1/chat/completions 风格"

    usage = data.get("usage") or {}
    tokens = f" · tokens {usage.get('prompt_tokens')}/{usage.get('completion_tokens')}" if usage else ""
    if not content.strip():
        return True, (
            f"通（HTTP 200）· {elapsed:.2f}s · 但正文为空：推理模型把 256 个 token 都花在思考过程上了，"
            "实际调用用 LLM_MAX_TOKENS，不受影响"
        )
    return True, f"通 · {elapsed:.2f}s · 回复 {content.strip()[:30]!r}{tokens}"


def main() -> int:
    settings = Settings.from_env()
    providers = iter_providers(settings)

    print("=" * 68)
    print("模型链配置（按调用顺序）")
    print("=" * 68)
    if not providers:
        print("两个位置都没配 key：LLM_API_KEY 与 LLM_FALLBACK_API_KEY 都是空的。")
        print("打开项目根目录的 .env，至少把首选那组填上（key + base_url + model）。")
        print("注意：改完 .env 必须重启 uvicorn 才生效（Settings 有 lru_cache 缓存）。")
        return 1

    for index, provider in enumerate(providers, start=1):
        role = "首选" if index == 1 else "备用"
        print(f"[{index}] {role} · {provider.name}")
        print(f"    model     : {provider.model}")
        print(f"    base_url  : {provider.base_url}")
        print(f"    api_key   : {mask(provider.api_key)}")
    print(f"超时 {settings.llm_timeout}s · 单端点重试 {settings.llm_max_retries} 次")
    print()

    results: list[tuple[LLMProvider, bool, str]] = []
    for index, provider in enumerate(providers, start=1):
        role = "首选" if index == 1 else "备用"
        print("-" * 68)
        print(f"测试 {role} {provider.name}（{provider.model}）")
        ok, note = probe(provider, settings)
        print(f"  {'✓' if ok else '✗'} {note}")
        results.append((provider, ok, note))
        print()

    print("=" * 68)
    live = [item for item in results if item[1]]
    if not live:
        print("✗ 全部不可用。看上面每条的具体原因，逐条改 .env 后重新运行。")
        return 1

    winner = live[0][0]
    print(f"✓ 实际会使用：{winner.name}（{winner.model}）")
    if results[0][1]:
        print("  首选正常，备用暂时用不到（只会在首选失败时兜底）。")
    else:
        print("  首选不可用，调用时会自动落到备用，功能不受影响，但建议把首选修好。")
    print()
    print("下一步：重启 uvicorn → 点看板「✦ AI 诊断」，或")
    print("  curl 'localhost:8000/api/analyze/688049?refresh=true'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
