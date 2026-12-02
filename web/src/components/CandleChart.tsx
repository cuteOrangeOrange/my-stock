import { useMemo, useState } from 'react'
import type { Bar } from '../types'
import { fmtAmount, fmtPct, fmtPrice, fmtVolume, shortDate, trendColor } from '../lib/format'
import { useElementSize } from '../hooks/useElementSize'
import { Card, CardHeader } from './ui'

interface Props {
  symbol: string | null
  name?: string
  bars: Bar[]
  loading: boolean
  error: string | null
  /** 点「AI 诊断」：由 App 打开抽屉 */
  onDiagnose?: (symbol: string) => void
}

const HEIGHT = 384
const PAD = { top: 12, right: 58, bottom: 24, left: 14 }

/** 简易 K 线：纯 SVG 手绘，不引图表库（体积极小、样式完全可控）。 */
export function CandleChart({ symbol, name, bars, loading, error, onDiagnose }: Props) {
  const [sizeRef, width] = useElementSize<HTMLDivElement>()
  const [hover, setHover] = useState<number | null>(null)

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

    const labelStep = Math.max(1, Math.ceil(n / 6))
    const xLabels = bars
      .map((bar, index) => ({ index, date: bar.trade_date }))
      .filter(({ index }) => index % labelStep === 0)

    return {
      chartWidth,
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
  }, [bars, width])

  const active = hover != null ? bars[hover] : undefined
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
                title="读取最近 180 根日线，给出趋势 / 关键位 / 量价配合"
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

      <div className="flex items-center gap-4 px-5 pt-3 text-[10px] text-subtle">
        <span className="flex items-center gap-1.5">
          <span className="h-[2px] w-3 rounded bg-ma5" /> MA5
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-[2px] w-3 rounded bg-ma20" /> MA20
        </span>
        <span className="ml-auto">红涨绿跌</span>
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
          <div className="grid h-[384px] place-items-center px-6 text-center text-[12px] text-subtle">
            {error ?? '该标的暂无行情数据，请先跑一次同步'}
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

            {/* 日期轴 */}
            {geo.xLabels.map(({ index, date }) => (
              <text
                key={date}
                x={Math.min(Math.max(geo.x(index), 24), geo.chartWidth - PAD.right - 4)}
                y={HEIGHT - 8}
                fill="var(--chart-axis)"
                fontSize={10}
                textAnchor="middle"
              >
                {shortDate(date)}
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
            className="pointer-events-none absolute top-2 z-10 w-[186px] rounded-lg border border-line-2 bg-pop/95 px-2.5 py-2 text-[11px] shadow-xl backdrop-blur"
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
                量 <span className="tnum text-ink">{fmtVolume(active.volume)}万手</span>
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
          </div>
        ) : null}
      </div>
    </Card>
  )
}
