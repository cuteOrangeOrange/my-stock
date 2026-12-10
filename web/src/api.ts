import type {
  DiagnoseResponse,
  HkConnectResponse,
  ScreenshotImportResult,
  ScreenshotParseResponse,
  ScreenshotTrade,
  QuoteSeries,
  SnapshotRow,
  StockName,
  SyncResult,
  TagStats,
  Attribution,
  TradeCreate,
  TradeList,
  TradePairs,
  TradePlan,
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

/** multipart 上传（截图识别）；不能带 Content-Type，交给浏览器生成 boundary */
async function upload<T>(path: string, form: FormData): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, { method: 'POST', body: form })
  } catch {
    throw new ApiError(0, '连不上后端，请先启动 uvicorn app.main:app --port 8000')
  }
  const text = await response.text()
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
      /** 库里一行行情都没有的标的（新加自选 / 截图导入），任何时候都该补 */
      empty_symbols: string[]
      needs_sync: boolean
    }>(
      `/api/quotes/freshness${
        symbols && symbols.length ? `?symbols=${encodeURIComponent(symbols.join(','))}` : ''
      }`,
    ),

  /** 交割单截图 → 结构化成交（只解析，不落库） */
  parseScreenshot: (file: File) => {
    const form = new FormData()
    form.append('file', file, file.name || 'screenshot.png')
    return upload<ScreenshotParseResponse>('/api/trades/parse-image', form)
  },

  /** 把勾选的成交批量入库；标的不在自选池会自动加入 */
  importTrades: (payload: {
    symbol?: string | null
    name?: string | null
    trades: ScreenshotTrade[]
    add_to_watchlist?: boolean
  }) =>
    request<ScreenshotImportResult>('/api/trades/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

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

  /** 港股通标的名单（本地缓存，不联网；query 可空） */
  hkConnect: (query?: string, limit = 200) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (query) params.set('query', query)
    return request<HkConnectResponse>(`/api/hk/connect?${params.toString()}`)
  },

  /** 重新拉取港股通名单（深交所官方源，约 700 只，要翻 36 页，约 10 秒） */
  refreshHkConnect: () =>
    request<{ count: number; updated_at: string | null }>('/api/hk/connect/refresh', {
      method: 'POST',
    }),

  /** 同步行情（阻塞到抓完）：加自选后用它把新标的的数据补上 */
  sync: (symbols: string[], startDate?: string) =>
    request<SyncResult>('/api/quotes/sync', {
      method: 'POST',
      body: JSON.stringify({ symbols, start_date: startDate ?? null }),
    }),

  /** limit 不传 / 为 0 表示不截断，返回库里全部历史 */
  bars: (symbol: string, limit?: number, signal: { fast?: number; slow?: number } | 'none' = {}) => {
    const query = new URLSearchParams({ ma: '5,20' })
    if (signal === 'none') query.set('signal', 'none')
    else {
      query.set('signal', 'ma_cross')
      if (signal.fast) query.set('fast', String(signal.fast))
      if (signal.slow) query.set('slow', String(signal.slow))
    }
    if (limit && limit > 0) query.set('limit', String(limit))
    return request<QuoteSeries>(`/api/quotes/${symbol}?${query.toString()}`)
  },

  /** AI 行情诊断：同一交易日同一模型走后端缓存，refresh=true 强制重算 */
  analyze: (symbol: string, options: { refresh?: boolean; lookback?: number } = {}) => {
    const query = new URLSearchParams()
    if (options.refresh) query.set('refresh', 'true')
    if (options.lookback) query.set('lookback', String(options.lookback))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<DiagnoseResponse>(`/api/analyze/${symbol}${suffix}`)
  },

  /** 买卖点建议（规则版，不调大模型）：买点条件 / 止盈止损位 / 今日纪律红线 */
  plan: (symbol: string) =>
    request<TradePlan>(`/api/advice/${encodeURIComponent(symbol)}`),

  trades: (start?: string, end?: string, limit = 50, symbol?: string) => {
    const query = new URLSearchParams({ limit: String(limit) })
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    if (symbol) query.set('symbol', symbol)
    return request<TradeList>(`/api/trades?${query.toString()}`)
  },

  createTrade: (payload: TradeCreate) =>
    request<Trade>('/api/trades', { method: 'POST', body: JSON.stringify(payload) }),

  deleteTrade: (id: number) => request<void>(`/api/trades/${id}`, { method: 'DELETE' }),

  /** FIFO 配对（K 线连线与点选定位） */
  pairs: (symbol: string) =>
    request<TradePairs>(`/api/trades/pairs?symbol=${encodeURIComponent(symbol)}`),

  /** 买卖点归因：按买入逻辑 / 当时情绪分组 */
  attribution: (start?: string, end?: string) => {
    const query = new URLSearchParams()
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    const suffix = query.toString() ? `?${query}` : ''
    return request<Attribution>(`/api/trades/attribution${suffix}`)
  },

  tagStats: (start?: string, end?: string) => {
    const query = new URLSearchParams()
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    const suffix = query.toString() ? `?${query}` : ''
    return request<TagStats>(`/api/trades/tag-stats${suffix}`)
  },

  stats: (start?: string, end?: string) => {
    const query = new URLSearchParams()
    if (start) query.set('start', start)
    if (end) query.set('end', end)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<TradeStats>(`/api/trades/stats${suffix}`)
  },
}
