# my-stock：A 股行情 + 交易日志 + 收盘复盘

一条完整的本地链路：

```
akshare ──► SQLite ──► FastAPI ──► 前端 / 脚本
                 │
                 └──► APScheduler(15:35) ──► 大模型生成复盘 ──► 飞书卡片
```

四个部分：

| 模块 | 作用 | 文件 |
|---|---|---|
| 采集器 | akshare 拉日线，UPSERT 去重，断点增量 | `fetch_a_share_daily.py` |
| 服务 | 行情查询、交易日志、统计、复盘存档 | `app/` |
| 定时任务 | 收盘后同步 + 复盘 + 推送飞书 | `app/services/jobs.py`、`app/scheduler.py` |
| Web 看板 | 自选股行情 + K 线 + 交易复盘录入 | `web/` |

## 目录结构

```
my-stock/
├── fetch_a_share_daily.py       # 采集器（可独立 CLI 使用）
├── test_fetch_a_share_daily.py  # 采集器离线单测
├── app/
│   ├── main.py                  # FastAPI 入口（create_app 可注入配置，便于测试）
│   ├── config.py                # 环境变量 / .env
│   ├── db.py                    # 连接工厂 + 建表
│   ├── schemas.py               # Pydantic 请求/响应模型
│   ├── deps.py                  # 连接注入 + 可选 Token 鉴权
│   ├── scheduler.py             # APScheduler cron
│   ├── routers/                 # quotes / trades / watchlist / jobs
│   └── services/
│       ├── quotes.py            # K 线查询、MA、快照
│       ├── trades.py            # 交易日志 CRUD、自选股
│       ├── analytics.py         # FIFO 配对（逐批 + 带两端成交的 segments）、胜率、持仓、K 线配对连线
│       ├── tag_stats.py         # 按买入标签归因的战法战绩（带标签 FIFO）
│       ├── attribution.py       # 买卖点归因：逻辑标签 / 当时情绪两维度的笔数·胜率·盈亏
│       ├── review.py            # Prompt、模型调用、JSON 兜底、降级
│       ├── feishu.py            # 卡片、签名、重试
│       ├── market_sync.py       # 复用采集器做同步
│       ├── signals.py           # MA5×MA20 战法信号与回测
│       └── jobs.py              # 收盘任务编排
├── scripts/tag_report.py        # 战法战绩 CLI 报告（表格 / JSON / CSV）
├── web/                         # React + Vite + Tailwind 看板
│   ├── src/components/          # 行情表 / K 线 / 录入表单 / 交易流水 / 统计
│   ├── src/api.ts               # 后端客户端（含错误归一化）
│   └── vite.config.ts           # /api 代理到 127.0.0.1:8000
├── tests/test_api.py            # 85 项集成测试
├── requirements.txt
└── .env.example
```

## 快速开始

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # 填 LLM_API_KEY（首选+备用）/ FEISHU_WEBHOOK_URL

# 先把行情灌进库
python fetch_a_share_daily.py -f symbols.txt --start 20200101

# 起服务
uvicorn app.main:app --reload --port 8000
# 文档 http://127.0.0.1:8000/docs

# 起看板（另开一个终端）
cd web && npm install && npm run dev
# http://127.0.0.1:5173
```

跑测试（全离线，不碰网络）：

```bash
python -m pytest tests -q
python test_fetch_a_share_daily.py
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查：行情覆盖、模型/飞书是否配置、下次定时时间 |
| GET | `/api/quotes/{symbol}` | 日线，支持 `start/end/limit/adjust/ma`，以及 `signal=ma_cross&fast=5&slow=20` 返战法买卖点与胜率 |
| GET | `/api/quotes/{symbol}/latest` | 最新一根 K 线 |
| GET | `/api/quotes` | 多只最新快照（窗口函数一次查完） |
| GET | `/api/quotes/coverage` | 库内行数 / 标的数 / 日期区间 |
| POST | `/api/quotes/sync` | 触发同步，不传 symbols 则用自选股 |
| GET | `/api/trades` | 列表，支持 symbol/side/日期区间/分页 |
| POST | `/api/trades` | 新增交易 |
| GET | `/api/trades/{id}` | 详情 |
| PATCH | `/api/trades/{id}` | 局部更新 |
| DELETE | `/api/trades/{id}` | 软删除（保留审计痕迹） |
| GET | `/api/trades/stats` | FIFO 已实现盈亏、胜率、持仓、月度分布 |
| GET | `/api/trades/pairs` | 单只标的的 FIFO 买卖配对（买点↔卖点、收益率、持仓批次），给 K 线连线用 |
| GET | `/api/trades/tag-stats` | 按「买入逻辑标签」分组的战法战绩（次数/胜率/盈亏比） |
| GET | `/api/trades/attribution` | 买卖点归因：按买入逻辑 / 当时情绪分组的笔数、胜率、已实现盈亏 |
| GET/POST | `/api/watchlist` | 自选股列表 / 添加（POST 是 upsert，可带 name） |
| DELETE | `/api/watchlist/{symbol}` | 移除 |
| GET | `/api/stocks/search` | 按中文名或代码/前缀搜股票（A 股 6 位 / 港股 5 位），给加自选的联想用 |
| GET | `/api/hk/connect` | 港股通标的名单（本地缓存，`query` 按代码前缀/名称过滤） |
| POST | `/api/hk/connect/refresh` | 重新拉全量港股通名单（深交所官方口径，约 700 只） |
| POST | `/api/stocks/refresh` | 强制刷新股票名称库（首次中文搜索会自动触发） |
| POST | `/api/jobs/close-review` | 手动跑收盘任务 |
| GET | `/api/jobs` | 定时任务与下次触发时间 |
| GET | `/api/reviews` | 复盘存档列表 |
| GET | `/api/reviews/{date}` | 某日复盘详情 |
| GET | `/api/analyze/{symbol}` | AI 诊断：趋势 / 关键位 / 量价配合（`?refresh=true` 强制重算） |
| GET | `/api/analyze/{symbol}/history` | 该标的历史诊断缓存 |

几个例子：

```bash
# 最近 30 根 + MA5/MA20
curl "localhost:8000/api/quotes/600519?limit=30&ma=5,20"

# 记一笔交易
curl -X POST localhost:8000/api/trades -H 'Content-Type: application/json' -d '{
  "symbol":"600519","side":"buy","trade_date":"2026-12-02",
  "price":1680.5,"quantity":100,"fee":5,
  "reason":"回踩 20 日线不破","plan":"跌破 1650 止损","emotion":"平静","tags":["试仓"]
}'

# 统计
curl "localhost:8000/api/trades/stats?start=2026-11-01"

# 手动触发收盘复盘（force 可绕过"已存在/非交易日"检查）
curl -X POST localhost:8000/api/jobs/close-review -H 'Content-Type: application/json' \
  -d '{"force":true,"sync_first":true,"send_feishu":true}'
```

配置了 `API_TOKEN` 后，写接口需带 `X-API-Token` 头。

## 收盘后自动补齐当日行情

服务端不做「页面一打开就全量同步」这种重活，只做一次轻量比对：

1. 前端 `refresh()` 先调 `GET /api/quotes/freshness?symbols=...`；
2. 后端按传入的 symbols **逐个**比对 `MAX(trade_date)`（不是全库取最大值，
   否则某只已更新会掩盖其余标的）；
