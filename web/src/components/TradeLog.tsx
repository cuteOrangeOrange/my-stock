import type { Trade } from '../types'
import { fmtMoney, fmtPrice } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  trades: Trade[]
  loading: boolean
  onDelete: (id: number) => Promise<void>
}

export function TradeLog({ trades, loading, onDelete }: Props) {
  const total = trades.reduce((sum, trade) => sum + trade.amount, 0)

  return (
    <Card>
      <CardHeader
        title="今日交易记录"
        subtitle={`${trades.length} 笔 · 合计 ${fmtMoney(total)}`}
        right={
          <span className="text-[10px] text-faint">
            {loading ? '加载中…' : '按时间倒序'}
          </span>
        }
      />

      {trades.length === 0 ? (
        <div className="px-5 py-8 text-center text-[12px] text-subtle">
          {loading ? '加载中…' : '今天还没有交易记录'}
        </div>
      ) : (
        <ul className="max-h-[320px] divide-y divide-line overflow-auto">
          {trades.map((trade) => {
            const isBuy = trade.side === 'buy'
            return (
              <li key={trade.id} className="group px-5 py-3">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      isBuy ? 'bg-up-soft text-up' : 'bg-down-soft text-down'
                    }`}
                  >
                    {isBuy ? '买入' : '卖出'}
                  </span>
                  <span className="tnum text-[12.5px] font-medium text-ink">
                    {trade.symbol}
                  </span>
                  <span className="truncate text-[11px] text-subtle">
                    {trade.name ?? ''}
                  </span>
                  <span className="tnum ml-auto text-[12px] text-ink-2">
                    {fmtPrice(trade.price)}
                    <span className="ml-1 text-[11px] text-subtle">× {trade.quantity}</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => void onDelete(trade.id)}
                    className="ml-1 rounded px-1 text-[11px] text-faint opacity-0 transition group-hover:opacity-100 hover:text-up"
                    title="删除"
                  >
                    ×
                  </button>
                </div>

                <div className="mt-1 flex items-center gap-2 text-[10.5px] text-faint">
                  <span className="tnum">{trade.trade_date}</span>
                  {trade.trade_time ? <span className="tnum">{trade.trade_time}</span> : null}
                  <span className="tnum">¥{fmtMoney(trade.amount)}</span>
                  {trade.fee > 0 ? <span className="tnum">费 {trade.fee}</span> : null}
                </div>

                {trade.tags.length > 0 || trade.emotion ? (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                    {trade.tags.map((tag) => (
                      <span
                        key={tag}
                        className="rounded-full bg-soft-2 px-1.5 py-0.5 text-[10px] text-muted"
                      >
                        {tag}
                      </span>
                    ))}
                    {trade.emotion ? (
                      <span className="text-[10px] text-warn">{trade.emotion}</span>
                    ) : null}
                  </div>
                ) : null}

                {trade.reason ? (
                  <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-subtle">
                    {trade.reason}
                  </p>
                ) : null}
                {trade.plan ? (
                  <p className="mt-0.5 text-[10.5px] text-info">计划：{trade.plan}</p>
                ) : null}
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}
