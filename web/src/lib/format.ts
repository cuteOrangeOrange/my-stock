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

/** 成交量单位是「手」，展示为万手 */
export const fmtVolume = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(2)}`
  return String(value)
}

export const fmtMoney = (value?: number | null): string => {
  if (value == null || Number.isNaN(value)) return '—'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
}

/** 红涨绿跌（A 股约定，和美股相反） */
export const trendColor = (value?: number | null): string => {
  if (value == null || value === 0) return 'text-neutral-400'
  return value > 0 ? 'text-rose-400' : 'text-emerald-400'
}

export const trendBg = (value?: number | null): string => {
  if (value == null || value === 0) return 'bg-neutral-500/10 text-neutral-300'
  return value > 0 ? 'bg-rose-500/10 text-rose-400' : 'bg-emerald-500/10 text-emerald-400'
}

export const todayISO = (): string => {
  const now = new Date()
  const offset = now.getTimezoneOffset() * 60_000
  return new Date(now.getTime() - offset).toISOString().slice(0, 10)
}

export const shortDate = (iso: string): string => (iso ?? '').slice(5)