3. 只有「今天是交易日」且「已过 `SYNC_CUTOFF`（默认 15:05）」且「该股最新日期 < 今天」
   才判定 stale，前端只对 `stale_symbols` 发 `POST /api/quotes/sync`，并提示
   「已同步 2026-12-02 收盘行情（4 只 / 4 根）」；
   **库里一行都没有的标的**（新加自选、截图导入自动入池）单独走 `empty_symbols`：
   跟收盘线无关、任何时候都补，否则 K 线会一直是空白；同一只 10 分钟内只重试一次，
   避免上游确实没数据（停牌/退市/代码错）时每次刷新都全量重拉；
4. 盘中（未到 cutoff）与非交易日一律不催同步；`trade_calendar` 未缓存时用
   `weekday() < 5` 粗判，避免每次刷新都联网拉日历。

```bash
curl 'localhost:8000/api/quotes/freshness?symbols=688049,600487,002379'
# -> {"today":"2026-12-02","market_closed":true,"needs_sync":false,
#     "latest_date":"2026-12-02","stale_symbols":[], ...}
```

### 两个必须知道的限制

- **同步是串行的**：akshare 里新浪日历、cninfo 系数据源内部用 `py_mini_racer` 跑 V8，
  多线程同时初始化会让整个 Python 进程 `abort`（`libmini_racer` FATAL）。
  因此 `market_sync.sync_symbols` 用进程内 `_SYNC_LOCK` 包住整段，
  并发请求排队执行；前端也用 `refreshInFlight` 防 React StrictMode 的双次 effect。
- **涨跌幅是算出来的**：新浪、腾讯日线只给 OHLCV，不含 `pct_change`（东财才有）。
  多源降级后 `latest_bar` / `latest_snapshot` 会用前收盘补齐涨跌额、涨跌幅、振幅，
  否则表里这一列会因为数据源不同而变成「—」。

## 定时任务

进程内 APScheduler，`SCHEDULER_ENABLED=true` 时随服务启动：

```
cron: 15:35, 周一至周五, Asia/Shanghai
```

单次任务顺序：

1. **交易日判断**：查 `trade_calendar` 缓存，没有则拉 akshare 日历（今日收盘后仍可离线判断）；网络失败降级为"工作日"；
2. **同步行情**：调用采集器，不复权走增量，已入库的当天不会重复下载；
3. **数据校验**：库里没有当日 K 线就跳过（未收盘 / 停牌 / 非交易日），不生成错误复盘；
4. **生成复盘**：调大模型 → 结构化 JSON → Markdown；
5. **存档**：`daily_review` 表，按日期主键 UPSERT；
6. **推送飞书**：卡片，失败降级纯文本。

任务用非阻塞锁保护：定时与手动同时触发时，后到的直接返回 `skipped`，不会重复发文。同一交易日重复执行也返回 `skipped`（除非 `force=true`）。

> 多进程部署（`uvicorn --workers N`）时每个进程都会起自己的 cron，会导致重复推送。用多 worker 就把 `SCHEDULER_ENABLED` 关掉，改用系统 crontab 调 API：
> ```
> 35 15 * * 1-5 curl -s -X POST localhost:8000/api/jobs/close-review -H 'Content-Type: application/json' -d '{"send_feishu":true}'
> ```

## 复盘生成

**输入**：自选股最近 N 日行情（收盘、涨跌幅、区间收益、量比）、当日交易（含理由/计划/情绪）、近 30 日统计（笔数、已实现盈亏、胜率、盈亏比）、当前持仓、近三月月度盈亏。

**Prompt 约束**：只用给定数据、不编造行情消息、不做收益承诺、不给买卖点位、数据不足就说数据不足、只输出 JSON。

**三级兜底**（模型不听话是常态）：

1. 直接 `json.loads`；
2. 剥 ` ```json ` 围栏；
3. 截取最外层 `{}`，再修尾随逗号。

仍失败或网络/鉴权报错，则走**规则降级**：用统计口径生成一份"涨跌家数 + 交易笔数 + 风险提示"的摘要，标 `fallback(rule-based)`，任务状态 `degraded`，飞书照常推送并标注降级。这样定时任务不会因为第三方挂掉而静默失败。

### 模型链：首选失败自动切备用

`.env` 里配两组，按顺序尝试，前一组挂了自动换后一组，**不会因为首选挂了就降级成规则结论**：

```ini
# 首选：腾讯混元（TokenHub 新平台）
LLM_PROVIDER=hunyuan
LLM_API_KEY=sk-xxx
LLM_BASE_URL=https://tokenhub.tencentmaas.com/v1
LLM_MODEL=hy4-flash

# 备用：DeepSeek（留空则不启用兜底）
LLM_FALLBACK_PROVIDER=deepseek
LLM_FALLBACK_API_KEY=sk-yyy
LLM_FALLBACK_BASE_URL=https://api.deepseek.com/v1
LLM_FALLBACK_MODEL=deepseek-chat

LLM_THINKING=disabled   # 混元 hy3/hy4 默认先写几千字思考，关掉 28s → 4s
LLM_MAX_TOKENS=4000
```

- **什么时候切**：401/404/422 等 4xx（key 或模型名不对，直接切，不浪费 3 次重试）、429/5xx（退避重试 3 次后切）、超时、返回空正文；
- **什么时候降级**：整条链都不可用，才回落 `fallback(rule-based)`，飞书照常推送并标注降级；
- **缓存键是实际答话的模型名**：备用顶上时不会冒充首选，抽屉底部标「（首选不可用，已切备用）」；
- 自检：`python check_llm.py` 逐个探活，打印每个端点的真实请求地址、状态码与建议。

> 腾讯两个入口的 key **不通用**：TokenHub 新平台 `https://tokenhub.tencentmaas.com/v1`（模型 `hy4-flash` / `hy3`），
> 老混元控制台 `https://api.hunyuan.cloud.tencent.com/v1`（模型 `hunyuan-turbos-latest`）。
> 用错入口会返回 `401 Incorrect API key`。

## 交割单截图导入

买卖记录不必手敲：把券商 App 的成交明细截下来，直接粘进「交易复盘记录」卡片。

```bash
# 只解析，不落库
curl -X POST localhost:8000/api/trades/parse-image -F "file=@交割单.png"
# -> {"symbol":"601985","name":"中国核电","engine":"hunyuan(hy4-flash)",
#     "in_watchlist":false,"warnings":[],"trades":[{"side":"sell",
#     "trade_date":"2026-12-02","trade_time":"10:25:32","price":9.77,
#     "quantity":2100,"fee":12.52,"amount":20517.0}, ...]}

# 勾选确认后批量入库（标的不在自选池会自动加入）
curl -X POST localhost:8000/api/trades/import -H 'Content-Type: application/json' \
  -d '{"symbol":"601985","name":"中国核电","add_to_watchlist":true,
       "trades":[{"side":"buy","trade_date":"2026-11-30","price":9.61,"quantity":1000,"fee":1.06}]}'
```

前端流程：截图 → **页面任意位置按 ⌘/Ctrl+V** → 模型读图 3–8 秒 →
列出识别到的每笔（默认全选，可取消勾选）→ 导入。截图里的标的如果不在自选池，
导入时自动加入 `watchlist`，并带上股票名称。

粘贴这块专门做了兼容，不必先存成文件再上传：

