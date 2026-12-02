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
│       ├── analytics.py         # FIFO 配对、胜率、持仓
│       ├── review.py            # Prompt、模型调用、JSON 兜底、降级
│       ├── feishu.py            # 卡片、签名、重试
│       ├── market_sync.py       # 复用采集器做同步
│       └── jobs.py              # 收盘任务编排
├── web/                         # React + Vite + Tailwind 看板
│   ├── src/components/          # 行情表 / K 线 / 录入表单 / 交易流水 / 统计
│   ├── src/api.ts               # 后端客户端（含错误归一化）
│   └── vite.config.ts           # /api 代理到 127.0.0.1:8000
├── tests/test_api.py            # 30 项集成测试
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
| GET | `/api/quotes/{symbol}` | 日线，支持 `start/end/limit/adjust/ma` |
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
| GET/POST | `/api/watchlist` | 自选股列表 / 添加（POST 是 upsert，可带 name） |
| DELETE | `/api/watchlist/{symbol}` | 移除 |
| GET | `/api/stocks/search` | 按中文名或 6 位代码/前缀搜股票，给加自选的联想用 |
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

## 中文名加自选

股票名称不在行情接口里，所以单独建了一张 `stock_name` 表：

- 数据来源 `ak.stock_info_a_code_name()`，一次给全市场 5582 只（约 5~8 秒、翻十几页），所以**不放在请求路径上反复拉**：第一次搜索时抓一次入库（`app/services/stock_names.py` 里的 `ensure_loaded`），之后 7 天 TTL 才过期；冷启动多个请求同时到达时用 `threading.Lock` 双检，只让一个去抓，其余等结果；
- 检索走 `GET /api/stocks/search?q=`：纯数字按 `symbol LIKE 'x%'` 前缀匹配，中文按 `name LIKE '%x%'`，并按「是否以关键词开头 → 名字长度 → 代码」排序，所以打「银行」第一条不会是名字很长的杂鱼；
- 名称库拿不到（网络问题）时**只告警不报错**，退化成"只能按代码搜"，不会把加自选整条链路拖死；
- 联想选中后前端把 `{symbol, name}` 一起 `POST /api/watchlist`（本身是 upsert），自选表里就带着中文名了。

## AI 行情诊断

K 线卡片右上角（价格旁边）的 **AI 诊断** 按钮，点开是右侧抽屉。

链路：`GET /api/analyze/{symbol}` →
读 `stock_daily` 最近 **180 根**不复权日线 → 现算指标（MA5/MA20/MA60、5/10/20/60 日涨跌幅、
20/60 日区间高低点与分位、量比、5 日/20 日均量比、20 日均振幅）→ 组装 Prompt →
调大模型 → 解析 JSON → 落 `stock_diagnosis` 缓存。

模型只被要求回答三件事：**① 趋势判断 ② 关键支撑与压力 ③ 量价配合**，
外加风险点与后续观察信号。Prompt 里三条硬约束：只用量价数据（不编消息面/基本面）、
关键位必须是数据里真实出现过的价格、不给买卖指令。

```bash
# 首次（可能命中当日缓存）
curl "localhost:8000/api/analyze/688049"
# 强制重算
curl "localhost:8000/api/analyze/688049?refresh=true"
```

缓存口径：同一 `(标的, 交易日, 模型)` 只算一次。降级结果的 model 是
`fallback(rule-based)`，等配好 `LLM_API_KEY` 后键不同会自动重算，不会把降级结论当永久缓存。

**没有大模型也能用**：`LLM_API_KEY` 未配置或调用失败时，按均线排列 + 区间位置 + 量比
生成规则版结论（`degraded: true`），抽屉里会标明「规则降级」并给出原因。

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
- 日线 K 线：纯 SVG 手绘，无图表库依赖（构建产物 gzip 79 KB）。含 120 根蜡烛 + 成交量副图 + MA5/MA20、右侧价格轴、十字光标与 OHLC 悬浮明细；
- 近 30 日表现：交易笔数 / 已实现盈亏 / 胜率 / 盈亏比 + 当前持仓（FIFO 成本，含手续费）。

**右栏**

- 交易复盘记录表单：标的、买入价（自动带出最新收盘）、成交日期、手续费、**仓位滑块**、**买入逻辑归因**（6 个预设标签多选 + 自由文本）、情绪、止损计划；
- 仓位换算：`可用资金 × 仓位% ÷ 价格`，按 A 股 100 股一手取整；资金不足一手会直接说明需要多少钱，而不是默默显示 0 股；也可切「手动股数」；
- 今日交易流水：按时间倒序，展示标签、情绪、理由、计划，支持删除（软删除）。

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

## 验证记录

- **29 项集成测试全绿**：行情区间/MA/404、交易 CRUD 与 422 校验、FIFO 数字核对（成本 1607.5、收入 1942.5、盈亏 335、胜率 1.0、剩余 50 股 @12.05）、Token 鉴权、自选股、任务链路、JSON 四级解析、飞书签名。
- **真链路 e2e**（本地假 LLM + 假 webhook，真实 HTTP 请求）：24 项断言全过，含卡片标题/内容、Prompt 结构、复盘回查、重复执行跳过。
- **真实数据**：`600519`、`000001` 各 706 行（2024-01-02 ~ 2026-12-02）；`--full` 重拉后行数不变；前复权独立口径 6055 行。
- **交易日历**：2026-12-02 开市、12-05 周六休市、10-01 国庆休市，判断正确并缓存。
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
