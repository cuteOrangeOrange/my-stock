"""交割单截图识别：把券商 App 的成交截图转成结构化交易记录。

设计取舍：
- 不做本地 OCR。券商 App 的成交明细是「价格 / 数量 / 金额 / 费用」四列错行排布，
  纯 OCR 出文再写正则，列对齐一崩就全错；直接让多模态模型读版面更稳。
- 复用 review 的模型链（`call_llm_with_provider`）：首选失败自动切备用，
  混元的 thinking 参数也由它统一处理。
- 模型输出的 JSON 一律当脏数据处理：字段缺失、数量为负、日期写成 2026/12/02、
  金额与「价格 × 数量」不一致，都在这里归一化并写进 warnings，交给用户确认。
"""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from typing import Any

from app.config import Settings
from app.services.review import ReviewError, _extract_json, call_llm_with_provider

#: 手机截图一般几百 KB，8MB 足够，再大基本是误传原图
MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_MIME = ("image/png", "image/jpeg", "image/webp")

PROMPT = """这是券商 App 的成交记录 / 交割单截图（可能上方还带有行情报价区域）。

只提取「真实成交明细」，行情报价、五档盘口、当前价、涨跌幅都不算成交。

严格输出 JSON，不要 markdown 代码块，不要任何解释文字：

{
  "symbol": "A 股 6 位数字（601985）；港股 5 位数字（01810）；识别不到就给空字符串",
  "name": "股票名称，识别不到就给空字符串",
  "trades": [
    {
      "side": "buy 或 sell",
      "trade_date": "YYYY-MM-DD",
      "trade_time": "HH:MM:SS，没写时间就留空字符串",
      "price": 9.77,
      "quantity": 2100,
      "fee": 12.52,
      "amount": 20517.0
    }
  ]
}

规则：
1. 买入写 buy，卖出写 sell；数量一律输出正数，不要带负号。
2. price 用明细里精度最高的那个（例如 9.770 就写 9.77）。
3. fee 只取「费用 / 手续费 / 佣金」列；没有这一列就填 0。
4. amount 取「金额」列的原值；没有就填 price × quantity。
5. 一条成交输出一个对象，即使同一天有多笔也要全部列出，不要合并、不要合计。
6. 日期写成 YYYY-MM-DD；截图里只有月日、年份从分组标题（如「2026-11-17 建仓」）推断。
7. 一笔都没识别出来时，trades 返回空数组。
8. 代码优先看顶部标题栏。港股常写成 HK1810 / 1810.HK / 01810，一律输出 5 位数字并左补 0（HK1810 → 01810）；
   A 股（沪 60xxxx / 深 00xxxx、30xxxx）原样输出 6 位。不要把港股写成 6 位或带 HK 前缀。
9. name 原样保留（如「小米集团-W」），不要翻译、不要去掉 -W / -SW 这类标记。
10. 港股 App 的「建仓 / 清仓」分组标题只是持仓周期的分隔线，不是成交，别当成一笔。"""


class ScreenshotError(RuntimeError):
    """截图无法识别（图片不合法、模型失败、没识别到成交）。"""