| 剪贴板里的形态 | 典型来源 | 处理 |
| --- | --- | --- |
| `clipboardData.files` | 系统截图工具、「复制图片」 | 直接取 File |
| `clipboardData.items`（kind=file） | Safari、部分输入法 | `getAsFile()` 兜底 |
| `text/html` 里的 `<img src>` | 微信 / 飞书 / 网页复制图片 | 取出 src 再 fetch 成 File |
| `text/plain` 是图片地址 | 复制图片链接 | `fetch` 后当图片 |

监听挂在 `document` 的捕获阶段，**焦点在输入框里也生效**；只有剪贴板里确实
没有图片时才放行，普通文字粘贴不受影响。另外还留了个「粘贴」按钮走
`navigator.clipboard.read()`，用于键盘事件被拦截的场景。

几个实现要点：

- **不做本地 OCR**。交割单是「价格 / 数量 / 金额 / 费用」四列错行排布，
  纯 OCR 出文再写正则，列一对不齐就全错；直接让多模态模型读版面更稳，
  也顺带解决了「一张图里有多笔成交、还要按日期分组」的问题。
- **模型输出一律当脏数据处理**（`app/services/screenshot.py` 的 `normalize`）：
  买入/卖出中英文互认、数量负数取绝对值、`2026/12/02` 归一成 `2026-12-02`、
  `"20,517.00"` 去千分位、金额与「价格 × 数量」偏差超过 1% 时按成交价重算、
  完全重复的行去重，所有修补都写进 `warnings` 回显给用户，不静默吞掉。
- **只解析不落库**：`parse-image` 纯读，落库要用户在界面上点「导入 N 笔」，
  避免识别错一笔就污染 FIFO 盈亏。
- **港股也认**：同花顺等 App 顶部写的是 `HK1810`、`1810.HK`，统一归一成 5 位 `01810`
  （位数即市场：6 位 A 股、5 位港股）；模型漏读代码时还会拿名称去名称库反查兜底
  （全角转半角后比对，`小米集团－Ｗ` 与截图里的 `小米集团-W` 能对上）。
- **港股通金额是人民币折算**：截图「金额 / 费用」是人民币，价格是港币
  （例：25.02 港币 × 4400 股 = 110,088 港币，金额列写 93,486.72，比值就是汇率）。
  入库统一按 港币价 × 数量 记金额，不再逐笔报「金额不一致」，只在顶部给一条口径提示。
- 走的是同一条模型链（混元 hy4-flash → DeepSeek），首选挂了会自动切备用。

### 重复导入判重

同一张交割单反复粘贴很常见（手机复制一次、电脑再贴一次），所以导入前后各有一道判重：

- **判重口径**：股票 + 买卖方向 + 成交日期 + 成交时间 + 成交价（容差 ±0.005）+ 数量。
  手续费不参与判定（券商的 5 元最低、按比例收取会让同一笔费用算不相等）。
  两边有一边没记时间（手工补录过、或截图把时间裁掉了）时，退化为
  「同标的同日同方向同价同量」也算重复，避免日期错位造成的重复流水。
- **解析阶段**（`POST /api/trades/parse-image`）：每笔返回 `duplicate_of`（命中库里哪条 id）
  与 `duplicates` 计数，前端把这些行置灰、勾选框禁用，标「已存在」，默认只勾新的那几笔。
- **导入阶段**（`POST /api/trades/import`）：写入前再查一遍库，已有的直接跳过，
  返回 `created` / `skipped` / `skipped_count`，前端横幅显示「记录 X 笔，跳过 Y 笔已在库中」。
  确实需要强制写入（例如同价位同量的两笔真实成交）可传 `"skip_duplicates": false`。


## 中文名加自选

股票名称不在行情接口里，所以单独建了一张 `stock_name` 表：

- 数据来源 `ak.stock_info_a_code_name()`，一次给全市场 5582 只（约 5~8 秒、翻十几页），所以**不放在请求路径上反复拉**：第一次搜索时抓一次入库（`app/services/stock_names.py` 里的 `ensure_loaded`），之后 7 天 TTL 才过期；冷启动多个请求同时到达时用 `threading.Lock` 双检，只让一个去抓，其余等结果；
- 检索走 `GET /api/stocks/search?q=`：纯数字按 `symbol LIKE 'x%'` 前缀匹配，中文按 `name LIKE '%x%'`，并按「是否以关键词开头 → 名字长度 → 代码」排序，所以打「银行」第一条不会是名字很长的杂鱼；
- 名称库拿不到（网络问题）时**只告警不报错**，退化成"只能按代码搜"，不会把加自选整条链路拖死；
- 联想选中后前端把 `{symbol, name}` 一起 `POST /api/watchlist`（本身是 upsert），自选表里就带着中文名了。

## 港股与港股通

A 股和港股在代码、交易日历、成交量口径全都不一样，所以没有共用一条链路，而是在关键分岔处按代码位数分流：

- **代码归一**：6 位是 A 股、5 位是港股（`app/markets.py` 里的 `market_of()`）。输入 `700`、`00700.HK` 都会被 `normalize_symbol()` 收敛成 `00700`；接口层的代码校验也从「必须 6 位」放宽到 5–6 位，所以自选、交易、诊断、K 线都能直接吃 5 位代码。
- **取数**：`ak.stock_hk_hist_em` / `stock_hk_daily` 在当前版本里并不存在，真正能用的是 `stock_hk_hist_sina`。港股固定走 **新浪优先、东财备用**（新浪一次给 5527 根到最新，列 `date/open/high/low/close/volume/amount`），不像 A 股那样从东财开始试。量纲在 `to_canonical(volume_in_shares=False)` 这一步处理：新浪给的是「股」，不再除 100，所以港股成交量在库里是股数而不是手数，前端按 **万股** 展示。
- **收盘界线**：港股 16:00 收盘，比 A 股晚一小时。采集器用 `HK_CUTOFF = "16:10"`，`freshness()` 也按标的位数分别判定，否则 15:05 之后一整个小时都会把港股误判成「今天的数据还没到」。
- **港股通标的**：`hk_connect` 表（约 700 只，`app/services/hk_connect.py`）。首选深交所「港股通标的证券名单」（`CATALOGID=SGT_GGTBDQD`，每页 20 条翻 36 页，官方口径、稳定可抓），失败再退东财 push2 和 akshare。名单有 1 天 TTL、刷新失败保留旧名单，不阻断加自选。自选表里港股会带 `HK` 徽标，属于港股通的再加一个 `通` 标记。
- **名称搜索**：`stock_name` 里 A 股 5583 条 + 港股 2805 条（`stock_hk_spot_sina`），另外 `search()` 会把 `hk_connect` 一起并进来查，所以即使港股名称库没抓成功，港股通里的票也能按名字搜到。

前端在自选卡片右上角有一个 **港股通** 按钮：弹出的面板按代码/名称在本地名单里过滤，点一行就直接加自选并顺手把这只票的日线拉下来（走 `POST /api/quotes/sync`），面板底部显示名单条数和更新时间。

## 买卖点配对连线：一笔交易从买到卖

真实成交点只说明「哪天买卖了」，看不出哪次买被哪次卖平掉、这笔赚没赚。`GET /api/trades/pairs?symbol=` 用 FIFO 把买入批次和卖出配对（`app/services/analytics.py` 的 `fifo_segments()` / `pair_trades()`），前端在 K 线上画连线。

