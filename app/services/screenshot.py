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
一张交割单里可能有**多只股票**（例如「当日成交」列表），每一行都要带自己的代码和名称。

严格输出 JSON，不要 markdown 代码块，不要任何解释文字：

{
  "symbol": "整张图只有一只股票时才填；多只股票留空字符串",
  "name": "同上，多只股票留空字符串",
  "trades": [
    {
      "symbol": "这一笔的代码：A 股 6 位（601985）；港股 5 位（01810）",
      "name": "这一笔的股票名称",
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
10. 港股 App 的「建仓 / 清仓」分组标题只是持仓周期的分隔线，不是成交，别当成一笔。
11. 交割单有「证券代码 / 证券名称」列时，逐行照抄到 trades[].symbol / trades[].name，不要因为股票多就省掉，
    也不要把不同股票的行合并成一只。第 4 位是 6 位数字（A 股）还是 5 位（港股）按列里的原值判断。"""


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
    """把模型输出归一化成可直接入库的结构，问题记进 warnings。

    一张交割单可能横跨多只股票（「当日成交」列表），所以代码/名称是**逐笔**属性：
    顶层 `symbol` 只在这一张图里只有一只股票时才有意义，逐笔的 `symbol` 优先。
    """
    warnings: list[str] = []
    trades: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    top_symbol = _symbol(raw.get("symbol"))
    top_name = str(raw.get("name") or "").strip()

    rows = raw.get("trades")
    if not isinstance(rows, list):
        rows = []
        warnings.append("模型没有返回 trades 数组")

    hk_amount_converted = False

    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            warnings.append(f"第 {index} 条格式异常，已跳过")
            continue

        symbol = _symbol(row.get("symbol")) or top_symbol
        row_name = str(row.get("name") or "").strip()
        # 单标的截图的名称常写在顶部，逐行没带；多标的时不能这样兜底，否则每行都被套上第一只的名字
        if not row_name and top_name and (not symbol or symbol == top_symbol):
            row_name = top_name
        # 只有名称没有代码的行先留着：路由层还能拿名称反查代码（港股 HK1810 常读丢）
        if not symbol and not row_name:
            warnings.append(f"第 {index} 条既没代码也没名称，已跳过")
            continue
        is_hk = len(symbol) == 5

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
        key = (symbol, side, trade_date, trade_time, round(price, 3), quantity)
        if key in seen:
            warnings.append(f"第 {index} 条与前面的记录重复，已去重")
            continue
        seen.add(key)

        trades.append(
            {
                "symbol": symbol,
                "name": row_name,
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
    trades.sort(key=lambda item: (item["trade_date"], item["trade_time"] or "", item["symbol"]))

    if hk_amount_converted:
        warnings.insert(
            0,
            "港股通交割单的「金额 / 费用」是人民币折算，价格是港币；"
            "这里按 港币成交价 × 数量 记金额，费用原样保留，所以成本和盈亏都是港币口径",
        )

    groups: dict[str, dict[str, Any]] = {}
    for item in trades:
        if not item["symbol"]:
            continue
        group = groups.setdefault(
            item["symbol"], {"symbol": item["symbol"], "name": "", "count": 0}
        )
        group["count"] += 1
        if not group["name"] and item["name"]:
            group["name"] = item["name"]
    symbols = [groups[key] for key in sorted(groups)]

    unresolved = any(not item["symbol"] for item in trades)
    single = symbols[0] if (len(symbols) == 1 and not unresolved) else None
    return {
        "symbol": single["symbol"] if single else "",
        "name": (single["name"] or top_name) if single else "",
        "symbols": symbols,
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

    一张交割单可能多只股票，所以逐笔用自己的 `symbol`；调用方传的 `symbol` 只在逐笔没带时兜底。
    只查库、不写库，供 `POST /api/trades/parse-image` 返回给前端做勾选前的提示。
    """
    from app.services import trades as trade_service

    rows: list[dict[str, Any]] = []
    for item in trades:
        row, matched = trade_service.find_duplicate(
            conn,
            symbol=item.get("symbol") or symbol,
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

    # 逐笔判重漏掉的「拆单/并单」：同一价位拆成几笔，库里是合计的一条
    splits = trade_service.find_split_duplicates(
        conn,
        [{**item, "symbol": item.get("symbol") or symbol} for item in rows],
    )
    for index, target in splits.items():
        if rows[index]["duplicate_of"]:
            continue
        rows[index]["duplicate_of"] = target["id"]
        rows[index]["duplicate_match"] = "split"
    return rows


def import_trades(
    conn,
    *,
    symbol: str | None,
    name: str | None,
    trades: list[dict[str, Any]],
    add_to_watchlist: bool = True,
    skip_duplicates: bool = True,
) -> dict[str, Any]:
    """批量写入交易流水；标的不在自选池时顺手加进去。

    一张交割单可能含多只股票：逐笔的 `symbol` 优先，`symbol` 参数只在单标的截图（或旧客户端）时兜底。
    逐条走 `trade_service.create_trade`，保证和手工录入走同一套校验/时间戳。
    导入前先按「股票+方向+日期+时间+价格+数量」判重：库里已有的成交直接跳过，
    所以同一张交割单重复粘贴不会写出重复流水（`skip_duplicates=False` 可强制写入）。
    """
    from app.services import stock_names
    from app.services import trades as trade_service
    from app.schemas import TradeCreate

    fallback = (symbol or "").strip()
    display: dict[str, str] = {}
    for item in trades:
        code = (item.get("symbol") or fallback).strip()
        if not code:
            raise ValueError("有一笔成交没带股票代码，无法入库")
        row_name = (item.get("name") or (name if code == fallback else "") or "").strip()
        if row_name and not display.get(code):
            display[code] = row_name

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    split_hits: dict[int, dict[str, Any]] = {}
    if skip_duplicates:
        split_hits = trade_service.find_split_duplicates(
            conn,
            [{**item, "symbol": (item.get("symbol") or fallback).strip()} for item in trades],
        )
    for index, item in enumerate(trades):
        code = (item.get("symbol") or fallback).strip()
        if skip_duplicates and index in split_hits:
            skipped.append({"trade": {**item, "symbol": code},
                            "existing_id": split_hits[index]["id"], "match": "split"})
            continue
        if skip_duplicates:
            row, matched = trade_service.find_duplicate(
                conn,
                symbol=code,
                side=item["side"],
                trade_date=item["trade_date"],
                trade_time=item.get("trade_time"),
                price=float(item["price"]),
                quantity=int(item["quantity"]),
            )
            if row:
                skipped.append({"trade": {**item, "symbol": code},
                                "existing_id": row["id"], "match": matched})
                continue
        resolved_name = display.get(code) or stock_names.lookup(conn, code)
        payload = TradeCreate(
            symbol=code,
            name=resolved_name or None,
            side=item["side"],
            trade_date=item["trade_date"],
            trade_time=item.get("trade_time"),
            price=float(item["price"]),
            quantity=int(item["quantity"]),
            fee=float(item.get("fee") or 0),
        )
        created.append(trade_service.create_trade(conn, payload))

    codes = sorted({(item.get("symbol") or fallback).strip() for item in trades})
    added: list[str] = []
    existing = {row["symbol"] for row in trade_service.list_watch(conn)}
    if add_to_watchlist:
        for code in codes:
            if code in existing:
                continue
            watch_name = display.get(code) or stock_names.lookup(conn, code) or None
            trade_service.add_watch(conn, code, watch_name, note="由交割单截图导入")
            added.append(code)

    if len(codes) == 1:
        only = codes[0]
        result_symbol = only
        result_name = display.get(only) or stock_names.lookup(conn, only) or None
    else:
        result_symbol = ""
        result_name = None

    return {
        "symbol": result_symbol,
        "name": result_name,
        "symbols": [
            {
                "symbol": code,
                "name": display.get(code) or stock_names.lookup(conn, code) or None,
                "created": sum(1 for row in created if row["symbol"] == code),
                "skipped": sum(1 for row in skipped if row["trade"]["symbol"] == code),
            }
            for code in codes
        ],
        "created": len(created),
        "ids": [item["id"] for item in created],
        "items": created,
        "skipped": skipped,
        "skipped_count": len(skipped),
        "watchlist_added": bool(added),
        "watchlist_added_symbols": added,
    }
