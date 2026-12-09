import { useEffect, useMemo, useRef, useState } from 'react'
import type { Trade } from '../types'
import { fmtPrice, fmtSigned, signedAmount, todayISO } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  trades: Trade[]
  total: number
  loading: boolean
  hasMore: boolean
  onDelete: (id: number) => Promise<void>
  onLoadMore: () => void
  /** 从 K 线点 B/S 标记过来要定位的成交：id + 触发时刻（同一笔再点一次也要重新定位） */
  focus?: { id: number; at: number } | null
}

interface DayGroup {
  date: string
  items: Trade[]
  /** 买入总额（正） */
  buyAmount: number
  /** 卖出总额（负） */
  sellAmount: number
}

/** 后端按 trade_date 倒序返回，这里只做分组，不重新排序 */
function groupByDate(trades: Trade[]): DayGroup[] {
  const groups: DayGroup[] = []
  const index = new Map<string, DayGroup>()
  for (const trade of trades) {
    let group = index.get(trade.trade_date)
    if (!group) {
      group = { date: trade.trade_date, items: [], buyAmount: 0, sellAmount: 0 }
      index.set(trade.trade_date, group)
      groups.push(group)
    }
    group.items.push(trade)
    const signed = signedAmount(trade.amount, trade.side)
    if (signed >= 0) group.buyAmount += signed
    else group.sellAmount += signed
  }
  return groups
}

function weekdayLabel(date: string): string {
  const parsed = new Date(`${date}T00:00:00`)
  if (Number.isNaN(parsed.getTime())) return ''
  return `周${'日一二三四五六'[parsed.getDay()]}`
}

export function TradeLog({
  trades,
  total,
  loading,
  hasMore,
  onDelete,
  onLoadMore,
  focus = null,
}: Props) {
  const today = todayISO()
  const itemRefs = useRef(new Map<number, HTMLLIElement>())
  const [focusedId, setFocusedId] = useState<number | null>(null)
  // 目标那笔在更早的分页里时自动多翻几页；按 focus.at 计数，避免翻不到时死循环
  const attempts = useRef<{ at: number; n: number }>({ at: 0, n: 0 })

  useEffect(() => {
    if (!focus) return
    const element = itemRefs.current.get(focus.id)
    if (element) {
      element.scrollIntoView({ block: 'center', behavior: 'smooth' })
      setFocusedId(focus.id)
      const timer = window.setTimeout(() => setFocusedId(null), 2800)
      return () => window.clearTimeout(timer)
    }
    if (!hasMore || loading) return
    if (attempts.current.at !== focus.at) attempts.current = { at: focus.at, n: 0 }
    if (attempts.current.n >= 10) return
    attempts.current.n += 1
    onLoadMore()
  }, [focus, trades, hasMore, loading, onLoadMore])
  const groups = useMemo(() => groupByDate(trades), [trades])
  // 带符号加总：买入 +，卖出 -，得到净买入额
  const netAmount = trades.reduce((sum, trade) => sum + signedAmount(trade.amount, trade.side), 0)

  return (
    <Card>
      <CardHeader
        title="交易记录"
        subtitle={
          loading && trades.length === 0
            ? '加载中…'
            : `${groups.length} 个交易日 · 已显示 ${trades.length}/${total} 笔 · 净额 ${fmtSigned(netAmount)}`
        }
        right={
          <span className="text-[10px] text-faint">
            {focusedId != null ? '已定位到图上点的那笔' : '按日期倒序'}
          </span>
        }
      />

      {trades.length === 0 ? (
        <div className="px-5 py-8 text-center text-[12px] text-subtle">
          {loading ? '加载中…' : '还没有交易记录，手工录入或用交割单截图导入'}
        </div>
      ) : (
        <>
          <ul className="max-h-[460px] divide-y divide-line overflow-auto">
            {groups.map((group) => (
              <li key={group.date}>
                {/* 日期分组头：吸顶，滚动时知道自己在哪一天 */}
                <div className="sticky top-0 z-10 flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-line bg-panel/95 px-5 py-1.5 backdrop-blur">
                  <span className="tnum text-[11.5px] font-medium text-ink-2">{group.date}</span>
                  <span className="text-[10px] text-faint">{weekdayLabel(group.date)}</span>
                  {group.date === today ? (
                    <span className="rounded bg-up-soft px-1.5 py-0.5 text-[10px] text-up">今天</span>
                  ) : null}
                  <span className="ml-auto flex items-center gap-2 text-[10px] text-faint">
                    <span>{group.items.length} 笔</span>
                    {group.buyAmount > 0 ? (
                      <span className="tnum text-up">买 {fmtSigned(group.buyAmount)}</span>
                    ) : null}
                    {group.sellAmount < 0 ? (
                      <span className="tnum text-down">卖 {fmtSigned(group.sellAmount)}</span>
                    ) : null}
                    {group.buyAmount > 0 && group.sellAmount < 0 ? (
                      <span className="tnum text-ink-2">
                        净 {fmtSigned(group.buyAmount + group.sellAmount)}
                      </span>
                    ) : null}
                  </span>
                </div>

                <ul className="divide-y divide-line/60">
                  {group.items.map((trade) => {
                    const isBuy = trade.side === 'buy'
                    return (
                      <li
                        key={trade.id}
                        ref={(element) => {
                          if (element) itemRefs.current.set(trade.id, element)
                          else itemRefs.current.delete(trade.id)
                        }}
                        className={`group px-5 py-3 transition-colors duration-500 ${
                          focusedId === trade.id
                            ? 'bg-up-soft/60 ring-1 ring-inset ring-rose-500/35'
                            : ''
                        }`}
                      >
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
                            <span className="ml-1 text-[11px] text-subtle">
                              × {trade.quantity}
                            </span>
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
                          {trade.trade_time ? (
                            <span className="tnum">{trade.trade_time}</span>
                          ) : (
                            <span className="text-faint">未记时间</span>
                          )}
                          <span className={`tnum ${isBuy ? 'text-up' : 'text-down'}`}>
                            ¥{fmtSigned(signedAmount(trade.amount, trade.side))}
                          </span>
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
                        {trade.stop_loss != null || trade.target_price != null ? (
                          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[10.5px] text-info">
                            {trade.stop_loss != null ? (
                              <span className="tnum">
                                止损 {fmtPrice(trade.stop_loss)}
                                <span className="text-faint">
                                  {' '}
                                  ({(((trade.stop_loss - trade.price) / trade.price) * 100).toFixed(1)}%)
                                </span>
                              </span>
                            ) : null}
                            {trade.target_price != null ? (
                              <span className="tnum">
                                目标 {fmtPrice(trade.target_price)}
                                <span className="text-faint">
                                  {' '}
                                  (+{(((trade.target_price - trade.price) / trade.price) * 100).toFixed(1)}%)
                                </span>
                              </span>
                            ) : null}
                          </p>
                        ) : null}
                        {trade.plan ? (
                          <p className="mt-0.5 text-[10.5px] text-info">计划：{trade.plan}</p>
                        ) : null}
                      </li>
                    )
                  })}
                </ul>
              </li>
            ))}
          </ul>

          {hasMore ? (
            <div className="border-t border-line px-5 py-2.5">
              <button
                type="button"
                onClick={onLoadMore}
                disabled={loading}
                className="w-full rounded-lg border border-line-2 py-1.5 text-[11.5px] text-ink-2 transition hover:border-rose-500/40 hover:text-ink disabled:opacity-50"
              >
                {loading ? '加载中…' : `加载更多（还有 ${total - trades.length} 笔）`}
              </button>
            </div>
          ) : null}
        </>
      )}
    </Card>
  )
}
