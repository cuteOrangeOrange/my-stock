import type { StatsOverview } from '../types'
import { fmtMoney, trendColor } from '../lib/format'
import { Dot } from './ui'

interface Props {
  status: 'loading' | 'online' | 'offline'
  lastDate: string | null
  refreshing: boolean
  onRefresh: () => void
  overview: StatsOverview | null
}

export function Header({ status, lastDate, refreshing, onRefresh, overview }: Props) {
  const winRate = overview?.win_rate
  return (
    <header className="sticky top-0 z-20 border-b border-white/[0.06] bg-[#08090b]/90 backdrop-blur">
      <div className="mx-auto flex max-w-[1600px] flex-wrap items-center gap-x-6 gap-y-3 px-5 py-3">
        <div className="flex items-center gap-3">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-rose-500 to-orange-500 text-[13px] font-bold text-white">
            股
          </div>
          <div className="leading-tight">
            <div className="text-[15px] font-semibold text-neutral-100">my-stock</div>
            <div className="text-[11px] text-neutral-500">自选股 · 行情 · 交易复盘</div>
          </div>
        </div>

        <div className="hidden h-8 w-px bg-white/[0.06] sm:block" />

        <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-[11px] text-neutral-500">
          <span>
            最新交易日 <span className="tnum text-neutral-300">{lastDate ?? '—'}</span>
          </span>
          <span>
            今日成交 <span className="tnum text-neutral-300">{overview?.trade_count ?? 0}</span> 笔
          </span>
          <span>
            近30日已实现{' '}
            <span className={`tnum ${trendColor(overview?.realized_pnl)}`}>
              {fmtMoney(overview?.realized_pnl ?? 0)}
            </span>
          </span>
          <span>
            胜率{' '}
            <span className="tnum text-neutral-300">
              {winRate == null ? '—' : `${(winRate * 100).toFixed(0)}%`}
            </span>
          </span>
        </div>

        <div className="ml-auto flex items-center gap-3">
          <div className="flex items-center gap-1.5 rounded-full border border-white/[0.06] bg-white/[0.02] px-2.5 py-1 text-[11px] text-neutral-400">
            <Dot status={status} />
            {status === 'online' ? '后端已连接' : status === 'offline' ? '后端离线' : '连接中'}
          </div>
          <button
            type="button"
            onClick={onRefresh}
            disabled={refreshing}
            className="rounded-lg border border-white/[0.08] bg-white/[0.03] px-3 py-1.5 text-[12px] text-neutral-300 transition hover:border-white/20 hover:bg-white/[0.06] disabled:opacity-50"
          >
            {refreshing ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>
    </header>
  )
}
