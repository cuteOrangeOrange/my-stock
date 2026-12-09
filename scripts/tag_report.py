#!/usr/bin/env python3
"""按「买入逻辑标签」复盘战绩：每套战法打了几次、胜率多少、盈亏比多少。

用法：
    python scripts/tag_report.py                 # 直接看表
    python scripts/tag_report.py --start 2026-11-01
    python scripts/tag_report.py --json          # 给别的脚本吃
    python scripts/tag_report.py --csv tag.csv   # 导出 CSV 用 Excel 画图

口径和 API 完全一致（都走 `app.services.tag_stats`），所以脚本里看到的就是看板上的：
    - 按买入时勾的标签归因，卖出时勾的标签不参与；
    - 一笔卖出平掉多个买入批次时按「卖出×标签」合并计 1 次；
    - 一笔买入带多个标签会在多个战法里各算一次，各标签盈亏相加 ≠ 账户总盈亏；
    - 未平仓只计笔数与成本，不参与胜率。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db import connect  # noqa: E402
from app.services import tag_stats  # noqa: E402


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _money(value: float | None) -> str:
    return "—" if value is None else f"{value:+,.2f}"


def _num(value: float | None, digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def row_label(item: dict) -> str:
    """兜底组也带上「默认」字样，免得和真的手打标签混淆。"""
    return f"{item['tag']}（默认）" if item["tag"] == tag_stats.UNTAGGED else item["tag"]


def _print_table(result: dict, *, dump_untagged: bool) -> None:
    tags = result["tags"]
    overview = result["overview"]

    print(
        f"按买入标签复盘  区间 {result['range']['start'] or '全部'} ~ {result['range']['end'] or '全部'}"
        f"  |  买入 {overview['buy_count']} 笔，其中打了标签 {overview['tagged_buy_count']} 笔"
        f"（覆盖 {_pct(overview['tag_coverage'])}），"
        f"平仓 {overview['closed_count']} 次、可归因 {overview.get('tagged_closed_count', 0)} 次"
    )
    if not tags:
        print("\n还没有任何带标签的买入，去表单里勾「买入逻辑归因」后再回来看。")
        return

    header = (
        f"{'战法':<14}{'买入':>5}{'平仓':>5}{'胜':>4}{'负':>4}"
        f"{'胜率':>8}{'盈亏比':>8}{'平均盈亏':>10}{'累计':>12}{'均涨跌':>8}{'持仓天':>7}"
    )
    print("\n" + header)
    print("-" * len(header.encode("gbk", errors="ignore")) if sys.platform == "win32" else "-" * 92)
    for item in tags:
        flag = " *小样本" if item["small_sample"] else ""
        print(
            f"{item['tag']:<14}{item['buy_count']:>5}{item['closed_count']:>5}"
            f"{item['wins']:>4}{item['losses']:>4}"
            f"{_pct(item['win_rate']):>8}{_num(item['payoff_ratio']):>8}"
            f"{_money(item['avg_pnl']):>10}{_money(item['total_pnl']):>12}"
            f"{_num(item['avg_pnl_pct']):>8}{_num(item['avg_hold_days'], 1):>7}"
            f"{flag}"
        )

    if dump_untagged and result["untagged"]:
        item = result["untagged"]
        print(
            f"\n{row_label(item)}：买入 {item['buy_count']} 笔，平仓 {item['closed_count']} 次，"
            f"胜率 {_pct(item['win_rate'])}，累计 {_money(item['total_pnl'])}"
            "  ← 没打标签的买入默认落在这一组"
        )

    if any(item["small_sample"] for item in tags):
        print(f"\n* 平仓不足 {tag_stats.MIN_SAMPLE} 次，胜率只能当参考，别据此加仓。")
    print(f"\n口径：{result['params']['note']}")


def _write_csv(path: Path, result: dict) -> None:
    fields = [
        "tag", "buy_count", "closed_count", "wins", "losses", "win_rate",
        "payoff_ratio", "profit_factor", "avg_pnl", "total_pnl", "avg_pnl_pct",
        "avg_win", "avg_loss", "avg_hold_days", "open_count", "open_cost", "last_sell_date",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for item in result["tags"]:
            writer.writerow({key: item.get(key) for key in fields})
    print(f"已写入 {path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="按买入逻辑标签统计胜率与盈亏比")
    parser.add_argument("--db", default=None, help="SQLite 路径，默认用 .env 里的 DB_PATH")
    parser.add_argument("--start", default=None, help="起始日期 YYYY-MM-DD（含）")
    parser.add_argument("--end", default=None, help="结束日期 YYYY-MM-DD（含）")
    parser.add_argument("--json", action="store_true", help="输出 JSON，不打印表格")
    parser.add_argument("--csv", default=None, help="导出 CSV 路径")
    parser.add_argument("--hide-untagged", action="store_true", help="不打印「投机」（没打标签的默认组）")
    args = parser.parse_args()

    db_path = Path(args.db).expanduser() if args.db else get_settings().db_path
    if not db_path.exists():
        print(f"库不存在：{db_path}", file=sys.stderr)
        return 1

    conn = connect(db_path)
    try:
        result = tag_stats.summarize(conn, start=args.start, end=args.end)
    finally:
        conn.close()

    if args.csv:
        _write_csv(Path(args.csv).expanduser(), result)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_table(result, dump_untagged=not args.hide_untagged)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
