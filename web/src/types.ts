/** 与 FastAPI 后端一一对应的类型（app/schemas.py） */

export type Side = 'buy' | 'sell'

export interface Bar {
  trade_date: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  volume: number | null
  amount: number | null
  amplitude: number | null
  pct_change: number | null
  change: number | null
  turnover: number | null
  /** 由 ?ma=5,20 计算，窗口不足时为 null */
  ma5?: number | null
  ma20?: number | null
}

/** 战法信号点：MA5 上穿 MA20 = 买，下穿 = 卖（按全量历史计算） */
export interface SignalPoint {
  trade_date: string
  side: Side
  price: number | null
  ma_fast: number | null
  ma_slow: number | null
  label: string
}

export interface SignalTrade {
  entry_date: string
  entry_price: number
  exit_date: string
  exit_price: number
  return_pct: number | null
  hold_bars: number | null
}

export interface SignalStats {
  kind: string
  fast: number
  slow: number
  label: string
  note: string
  bars: number
  signal_count: number
  buy_count: number
  sell_count: number
  closed_trades: number
  wins: number
  losses: number
  win_rate: number | null
  avg_return: number | null
  avg_win: number | null
  avg_loss: number | null
  best: number | null
  worst: number | null
  profit_factor: number | null
  avg_hold_bars: number | null
  total_return: number | null
  buy_hold_return: number | null
  excess_return: number | null
  open_position: {
    entry_date: string
    entry_price: number
    latest_close: number
    return_pct: number | null
    hold_bars: number | null
  } | null
  span_start: string | null
  span_end: string | null
  trades: SignalTrade[]
}

export interface QuoteSeries {
  symbol: string
  adjust: string
  count: number
  start: string | null
  end: string | null
  bars: Bar[]
  signals?: SignalPoint[] | null
  signal_stats?: SignalStats | null
}

export interface SnapshotRow {
  symbol: string
  trade_date: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  volume: number | null
  amount: number | null
  pct_change: number | null
  change: number | null
  turnover: number | null
}

export interface WatchItem {
  symbol: string
  name: string | null
  note: string | null
  sort_order: number
  created_at?: string
  /** cn = 6 位 A 股；hk = 5 位港股 */
  market?: 'cn' | 'hk'
  /** 港股是否为港股通标的（A 股恒为 false） */
  hk_connect?: boolean
}

export interface Trade {
  id: number
  symbol: string
  name: string | null
  side: Side
  trade_date: string
  trade_time: string | null
  price: number
  quantity: number
  fee: number
  amount: number
  /** 计划止损价（买入时填，老数据为 null） */
  stop_loss: number | null
  /** 计划目标价 */
  target_price: number | null
  reason: string | null
  plan: string | null
  emotion: string | null
  tags: string[]
  note: string | null
  created_at: string
  updated_at: string
}

export interface TradeCreate {
  symbol: string
  name?: string | null
  side: Side
  trade_date: string
  trade_time?: string | null
  price: number
  quantity: number
  fee?: number
  stop_loss?: number | null
  target_price?: number | null
  reason?: string | null
  plan?: string | null
  emotion?: string | null
  tags?: string[]
  note?: string | null
}

export interface TradeList {
  total: number
  limit: number
  offset: number
  items: Trade[]
}

export interface StatsOverview {
  trade_count: number
  buy_count: number
  sell_count: number
  buy_amount: number
  sell_amount: number
  net_cash_flow: number
  total_fee: number
  closed_count: number
  realized_pnl: number
  win_rate: number | null
  avg_win: number | null
  avg_loss: number | null
  profit_factor: number | null
}

export interface Position {
  symbol: string
  quantity: number
  avg_cost: number
  cost: number
}

export interface TradeStats {
  range: { start: string | null; end: string | null }
  overview: StatsOverview
  positions: Position[]
  closed_trades: {
    id: number
    symbol: string
    name?: string | null
    sell_date: string
    matched_quantity?: number
    avg_cost?: number
    sell_price?: number
    pnl: number
    pnl_pct: number | null
  }[]
  monthly_pnl: { month: string; pnl: number }[]
}

/** GET /api/trades/tag-stats：一种买入战法的战绩 */
/** 战法结论词：重点跟踪 / 低效慎用 / 样本不足需观察…（后端 advice.tag_advice 生成） */
export interface TagAdvice {
  level: 'track' | 'hold' | 'watch' | 'avoid' | 'sample' | 'pending'
  label: string
  reason: string
}

