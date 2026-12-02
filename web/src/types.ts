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

export interface QuoteSeries {
  symbol: string
  adjust: string
  count: number
  start: string | null
  end: string | null
  bars: Bar[]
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
  closed_trades: { id: number; symbol: string; sell_date: string; pnl: number; pnl_pct: number | null }[]
  monthly_pnl: { month: string; pnl: number }[]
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
}

/** GET /api/analyze/{symbol} —— AI 行情诊断 */
export interface DiagnoseLevel {
  price: number | null
  label: string
  reason: string
}

export interface DiagnoseResult {
  symbol: string
  name: string | null
  trade_date: string
  trend: { label: string; strength: string; reasons: string[] }
  levels: { support: DiagnoseLevel[]; resistance: DiagnoseLevel[] }
  volume_price: { verdict: string; comment: string }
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
  ret_20: number | null
  high_20: number | null
  low_20: number | null
  volume_ratio: number | null
  range_position_20: number | null
  [key: string]: unknown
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
  result: DiagnoseResult
  meta?: {
    error?: string | null
    // 实际答话的端点：首选不可用时会是备用模型
    provider?: string | null
    fallback_used?: boolean
  }
}
