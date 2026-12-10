"""确定性自测：用假数据源验证 重试 / 断点增量 / UPSERT 幂等 / updated_at 守卫 / 故障隔离。

全程不访问网络：
    python test_fetch_a_share_daily.py
"""
import sqlite3
import sys
import tempfile
from pathlib import Path
from datetime import datetime, timedelta

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import fetch_a_share_daily as m
import pandas as pd

m.logger.setLevel(50)  # 静音

DB = str(Path(tempfile.gettempdir()) / "ashare_unit.db")
for suffix in ("", "-wal", "-shm"):
    try:
        import os; os.remove(DB + suffix)
    except FileNotFoundError:
        pass


def fake_frame(symbol, start, end, rows=3):
    """按 requested start 生成 rows 天的假行情，日期从 start 起。"""
    d0 = pd.to_datetime(start)
    days = [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(rows)]
    return pd.DataFrame({
        "日期": days,
        "股票代码": [symbol] * rows,
        "开盘": [10.0 + i for i in range(rows)],
        "收盘": [11.0 + i for i in range(rows)],
        "最高": [12.0 + i for i in range(rows)],
        "最低": [9.0 + i for i in range(rows)],
        "成交量": [1000 + i for i in range(rows)],
        "成交额": [1e6 + i for i in range(rows)],
        "振幅": [2.0] * rows,
        "涨跌幅": [1.0] * rows,
        "涨跌额": [0.5] * rows,
        "换手率": [0.3] * rows,
    })