export interface TagScore {
  tag: string
  buy_count: number
  closed_count: number
  wins: number
  losses: number
  win_rate: number | null
  total_pnl: number
  avg_pnl: number | null
  avg_pnl_pct: number | null
  avg_win: number | null
  avg_loss: number | null
  /** 平均赚 / 平均亏 */
  payoff_ratio: number | null
  /** 总赚 / 总亏 */
  profit_factor: number | null
  best: number | null
  worst: number | null
  avg_hold_days: number | null
  small_sample: boolean
  last_sell_date: string | null
  open_count: number
  open_cost: number
  advice: TagAdvice
}

/** 归因面板的一行：一个标签组或一个情绪组 */
export interface AttributionRow {
  label: string
  closed_count: number
  wins: number
  losses: number
  flat: number
  win_rate: number | null
  realized_pnl: number
  avg_pnl: number | null
  avg_win: number | null
  avg_loss: number | null
  small_sample: boolean
  last_sell_date: string | null
  open_count: number
}

/** 归因面板顶部的一条行动建议 */
export interface ActionItem {
  tone: 'warn' | 'down' | 'up' | 'info'
  title: string
  text: string
  metric: string | null
}

export interface Attribution {
  range: { start: string | null; end: string | null }
  params: { min_sample: number; note: string }
  summary: {
    closed_count: number
    realized_pnl: number
    buy_count: number
    open_count: number
    tag_coverage: number | null
    emotion_coverage: number | null
  }
  tags: AttributionRow[]
  emotions: AttributionRow[]
  /** 2~3 条按紧迫度排好的执行建议 */
  actions: ActionItem[]
}

export interface TagStats {
  range: { start: string | null; end: string | null }
  params: { min_sample: number; note: string }
  overview: {
    buy_count: number
    tagged_buy_count: number
    tag_coverage: number | null
    tag_count: number
    closed_count: number
    tagged_closed_count: number
  }
  tags: TagScore[]
  untagged: TagScore | null
}

/** FIFO 配对出的一段：一笔买入批次 ↔ 一笔卖出（一笔卖出平多批就有多段） */
export interface TradePair {
  buy_id: number
  buy_date: string
  buy_time: string | null
  buy_price: number
  sell_id: number
  sell_date: string
  sell_time: string | null
  sell_price: number
  quantity: number
  unit_cost: number
  pnl: number
  pnl_pct: number | null
  hold_days: number | null
  tags: string[]
}

export interface PairSummary {
  closed_count: number
  wins: number
  losses: number
  win_rate: number | null
  realized_pnl: number
  avg_pnl_pct: number | null
  best_pct: number | null
  worst_pct: number | null
}

/** GET /api/trades/pairs 的返回：K 线连线用 */
export interface TradePairs {
  symbol: string
  pairs: TradePair[]
  open_lots: {
    buy_id: number
    buy_date: string
    quantity: number
    unit_cost: number
    cost: number
    tags: string[]
  }[]
  summary: PairSummary
}

/** POST /api/quotes/sync 的单只结果 */
export interface SyncItem {
  symbol: string
  status: 'ok' | 'empty' | 'error' | 'skipped'
  rows: number
  start: string
  end: string
  error: string
  source: string
}

export interface SyncResult {
  results: SyncItem[]
  ok: number
  error: number
  rows: number
}

/** GET /api/stocks/search 的条目 */
export interface StockName {
  symbol: string
  name: string
  market?: 'cn' | 'hk'
}

/** GET /api/hk/connect 的条目（港股通标的） */
export interface HkConnectItem {
  symbol: string
  name: string
  market: 'hk'
}

export interface HkConnectResponse {
  count: number
  total: number
  updated_at: string | null
  stale: boolean
  items: HkConnectItem[]
}

/** GET /api/analyze/{symbol} —— AI 行情诊断 */
export interface DiagnoseLevel {
  price: number | null
  label: string
  reason: string
}

/** 模型绑定当前持仓的那段结论（无账本数据时字段为空，前端隐藏） */
export interface DiagnosePositionView {
  verdict: string
  cost_comment: string
  stop_note: string
  advice: string[]
}

export interface DiagnoseResult {
  symbol: string
  name: string | null
  trade_date: string
  trend: { label: string; strength: string; reasons: string[] }
  levels: { support: DiagnoseLevel[]; resistance: DiagnoseLevel[] }
  volume_price: { verdict: string; comment: string }
  position_view?: DiagnosePositionView
  risk: string[]
  watch: string[]
  one_line: string
  disclaimer: string
}

export interface DiagnoseMetrics {
  bars: number
  start_date: string
  trade_date: string
  close: number | null
  pct_change: number | null
  ma5: number | null
  ma20: number | null
  ma60: number | null
  ma120: number | null
  ma250: number | null
  ret_20: number | null
  ret_250: number | null
  high_20: number | null
  low_20: number | null
  high_250: number | null
  low_250: number | null
  max_drawdown: number | null
  volume_ratio: number | null
  range_position_20: number | null
  range_position_250: number | null
  [key: string]: unknown
}

