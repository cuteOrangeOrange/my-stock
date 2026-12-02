import type {
  DiagnoseResponse,
  QuoteSeries,
  SnapshotRow,
  StockName,
  SyncResult,
  TradeCreate,
  TradeList,
  TradeStats,
  Trade,
  WatchItem,
} from './types'

/**
 * 默认用相对路径，由 Vite 代理转到 127.0.0.1:8000；
 * 若前端独立部署（不走代理），设置 VITE_API_BASE=http://host:8000。
 */
const BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '')

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch {
    throw new ApiError(0, '连不上后端，请先启动 uvicorn app.main:app --port 8000')
  }

  if (response.status === 204) return undefined as T

  const text = await response.text()
  // 后端异常时可能返回纯文本（如 "Internal Server Error"），不能直接 JSON.parse
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }

  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((item: { msg?: string }) => item.msg ?? '').join('；')
          : text.trim().slice(0, 200) || `请求失败（HTTP ${response.status}）`
    throw new ApiError(response.status, message)
  }
  return data as T
}

export const api = {
  health: () =>
    request<{
      status: string
      coverage: { rows: number; symbols: number; start: string | null; end: string | null }
      llm_configured: boolean
      feishu_configured: boolean
      scheduler_enabled: boolean
    }>('/health'),

  /** 库里的行情是否已更新到最近收盘日（收盘后返回 needs_sync=true） */
  freshness: (symbols?: string[]) =>
    request<{
      today: string
      now: string
      cutoff: string
      market_closed: boolean
      is_trading_day: boolean
      calendar_cached: boolean
      expected_date: string | null
      latest_date: string | null
      stale_symbols: string[]
      needs_sync: boolean
    }>(
      `/api/quotes/freshness${
        symbols && symbols.length ? `?symbols=${encodeURIComponent(symbols.join(','))}` : ''
      }`,
    ),

  watchlist: () => request<{ count: number; items: WatchItem[] }>('/api/watchlist'),

  addWatch: (symbol: string, name?: string) =>
    request<WatchItem>('/api/watchlist', {
      method: 'POST',
      body: JSON.stringify({ symbol, name: name || null }),
    }),

  removeWatch: (symbol: string) =>
    request<void>(`/api/watchlist/${symbol}`, { method: 'DELETE' }),

  snapshot: (symbols: string[]) =>
    request<{ count: number; items: SnapshotRow[] }>(
      `/api/quotes?symbols=${encodeURIComponent(symbols.join(','))}`,
    ),

  /** 按中文名或代码搜索股票（加自选输入框的联想） */
  searchStocks: (q: string, limit = 8) =>
    request<{ count: number; items: StockName[]; catalog_size: number }>(
      `/api/stocks/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),

  /** 同步行情（阻塞到抓完）：加自选后用它把新标的的数据补上 */
  sync: (symbols: string[], startDate?: string) =>
    request<SyncResult>('/api/quotes/sync', {
      method: 'POST',
      body: JSON.stringify({ symbols, start_date: startDate ?? null }),
    }),

  bars: (symbol: string, limit = 120) =>
    request<QuoteSeries>(`/api/quotes/${symbol}?limit=${limit}&ma=5,20`),

  /** AI 行情诊断：同一交易日同一模型走后端缓存，refresh=true 强制重算 */
  analyze: (symbol: string, options: { refresh?: boolean; lookback?: number } = {}) => {
    const query = new URLSearchParams()
    if (options.refresh) query.set('refresh', 'true')
    if (options.lookback) query.set('lookback', String(options.lookback))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<DiagnoseResponse>(`/api/analyze/${symbol}${suffix}`)
  },

  trades: (start?: string, end?: string, limit = 50) => {
    const query = new URLSearchParams({ limit: String(limit) })
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    return request<TradeList>(`/api/trades?${query.toString()}`)
  },

  createTrade: (payload: TradeCreate) =>
    request<Trade>('/api/trades', { method: 'POST', body: JSON.stringify(payload) }),

  deleteTrade: (id: number) => request<void>(`/api/trades/${id}`, { method: 'DELETE' }),

  stats: (start?: string, end?: string) => {
    const query = new URLSearchParams()
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<TradeStats>(`/api/trades/stats${suffix}`)
  },
}