- **逐批 FIFO，逐股摊成本**：`pnl = 卖出价 × 卖出股数 − 该批次摊到的成本 − 该笔卖出按股数分摊的手续费`，`pnl_pct = 卖出价 ÷ 单位成本 − 1`；一次卖出打穿多个买入批次，就切成多段，每段各自算收益率；
- **连线颜色**：盈利红虚线、亏损绿虚线、持平用坐标轴灰；线两端取「按股数加权均价」，同一天多批买入被同一笔卖出平掉时会完全重合，所以按 `(买点, 卖点)` 去重合并成一条，并在线上的 `title` 里写清「买哪几批 → 卖在哪天、均价、股数、盈亏」；
- **收益率标在 S 后面**（`S2 −1.4%`），不是单独一个浮标：之前试过画在卖点旁边，成交密集时标签互相压、还盖住蜡烛，弃用。现在百分比按「这一笔卖出整体」算（`Σpnl ÷ Σcost`），一个卖点只出一个数；S 字母用跌色、百分比按盈亏上红下绿（跟红涨绿跌一致）；
- **标签排位是贪心的**：卖点标签带收益率后宽度翻倍，光靠「相邻蜡烛错级」不够，而且原来只往上错、撞到价格区顶边会被压到同一行（601985 在 6 月视图就叠出了两个 `S…%`）。现在按「离标记最近的一行 → 被占就外移 → 触边翻向另一侧」找空位，买卖两侧共用一个占位表，贴右轴时自动改右对齐向左排；
- **点击定位**：B/S 字母、圆点（带 7.5px 透明热区）都能点，点了之后右栏「交易记录」自动滚到那一笔并高亮 2.8 秒（`ring-rose-500`），头部文案变成「已定位到图上点的那笔」；那笔不在当前分页时自动「加载更多」最多 10 次；
- **退化行为**：切到「3 年 / 全部」时每根蜡烛只有 1~5px，收益率文字整体不画（只留 B/S 字母），收益率看悬停浮层和图例；图例里始终有 `配对 N 段 · 胜率 x%（w/closed）`。

```bash
curl "localhost:8000/api/trades/pairs?symbol=601985"
# {"symbol":"601985","pairs":[{"buy_id":17,"sell_id":42,"buy_date":"2026-11-20",
#   "sell_date":"2026-11-24","quantity":1000,"unit_cost":9.9,"pnl":-120.5,
#   "pnl_pct":-0.0122,"hold_days":3,"tags":["突破买入"]}...],
#  "open_lots":[...],"summary":{"closed_count":11,"wins":4,"losses":7,"win_rate":0.3636}}
```

## MA5 × MA20 战法信号（K 线自动买卖点）

`app/services/signals.py` 用 pandas 在全量历史上算「MA5 上穿 MA20 买、下穿 MA20 卖」，跟着行情接口一起返回，前端直接画在 K 线上，用来回看这套战法过去到底赚不赚钱。

```bash
curl "localhost:8000/api/quotes/002379?limit=250&signal=ma_cross&fast=5&slow=20"
# -> {..., "signals":[{"trade_date":"2026-11-06","side":"buy","price":14.72,
#                      "ma_fast":..., "ma_slow":..., "label":"MA5上穿MA20"}, ...],
#     "signal_stats":{"closed_trades":26,"wins":12,"win_rate":46.15,
#                     "avg_return":5.17,"total_return":181.04,
#                     "buy_hold_return":200.93,"excess_return":-19.89, ...}}
```

口径（也写在返回的 `signal_stats.note` 里）：

- 信号**当日收盘确认、按当日收盘价成交**，不含手续费与滑点 —— 这是回测里最乐观的假设，实盘一定更差；
- 一笔完整交易 = 买信号 → 其后最近的卖信号；末尾没等到卖信号的记在 `open_position`（浮动盈亏），**不计入胜率**；
- `total_return` 是逐笔复利、`buy_hold_return` 是同期买入持有，`excess_return` 两者之差 —— 差值为负说明这套战法跑不赢躺着不动。

**关键设计：信号与胜率按全量历史算，不按当前视图算。** 切「3 月」视图时如果跟着只算最近 60 根，胜率会掉到个位数样本、来回跳。
所以路由在带 `limit/start/end` 时会额外取一次全量日线算信号，返回的 `bars` 仍然只是窗口。

前端渲染（`web/src/components/CandleChart.tsx`）：

- 战法信号和真实成交点是两套视觉：成交点是「细虚线 + 小圆点 + 9.5px 文字」，战法信号是**实心圆 + 白色粗体 B/S + 实线引线**，买点画在当日最低价下方、卖点画在最高价上方；
- 缩放到「3 年 / 全部」时每根只有 1~2px，标签会糊成一团，所以按槽宽自适应：够宽才画字母，太窄只留彩色圆点，细节靠悬停浮层（浮层里会多一行 `B MA5上穿MA20` 徽标）；
- 图例右侧按钮显示 `MA5 × MA20 胜率 46.1%（12/26 笔）`，点一下隐藏 / 显示，`title` 里是完整统计（信号数、平均每笔、策略累计、买入持有、区间）。

## 按买入标签复盘：哪种战法真的赚钱

`trade_log.tags` 里的「突破买入 / 回踩支撑 / 超跌反弹 / 放量突破 / 消息驱动 / 跟随趋势」不只是记账备注，`app/services/tag_stats.py` 会把这些标签接上 FIFO 平仓结果，算出**每种战法**的总交易次数、胜率、盈亏比。

```bash
# CLI 报告（终端表格；--json / --csv 出结构化；--hide-untagged 只看打了标签的）
<venv>/python scripts/tag_report.py
<venv>/python scripts/tag_report.py --start 2026-01-01 --end 2026-12-31 --csv tag-stats.csv

# 接口（前端左栏「战法胜率」面板就是这个）
curl "localhost:8000/api/trades/tag-stats?start=2026-01-01&end=2026-12-31"
# -> {"overview":{"buy_count":18,"tagged_buy_count":4,"tag_coverage":0.2222,
#                 "tag_count":4,"closed_count":8},
#     "tags":[{"tag":"超跌反弹","buy_count":2,"closed_count":0,"win_rate":null,
#              "payoff_ratio":null,"total_pnl":0,"open_count":2,"open_cost":...,
#              "small_sample":true, ...}],
#     "untagged":{...}}
```

为什么要另写一个统计器，而不是复用 `/api/trades/stats`：`analytics.fifo_match()` 配完对就把买入批次丢了，事后没法回答「这笔赚的钱是哪个战法赚的」。所以 `tag_stats.py` 里另起一套 FIFO，**让每个买入批次随身带着买入时的 `tags`**，卖出时逐股结算，再把盈亏摊回对应的买入批次。

口径（返回的 `params.note` 和面板页脚都写着，避免看错数）：

- 只按**买入侧**标签归因，卖出时才勾的标签不参与 —— 战法是「为什么买」，不是「为什么卖」；
- 一笔卖出平掉多个买入批次时，按「卖出 × 标签」合并，**算 1 次平仓**，不会因为拆成三批就变成三笔交易；
- 一笔买入勾了多个标签，会在多个战法里**各算一次**（每个战法都该为这笔交易负责），所以**各标签盈亏相加 ≠ 账户总盈亏**；
- 未平仓只计笔数与成本，不进胜率；平仓次数 < 5 标 `small_sample`，面板整行压暗，胜率只能当参考；
- 盈亏口径是 `卖出收入 − 卖出分摊手续费 − 买入成本`，逐股结算不按成本占比分收入 —— 这条是被测试抓出来的：100 股 @10 + 50 股 @12 卖 150 股 @13，按占比分摊会把便宜批次算成 +218.75，逐股结算才是正确的 +300。

