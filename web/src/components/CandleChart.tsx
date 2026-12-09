import { useMemo, useState } from 'react'
import type { Bar, PairSummary, SignalPoint, SignalStats, Trade, TradePair } from '../types'
import { fmtAmount, fmtPct, fmtPrice, fmtVolume, shortDate, trendColor } from '../lib/format'
import { useElementSize } from '../hooks/useElementSize'
import { Card, CardHeader } from './ui'

interface Props {
  symbol: string | null
  name?: string
  bars: Bar[]
  /** 当前标的的成交记录：按 trade_date 对齐到蜡烛上打 B / S */
  trades?: Trade[]
  /** FIFO 配对结果：把买入批次和它的卖出连成一条线，并在卖点旁标收益率 */
  pairs?: TradePair[]
  /** 配对汇总（胜率 / 已实现盈亏），放在图例里 */
  pairSummary?: PairSummary | null
  /** 点 B/S 标记：定位到右侧交易记录 */
  onSelectTrade?: (id: number) => void
  /** 当前被定位的成交 id：标记加一圈高亮 */
  focusTradeId?: number | null
  /** MA5×MA20 战法信号（后端按全量历史算好，前端只负责画） */
  signals?: SignalPoint[]
  /** 该战法的历史胜率统计 */
  signalStats?: SignalStats | null
  loading: boolean
  error: string | null
  /** 点「AI 诊断」：由 App 打开抽屉 */
  onDiagnose?: (symbol: string) => void
  /** 空数据时手动拉一次历史日线 */
  onSync?: (symbol: string) => void
  syncing?: boolean
  /** 显示窗口（日线根数）。0 = 全部历史 */
  range: number
  onRange: (bars: number) => void
}

/** K 线显示区间：默认 3 年（约 750 个交易日），可选全部 */
export const RANGES: { label: string; value: number }[] = [
  { label: '3月', value: 60 },
  { label: '6月', value: 120 },
  { label: '1年', value: 250 },
  { label: '3年', value: 750 },
  { label: '全部', value: 0 },
]

const HEIGHT = 384
const PAD = { top: 12, right: 58, bottom: 24, left: 14 }