/** 喂给模型、也回给前端的持仓上下文（同样口径给 /api/analyze 用） */
export interface DiagnosePosition {
  has_trades: boolean
  has_position: boolean
  trade_count: number
  quantity: number
  avg_cost: number | null
  cost_basis: number | null
  close: number | null
  unrealized_pnl: number | null
  unrealized_pct: number | null
  hold_days: number | null
  first_buy_date: string | null
  realized_pnl: number
  closed_count: number
  wins: number
  losses: number
  win_rate: number | null
  stop_loss: number | null
  stop_loss_date: string | null
  /** manual = 我自己填过止损；none = 未设止损（不会拿系统参考位冒充） */
  stop_source: 'manual' | 'none'
  /** 未设止损时的结构参照（MA20 / 20 日低点），只读，不落库 */
  reference_stop: {
    price: number
    label: string
    from_close_pct: number | null
    below_close: boolean
  } | null
  /** 浮盈 ≥ 3% 时给出的退出线上移建议 */
  protect: {
    active: boolean
    threshold: number
    unrealized_pct?: number | null
    suggest_price?: number | null
    basis?: string | null
    breakeven?: number | null
    ma10?: number | null
    note?: string
  }
  stop_from_close_pct: number | null
  stop_from_cost_pct: number | null
  target_price: number | null
  target_date: string | null
  target_from_close_pct: number | null
  reason: string | null
  reason_date: string | null
  plan: string | null
  emotion: string | null
  tags: string[]
  context_hash: string
}

export interface DiagnoseResponse {
  symbol: string
  name: string | null
  trade_date: string
  bars: number
  model: string
  degraded: boolean
  cached: boolean
  created_at: string
  metrics: DiagnoseMetrics
  position?: DiagnosePosition
  result: DiagnoseResult
  meta?: {
    error?: string | null
    // 实际答话的端点：首选不可用时会是备用模型
    provider?: string | null
    fallback_used?: boolean
  }
}

export interface ScreenshotTrade {
  /** 这一笔的标的：一张交割单可能横跨多只股票，逐笔带 */
  symbol?: string | null
  name?: string | null
  side: Side
  trade_date: string
  trade_time: string | null
  price: number
  quantity: number
  fee: number
  amount?: number | null
  /** 命中库里已有成交时，那条记录的 id */
  duplicate_of?: number | null
  /** exact = 时间也对得上；time-missing = 有一边没记时间，按同日同价同量判重 */
  duplicate_match?: string | null
}

/** 识别结果里的一只标的（多标的交割单逐只汇总） */
export interface ScreenshotSymbolGroup {
  symbol: string
  name: string
  count: number
  duplicates: number
  in_watchlist: boolean
}

export interface ScreenshotParseResponse {
  /** 整张图只有一只股票时才有值；多标的为空字符串 */
  symbol: string
  name: string | null
  symbols: ScreenshotSymbolGroup[]
  trades: ScreenshotTrade[]
  warnings: string[]
  /** 实际读图的端点，如 hunyuan(hy4-flash) */
  engine: string
  in_watchlist: boolean
  /** 识别出的成交里，有多少笔库里已经有了 */
  duplicates: number
}

export interface ScreenshotImportResult {
  symbol: string
  name: string | null
  /** 逐只标的的写入结果（多标的交割单） */
  symbols?: {
    symbol: string
    name: string | null
    created: number
    skipped: number
  }[]
  created: number
  ids: number[]
  items: Trade[]
  /** 被判定为重复、没有写入的成交 */
  skipped: { trade: ScreenshotTrade; existing_id: number; match: string }[]
  skipped_count: number
  watchlist_added: boolean
  watchlist_added_symbols?: string[]
}

/** 买卖点建议里的一条：文字 +（可选）要盯的价格 */
export interface PlanItem {
  kind: 'trigger' | 'zone' | 'stop' | 'target' | 'protect' | 'risk' | 'rule' | 'note'
  price: number | null
  text: string
}

export interface PlanBlock {
  title: string
  items: PlanItem[]
  note: string
}

/** `GET /api/advice/{symbol}`：结合持仓与 K 线指标的规则版买卖点建议 */
export interface TradePlan {
  symbol: string
  name: string | null
  trade_date: string
  close: number | null
  pct_change: number | null
  meta: { bars: number; rule_based: boolean; note: string }
  position: {
    has_position: boolean
    quantity: number
    avg_cost: number | null
    unrealized_pct: number | null
    stop_loss: number | null
    stop_source: 'manual' | 'none'
    reference_stop: DiagnosePosition['reference_stop']
    protect: DiagnosePosition['protect']
    target_price: number | null
    tags: string[]
    emotion: string | null
  }
  entry: PlanBlock
  exit: PlanBlock
  discipline: PlanBlock
}