指标字段：`win_rate`、`payoff_ratio`（平均赚 ÷ 平均亏）、`profit_factor`（总赚 ÷ 总亏）、`total_pnl`、`avg_pnl`、`avg_pnl_pct`、`avg_win`/`avg_loss`、`best`/`worst`、`avg_hold_days`、`open_count`/`open_cost`。

前端 `web/src/components/TagStatsPanel.tsx` 在左栏「近 30 天表现 / 买卖点归因」那排下面：每行一个战法，胜率格子里带一条胜率条（≥50% 红、<50% 绿，跟红涨绿跌一致），鼠标准星 `title` 上是完整明细；头部显示标签覆盖率（「标签覆盖 21/35 笔买入（60%）」）——覆盖率低的时候数字没有说服力，这一点必须让人一眼看到。没有平仓交易时显示「待平仓」，不显示 0%。

## 买卖点归因分析：哪类买点在赚钱，哪类在亏钱

`app/services/attribution.py` 把同一份 FIFO 切片（`analytics.fifo_segments()`）按**两个维度**各切一刀：买入时勾的「逻辑标签」，和买入时记的「情绪」。前端左栏底部「买卖点归因分析」面板就是它，和「近 30 日表现」并排。

```bash
curl "localhost:8000/api/trades/attribution"
# -> {"summary":{"closed_count":14,"realized_pnl":-13482.28,"buy_count":26,
#                "open_count":10,"tag_coverage":0.1538,"emotion_coverage":0.1538},
#     "tags":[{"label":"超跌反弹","closed_count":2,"wins":0,"losses":2,"win_rate":0.0,
#              "realized_pnl":-1528.75,"open_count":1,"small_sample":true,...}],
#     "emotions":[{"label":"犹豫",...},{"label":"未记情绪",...}]}
```

口径与 `tag_stats` 完全一致（同一份切片，不另算一遍）：只按买入侧属性归因；一笔卖出平掉多个批次时按「卖出 × 分组」合并算 1 次；一笔买入带多个标签会在每个标签下各算一次，**各组盈亏相加 ≠ 账户总盈亏**；未平仓只计笔数，不进胜率。

三条刻意的设计：

- **排序按已实现盈亏降序**：赚钱的组在最上面、亏最多的沉到底；只持仓没平仓的组（`realized_pnl` 恒为 0）一律压在最后，否则它们会排在亏钱的组前面，看着像「不赚不亏，比亏钱好」。
- **没打标签的买入一律算「投机」**（`UNTAGGED = "投机"`，`attribution` 与 `tag_stats` 用同一个常量，两块面板对得上）：它在列表里是正常分组，名字后挂一个灰色「默认」小标，提醒这是兜底而不是手打的标签。情绪维度不同 —— 没记情绪仍单独成「未记情绪」并弱化显示，不硬塞进某个情绪档。头部同时给出覆盖率，覆盖率 < 50% 时页脚写「其余按「投机」默认归组；补完标签再看结论更准」。
- **条形是中轴对称的发散条**：向右红＝贡献利润，向左绿＝制造亏损，长度以两个维度里最大的 `|realized_pnl|` 归一 —— 共用一把尺子，跨维度比长度才有意义（否则 +4200 的标签条和 −4000 的情绪条会画成一样长）。

## AI 行情诊断

K 线卡片右上角（价格旁边）的 **AI 诊断** 按钮，点开是右侧抽屉。

链路：`GET /api/analyze/{symbol}` →
读 `stock_daily` 最近 **250 根**（约一年）不复权日线 → 现算指标 →
**取这只票在 `trade_log` 里的成交、FIFO 持仓均价、最近填的止损/目标/逻辑/情绪** →
组装 Prompt → 调大模型 → 解析 JSON → 落 `stock_diagnosis` 缓存。

指标清单（都在后端算好，不给模型原始 K 线，避免它自己算错）：

- 均线：MA5 / MA10 / MA20 / MA60 / MA120（半年线）/ MA250（年线），以及收盘是否站上、均线之间的乖离；
- 涨跌：近 5 / 10 / 20 / 60 / 120 / 250 日涨跌幅；
- 区间：20 / 60 / 120 / 250 日高低点，当前在 20 / 120 / 250 日区间的分位，距一年高 / 低点多少；
- 波动：窗口内最大回撤、20 日均振幅；
- 量能：当日量、量比（对前 5 日均量）、5 日均量 / 20 日均量。

> 为什么不是 180 根：模型看到的不是逐根 K 线，而是上面这些浓缩指标，
> 真正决定"视野"的是最长周期的均线与区间。180 根最长只够 MA60（约 3 个月），
> 半年线、年线、一年高低点全都算不出来，支撑压力就只剩短线级别。
> `lookback` 参数仍可调（20 ~ 500），前端固定传 250；缓存按「根数」校验，
> 改了窗口不会命中旧窗口算出来的结论。

模型被要求回答 **① 我的持仓 ② 结合我的持仓的判断 ③ 趋势 ④ 关键支撑与压力 ⑤ 量价配合**，
外加风险点与后续观察信号。Prompt 里的硬约束：只用给到的数据（不编消息面/基本面）、
关键位必须是数据里真实出现过的价格、不给无条件的买卖指令（只能写成"若 X 则 Y"）。

### 带入「我自己的持仓与买卖点」

`build_position()` 把这只票的账本状态压成一段给模型看：

- 持仓：FIFO 未平仓批次的股数、**成本均价（含买入手续费）**、最早建仓日、持有天数、浮动盈亏；
- 已实现：平仓次数、胜负、胜率、累计盈亏（与 stats 面板同一套 FIFO 口径）；
- 最近一次填写的**止损价 / 目标价**，各自距现价、距成本多少；
- 最近一次写的**买入逻辑 / 计划**，以及标签与情绪；
- 最近 8 笔成交（新→旧，含平仓盈亏），单条备注超过 80 字截断。

Prompt 里这段叫【我的持仓与买卖记录】，并要求模型单出一段 `position_view`：
`verdict`（逻辑仍成立 / 部分失效 / 已失效 / 无持仓，必须先对着「我当时的买入逻辑」判断，
不能只看浮盈亏）、`cost_comment`（现价相对成本在结构里的位置）、
`stop_note`（止损/目标与支撑压力逐一对照：是否已被跌破、是否贴着支撑没有缓冲）、
`advice`（1~3 条带触发价的条件式动作）。

前端抽屉里对应 ①「我的持仓」（股数 · 成本 · 浮动 · 止损/目标距现价 · 当时逻辑）
和 ②「结合我的持仓」（判定徽章 + 成本位置 + 止损对照 + 条件式动作）。

### 止损来源要标清楚，历史「没填」就保持没填

账本里 47 笔历史成交的 `stop_loss` 全是 `NULL`。**不批量回填** —— 一旦补上，"我当初到底有没有纪律"
这件事就永久失真，后面的纪律归因统计全是假的。所以改成分开表述，让模型和界面都不能含混：

- `stop_source`：`manual`（填过止损）或 `none`（没填，`reference_stop` 依然是 `None` 之外的值）；
- `reference_stop`：只读的**系统参考位** —— 在 MA20 与 20 日低点里挑「离现价最近的下方那个」，
  带上标签、距现价百分比、是否在现价下方。它**永远不会写进 `stop_loss`**；
