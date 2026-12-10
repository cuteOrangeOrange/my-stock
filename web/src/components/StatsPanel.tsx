import type { TradeStats } from '../types'
import { fmtMoney, fmtPrice, trendColor } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  stats: TradeStats | null
}

export function StatsPanel({ stats }: Props) {
  const overview = stats?.overview
  const positions = stats?.positions ?? []
  // 最近 3 笔平仓：填补「指标 + 持仓」之间的空档，也顺手交代了这几笔是怎么亏的
  const recent = [...(stats?.closed_trades ?? [])]
    .sort((a, b) => b.sell_date.localeCompare(a.sell_date))
    .slice(0, 3)

  const cells = [
    { label: '交易笔数', value: String(overview?.trade_count ?? 0), className: 'text-ink' },
    {
      label: '已实现盈亏',
      value: fmtMoney(overview?.realized_pnl ?? 0),
      className: trendColor(overview?.realized_pnl),
    },
    {
      label: '胜率',
      value: overview?.win_rate == null ? '—' : `${(overview.win_rate * 100).toFixed(0)}%`,
      className: 'text-ink',
    },
    {
      label: '盈亏比',
      value: overview?.profit_factor == null ? '—' : overview.profit_factor.toFixed(2),
      className: 'text-ink',
    },
  ]

  return (
    <Card>
      <CardHeader
        title="近 30 日表现"
        subtitle={
          stats?.range?.start
            ? `${stats.range.start.slice(5)} ~ ${stats.range.end?.slice(5) ?? ''} · FIFO 已实现`
            : 'FIFO 已实现口径 · 含手续费'
        }
        right={
          <span className="whitespace-nowrap text-[10px] text-faint">
            平仓 {overview?.closed_count ?? 0} · 持仓 {positions.length}
          </span>
        }
      />

      {/* 四个指标一格一格摊平，左右边界与下面持仓表共用同一套 padding */}
      <div className="grid grid-cols-4 divide-x divide-line">
        {cells.map((cell) => (
          <div key={cell.label} className="px-2 py-2.5 text-center">
            <div className={`tnum text-[14.5px] font-medium leading-tight ${cell.className}`}>
              {cell.value}
            </div>
            <div className="mt-0.5 text-[9.5px] text-faint">{cell.label}</div>
          </div>
        ))}
      </div>

      <div className="border-t border-line">
        <div className="flex items-baseline justify-between px-3 pb-1 pt-1.5">
          <span className="text-[10px] text-subtle">当前持仓</span>
          <span className="text-[9px] text-faint">FIFO 成本</span>
        </div>

        {positions.length === 0 ? (
          <p className="px-3 pb-2 text-[11px] text-subtle">空仓</p>
        ) : (
          <>
            <div className="grid grid-cols-[minmax(0,1fr)_54px_62px] gap-1.5 border-b border-line/60 px-3 pb-1 text-[9px] text-faint">
              <span>标的</span>
              <span className="text-right">股数</span>
              <span className="text-right">成本</span>
            </div>
            {positions.map((position) => (
              <div
                key={position.symbol}
                className="grid grid-cols-[minmax(0,1fr)_54px_62px] items-baseline gap-1.5 px-3 py-[3px] text-[11px] hover:bg-soft/60"
                title={`${position.symbol} · ${position.quantity} 股 · 成本 ${fmtPrice(
                  position.avg_cost,
                )} · 持仓成本合计 ${fmtMoney(position.cost)}`}
              >
                <span className="tnum truncate text-ink-2">{position.symbol}</span>
                <span className="tnum text-right text-muted">{position.quantity}</span>
                <span className="tnum text-right text-ink">{fmtPrice(position.avg_cost)}</span>
              </div>
            ))}
          </>
        )}
      </div>

      {recent.length ? (
        <div className="border-t border-line">
          <div className="flex items-baseline justify-between px-3 pb-1 pt-1.5">
            <span className="text-[10px] text-subtle">最近平仓</span>
            <span className="text-[9px] text-faint">FIFO 已实现</span>
          </div>
          {recent.map((trade) => (
            <div
              key={trade.id}
              className="grid grid-cols-[36px_minmax(0,1fr)_62px_44px] items-baseline gap-1.5 px-3 py-[3px] text-[10.5px] hover:bg-soft/60"
              title={`${trade.symbol} ${trade.name ?? ''} · ${trade.sell_date} 卖出 ${trade.matched_quantity} 股`}
            >
              <span className="tnum text-faint">{trade.sell_date.slice(5)}</span>
              <span className="tnum truncate text-ink-2">{trade.symbol}</span>
              <span className={`tnum text-right ${trendColor(trade.pnl)}`}>{fmtMoney(trade.pnl)}</span>
              <span className={`tnum text-right ${trendColor(trade.pnl)}`}>
                {trade.pnl_pct == null ? '—' : `${trade.pnl_pct > 0 ? '+' : ''}${trade.pnl_pct.toFixed(1)}%`}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </Card>
  )
}