/** 数字格式化：A 股习惯用「万 / 亿」，并且红涨绿跌。 */

export const fmtPrice = (value?: number | null): string =>
  value == null || Number.isNaN(value) ? '—' : value.toFixed(2)

export const fmtPct = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toFixed(2)}%`
}

/** 成交额：1.23 亿 / 4560 万 */
export const fmtAmount = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)} 亿`
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(0)} 万`
  return value.toFixed(0)
}

/**
 * 成交量：A 股库里存「手」，港股存「股」（新浪港股不给手），
 * 所以港股按万股展示，避免把 2400 万股写成 2400 万手。
 */
export const fmtVolume = (value?: number | null, market?: 'cn' | 'hk'): string => {
  if (value == null || Number.isNaN(value)) return '—'
  if (market === 'hk') {
    if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)} 亿股`
    return `${(value / 1e4).toFixed(0)} 万股`
  }
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(2)}`
  return String(value)
}

export const fmtMoney = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
}

/**
 * 交易现金流符号：买入是「掏出去的钱」记正，卖出是「收回来得钱」记负，
 * 这样加总起来就是净买入额（当前看板约定）。
 */
export const signedAmount = (amount: number, side: 'buy' | 'sell'): number =>
  side === 'buy' ? Math.abs(amount) : -Math.abs(amount)

/** 带正负号的金额：+11,640 / -20,517 / 0 */
export const fmtSigned = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  const sign = value > 0 ? '+' : value < 0 ? '-' : ''
  return `${sign}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
}

/** 红涨绿跌（A 股约定，和美股相反） */
export const trendColor = (value?: number | null): string => {
  if (value == null || value === 0) return 'text-muted'
  return value > 0 ? 'text-up' : 'text-down'
}

export const trendBg = (value?: number | null): string => {
  if (value == null || value === 0) return 'bg-soft-2 text-muted'
  return value > 0 ? 'bg-up-soft text-up' : 'bg-down-soft text-down'
}

export const todayISO = (): string => {
  const now = new Date()
  const offset = now.getTimezoneOffset() * 60_000
  return new Date(now.getTime() - offset).toISOString().slice(0, 10)
}

/** 往前推 N 天的日期（本地时区），用于「近 30 日」这类统计窗口 */
export const daysAgoISO = (days: number): string => {
  const now = new Date()
  now.setDate(now.getDate() - days)
  const offset = now.getTimezoneOffset() * 60_000
  return new Date(now.getTime() - offset).toISOString().slice(0, 10)
}

export const shortDate = (iso: string): string => (iso ?? '').slice(5)