- 抽屉里两种徽章：红框「预设止损 9.50（-3.7%）」vs 黄框「未设止损 · 系统参考 20 日低点 23.56（-5.61%，仅参照）」；
- Prompt 加硬约束：只有 `[预设止损]` 才能说"你的止损"，`[未设止损]` 必须明确写成结构参照、不许当成纪律线。
  实测模型会自己补一句「若跌到该位置，账面仍略高于成本」，这类交叉核对正是分开标注换来的。

### 新单自动预填止损 + 浮盈超 3% 提示上移

漏填止损是最大的漏洞，所以把"默认有"做进表单：

- 选好标的、填了买入价后，止损价自动预填 **−6%**（`AUTO_STOP_PCT = 6`），下方一行小字写明「已按 −6% 预填」，
  旁边给一个「用 MA20 9.83」按钮（拉 `api.bars(symbol, 40)` 取最后一根的 `ma20`）——想按结构止损点一下就行；
- 手改止损即停用自动模式（否则每次输价格都会被覆盖），提交成功后复位；留空则黄字提醒「留空 = 记为未设止损」；
- 预填后风险金额与占比即时联动（`潜在亏损 / 占可用资金`，超 2% 标红），漏填的概率直接降到"主动留空"。

浮盈保护位（`PROTECT_THRESHOLD = 3.0`）：`protect.active` 为真时，`suggest_price = max(成本价, MA10)`
（`basis` 告诉你取的是哪个），抽屉里出一条黄色提示条「浮盈 +7.52% 已超 3%：建议把退出线上移到 25.59（MA10），收盘跌破就走」，
同时进 `advice` 首条。取 `max` 是因为两种情况下保护位不同：浮盈小的时候成本价就够（保本），
浮盈大了 MA10 已经高于成本，此时"保本"是废话，得按趋势线守。

```bash
curl "localhost:8000/api/analyze/601985" | jq '{position, view: .result.position_view}'
# position.quantity / avg_cost / stop_loss / target_price / reason / context_hash
```

**缓存要靠持仓指纹校验**：同一 `(标的, 交易日, 模型)` 之外还比 `context_hash`
（成交笔数 + 最后一笔的 `updated_at` + 持仓股数 + 成本）。当天补记一笔成交后指纹变了，
旧的「空仓结构判断」不会被当成今天的答案；`stock_diagnosis.context_hash` 由
`_migrate()` 补列，老缓存该列为 NULL，读到即按不一致处理，自动重算一次。

```bash
# 首次（可能命中当日缓存）
curl "localhost:8000/api/analyze/688049"
# 强制重算
curl "localhost:8000/api/analyze/688049?refresh=true"
```

缓存口径：同一 `(标的, 交易日, 模型)` 且持仓指纹一致才复用。降级结果的 model 是
`fallback(rule-based)`，等配好 `LLM_API_KEY` 后键不同会自动重算，不会把降级结论当永久缓存。

**没有大模型也能用**：`LLM_API_KEY` 未配置或调用失败时，按均线排列 + 区间位置 + 量比
生成规则版结论（`degraded: true`），抽屉里会标明「规则降级」并给出原因。
降级版也会给持仓段落，但只陈述可核对的事实：现价相对成本多少、止损落在最近支撑的上方还是下方、
跌破哪条线算原逻辑失效 —— 不冒充分析。

模型与复盘共用同一条链（混元优先、DeepSeek 兜底），配置见上面的「模型链」一节。

## 飞书

1. 群 → 设置 → 群机器人 → 添加"自定义机器人" → 复制 Webhook；
2. `FEISHU_WEBHOOK_URL=` 贴进去；
3. 若勾选了「签名校验」，把密钥填到 `FEISHU_WEBHOOK_SECRET`（HMAC-SHA256，脚本自动算 `timestamp` + `sign`）。

卡片形如：标题「收盘复盘 · 2026-12-02」（强势绿 / 弱势红 / 震荡蓝），正文为基调、自选股逐条、交易复盘（✅做对 / ⚠️做错）、风险点、明日计划，底部 note 标模型与近 30 日统计。

## 数据库

同一份 SQLite（WAL）里 4 张表：

| 表 | 说明 |
|---|---|
| `stock_daily` | 行情，主键 `(symbol, trade_date, adjust)` |
| `trade_log` | 交易日志，软删除 |
| `watchlist` | 自选股，同步与复盘的标的来源 |
| `daily_review` | 复盘存档（结构化 JSON + Markdown） |
| `trade_calendar` | 交易日历缓存 |
| `sync_log` | 每只股票最近一次同步状态（采集器写入） |
| `stock_name` | 全市场代码/名称字典（5582 只 A 股），给中文名检索用 |
| `stock_diagnosis` | AI 诊断缓存，主键 `(symbol, trade_date, model)` |

## Web 看板

`web/` 是单页看板，左右两栏：

**左栏**

- 自选股行情表：最新价 / 涨跌幅 / 涨跌额 / 量 / 成交额，行内点击切换 K 线；红涨绿跌（A 股约定）；
- **加自选支持中文输入**：右上角输入框可打 6 位代码（`600519`）或中文名（`茅台` / `银行`），250ms 防抖后弹联想下拉（代码 + 名称），↑↓ 选、回车确认，也可以只打代码直接回车；
- 加自选会**顺手调 `POST /api/quotes/sync` 把这只的日线拉下来**（表格里显示「拉取中…」），所以新标的不会停在空行；失败会弹横幅说明原因，但自选本身已经加进去了；
- 日线 K 线：纯 SVG 手绘，无图表库依赖。蜡烛 + 成交量副图 + MA5/MA20、右侧价格轴、十字光标与 OHLC 悬浮明细；
- **显示窗口可切**：图例右侧 `3月 / 6月 / 1年 / 3年 / 全部`，默认 **3 年（750 根）**，选择记在 `localStorage` 的 `my-stock:range`；
  `全部` 走 `GET /api/quotes/{symbol}`（不带 `limit`，返回库里全量，最长如 600487 有 5000+ 根）；
  视图跨年时横轴标签自动从 `08-25` 切成 `2025-08`，避免多年图分不清年份；
- **历史深度**：默认按 `20230101` 起算拉 3 年以上（约 740 根/只），新加自选走全历史（`DEFAULT_START_DATE=19900101`）；
  早前只从 2024-01 起算的 4 只（300750 / 000001 / 600519 / 002379）已用 `full=true, start_date=20230101` 回补；
- **K 线上的买卖点**：切到哪只标的，就只画这只标的的成交（`GET /api/trades?symbol=…`）。
  买入标 `B`（下影线外、红色），卖出标 `S`（上影线外、绿色），圆点落在实际成交价上，
  实线连到标签；同一根蜡烛上同方向的多笔成交合并成 `B3 / S2`，标签排位见下面「买卖点配对连线」。
  成交日期若落在非交易日，对齐到之前最近的一根蜡烛；悬停时浮层除了 OHLC 还会列出当天的成交明细，
  带「卖出平 N 批 · ±¥xxx / ±x.x%」一行，点浮层里的成交也能定位；
- **战法信号自动标记**：见下一节「MA5 × MA20 战法信号」，图例里直接显示历史胜率并可一键隐藏；
- 近 30 日表现：交易笔数 / 已实现盈亏 / 胜率 / 盈亏比 + 当前持仓（FIFO 成本，含手续费）。

**右栏**

