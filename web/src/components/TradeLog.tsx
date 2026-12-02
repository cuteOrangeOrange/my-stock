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
          <span className="text-[10px] text-neutral-600">
            {loading ? '加载中…' : '按时间倒序'}
          </span>
        }
      />

      {trades.length === 0 ? (
        <div className="px-5 py-8 text-center text-[12px] text-neutral-500">
          {loading ? '加载中…' : '今天还没有交易记录'}
        </div>
      ) : (
        <ul className="max-h-[320px] divide-y divide-white/[0.04] overflow-auto">
          {trades.map((trade) => {
            const isBuy = trade.side === 'buy'
            return (
              <li key={trade.id} className="group px-5 py-3">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      isBuy ? 'bg-rose-500/15 text-rose-300' : 'bg-emerald-500/15 text-emerald-300'
                    }`}
                  >
                    {isBuy ? '买入' : '卖出'}
                  </span>
                  <span className="tnum text-[12.5px] font-medium text-neutral-200">
                    {trade.symbol}
                  </span>
                  <span className="truncate text-[11px] text-neutral-500">
                    {trade.name ?? ''}
                  </span>
                  <span className="tnum ml-auto text-[12px] text-neutral-300">
                    {fmtPrice(trade.price)}
                    <span className="ml-1 text-[11px] text-neutral-500">× {trade.quantity}</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => void onDelete(trade.id)}
                    className="ml-1 rounded px-1 text-[11px] text-neutral-700 opacity-0 transition group-hover:opacity-100 hover:text-rose-400"
                    title="删除"
                  >
                    ×
                  </button>
                </div>

                <div className="mt-1 flex items-center gap-2 text-[10.5px] text-neutral-600">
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
                        className="rounded-full bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-neutral-400"
                      >
                        {tag}
                      </span>
                    ))}
                    {trade.emotion ? (
                      <span className="text-[10px] text-amber-500/70">{trade.emotion}</span>
                    ) : null}
                  </div>
                ) : null}

                {trade.reason ? (
                  <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-neutral-500">
                    {trade.reason}
                  </p>
                ) : null}
                {trade.plan ? (
                  <p className="mt-0.5 text-[10.5px] text-sky-500/70">计划：{trade.plan}</p>
                ) : null}
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}
