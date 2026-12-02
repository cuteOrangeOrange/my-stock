import type { TradeStats } from '../types'
import { fmtMoney, fmtPrice, trendColor } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  stats: TradeStats | null
}

export function StatsPanel({ stats }: Props) {
  const overview = stats?.overview
  const positions = stats?.positions ?? []

  const cells = [
    { label: '交易笔数', value: String(overview?.trade_count ?? 0), className: 'text-neutral-200' },
    {
      label: '已实现盈亏',
      value: fmtMoney(overview?.realized_pnl ?? 0),
      className: trendColor(overview?.realized_pnl),
    },
    {
      label: '胜率',
      value: overview?.win_rate == null ? '—' : `${(overview.win_rate * 100).toFixed(0)}%`,
      className: 'text-neutral-200',
    },
    {
      label: '盈亏比',
      value: overview?.profit_factor == null ? '—' : overview.profit_factor.toFixed(2),
      className: 'text-neutral-200',
    },
  ]

  return (
    <Card>
      <CardHeader
        title="近 30 日表现"
        subtitle="FIFO 已实现口径 · 含手续费"
        right={
          <span className="text-[10px] text-neutral-600">
            平仓 {overview?.closed_count ?? 0} 笔
          </span>
        }
      />

      <div className="grid grid-cols-4 divide-x divide-white/[0.05]">
        {cells.map((cell) => (
          <div key={cell.label} className="px-3 py-3 text-center">
            <div className={`tnum text-[15px] font-medium ${cell.className}`}>{cell.value}</div>
            <div className="mt-0.5 text-[10px] text-neutral-600">{cell.label}</div>
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-white/[0.05] px-5 py-3">
        <span className="text-[11px] text-neutral-600">当前持仓</span>
        {positions.length === 0 ? (
          <span className="text-[11px] text-neutral-500">空仓</span>
        ) : (
          positions.map((position) => (
            <span key={position.symbol} className="text-[11px] text-neutral-400">
              <span className="tnum text-neutral-200">{position.symbol}</span>{' '}
              <span className="tnum">{position.quantity}</span> 股 · 成本{' '}
              <span className="tnum">{fmtPrice(position.avg_cost)}</span>
            </span>
          ))
        )}
      </div>
    </Card>
  )
}