- 交易复盘记录表单：标的、买入价（自动带出最新收盘）、成交日期、手续费、**仓位滑块**、**买入逻辑归因**（6 个预设标签多选 + 自由文本）、情绪、止损计划；
- 仓位换算：`可用资金 × 仓位% ÷ 价格`，按 A 股 100 股一手取整；资金不足一手会直接说明需要多少钱，而不是默默显示 0 股；也可切「手动股数」；
- **止损价 / 目标价 + 风险预算**（只对买入单显示，卖出单没有这个概念）：
  填完止损价和目标价，右侧输入框里直接回显相对买入价的比例（`−3.1%` / `+10.2%`），下面三格实时算
  「潜在亏损 = (买入价 − 止损价) × 股数 + 手续费」、`占可用资金 = 潜在亏损 ÷ 可用资金`、`盈亏比 = (目标价 − 买入价) ÷ (买入价 − 止损价)`；
  占可用资金超过 **2%** 时数字和 `超 2%` 标记一起标红并给一句提示（建议减小仓位或收紧止损），
  止损价填得比买入价高 / 目标价填得比买入价低时不算数，直接提示先改对方向，提交也会拦一道。
  点「记录买入」时两个价格随其他字段一起存进 `trade_log.stop_loss / target_price`，交易记录里会以「止损 9.50 (-3.1%) 目标 10.80 (+10.2%)」回显；
- 交易记录：**不再只显示当天**，默认拉最近 50 笔（`GET /api/trades?limit=50`），
  按 `trade_date` 分组成「日期头 + 当日明细」，日期头吸顶并汇总当日笔数、买入额、卖出额，
  当天那条额外打「今天」标记；底部「加载更多」每次 +50 笔，显示还剩多少笔。
  每条展示标签、情绪、理由、计划，支持删除（软删除）。
- **止损 / 目标价的落库方式**：`trade_log` 增加了 `stop_loss`、`target_price` 两列（`REAL`，可空）。
  老库不重建表 —— `app/db.py` 的 `_migrate()` 启动时按 `PRAGMA table_info` 判断缺列就 `ALTER TABLE ADD COLUMN`，
  历史成交这两列保持 `NULL`；「当时没定止损」和「止损价 = 0」是两回事，用 `NULL` 表达前者。
- 金额符号约定：**买入记 `+`（钱花出去），卖出记 `-`（钱收回来）**，
  日期头按「买 +X / 卖 -Y / 净 ±Z」汇总，标题栏的「净额」是全表带符号加总（净买入额）；
  单笔金额的颜色仍按买卖（买红卖绿），只有符号跟随现金流方向。

技术选型：React 19 + TypeScript（`strict`，构建前 `tsc --noEmit`）+ Tailwind v4（`@tailwindcss/vite`，无 config 文件）。开发期 `/api` 由 Vite 代理到 `127.0.0.1:8000`，前端只写相对路径；独立部署时设 `VITE_API_BASE` 指向后端。

### 暗色 / 亮色主题

右上角的日/月按钮切换，选择记在 `localStorage` 的 `my-stock:theme`（首次访问默认暗色）。`index.html` 里有一小段预执行脚本先写 `<html data-theme>`，避免刷新时先亮后暗闪一下。

颜色全部走 CSS 变量，只在 `web/src/index.css` 两处出现：`:root` 是亮色值，`[data-theme='dark']` 覆盖成暗色。再通过 `@theme inline` 映射成语义 class：

| class | 用途 |
| --- | --- |
| `bg-bg` / `bg-panel` / `bg-pop` | 页面底色 / 卡片 / 浮层（下拉、tooltip） |
| `border-line` / `border-line-2` / `border-line-3` | 分割线 / 控件描边 / hover 描边 |
| `text-ink` / `text-ink-2` / `text-muted` / `text-subtle` / `text-faint` | 五级文字层级 |
| `text-up` / `text-down` / `bg-up-soft` / `bg-down-soft` | 红涨绿跌（亮色下用深一档，暗色下用浅一档） |
| `bg-soft` / `bg-hover` / `bg-active` / `bg-input` | 浅填充 / hover / 选中 / 输入框 |

`@theme inline` 让产物里是 `var(--bg)` 本身而不是编译期快照，所以切主题只是改 `data-theme`，不会重新生成 CSS。K 线是纯 SVG，里面同样用 `var(--up)` / `var(--chart-grid)` 这类变量，所以图表也跟着换色。新增一个颜色只需要：两份变量各加一行 → `@theme inline` 里加一行映射。

```bash
cd web
npm run dev     # 开发
npm run build   # 类型检查 + 生产构建（dist/）
```

## 设计取舍

- **统计用 FIFO 不用加权平均**：A 股同一标的反复加减仓，加权平均回答不了"哪一笔卖出赚了"，而复盘最需要逐笔结果与胜率。买入手续费摊进成本、卖出手续费从收入扣，持仓成本同口径。
- **`limit` 取"最近 N 条"**：先倒序 `LIMIT` 再翻回升序。否则 `limit=30` 拿到的是 2018 年的最早 30 根。
- **MA 不足窗口返回 `null`**：`limit` 小于窗口时前几根本来就没有 MA，不填充 0 也不拿短窗口凑。
- **读也走读写连接**：WAL 只读句柄遇到 `-wal` 需要恢复时会报 `attempt to write a readonly database`，本服务读多写少，普通连接 + 只发 SELECT 更稳。
- **复用采集器**：`/api/quotes/sync` 和定时任务都调 `fetch_a_share_daily.sync_symbol`，重试/增量/UPSERT 只有一份实现。
- **写接口按需鉴权**：不配 `API_TOKEN` 时本地全放开，配了才校验，避免自用还要折腾 token。

- `stock_diagnosis`：`symbol + trade_date + model` 为缓存键，`structured` 是模型 JSON，
  `bars` 与 `context_hash`（持仓指纹）参与缓存校验。

## 验证记录