def _num(value: Any) -> float | None:
    """把 "20,517.00"、"9.770"、"￥9610" 这类脏字符串转成 float。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d.\-]", "", str(value))
    if not text or text in {"-", ".", "-."}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None:
        return None
    return int(round(abs(number)))


def _side(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"buy", "b", "买入", "买", "证券买入", "融资买入"}:
        return "buy"
    if text in {"sell", "s", "卖出", "卖", "证券卖出", "融券卖出"}:
        return "sell"
    if "买" in text:
        return "buy"
    if "卖" in text:
        return "sell"
    return None


def _date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 8:
        candidate = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        try:
            datetime.strptime(candidate, "%Y-%m-%d")
        except ValueError:
            return None
        return candidate
    return None


def _time(value: Any) -> str | None:
    text = str(value or "").strip()
    match = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
    if not match:
        return None
    hour, minute, second = match.group(1), match.group(2), match.group(3)
    result = f"{int(hour):02d}:{minute}"
    return f"{result}:{second}" if second else result


def _symbol(value: Any) -> str:
    """代码归一：A 股 6 位原样，港股一律 5 位（HK1810 / 1810.HK / 1810 → 01810）。

    位数就是市场：6 位 = A 股，5 位 = 港股（见 app/markets.py）。
    """
    text = str(value or "").strip()
    digits = re.sub(r"\D", "", text)
    if not digits:
        return ""
    if "HK" in text.upper():                       # 显式港股标记，优先于位数
        return digits[-5:].zfill(5) if len(digits) <= 5 else digits[:5]
    if len(digits) >= 6:
        return digits[:6]
    if len(digits) == 5:
        return digits
    if len(digits) == 4:
        return digits.zfill(5)
    return ""


def normalize(raw: dict[str, Any]) -> dict[str, Any]:
    """把模型输出归一化成可直接入库的结构，问题记进 warnings。"""
    warnings: list[str] = []
    trades: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    symbol = _symbol(raw.get("symbol"))
    is_hk = len(symbol) == 5
    hk_amount_converted = False

    rows = raw.get("trades")
    if not isinstance(rows, list):
        rows = []
        warnings.append("模型没有返回 trades 数组")

    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            warnings.append(f"第 {index} 条格式异常，已跳过")
            continue

        side = _side(row.get("side"))
        if not side:
            warnings.append(f"第 {index} 条认不出买卖方向，已跳过")
            continue

        trade_date = _date(row.get("trade_date"))
        if not trade_date:
            warnings.append(f"第 {index} 条缺成交日期，已跳过")
            continue

        price = _num(row.get("price"))
        quantity = _int(row.get("quantity"))
        if not price or price <= 0 or not quantity:
            warnings.append(f"第 {index} 条价格/数量缺失，已跳过")
            continue

        fee = _num(row.get("fee")) or 0.0
        if fee < 0:
            fee = 0.0

        amount = _num(row.get("amount"))
        computed = round(price * quantity, 2)
        if is_hk:
            # 港股通交割单的「金额」列是人民币折算（截图里 25.02×4400=110,088 港币，
            # 金额列写 93,486.72，比值就是汇率），和港币价×数量必然不等。
            # 库里的成本和盈亏都按港币算，所以统一用成交价×数量，不当成识别错误。
            if amount is not None and abs(amount - computed) > max(1.0, computed * 0.01):
                hk_amount_converted = True
            amount = computed
        elif amount is None:
            amount = computed
        elif abs(amount - computed) > max(1.0, computed * 0.01):
            warnings.append(
                f"第 {index} 条金额 {amount:,.2f} 与 价格×数量 {computed:,.2f} 不一致，按成交价重算"
            )
            amount = computed

        trade_time = _time(row.get("trade_time"))
        key = (side, trade_date, trade_time, round(price, 3), quantity)
        if key in seen:
            warnings.append(f"第 {index} 条与前面的记录重复，已去重")
            continue
        seen.add(key)

        trades.append(
            {
                "side": side,
                "trade_date": trade_date,
                "trade_time": trade_time,
                "price": round(price, 3),
                "quantity": quantity,
                "fee": round(fee, 2),
                "amount": round(amount, 2),
            }
        )

    # 按成交时间正序，导入后与券商流水顺序一致
    trades.sort(key=lambda item: (item["trade_date"], item["trade_time"] or ""))

    if hk_amount_converted:
        warnings.insert(
            0,
            "港股通交割单的「金额 / 费用」是人民币折算，价格是港币；"
            "这里按 港币成交价 × 数量 记金额，费用原样保留，所以成本和盈亏都是港币口径",
        )

    return {
        "symbol": symbol,
        "name": str(raw.get("name") or "").strip(),
        "trades": trades,
        "warnings": warnings,
    }


def _messages(image_b64: str, mime: str) -> list[dict[str, Any]]:
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{image_b64}"},
                },
            ],
        }
    ]


def parse_screenshot(image_bytes: bytes, mime: str, settings: Settings) -> dict[str, Any]:
    """图片 → {symbol, name, trades[], warnings[], engine}。"""
    if not image_bytes:
        raise ScreenshotError("图片是空的")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ScreenshotError(
            f"图片 {len(image_bytes) / 1024 / 1024:.1f}MB，超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB 上限"
        )
    if mime not in ALLOWED_MIME:
        raise ScreenshotError(f"不支持的图片格式 {mime}，请用 PNG / JPEG / WebP")

    image_b64 = base64.b64encode(image_bytes).decode()
    try:
        text, provider = call_llm_with_provider(_messages(image_b64, mime), settings)
    except ReviewError as exc:
        raise ScreenshotError(f"模型识别失败：{exc}") from exc

    try:
        raw = _extract_json(text)
    except (ReviewError, json.JSONDecodeError) as exc:  # noqa: PERF203 - 两种解析失败都要转成 422
        raise ScreenshotError(f"模型没有返回可解析的 JSON：{text[:200]}") from exc

    result = normalize(raw)
    result["engine"] = provider.label
    if not result["trades"]:
        raise ScreenshotError(
            "没在截图里找到成交记录（只看到行情报价，或图片太模糊）；"
            "请截包含「买入/卖出 + 价格 + 数量」的明细部分"
        )
    return result


def annotate_duplicates(conn, symbol: str, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给识别出的每一笔打上 `duplicate_of`（命中库里已有成交时是那条的 id）。

    只查库、不写库，供 `POST /api/trades/parse-image` 返回给前端做勾选前的提示。
    """
    from app.services import trades as trade_service

    rows: list[dict[str, Any]] = []
    for item in trades:
        row, matched = trade_service.find_duplicate(
            conn,
            symbol=symbol,
            side=item["side"],
            trade_date=item["trade_date"],
            trade_time=item.get("trade_time"),
            price=float(item["price"]),
            quantity=int(item["quantity"]),
        )
        rows.append(
            {
                **item,
                "duplicate_of": row["id"] if row else None,
                "duplicate_match": matched or None,
            }
        )
    return rows