checks = []
def check(name, cond, detail=""):
    checks.append((name, cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def run(symbols, cfg, fetcher=None):
    calls = []
    def counting_fetch(*a, **kw):
        calls.append((a, kw))
        return fetcher(*a, **kw) if fetcher else None
    original = m.fetch_daily
    m.fetch_daily = counting_fetch
    conn = m.connect(m.Path(DB))
    try:
        results = []
        for s in symbols:
            try:
                results.append(m.sync_symbol(conn, s, cfg))
            except Exception as e:
                results.append(m.SyncResult(s, "error", 0, "", "", str(e)))
    finally:
        m.fetch_daily = original
        conn.close()
    return results, calls


cfg = m.SyncConfig(db_path=m.Path(DB), start_date="20240101", end_date="20241231",
                   retries=4, base_delay=0.01, sleep_between=0, adjust="")

# 1) 前两次抛异常，第三次成功 -> 只是重试，不算失败
state = {"n": 0}
def flaky(symbol, start, end, **kw):
    state["n"] += 1
    if state["n"] < 3:
        raise ConnectionError("模拟连接中断")
    return fake_frame(symbol, start, end)
res, calls = run(["600519"], cfg, flaky)
check("重试后成功", res[0].status == "ok" and state["n"] == 3, f"尝试{state['n']}次")

# 2) 幂等：同数据再跑一遍，行数不变
def stable(symbol, start, end, **kw):
    return fake_frame(symbol, "20240101", end)
before = sqlite3.connect(DB).execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
res, _ = run(["600519"], m.SyncConfig(db_path=m.Path(DB), start_date="20240101",
             end_date="20241231", retries=2, base_delay=0.01, adjust="", full_refresh=True), stable)
after = sqlite3.connect(DB).execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
check("UPSERT 幂等", before == after == 3, f"{before}->{after}")

# 3) 断点增量：本地最新 2024-01-03，应只请求 20240104 起
res, calls = run(["600519"], m.SyncConfig(db_path=m.Path(DB), start_date="20240101",
                 end_date="20241231", retries=2, base_delay=0.01, adjust=""), stable)
req_start = calls[0][1].get("start_date") or calls[0][0][1]
check("断点增量起点", req_start == "20240104", f"start_date={req_start}")

# 4) 全部重试耗尽 -> 该只 error，其余股票照常完成
def broken(symbol, **kw):
    raise TimeoutError("模拟超时")
def half(symbol, start, end, **kw):
    if symbol == "000002":
        raise RuntimeError("模拟上游 500")
    return fake_frame(symbol, start, end)
res, _ = run(["000002", "600000"], m.SyncConfig(db_path=m.Path(DB), start_date="20240101",
             end_date="20241231", retries=2, base_delay=0.01, adjust=""), half)
check("故障隔离", res[0].status == "error" and res[1].status == "ok",
      f"{res[0].status},{res[1].status}")

# 5) updated_at 守卫：旧快照不得覆盖新快照
conn = m.connect(m.Path(DB))
conn.execute("UPDATE stock_daily SET close=999.0, updated_at='2099-01-01' "
             "WHERE symbol='600519' AND trade_date='2024-01-01'")
conn.commit()
m.upsert_rows(conn, [("600519", "2024-01-01", "", 10.0, 11.0, 12.0, 5.0,
                      1000, 1e6, 2.0, 1.0, 0.5, 0.3, "2020-01-01T00:00:00")])
val = conn.execute("SELECT close FROM stock_daily WHERE symbol='600519' AND trade_date='2024-01-01'").fetchone()[0]
check("旧数据不回滚新数据", val == 999.0, f"close={val}")
# 反向：库内是旧快照，新快照应覆盖
conn.execute("UPDATE stock_daily SET updated_at='2020-01-01T00:00:00' "
             "WHERE symbol='600519' AND trade_date='2024-01-01'")
conn.commit()
m.upsert_rows(conn, [("600519", "2024-01-01", "", 10.0, 11.0, 12.0, 7.5,
                      1000, 1e6, 2.0, 1.0, 0.5, 0.3, "2026-01-01T00:00:00")])
val = conn.execute("SELECT close FROM stock_daily WHERE symbol='600519' AND trade_date='2024-01-01'").fetchone()[0]
check("新数据可覆盖", val == 7.5, f"close={val}")
conn.close()

# 6) 代码清洗 & 日期格式兼容
check("代码归一化", m.normalize_symbols(["sh600519", "600519.SH", " 600519 ", "000001"])
      == ["600519", "000001"])
frame = pd.DataFrame({"日期": ["20240102"], "开盘": [1], "收盘": [2], "最高": [3],
                      "最低": [0.5], "成交量": ["1234"], "成交额": [1.0],
                      "振幅": [1], "涨跌幅": [1], "涨跌额": [1], "换手率": [1]})
rows = m.normalize_frame(frame, "600519", "", "now")
check("YYYYMMDD 日期转换", rows[0][1] == "2024-01-02", rows[0][1])

# 7) 空表不算脏数据
check("空结果不写库", m.normalize_frame(pd.DataFrame(), "600519", "", "now") == [])

# 8) 缺收盘价的脏行被丢弃
dirty = pd.DataFrame({"日期": ["2024-01-02", "2024-01-03"], "收盘": [None, 10.0]})
check("脏行被过滤", len(m.normalize_frame(dirty, "600519", "", "now")) == 1)

# 9) 多源兜底：前缀映射
check("代码加市场前缀",
      [m.symbol_with_prefix(s) for s in ("600519", "000001", "300750", "688981", "830799")]
      == ["sh600519", "sz000001", "sz300750", "sh688981", "bj830799"])
# ETF / LOF 不能掉进 bj：58xxxx 是沪市科创板 ETF，159xxx 是深市 ETF
check("ETF 前缀不给 bj",
      [m.symbol_with_prefix(s) for s in ("588210", "510300", "512880", "159915", "161725")]
      == ["sh588210", "sh510300", "sh512880", "sz159915", "sz161725"])
check("ETF 识别", all(m.is_fund(s) for s in ("588210", "510300", "159915"))
      and not any(m.is_fund(s) for s in ("600519", "002379", "830799")))
check("源列表解析", m.parse_sources("sina, EM ,tx") == ("sina", "em", "tx")
      and m.parse_sources("") == m.DEFAULT_SOURCES)

# 10) 新浪/腾讯口径 -> 东财口径：量（股->手）、换手率（小数->%）、涨跌现算
sina_like = pd.DataFrame({
    "date": ["2024-01-02", "2024-01-03"],
    "open": [10.0, 10.5], "high": [11.0, 11.5], "low": [9.5, 10.0],
    "close": [10.0, 11.0],
    "volume": [1_000_000.0, 2_000_000.0],       # 股
    "amount": [1e7, 2e7],
    "outstanding_share": [1e9, 1e9],
    "turnover": [0.001, 0.002],                 # 小数
})
canon = m.to_canonical(sina_like)
check("成交量 股->手", list(canon["volume"]) == [10_000.0, 20_000.0], str(list(canon["volume"])))
check("换手率 小数->%", list(canon["turnover"]) == [0.1, 0.2], str(list(canon["turnover"])))
check("涨跌幅现算", canon["pct_change"].iloc[1] == 10.0, str(canon["pct_change"].iloc[1]))
check("振幅现算", canon["amplitude"].iloc[1] == 15.0, str(canon["amplitude"].iloc[1]))
check("窗口首行留空不写 0",
      pd.isna(canon["pct_change"].iloc[0]) and pd.isna(canon["change"].iloc[0]))
rows = m.normalize_frame(canon, "600519", "", "now")
check("流通股列不污染入库", len(rows) == 2 and rows[1][7] == 20_000, str(rows[1][7]))

# 10b) 防御性裁剪：万一某个源无视 start/end 吐全历史，本地兜住
_full_history = pd.DataFrame({
    "trade_date": ["2011-06-30", "2024-01-02", "2024-01-03", "2024-01-04", "2026-12-01"],
    "open": [10.0, 10.0, 10.5, 11.0, 12.0],
    "high": [10.5, 11.0, 11.5, 12.0, 12.5],
    "low": [9.5, 9.5, 10.0, 10.5, 11.5],
    "close": [10.0, 10.0, 11.0, 11.5, 12.0],
    "volume": [500_000.0, 1_000_000.0, 2_000_000.0, 1_500_000.0, 800_000.0],
    "amount": [5e6, 1e7, 2e7, 1.5e7, 8e6],
    "turnover": [0.0005, 0.001, 0.002, 0.0015, 0.0008],
})


def _fake_sina(symbol, **kwargs):
    """模拟某个源吃下 start_date/end_date 却仍然返回全部历史。"""
    return _full_history.copy()


_real_resolve_sina = m._resolve_sina_func
m._resolve_sina_func = lambda ak: _fake_sina
try:
    one = m._fetch_sina("600519", "20240104", "20240110", "", "daily")
    check("源吐全历史时裁到请求范围", list(one["trade_date"]) == ["2024-01-04"],
          str(list(one["trade_date"])))
    # 裁剪在涨跌幅现算之后，窗口首行仍拿真实昨收（11.0 -> 11.5 = +4.545%）
    check("裁剪后首行涨跌幅仍按真实昨收算", one["pct_change"].iloc[0] == 4.545,
          str(one["pct_change"].iloc[0]))
    check("裁剪后成交量仍按手计", one["volume"].iloc[0] == 15_000.0, str(one["volume"].iloc[0]))

    wide = m._fetch_sina("600519", "20240101", "20240110", "", "daily")
    check("区间覆盖全部行时一行不少", len(wide) == 3, str(len(wide)))

    none = m._fetch_sina("600519", "20250101", "20250110", "", "daily")
    check("区间外无数据返回空表", none.empty, str(len(none)))
finally:
    m._resolve_sina_func = _real_resolve_sina

# 11) 降级链：东财挂 -> 新浪顶上
real_fetchers = dict(m.SOURCE_FETCHERS)
def em_dead(*a, **kw):
    raise RuntimeError("Push2RateLimitError: 当前 IP 被临时限流")
def sina_ok(*a, **kw):
    return sina_like.rename(columns={"date": "trade_date", "open": "open", "high": "high",
                                     "low": "low", "close": "close", "volume": "volume",
                                     "amount": "amount", "turnover": "turnover"})
try:
    m.SOURCE_FETCHERS.update({"em": em_dead, "sina": sina_ok})
    df = m.fetch_daily("600519", "20240101", "20240105")
    check("东财挂自动降级新浪", df.attrs.get("source") == "sina" and len(df) == 2, df.attrs.get("source"))

    # 12) 全挂要报错，且错误里带上每个源
    m.SOURCE_FETCHERS.update({"em": em_dead, "sina": em_dead, "tx": em_dead})
    try:
        m.fetch_daily("600519", "20240101", "20240105")
        check("全源失败抛错", False, "没有抛错")
    except RuntimeError as exc:
        msg = str(exc)
        check("全源失败抛错", all(k in msg for k in ("em:", "sina:", "tx:")), msg[:80])

    # 13) 各源都成功但没数据（周末跑增量）-> 返回空表而不是 error
    m.SOURCE_FETCHERS.update({"em": lambda *a, **kw: pd.DataFrame(),
                              "sina": lambda *a, **kw: pd.DataFrame(),
                              "tx": lambda *a, **kw: pd.DataFrame()})
    empty = m.fetch_daily("600519", "20240106", "20240107")
    check("全源空数据返回空表", empty.empty and empty.attrs.get("source") == "em")

    # 14) 单源模式不降级：只给 em 时，挂了就是挂
    m.SOURCE_FETCHERS.update({"em": em_dead})
    try:
        m.fetch_daily("600519", "20240101", "20240105", sources=("em",))
        check("单源模式不降级", False, "没有抛错")
    except RuntimeError as exc:
        check("单源模式不降级", "sina" not in str(exc), str(exc)[:60])
finally:
    m.SOURCE_FETCHERS.clear()
    m.SOURCE_FETCHERS.update(real_fetchers)

# 15) 盘中截断：未到收盘时间不碰当天
from datetime import datetime as _dt

_today = "20261202"
check("10:00 截到昨天",
      m.effective_end_date(_today, now=_dt(2026, 12, 2, 10, 0)) == "20261201")
check("15:04 仍截到昨天",
      m.effective_end_date(_today, now=_dt(2026, 12, 2, 15, 4)) == "20261201")
check("15:06 保留当天",
      m.effective_end_date(_today, now=_dt(2026, 12, 2, 15, 6)) == _today)
check("历史区间不动",
      m.effective_end_date("20240110", now=_dt(2026, 12, 2, 10, 0)) == "20240110")
check("显式允许盘中",
      m.effective_end_date(_today, now=_dt(2026, 12, 2, 10, 0), allow_intraday=True) == _today)
check("自定义截止时间",
      m.effective_end_date(_today, now=_dt(2026, 12, 2, 10, 0), cutoff="09:30") == _today)

# 16) 端到端：sync_symbol 真的不会去要当天数据
#     用 23:59 当截止时间，保证无论几点跑测试都处于"盘中"分支
# 这两个日期必须跟着"今天"走：effective_end_date 只有当请求日 == 真实今天时才会截断，
# 写死 20261202 在 12-03 之后就会退化成"历史区间不截断"，测试假失败。
_real_today = datetime.now().strftime("%Y%m%d")
_real_yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")
_real_today_iso = datetime.now().strftime("%Y-%m-%d")


def run_sync(cutoff, db_suffix):
    db = str(Path(tempfile.gettempdir()) / f"ashare_cutoff_{db_suffix}.db")
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(db + suffix)
        except FileNotFoundError:
            pass
    asked = {}
    def spy(symbol, start, end, **kw):
        asked["start"], asked["end"] = start, end
        # 上游把 start~end 每天都当交易日返回，方便验证 end 边界
        days, cur = [], pd.to_datetime(start)
        while cur.strftime("%Y%m%d") <= end:
            days.append(cur.strftime("%Y-%m-%d"))
            cur += timedelta(days=1)
        return pd.DataFrame({
            "日期": days, "开盘": [10.0] * len(days), "收盘": [11.0] * len(days),
            "最高": [12.0] * len(days), "最低": [9.0] * len(days),
            "成交量": [1000] * len(days), "成交额": [1e6] * len(days),
            "振幅": [2.0] * len(days), "涨跌幅": [1.0] * len(days),
            "涨跌额": [0.5] * len(days), "换手率": [0.3] * len(days),
        })
    real = m.fetch_daily
    m.fetch_daily = spy
    try:
        cfg = m.SyncConfig(db_path=Path(db), start_date=_real_yesterday,
                           end_date=_real_today, adjust="", retries=1,
                           intraday_cutoff=cutoff)
        conn = m.connect(Path(db))
        m.sync_symbol(conn, "600519", cfg)
        has_today = conn.execute(
            "SELECT COUNT(*) FROM stock_daily WHERE trade_date=?", (_real_today_iso,)).fetchone()[0]
        conn.close()
    finally:
        m.fetch_daily = real
    return asked, has_today

import os  # noqa: E402 - 只为清理临时库
asked, has_today = run_sync("23:59", "guard_on")
check("盘中只请求到昨天", asked["end"] == _real_yesterday, asked["end"])
check("盘中不写当天 K 线", has_today == 0, f"today_rows={has_today}")
asked, has_today = run_sync("00:00", "guard_off")
check("收盘后请求到当天", asked["end"] == _real_today, asked["end"])
check("收盘后可写当天", has_today == 1, f"today_rows={has_today}")

# 17) 日线接口还没放出当天时，用收盘实时快照补一根当天 K 线
sina_rt = ('var hq_str_sz002379="宏桥控股,12.960,12.980,13.110,13.160,12.780,'
           '13.110,13.120,33197794,431288810.950,34052,13.110,13000,13.100,86500,13.090,'
           '5200,13.080,27500,13.070,89500,13.120,120900,13.130,29300,13.140,173300,'
           '13.150,45700,13.160,2026-12-10,15:35:30,00,D|16800|220248.000";')
bar = m._parse_sina_realtime_a("002379", sina_rt)
check("新浪快照拼出当天日线", bar and bar["trade_date"] == "2026-12-10" and bar["close"] == 13.11,
      str(bar))
check("快照成交量按手存", bar and bar["volume"] == 331977, str(bar and bar["volume"]))
check("快照涨跌幅按昨收现算", bar and abs(bar["pct_change"] - 1.0015) < 1e-4, str(bar and bar["pct_change"]))

tx_hk = "v_hk01810=\"" + "~".join(
    ["100", "小米集团-W", "01810", "24.300", "24.660", "24.520", "74206963.0"]
    + ["0"] * 23
    + ["2026/12/10 15:51:18", "-0.360", "-1.46", "24.720", "24.240",
       "24.300", "74206963.0", "1813447281.952"]
) + "\";"
hk_bar = m._parse_tx_realtime("01810", tx_hk, hk=True)
check("腾讯快照解析港股当天", hk_bar and hk_bar["trade_date"] == "2026-12-10"
      and hk_bar["close"] == 24.3 and hk_bar["volume"] == 74206963, str(hk_bar))

# 停牌时现价为 0，不能写成一根 0 元日线
suspend = sina_rt.replace(",13.110,13.160,12.780,", ",0.000,0.000,0.000,")
check("停牌快照不写 0 元日线", m._parse_sina_realtime_a("002379", suspend) is None, "")

# 端到端：库里只到昨天，sync 走实时补丁后应多出当天一行
db_patch = str(Path(tempfile.gettempdir()) / "ashare_patch_test.db")
Path(db_patch).unlink(missing_ok=True)
conn = m.connect(Path(db_patch))
m.upsert_rows(conn, [("600519", "2026-12-09", "", 10.0, 10.2, 9.9, 10.0, 1000, 1e6,
                      1.0, 0.5, 0.05, None, "2026-12-09T00:00:00")])
real_bar = m.fetch_realtime_bar
m.fetch_realtime_bar = lambda symbol: m._realtime_bar("2026-12-10", 10.1, 10.4, 10.0, 10.3, 10.0, 1200, 1.2e6)
try:
    patched = m.patch_today_bar(conn, "600519", "", "20261210", "2026-12-10T16:00:00")
finally:
    m.fetch_realtime_bar = real_bar
row = conn.execute("SELECT close, volume FROM stock_daily WHERE trade_date='2026-12-10'").fetchone()
conn.close()
Path(db_patch).unlink(missing_ok=True)
check("日线缺口用实时补丁填上", patched == 1 and row and row[0] == 10.3, str(row))

failed = [n for n, ok in checks if not ok]
print(f"\n{len(checks) - len(failed)}/{len(checks)} 通过")
sys.exit(1 if failed else 0)