- **止损来源 / 自动预填 / 浮盈保护**：新增 1 条用例（100 买入、收盘 109.7 附近：`stop_loss` 为 `None`、`stop_source='none'`、`reference_stop.label` 落在 MA20 与 20 日低点之间、`protect.active` 且 `suggest_price >= avg_cost`、prompt 里出现「[未设止损]」「系统参考位」「浮盈保护」）全绿，共 85 项；真实库实跑 `01810`（2200 股 @24.43、浮盈 +2.19%）得 `stop_source=none`、`reference_stop={20 日低点 23.56, -5.61%}`、`protect.active=false`（未到 3%），模型原样写「系统参考位只是结构参照，不是你设的止损」；另复制真实库、给 01810 多加一笔 22.00 的买入（成本降到 23.21、浮盈 +7.52%）实跑，`protect.suggest_price=25.59`（MA10 高于成本，取高者）且 `advice` 首条变成「收盘跌破 25.59 就按保护线退出」，截图核对抽屉里的黄色「未设止损」徽章、系统参考位与浮盈保护条；表单侧无头 Chrome 选 601985（现价 9.82）后止损自动填 `9.23`（−6.0%）、提示「已按 −6% 预填」+「用 MA20 9.83」，填 20000 元显示 `潜在亏损 −¥1,180 / 占可用资金 1.18%`。
- **29 项集成测试全绿**：行情区间/MA/404、交易 CRUD 与 422 校验、FIFO 数字核对（成本 1607.5、收入 1942.5、盈亏 335、胜率 1.0、剩余 50 股 @12.05）、Token 鉴权、自选股、任务链路、JSON 四级解析、飞书签名。
- **真链路 e2e**（本地假 LLM + 假 webhook，真实 HTTP 请求）：24 项断言全过，含卡片标题/内容、Prompt 结构、复盘回查、重复执行跳过。
- **真实数据**：`600519`、`000001` 各 706 行（2024-01-02 ~ 2026-12-02）；`--full` 重拉后行数不变；前复权独立口径 6055 行。
- **交易日历**：2026-12-02 开市、12-05 周六休市、10-01 国庆休市，判断正确并缓存。
- **AI 诊断带入持仓**：3 条新用例（prompt 里出现【我的持仓与买卖记录】/「成本 100.000」/止损与目标价/「缺口回补后追入」且 `position` 字段回填正确、模型返回的 `position_view` 原样透给前端；当天新增一笔成交后 `cached` 变 false 并重算；无成交标的 prompt 明说「没有任何成交」且 `position_view` 为空）全绿，共 84 项。真实库实跑 601985（3700 股 @9.867）与 01810（2200 股 @24.43），两只历史成交都没填止损，模型如实写「当时没设止损」并改用 MA60 / 20 日低点做参照，都给「逻辑部分失效」+ 三条带触发价的条件式动作；另复制真实库、只给 601985 12-08 那笔买入补上止损 9.50 / 目标 10.80 / 逻辑文本，实跑后模型写到「止损 9.50 位于 MA60/20 日低点 9.48 上方 0.02 元，几乎没有缓冲」并引用了原计划「跌破 9.5 走，不恋战」，据此截图核对了 ①我的持仓 / ②结合我的持仓 两段排版。
- **买卖点归因**：3 条用例（一笔卖出打穿两个标签 → `closed_count=1`、+300/+50 两组且相加等于 350、还剩 1 批持仓；亏钱组沉底 + 没打标签落「投机」、没记情绪落「未记情绪」 + 覆盖率 50%；空库返回空列表与 `null` 覆盖率）全绿，共 81 项；真实库实跑 `平仓 14 笔 / −13,482 / 标签覆盖 15%`，另用 12 笔合成交易的演示库核对发散条两侧（突破买入 +4,200 向右红、消息驱动 −4,000 向左绿、冷静 +5,700），1500px 并排与 1100px 摞列两种宽度都截图确认。
- **止损/目标价**：3 条用例（带 `stop_loss`/`target_price` 建单 → 详情回显 + PATCH 单改一项、`0`/负数/非法值 422、老库缺列自动 ALTER 且历史行保持 `NULL`）全绿，共 78 项；无头 Chrome 实填 9.80 / 9.50 / 10.80（3000 股）核对面板 `−¥900 / 0.90% / 3.33 : 1`，改止损 9.00 后变 `−¥2,400 / 2.40%（超 2% 标红）/ 1.25 : 1`，交易记录行显示「止损 9.50 (-3.1%) 目标 10.80 (+10.2%)」。
- **买卖配对连线**：`pairs` 2 条用例（100股@10 + 100股@12 卖 150股@13 → 2 段、首段 +30%、次段 50 股、剩 50 股持仓、`summary.wins=2`；非法代码 422、无成交标的返回空 pairs + `win_rate: null`）全绿，共 73 项；无头 Chrome 在 601985（6 月视图，「S −1.2% / S2 −1.4% / S +1.9%」三行不重叠）与 002379（3 月视图，点 `S −1.6%` → 右栏高亮 `卖出 002379 12.83 × 1400 ¥-17,962`）实测截图核对。
- **战法战绩**：`tag-stats` 3 条用例（多批次逐股结算 +300 而非按占比 218.75、一笔卖出跨标签只算 1 次平仓、未打标签组与空态）全绿，共 71 项；真实库实跑 `覆盖 4/18 笔（22.2%）、平仓 8 次`，CLI 与面板数字一致；用合成演示库截了面板图核对列宽、胜率条、小样本压暗。
- **看板**：`tsc --noEmit` + `vite build` 通过；无头 Chrome 在 1600×1150 与 1280×900 两档宽度真实渲染截图核对；经 Vite 代理实测 POST 建单（201）→ 列表出现 → DELETE（204）→ 列表消失。

## 踩过的坑

- **akshare 改名**（1.20.45+ 连续两处）：`stock_zh_a_hist` → `stock_zh_a_hist_em`，`tool_trade_date_hist_sina` → `calendar_trade_date_hist_sina`。代码里都做了"新名优先、旧名兜底"的动态解析。
- **多源兜底**：东财 `Push2RateLimitError` 首次约 5 分钟恢复，反复触发可能 40 分钟以上，实测已经被限到没法取数。所以取数做成三源降级 `em → sina → tx`：东财挂了自动换新浪，再挂换腾讯，单只股票的日志里会写「已降级到 新浪 源」，汇总表有「来源」列。

| 源 | akshare 函数 | 代码格式 | 口径差异 |
|---|---|---|---|
| 东财 em | `stock_zh_a_hist_em`（旧名 `stock_zh_a_hist`） | `600519` | 成交量=手，换手率=%，自带振幅/涨跌幅/涨跌额 |
| 新浪 sina | `stock_zh_a_hist_sina`（旧名 `stock_zh_a_daily`） | `sh600519` | 成交量=**股**，换手率=**小数**，后三项需现算 |
| 腾讯 tx | `stock_zh_a_hist_tx` | `sh600519` | 同上；**只提供日线** |

口径差异在 `to_canonical()` 里统一：成交量 ÷100 转「手」、换手率 ×100 转百分数、涨跌额/涨跌幅/振幅用收盘价序列现算（窗口首行留 `NULL` 而不是填 0）。新浪/腾讯都不支持跨源连续，同一次同步尽量落在同一个源上。

```bash
python fetch_a_share_daily.py -s 600519 --sources sina,tx    # 只走新浪/腾讯，完全不碰东财
python fetch_a_share_daily.py -s 600519 --sources em         # 只用东财，挂了就报错（不降级）
```

服务端同一套逻辑，用 `SYNC_SOURCES` 控制；`/api/quotes/sync` 的返回里带 `source` 字段。

**收盘时间界线（不写盘中半根 K 线）**：默认 `15:05` 之前同步会跳过当天，`end_date` 自动截到昨天，所以白天手动点同步、白天加自选，都只会拿到已收盘的完整交易日。`effective_end_date()` 里三条规则：

- 请求的结束日期早于今天（明确要历史区间）→ 原样不动；
- 当前时间已过 `15:05` → 保留当天（收盘数据已完整）；
- 其余情况 → 截到昨天。

```bash
python fetch_a_share_daily.py -s 600519 --allow-intraday     # 想连盘中价一起写
python fetch_a_share_daily.py -s 600519 --cutoff 15:30       # 改界线
```

服务端对应 `SYNC_CUTOFF=15:05` 与 `ALLOW_INTRADAY_SYNC=false`。默认收盘任务 15:35 触发，在界线之后，能拿到完整日线。
- **当天数据**：收盘前抓的当日 K 线是盘中快照，收盘后再跑会 UPSERT 成终值。

## 已知限制

- 行情只有个股，没有指数/板块；复盘里的"大盘"描述依赖自选股整体表现，模型被要求不许编造指数点位。
- 没有回测与实时行情；`daily_review` 只存档不生成组合层归因。
- 单进程 cron，多 worker 需按上文改用系统定时。
- `.env` 里有密钥，别提交仓库（已加 `.gitignore`）。