/** 简易 K 线：纯 SVG 手绘，不引图表库（体积极小、样式完全可控）。 */
export function CandleChart({
  symbol,
  name,
  bars,
  trades = [],
  pairs = [],
  pairSummary = null,
  onSelectTrade,
  focusTradeId = null,
  signals = [],
  signalStats = null,
  loading,
  error,
  onDiagnose,
  onSync,
  syncing = false,
  range,
  onRange,
}: Props) {
  const [sizeRef, width] = useElementSize<HTMLDivElement>()
  const [hover, setHover] = useState<number | null>(null)
  // 5 位 = 港股：成交量存的是「股」而不是「手」，浮层单位要跟着换
  const isHk = (symbol ?? '').length === 5
  // 战法信号默认显示，可以一键关掉（真实成交点还是留着）
  const [showSignals, setShowSignals] = useState(true)

  const geo = useMemo(() => {
    const chartWidth = Math.max(width || 760, 320)
    const innerW = chartWidth - PAD.left - PAD.right
    const innerH = HEIGHT - PAD.top - PAD.bottom
    const priceH = Math.round(innerH * 0.72)
    const gap = 14
    const volH = innerH - priceH - gap
    const n = bars.length
    const slot = n > 0 ? innerW / n : innerW
    const bodyW = Math.max(1.2, Math.min(11, slot * 0.62))

    let min = Number.POSITIVE_INFINITY
    let max = Number.NEGATIVE_INFINITY
    let maxVol = 1
    for (const bar of bars) {
      const low = bar.low ?? bar.close ?? 0
      const high = bar.high ?? bar.close ?? 0
      if (low > 0) min = Math.min(min, low)
      if (high > 0) max = Math.max(max, high)
      maxVol = Math.max(maxVol, bar.volume ?? 0)
    }
    if (!Number.isFinite(min) || !Number.isFinite(max) || min <= 0) {
      min = 0
      max = 1
    }
    if (max - min < 1e-9) {
      max += max * 0.01 + 1
      min -= min * 0.01 + 1
    }
    const offset = (max - min) * 0.06
    min -= offset
    max += offset

    const x = (index: number) => PAD.left + slot * (index + 0.5)
    const yPrice = (price: number) => PAD.top + ((max - price) / (max - min)) * priceH
    const yVol = (volume: number) =>
      PAD.top + priceH + gap + volH - (volume / maxVol) * volH

    const maPath = (key: 'ma5' | 'ma20') => {
      const points: string[] = []
      bars.forEach((bar, index) => {
        const value = bar[key]
        if (value != null) points.push(`${x(index).toFixed(1)},${yPrice(value).toFixed(1)}`)
      })
      return points.length > 1 ? `M${points.join('L')}` : ''
    }

    const ticks = Array.from({ length: 5 }, (_, i) => {
      const price = max - ((max - min) * i) / 4
      return { price, y: yPrice(price) }
    })

    // 跨度跨年时用「年-月」，否则「月-日」，避免多年视图里标签全是 08-25 分不清年份
    const spanYears = n > 1 ? Number(bars[n - 1].trade_date.slice(0, 4)) - Number(bars[0].trade_date.slice(0, 4)) : 0
    const labelStep = Math.max(1, Math.ceil(n / 6))
    const xLabels = bars
      .map((bar, index) => ({
        index,
        date: bar.trade_date,
        text: spanYears > 0 ? bar.trade_date.slice(0, 7) : shortDate(bar.trade_date),
      }))
      .filter(({ index }) => index % labelStep === 0)

    // ---- 交易点：成交日期对齐到当天（非交易日则对齐到之前最近的一根）蜡烛 ----
    const priceTop = PAD.top
    const priceBottom = PAD.top + priceH
    const clampY = (value: number) => Math.min(priceBottom - 3, Math.max(priceTop + 3, value))
    const indexByDate = new Map<string, number>()
    bars.forEach((bar, index) => indexByDate.set(bar.trade_date, index))
    const alignIndex = (date: string): number => {
      const exact = indexByDate.get(date)
      if (exact != null) return exact
      let lo = 0
      let hi = n - 1
      let found = -1
      while (lo <= hi) {
        const mid = (lo + hi) >> 1
        if (bars[mid].trade_date <= date) {
          found = mid
          lo = mid + 1
        } else {
          hi = mid - 1
        }
      }
      return found
    }

    // 同一根蜡烛上同方向的成交合并成一个标记：点按各自成交价画，标签只出一个 "B2 / S1"，
    // 否则同一天多笔成交会把标签叠成一团（真实场景：一天分几次买）
    const clusters = new Map<string, { index: number; side: 'buy' | 'sell'; trades: Trade[] }>()
    for (const trade of trades) {
      const index = alignIndex(trade.trade_date)
      if (index < 0 || index >= n) continue // 成交发生在窗口之前，图上不画
      const key = `${index}-${trade.side}`
      const hit = clusters.get(key)
      if (hit) hit.trades.push(trade)
      else clusters.set(key, { index, side: trade.side, trades: [trade] })
    }

    // 卖出点收益率：按「这笔卖出整体」算（总盈亏 ÷ 总成本）；一个卖点平多批也只出一个数
    const sellStats = new Map<number, { pnl: number; cost: number }>()
    for (const pair of pairs) {
      const stat = sellStats.get(pair.sell_id) ?? { pnl: 0, cost: 0 }
      stat.pnl += pair.pnl
      stat.cost += pair.unit_cost * pair.quantity
      sellStats.set(pair.sell_id, stat)
    }

    const tradeMarks: {
      key: string
      index: number
      x: number
      side: 'buy' | 'sell'
      /** 每个圆点带成交 id：点它就能定位到右侧那条记录 */
      dots: { y: number; id: number }[]
      labelY: number
      label: string
      /** 卖点旁的收益率，如「−1.2%」；买点没有 */
      pctText: string | null
      pctTone: 'up' | 'down' | 'flat'
      /** 太密（3 年视图）时不出收益率，只留字母，细节走 hover 浮层 */
      showPct: boolean
      labelX: number
      labelAnchor: 'middle' | 'end'
      anchorY: number
      title: string
    }[] = []
    clusters.forEach((cluster) => {
      const cx = x(cluster.index)
      const bar = bars[cluster.index]
      const dots = cluster.trades
        .map((trade) => ({ y: clampY(yPrice(trade.price)), id: trade.id }))
        .sort((a, b) => a.y - b.y)
      const edge =
        cluster.side === 'buy'
          ? clampY(yPrice(bar?.low ?? cluster.trades[0].price))
          : clampY(yPrice(bar?.high ?? cluster.trades[0].price))
      // 买点标在下影线外，卖点标在上影线外，避免压住蜡烛实体
      const dotYs = dots.map((dot) => dot.y)
      const anchorY = cluster.side === 'buy' ? Math.max(edge, ...dotYs) : Math.min(edge, ...dotYs)
      const labelY = Math.min(
        priceBottom - 4,
        Math.max(priceTop + 8, anchorY + (cluster.side === 'buy' ? 13 : -13)),
      )
      const label =
        cluster.trades.length > 1
          ? `${cluster.side === 'buy' ? 'B' : 'S'}${cluster.trades.length}`
          : cluster.side === 'buy'
            ? 'B'
            : 'S'
      let pctText: string | null = null
      let pctTone: 'up' | 'down' | 'flat' = 'flat'
      if (cluster.side === 'sell') {
        let pnl = 0
        let cost = 0
        for (const trade of cluster.trades) {
          const stat = sellStats.get(trade.id)
          if (stat) {
            pnl += stat.pnl
            cost += stat.cost
          }
        }
        if (cost > 0) {
          const pct = (pnl / cost) * 100
          const abs = Math.abs(pct)
          pctText = `${pct > 0 ? '+' : pct < 0 ? '−' : ''}${abs.toFixed(abs >= 100 ? 0 : 1)}%`
          pctTone = pct > 0 ? 'up' : pct < 0 ? 'down' : 'flat'
        }
      }
      const title = cluster.trades
        .map(
          (trade) =>
            `${trade.side === 'buy' ? '买入' : '卖出'} ${trade.trade_date}${
              trade.trade_time ? ` ${trade.trade_time}` : ''
            } · ${fmtPrice(trade.price)} × ${trade.quantity} 股 · ¥${trade.amount.toLocaleString('zh-CN', {
              maximumFractionDigits: 0,
            })}`,
        )
        .join('\n')
      tradeMarks.push({
        key: `${cluster.index}-${cluster.side}`,
        index: cluster.index,
        x: cx,
        side: cluster.side,
        dots,
        labelY,
        label,
        pctText,
        pctTone,
        showPct: slot >= 5,
        labelX: cx,
        labelAnchor: 'middle',
        anchorY,
        title,
      })
    })

    // 标签排位：卖点标签后面挂了收益率（「S2 −1.4%」），宽度是单个字母的两倍多，
    // 光按「相邻几根蜡烛」错级不够，而且原来只往上错，撞到价格区顶边会被 clamp 到同一行，
    // 601985 在 6 月视图就出现了 S / S2 两个百分比叠在一起。
    // 改成贪心：从离标记最近的一行开始找空位，被占就往外挪，撞到上下边界就翻向另一侧。
    const labelWidth = (mark: (typeof tradeMarks)[number]) =>
      mark.label.length * 6.2 + (mark.showPct && mark.pctText ? 4 + mark.pctText.length * 5.4 : 0)
    const placedLabels: { x: number; y: number; w: number }[] = []
    // 卖点先排（信息多），买点再让位：两侧共用一个占位表，避免 B 和 S 互相压住
    for (const side of ['sell', 'buy'] as const) {
      const list = tradeMarks.filter((mark) => mark.side === side).sort((a, b) => a.index - b.index)
      const dir = side === 'buy' ? 1 : -1
      for (const mark of list) {
        const w = labelWidth(mark)
        // 贴右边轴时改成右对齐向左排，别把数字顶到价格轴上
        const flip = mark.x + w / 2 > chartWidth - PAD.right - 1
        mark.labelAnchor = flip ? 'end' : 'middle'
        mark.labelX = flip ? mark.x - 3 : mark.x
        const xEff = flip ? mark.labelX - w / 2 : mark.x
        const rows: number[] = []
        for (let k = 0; k < 5; k += 1) {
          rows.push(mark.anchorY + dir * (13 + k * 14))
          rows.push(mark.anchorY - dir * (13 + k * 14))
        }
        const fits = (cand: number) =>
          cand >= priceTop + 8 &&
          cand <= (side === 'buy' ? priceBottom - 4 : priceTop + (priceBottom - priceTop) * 0.62) &&
          !placedLabels.some(
            (p) => Math.abs(p.y - cand) < 11.5 && Math.abs(p.x - xEff) < (p.w + w) / 2 + 3,
          )
        let y = rows.find(fits)
        if (y === undefined) {
          // 实在没地方（成交簇挤满整屏），退回最近的一行，宁可压一点也不丢信息
          y = Math.min(
            side === 'buy' ? priceBottom - 4 : priceTop + (priceBottom - priceTop) * 0.62,
            Math.max(priceTop + 8, mark.anchorY + dir * 13),
          )
        }
        mark.labelY = y
        placedLabels.push({ x: xEff, y, w })
      }
    }

    // ---- FIFO 配对连线：买入批次 ↔ 它被卖掉的那笔卖出，盈利红虚线、亏损绿虚线 ----
    // 同一天买入的多批、被同一笔卖出平掉时，线会完全重合：按「买点 × 卖点」合并成一条，
    // 否则一天分三次建仓、一次减仓就能画出三条一模一样的线，图上全是毛。
    // 收益率按「这笔卖出整体」算（总盈亏 ÷ 总成本），一个卖点只标一个百分比。
    const linkGroups = new Map<
      string,
      {
        buyIndex: number
        sellIndex: number
        buyDate: string
        sellDate: string
        buyAmount: number
        sellAmount: number
        quantity: number
        cost: number
        pnl: number
        lots: number
        buyIds: number[]
        sellIds: number[]
      }
    >()
    for (const pair of pairs) {
      const buyIndex = alignIndex(pair.buy_date)
      const sellIndex = alignIndex(pair.sell_date)
      // 两端都在窗口里才连线；买点在窗口左侧之外时只保留卖点标记，不画半截线
      if (buyIndex < 0 || sellIndex < 0) continue
      const key = `${buyIndex}-${sellIndex}`
      const link = linkGroups.get(key) ?? {
        buyIndex,
        sellIndex,
        buyDate: pair.buy_date,
        sellDate: pair.sell_date,
        buyAmount: 0,
        sellAmount: 0,
        quantity: 0,
        cost: 0,
        pnl: 0,
        lots: 0,
        buyIds: [],
        sellIds: [],
      }
      link.buyAmount += pair.buy_price * pair.quantity
      link.sellAmount += pair.sell_price * pair.quantity
      link.quantity += pair.quantity
      link.cost += pair.unit_cost * pair.quantity
      link.pnl += pair.pnl
      link.lots += 1
      link.buyIds.push(pair.buy_id)
      link.sellIds.push(pair.sell_id)
      linkGroups.set(key, link)
    }

    const pairLinks = Array.from(linkGroups.values()).map((link) => {
      const pct = link.cost > 0 ? (link.pnl / link.cost) * 100 : 0
      const avgBuy = link.quantity > 0 ? link.buyAmount / link.quantity : 0
      const avgSell = link.quantity > 0 ? link.sellAmount / link.quantity : 0
      const lots = link.lots > 1 ? ` ×${link.lots} 批` : ''
      return {
        key: `${link.buyIndex}-${link.sellIndex}`,
        x1: x(link.buyIndex),
        y1: clampY(yPrice(avgBuy)),
        x2: x(link.sellIndex),
        y2: clampY(yPrice(avgSell)),
        pnl: link.pnl,
        buyIds: link.buyIds,
        sellIds: link.sellIds,
        title: `${link.buyDate} 买入${lots} ${fmtPrice(avgBuy)} → ${link.sellDate} 卖出 ${fmtPrice(
          avgSell,
        )}
${link.quantity} 股 · ${link.pnl >= 0 ? '+' : '−'}¥${Math.abs(link.pnl).toFixed(0)} · ${
          pct > 0 ? '+' : ''
        }${pct.toFixed(2)}%`,
      }
    })

    // ---- 战法信号：B 标在当日最低价下方、S 标在最高价上方，实心圆 + 白字，
    //      和「真实成交点」（细虚线 + 小圆点 + B/S 文本）刻意做出区分，避免看混 ----
    const signalMarks: {
      key: string
      index: number
      x: number
      y: number
      side: 'buy' | 'sell'
      point: SignalPoint
    }[] = []
    if (showSignals) {
      for (const point of signals) {
        const index = alignIndex(point.trade_date)
        if (index < 0 || index >= n) continue // 信号在窗口之外，图上不画
        const bar = bars[index]
        const base = point.side === 'buy' ? bar?.low ?? point.price : bar?.high ?? point.price
        if (base == null) continue
        const y =
          point.side === 'buy'
            ? clampY(yPrice(base) + 16)
            : clampY(yPrice(base) - 16)
        signalMarks.push({
          key: `${point.trade_date}-${point.side}`,
          index,
          x: x(index),
          y,
          side: point.side,
          point,
        })
      }
    }

    return {
      chartWidth,
      tradeMarks,
      pairLinks,
      signalMarks,
      priceH,
      volH,
      volTop: PAD.top + priceH + gap,
      slot,
      bodyW,
      min,
      max,
      x,
      yPrice,
      yVol,
      ma5: maPath('ma5'),
      ma20: maPath('ma20'),
      ticks,
      xLabels,
    }
  }, [bars, width, trades, pairs, signals, showSignals])

  const active = hover != null ? bars[hover] : undefined
  const activeTrades = active ? trades.filter((item) => item.trade_date === active.trade_date) : []
  const activeSignals = active
    ? signals.filter((item) => item.trade_date === active.trade_date)
    : []
  // 光标停在某个卖出日时，顺手把「这笔卖出整体赚了多少」算出来放进浮层
  const activePairs = useMemo(() => {
    if (!active) return []
    const groups = new Map<number, { pnl: number; cost: number; count: number }>()
    for (const pair of pairs) {
      if (pair.sell_date !== active.trade_date) continue
      const group = groups.get(pair.sell_id) ?? { pnl: 0, cost: 0, count: 0 }
      group.pnl += pair.pnl
      group.cost += pair.unit_cost * pair.quantity
      group.count += 1
      groups.set(pair.sell_id, group)
    }
    return Array.from(groups.entries()).map(([sellId, group]) => ({
      sellId,
      count: group.count,
      pnl: group.pnl,
      pct: group.cost > 0 ? (group.pnl / group.cost) * 100 : 0,
    }))
  }, [active, pairs])
  const latest = bars.length ? bars[bars.length - 1] : undefined

  function handleMove(event: React.MouseEvent<HTMLDivElement>) {
    const element = sizeRef.current
    if (!element || bars.length === 0) return
    const rect = element.getBoundingClientRect()
    const relativeX = event.clientX - rect.left
    const index = Math.floor((relativeX - PAD.left) / geo.slot)
    setHover(Math.max(0, Math.min(bars.length - 1, index)))
  }

  return (
    <Card>
      <CardHeader
        title={symbol ? `${symbol} ${name ?? ''} · 日线` : 'K 线'}
        subtitle={
          latest
            ? `区间 ${bars[0]?.trade_date} ~ ${latest.trade_date} · 共 ${bars.length} 根 · 不复权`
            : '选择左侧任意标的查看'
        }
        right={
          <div className="flex items-center gap-2.5">
            {latest ? (
              <div className="flex items-baseline gap-2">
                <span className={`tnum text-[18px] font-semibold ${trendColor(latest.pct_change)}`}>
                  {fmtPrice(latest.close)}
                </span>
                <span className={`tnum text-[12px] ${trendColor(latest.pct_change)}`}>
                  {fmtPct(latest.pct_change)}
                </span>
              </div>
            ) : null}
            {symbol && onDiagnose ? (
              <button
                type="button"
                onClick={() => onDiagnose(symbol)}
                title="读取最近 250 根日线（约一年），给出趋势 / 关键位 / 量价配合"
                className="group flex shrink-0 items-center gap-1.5 rounded-lg border border-rose-500/35 bg-up-soft px-2 py-1 text-[11px] font-medium text-up transition hover:border-rose-500/60 hover:bg-up-soft/80 focus:outline-none focus-visible:ring-2 focus-visible:ring-rose-500/30"
              >
                <svg width="11" height="11" viewBox="0 0 12 12" fill="none" aria-hidden="true">
                  <path
                    d="M6 1l1.1 2.9L10 5l-2.9 1.1L6 9 4.9 6.1 2 5l2.9-1.1L6 1z"
                    stroke="currentColor"
                    strokeWidth="1"
                    strokeLinejoin="round"
                  />
                  <circle cx="9.4" cy="9.4" r="1.1" stroke="currentColor" strokeWidth="0.9" />
                </svg>
                AI 诊断
              </button>
            ) : null}
          </div>
        }
      />

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 pt-3 text-[10px] text-subtle">
        <span className="flex items-center gap-1.5">
          <span className="h-[2px] w-3 rounded bg-ma5" /> MA5
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-[2px] w-3 rounded bg-ma20" /> MA20
        </span>
        {signalStats ? (
          <button
            type="button"
            onClick={() => setShowSignals((value) => !value)}
            title={`${signalStats.label}：${signalStats.span_start ?? ''} ~ ${
              signalStats.span_end ?? ''
            } 共 ${signalStats.bars} 根日线，${signalStats.signal_count} 个信号、${
              signalStats.closed_trades
            } 笔完整交易。胜率 ${signalStats.win_rate ?? '—'}%，平均每笔 ${
              signalStats.avg_return ?? '—'
            }%，策略累计 ${signalStats.total_return ?? '—'}%，同期买入持有 ${
              signalStats.buy_hold_return ?? '—'
            }%。${signalStats.note}。点击隐藏/显示`}
            className={`flex items-center gap-1.5 rounded border px-1.5 py-0.5 transition ${
              showSignals
                ? 'border-line-2 bg-soft/60 text-ink-2'
                : 'border-transparent text-faint hover:text-subtle'
            }`}
          >
            <span className="flex items-center gap-0.5">
              <span className="grid h-3 w-3 place-items-center rounded-full bg-up text-[6.5px] font-bold leading-none text-white">
                B
              </span>
              <span className="grid h-3 w-3 place-items-center rounded-full bg-down text-[6.5px] font-bold leading-none text-white">
                S
              </span>
            </span>
            <span>
              {signalStats.label} 胜率{' '}
              {signalStats.win_rate == null ? '—' : `${signalStats.win_rate.toFixed(1)}%`}
              <span className="text-faint">
                （{signalStats.wins}/{signalStats.closed_trades} 笔）
              </span>
            </span>
            <span className="text-faint">{showSignals ? '隐藏' : '显示'}</span>
          </button>
        ) : null}
        {trades.length > 0 ? (
          <span className="flex items-center gap-1.5">
            <span className="text-up">B</span>
            <span className="text-down">S</span>
            <span>交易点 {geo.tradeMarks.length}</span>
          </span>
        ) : null}
        {pairs.length > 0 ? (
          <span
            className="flex items-center gap-2"
            title={`FIFO 配对：买入批次 ↔ 卖掉它的那笔卖出。已平仓 ${
              pairSummary?.closed_count ?? pairs.length
            } 段${pairSummary?.win_rate != null ? `，胜率 ${(pairSummary.win_rate * 100).toFixed(1)}%` : ''}${
              pairSummary ? `，已实现 ${pairSummary.realized_pnl >= 0 ? '+' : '−'}¥${Math.abs(
                pairSummary.realized_pnl,
              ).toFixed(0)}` : ''
            }。红虚线=盈利，绿虚线=亏损`}
          >
            <span className="flex items-center gap-1">
              <svg width="16" height="4" aria-hidden="true">
                <line x1="0" y1="2" x2="16" y2="2" stroke="var(--up)" strokeWidth="1.2" strokeDasharray="4 3" />
              </svg>
              盈利
            </span>
            <span className="flex items-center gap-1">
              <svg width="16" height="4" aria-hidden="true">
                <line x1="0" y1="2" x2="16" y2="2" stroke="var(--down)" strokeWidth="1.2" strokeDasharray="4 3" />
              </svg>
              亏损
            </span>
            <span>
              配对 {geo.pairLinks.length} 段
              {pairSummary?.win_rate != null ? (
                <span className="text-faint">
                  {' '}
                  · 胜率 {(pairSummary.win_rate * 100).toFixed(0)}%（{pairSummary.wins}/
                  {pairSummary.closed_count}）
                </span>
              ) : null}
            </span>
          </span>
        ) : null}
        <span className="ml-auto">红涨绿跌</span>

        <div className="flex items-center gap-0.5 rounded-lg border border-line-2 bg-soft/60 p-0.5">
          {RANGES.map((item) => {
            const active = range === item.value
            return (
              <button
                key={item.value}
                type="button"
                onClick={() => onRange(item.value)}
                className={`rounded px-1.5 py-0.5 text-[10px] transition ${
                  active
                    ? 'bg-panel font-medium text-ink shadow-sm'
                    : 'text-subtle hover:text-ink'
                }`}
                title={item.value === 0 ? '库里全部历史' : `最近约 ${item.label}`}
              >
                {item.label}
              </button>
            )
          })}
        </div>
      </div>

      <div
        ref={sizeRef}
        className="relative overflow-hidden px-1"
        onMouseMove={handleMove}
        onMouseLeave={() => setHover(null)}
      >
        {loading ? (
          <div className="grid h-[384px] place-items-center text-[12px] text-subtle">
            加载中…
          </div>
        ) : bars.length === 0 ? (
          <div className="grid h-[384px] place-items-center px-6 text-center">
            <div>
              <div className="text-[12px] text-subtle">
                {error ?? '该标的历史日线还没同步，K 线暂时是空的'}
              </div>
              {symbol && onSync ? (
                <button
                  type="button"
                  onClick={() => onSync(symbol)}
                  disabled={syncing}
                  className="mt-2.5 rounded-md border border-rose-500/40 bg-up-soft px-3 py-1.5 text-[11.5px] text-up transition hover:border-rose-500/70 disabled:opacity-50"
                >
                  {syncing ? '同步中…' : '立即同步历史行情'}
                </button>
              ) : null}
            </div>
          </div>
        ) : (
          <svg width={geo.chartWidth} height={HEIGHT} className="block">
            {/* 横向网格 + 右侧价格轴 */}
            {geo.ticks.map((tick) => (
              <g key={tick.y}>
                <line
                  x1={PAD.left}
                  x2={geo.chartWidth - PAD.right}
                  y1={tick.y}
                  y2={tick.y}
                  stroke="var(--chart-grid)"
                  strokeDasharray="3 4"
                />
                <text
                  x={geo.chartWidth - PAD.right + 8}
                  y={tick.y + 3}
                  fill="var(--chart-axis)"
                  fontSize={10}
                  className="tnum"
                >
                  {fmtPrice(tick.price)}
                </text>
              </g>
            ))}

            {/* 成交量区基线 */}
            <line
              x1={PAD.left}
              x2={geo.chartWidth - PAD.right}
              y1={geo.volTop}
              y2={geo.volTop}
              stroke="var(--chart-grid)"
            />

            {/* 蜡烛 */}
            {bars.map((bar, index) => {
              const open = bar.open ?? bar.close ?? 0
              const close = bar.close ?? open
              const high = bar.high ?? Math.max(open, close)
              const low = bar.low ?? Math.min(open, close)
              const rising = close >= open
              const color = rising ? 'var(--up)' : 'var(--down)'
              const cx = geo.x(index)
              const bodyTop = geo.yPrice(Math.max(open, close))
              const bodyBottom = geo.yPrice(Math.min(open, close))
              return (
                <g key={bar.trade_date}>
                  <line
                    x1={cx}
                    x2={cx}
                    y1={geo.yPrice(high)}
                    y2={geo.yPrice(low)}
                    stroke={color}
                    strokeWidth={1}
                  />
                  <rect
                    x={cx - geo.bodyW / 2}
                    y={bodyTop}
                    width={geo.bodyW}
                    height={Math.max(1, bodyBottom - bodyTop)}
                    fill={color}
                  />
                  {bar.volume ? (
                    <rect
                      x={cx - geo.bodyW / 2}
                      y={geo.yVol(bar.volume)}
                      width={geo.bodyW}
                      height={Math.max(1, geo.volTop + geo.volH - geo.yVol(bar.volume))}
                      fill={color}
                      fillOpacity={0.45}
                    />
                  ) : null}
                </g>
              )
            })}

            {/* 均线 */}
            {geo.ma5 ? (
              <path d={geo.ma5} fill="none" stroke="var(--ma5)" strokeWidth={1.2} opacity={0.9} />
            ) : null}
            {geo.ma20 ? (
              <path d={geo.ma20} fill="none" stroke="var(--ma20)" strokeWidth={1.2} opacity={0.9} />
            ) : null}

            {/* FIFO 配对连线：买入批次 → 卖掉它的那笔卖出。
                红虚线 = 盈利、绿虚线 = 亏损；最细的一档，画在标记下面避免盖住 B/S */}
            {geo.pairLinks.map((link) => {
              const color =
                link.pnl > 0 ? 'var(--up)' : link.pnl < 0 ? 'var(--down)' : 'var(--chart-axis)'
              const focused =
                focusTradeId != null &&
                (link.buyIds.includes(focusTradeId) || link.sellIds.includes(focusTradeId))
              return (
                <g key={link.key}>
                  <title>{link.title}</title>
                  <line
                    x1={link.x1}
                    y1={link.y1}
                    x2={link.x2}
                    y2={link.y2}
                    stroke={color}
                    strokeWidth={focused ? 2 : 1.2}
                    strokeDasharray="3 2.5"
                    opacity={focused ? 1 : 0.8}
                  />
                </g>
              )
            })}

            {/* 买卖点：B 买（标在下影线外）/ S 卖（标在上影线外），圆点在成交价上；
                同一天同方向合并成 B2 / S3，避免标签叠在一起。
                每个圆点可点：定位到右侧对应的那条交易记录 */}
            {geo.tradeMarks.map((mark) => {
              const color = mark.side === 'buy' ? 'var(--up)' : 'var(--down)'
              const dotYs = mark.dots.map((dot) => dot.y)
              const markFocused = mark.dots.some((dot) => dot.id === focusTradeId)
              return (
                <g key={mark.key}>
                  <title>{mark.title}</title>
                  <line
                    x1={mark.x}
                    x2={mark.x}
                    y1={Math.min(mark.labelY, ...dotYs)}
                    y2={Math.max(mark.labelY, ...dotYs)}
                    stroke={color}
                    strokeWidth={markFocused ? 1.6 : 0.9}
                    opacity={markFocused ? 0.95 : 0.5}
                  />
                  {mark.dots.map((dot) => {
                    const dotFocused = dot.id === focusTradeId
                    return (
                      <g
                        key={dot.id}
                        className="cursor-pointer"
                        onClick={() => onSelectTrade?.(dot.id)}
                      >
                        {dotFocused ? (
                          <circle
                            cx={mark.x}
                            cy={dot.y}
                            r={6}
                            fill="none"
                            stroke={color}
                            strokeWidth={1.5}
                          />
                        ) : null}
                        <circle cx={mark.x} cy={dot.y} r={2.6} fill={color} />
                        {/* 透明大圆扩大点击热区，2.6px 的圆太难点中 */}
                        <circle cx={mark.x} cy={dot.y} r={7.5} fill="transparent" />
                      </g>
                    )
                  })}
                  <text
                    x={mark.labelX}
                    y={mark.labelY + 3}
                    fontSize={9.5}
                    fontWeight={700}
                    textAnchor={mark.labelAnchor}
                    className="cursor-pointer"
                    onClick={() => onSelectTrade?.(mark.dots[0]?.id)}
                  >
                    <tspan fill={color}>{mark.label}</tspan>
                    {mark.pctText && mark.showPct ? (
                      // 收益率直接挂在卖点标记后面：不另起一行，避免压在蜡烛上
                      <tspan
                        dx={4}
                        dy={0}
                        fontSize={9}
                        fontWeight={600}
                        fill={
                          mark.pctTone === 'up'
                            ? 'var(--up)'
                            : mark.pctTone === 'down'
                              ? 'var(--down)'
                              : 'var(--chart-axis)'
                        }
                        stroke="var(--panel)"
                        strokeWidth={2.4}
                        paintOrder="stroke"
                      >
                        {mark.pctText}
                      </tspan>
                    ) : null}
                  </text>
                </g>
              )
            })}

            {/* 战法信号：MA5 上穿 MA20 买（红色实心 B）/ 下穿卖（绿色实心 S）。
                和真实成交点区分开：这里是实心圆 + 白字 + 实线引线，尺寸也更大 */}
            {geo.signalMarks.map((mark) => {
              const color = mark.side === 'buy' ? 'var(--up)' : 'var(--down)'
              const point = mark.point
              // 缩放到「3年/全部」时每根才 1~2px，标记会糊成一团：
              // 按槽宽自适应，宽时实心圆+白字，窄时只留小圆点，靠 hover 浮层看细节
              const radius = geo.slot >= 8 ? 6.2 : geo.slot >= 5 ? 5.6 : 3.4
              const labelSize = geo.slot >= 8 ? 8.5 : 8
              const withLabel = geo.slot >= 5
              const edge = mark.side === 'buy' ? mark.y - 16 : mark.y + 16
              const fastLabel = signalStats?.fast ?? 5
              const slowLabel = signalStats?.slow ?? 20
              return (
                <g key={`signal-${mark.key}`}>
                  <title>
                    {`${point.label} · ${point.trade_date}\n收盘 ${fmtPrice(point.price)} · MA${fastLabel} ${fmtPrice(
                      point.ma_fast,
                    )} / MA${slowLabel} ${fmtPrice(point.ma_slow)}`}
                  </title>
                  {withLabel ? (
                    <line
                      x1={mark.x}
                      x2={mark.x}
                      y1={edge}
                      y2={mark.y}
                      stroke={color}
                      strokeWidth={1}
                      opacity={0.75}
                    />
                  ) : null}
                  <circle
                    cx={mark.x}
                    cy={mark.y}
                    r={radius}
                    fill={color}
                    stroke="var(--panel)"
                    strokeWidth={1.2}
                  />
                  {withLabel ? (
                    <text
                      x={mark.x}
                      y={mark.y + radius * 0.36}
                      fill="#fff"
                      fontSize={labelSize}
                      fontWeight={700}
                      textAnchor="middle"
                    >
                      {mark.side === 'buy' ? 'B' : 'S'}
                    </text>
                  ) : null}
                </g>
              )
            })}

            {/* 日期轴 */}
            {geo.xLabels.map(({ index, date, text }) => (
              <text
                key={date}
                x={Math.min(Math.max(geo.x(index), 24), geo.chartWidth - PAD.right - 4)}
                y={HEIGHT - 8}
                fill="var(--chart-axis)"
                fontSize={10}
                textAnchor="middle"
              >
                {text}
              </text>
            ))}

            {/* 十字光标 */}
            {hover != null ? (
              <line
                x1={geo.x(hover)}
                x2={geo.x(hover)}
                y1={PAD.top}
                y2={geo.volTop + geo.volH}
                stroke="var(--chart-cross)"
                strokeDasharray="3 3"
              />
            ) : null}
          </svg>
        )}

        {active ? (
          <div
            className="pointer-events-none absolute top-2 z-10 w-[186px] rounded-lg border border-line-2/70 bg-pop/55 px-2.5 py-2 text-[11px] shadow-lg backdrop-blur-[2px]"
            style={{
              left: Math.min(
                Math.max(geo.x(hover ?? 0) - 93, 6),
                Math.max(geo.chartWidth - 192, 6),
              ),
            }}
          >
            <div className="mb-1 flex items-center justify-between text-muted">
              <span className="tnum">{active.trade_date}</span>
              <span className={`tnum ${trendColor(active.pct_change)}`}>
                {fmtPct(active.pct_change)}
              </span>
            </div>
            <div className="grid grid-cols-2 gap-x-2 gap-y-0.5 text-muted">
              <span>
                开 <span className="tnum text-ink">{fmtPrice(active.open)}</span>
              </span>
              <span>
                高 <span className="tnum text-ink">{fmtPrice(active.high)}</span>
              </span>
              <span>
                低 <span className="tnum text-ink">{fmtPrice(active.low)}</span>
              </span>
              <span>
                收 <span className="tnum text-ink">{fmtPrice(active.close)}</span>
              </span>
              <span>
                量{' '}
                <span className="tnum text-ink">
                  {fmtVolume(active.volume, isHk ? 'hk' : 'cn')}
                  {isHk ? '' : '万手'}
                </span>
              </span>
              <span>
                额 <span className="tnum text-ink">{fmtAmount(active.amount)}</span>
              </span>
              <span>
                MA5{' '}
                <span className="tnum text-warn">{fmtPrice(active.ma5)}</span>
              </span>
              <span>
                MA20{' '}
                <span className="tnum text-info">{fmtPrice(active.ma20)}</span>
              </span>
            </div>
            {activeSignals.length > 0 ? (
              <div className="mt-1.5 flex flex-wrap items-center gap-1 border-t border-line-2 pt-1.5">
                {activeSignals.map((point) => (
                  <span
                    key={`${point.trade_date}-${point.side}`}
                    className={`flex items-center gap-1 rounded px-1 py-0.5 text-[9.5px] ${
                      point.side === 'buy' ? 'bg-up-soft text-up' : 'bg-down-soft text-down'
                    }`}
                    title={`${point.label} · 收盘 ${fmtPrice(point.price)}`}
                  >
                    <span className="font-bold">{point.side === 'buy' ? 'B' : 'S'}</span>
                    <span>{point.label}</span>
                  </span>
                ))}
              </div>
            ) : null}

            {activeTrades.length > 0 ? (
              <div className="mt-1.5 space-y-0.5 border-t border-line-2 pt-1.5">
                {activeTrades.slice(0, 3).map((trade) => (
                  <div key={trade.id} className="flex items-center gap-1.5">
                    <span
                      className={`rounded px-1 text-[9.5px] ${
                        trade.side === 'buy' ? 'bg-up-soft text-up' : 'bg-down-soft text-down'
                      }`}
                    >
                      {trade.side === 'buy' ? '买' : '卖'}
                    </span>
                    <span className="tnum text-ink-2">{fmtPrice(trade.price)}</span>
                    <span className="tnum text-faint">× {trade.quantity}</span>
                  </div>
                ))}
                {activeTrades.length > 3 ? (
                  <div className="text-faint">还有 {activeTrades.length - 3} 笔…</div>
                ) : null}
              </div>
            ) : null}

            {activePairs.length > 0 ? (
              <div className="mt-1.5 space-y-0.5 border-t border-line-2 pt-1.5">
                {activePairs.map((row) => (
                  <button
                    key={row.sellId}
                    type="button"
                    onClick={() => onSelectTrade?.(row.sellId)}
                    className="pointer-events-auto flex w-full items-center justify-between gap-2 text-left hover:opacity-80"
                    title="定位到这笔卖出记录"
                  >
                    <span className="text-faint">
                      卖出平 {row.count} 批 · {row.pnl >= 0 ? '+' : '−'}¥
                      {Math.abs(row.pnl).toFixed(0)}
                    </span>
                    <span
                      className={`tnum ${row.pct > 0 ? 'text-up' : row.pct < 0 ? 'text-down' : 'text-ink-2'}`}
                    >
                      {row.pct > 0 ? '+' : row.pct < 0 ? '−' : ''}
                      {Math.abs(row.pct).toFixed(1)}%
                    </span>
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </Card>
  )
}