def import_trades(
    conn,
    *,
    symbol: str,
    name: str | None,
    trades: list[dict[str, Any]],
    add_to_watchlist: bool = True,
    skip_duplicates: bool = True,
) -> dict[str, Any]:
    """批量写入交易流水；标的不在自选池时顺手加进去。

    逐条走 `trade_service.create_trade`，保证和手工录入走同一套校验/时间戳。
    导入前先按「股票+方向+日期+时间+价格+数量」判重：库里已有的成交直接跳过，
    所以同一张交割单重复粘贴不会写出重复流水（`skip_duplicates=False` 可强制写入）。
    """
    from app.services import stock_names
    from app.services import trades as trade_service
    from app.schemas import TradeCreate

    display_name = (name or "").strip() or stock_names.lookup(conn, symbol)
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for item in trades:
        if skip_duplicates:
            row, matched = trade_service.find_duplicate(
                conn,
                symbol=symbol,
                side=item["side"],
                trade_date=item["trade_date"],
                trade_time=item.get("trade_time"),
                price=float(item["price"]),
                quantity=int(item["quantity"]),
            )
            if row:
                skipped.append({"trade": item, "existing_id": row["id"], "match": matched})
                continue
        payload = TradeCreate(
            symbol=symbol,
            name=display_name or None,
            side=item["side"],
            trade_date=item["trade_date"],
            trade_time=item.get("trade_time"),
            price=float(item["price"]),
            quantity=int(item["quantity"]),
            fee=float(item.get("fee") or 0),
        )
        created.append(trade_service.create_trade(conn, payload))

    watchlist_added = False
    existing = {row["symbol"] for row in trade_service.list_watch(conn)}
    if add_to_watchlist and symbol not in existing:
        trade_service.add_watch(conn, symbol, display_name or None, note="由交割单截图导入")
        watchlist_added = True

    return {
        "symbol": symbol,
        "name": display_name or None,
        "created": len(created),
        "ids": [item["id"] for item in created],
        "items": created,
        "skipped": skipped,
        "skipped_count": len(skipped),
        "watchlist_added": watchlist_added,
    }
