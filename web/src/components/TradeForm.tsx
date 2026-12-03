import { useEffect, useMemo, useState } from 'react'
import type { Position, ScreenshotImportResult, Side, SnapshotRow, Trade, WatchItem } from '../types'
import { api } from '../api'
import { fmtMoney, todayISO } from '../lib/format'
import { Card, CardHeader } from './ui'
import { ScreenshotImport } from './ScreenshotImport'

interface Props {
  watchlist: WatchItem[]
  selected: string | null
  rows: SnapshotRow[]
  positions: Position[]
  onCreated: (trade: Trade) => void
  onImported: (result: ScreenshotImportResult) => void
}

const REASON_PRESETS = ['突破买入', '回踩支撑', '超跌反弹', '放量突破', '消息驱动', '跟随趋势']
const EMOTIONS = ['冷静', '犹豫', '急躁', '贪婪', '恐惧']
const CAPITAL_KEY = 'my-stock:capital'

const fieldClass =
  'w-full rounded-lg border border-line-2 bg-input px-2.5 py-2 text-[12.5px] text-ink outline-none transition placeholder:text-faint focus:border-rose-500/60 focus:ring-2 focus:ring-rose-500/10'
const labelClass = 'mb-1.5 block text-[11px] text-subtle'

export function TradeForm({ watchlist, selected, rows, positions, onCreated, onImported }: Props) {
  const [symbol, setSymbol] = useState(selected ?? '')
  const [side, setSide] = useState<Side>('buy')
  const [price, setPrice] = useState('')
  const [capital, setCapital] = useState(() => Number(localStorage.getItem(CAPITAL_KEY) ?? 100000))
  // 金额（元）是主输入；用户直接改股数时以股数为准，金额跟着反算
  const [amountInput, setAmountInput] = useState('')
  const [qtyInput, setQtyInput] = useState('')
  const [tags, setTags] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [emotion, setEmotion] = useState('冷静')
  const [plan, setPlan] = useState('')
  const [fee, setFee] = useState('0')
  const [tradeDate, setTradeDate] = useState(todayISO())
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)

  const latestClose = useMemo(
    () => rows.find((row) => row.symbol === symbol)?.close ?? null,
    [rows, symbol],
  )
  const positionQty = useMemo(
    () => positions.find((item) => item.symbol === symbol)?.quantity ?? 0,
    [positions, symbol],
  )

  // 切换标的后，价格默认带出最新收盘价，省得手敲
  useEffect(() => {
    if (!symbol && selected) setSymbol(selected)
  }, [selected, symbol])

  useEffect(() => {
    if (latestClose != null) setPrice(latestClose.toFixed(2))
  }, [latestClose, symbol])

  useEffect(() => {
    localStorage.setItem(CAPITAL_KEY, String(capital))
  }, [capital])

  const priceNum = Number(price) || 0
  const amountNum = Number(amountInput) || 0
  // 股数为 null = 以金额为准（自动折算）；非 null = 用户直接敲了股数
  const qtyTyped = qtyInput.trim() === '' ? null : Number(qtyInput) || 0

  // 金额 → 股数：买入按 100 股一手向下取整，卖出允许零股且不超过持仓
  const qtyFromAmount = useMemo(() => {
    if (!(priceNum > 0) || !(amountNum > 0)) return 0
    const raw = amountNum / priceNum
    if (side === 'buy') return Math.floor(raw / 100) * 100
    const whole = Math.floor(raw + 1e-6)
    return positionQty > 0 ? Math.min(whole, positionQty) : whole
  }, [amountNum, priceNum, side, positionQty])

  const quantity = qtyTyped ?? qtyFromAmount
  const amount = priceNum > 0 ? Number((quantity * priceNum).toFixed(2)) : 0

  // 滑块的百分比只是金额的另一种表达，拖动仍然可用，但不是唯一入口
  const capacity = side === 'buy' ? capital : positionQty * priceNum
  const sliderPct = capacity > 0 ? Math.min(100, Math.max(0, Math.round((amount / capacity) * 100))) : 0

  function onAmountChange(raw: string) {
    const cleaned = raw.replace(/[^\d.]/g, '')
    if (!/^\d*\.?\d{0,2}$/.test(cleaned)) return
    setAmountInput(cleaned)
    setQtyInput('')
  }

  function onQtyChange(raw: string) {
    const cleaned = raw.replace(/[^\d]/g, '')
    setQtyInput(cleaned)
    if (cleaned === '') setAmountInput('')
  }

  function applyPct(nextPct: number) {
    if (side === 'buy') {
      setAmountInput(String(Math.round((capital * nextPct) / 100)))
      setQtyInput('')
      return
    }
    const target = nextPct >= 100 ? positionQty : Math.floor((positionQty * nextPct) / 100)
    setQtyInput(String(target))
    setAmountInput(target > 0 ? String(Number((target * priceNum).toFixed(2))) : '')
  }

  function applyAmount(next?: number) {
    if (next != null) {
      setAmountInput(String(next))
      setQtyInput('')
      return
    }
    // 全部：卖出按持仓整股，买入按可用资金
    if (side === 'sell' && positionQty > 0) {
      setQtyInput(String(positionQty))
      return
    }
    setAmountInput(String(Math.round(capital)))
    setQtyInput('')
  }

  function toggleTag(tag: string) {
    setTags((prev) => (prev.includes(tag) ? prev.filter((item) => item !== tag) : [...prev, tag]))
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    setError(null)
    setOk(null)

    if (!symbol) return setError('请选择标的')
    if (!(priceNum > 0)) return setError('买入价需大于 0')
    if (!Number.isFinite(quantity) || quantity <= 0) {
      return setError(
        side === 'buy'
          ? `金额 ${fmtMoney(amountNum)} 按 ${priceNum.toFixed(2)} 元算不足 1 手（100 股约 ¥${Math.round(priceNum * 100)}），请加大金额`
          : '卖出数量为 0，请检查持仓或填写金额/股数',
      )
    }
    if (side === 'sell' && positionQty > 0 && quantity > positionQty) {
      return setError(`卖出数量超过持仓（${positionQty} 股）`)
    }

    setSubmitting(true)
    try {
      const trade = await api.createTrade({
        symbol,
        name: watchlist.find((item) => item.symbol === symbol)?.name ?? null,
        side,
        trade_date: tradeDate,
        price: Number(priceNum.toFixed(2)),
        quantity,
        fee: Number(fee) || 0,
        reason: reason.trim() || (tags.length ? tags.join('、') : null),
        plan: plan.trim() || null,
        emotion,
        tags,
      })
      onCreated(trade)
      setOk(`已记录：${side === 'buy' ? '买入' : '卖出'} ${symbol} ${quantity} 股 @ ${priceNum.toFixed(2)}`)
      setTags([])
      setReason('')
      setPlan('')
      setEmotion('冷静')
      setQtyInput('')
      setAmountInput('')
      window.setTimeout(() => setOk(null), 4000)
    } catch (err) {
      setError(err instanceof Error ? err.message : '提交失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Card>
      <CardHeader
        title="交易复盘记录"
        subtitle="买入价 / 金额 / 逻辑归因，落库后可在复盘里被引用"
        right={
          <div className="flex rounded-lg border border-line-2 bg-input p-0.5 text-[11px]">
            {(['buy', 'sell'] as Side[]).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setSide(item)}
                className={`rounded-md px-2.5 py-1 transition ${
                  side === item
                    ? item === 'buy'
                      ? 'bg-up-soft text-up'
                      : 'bg-down-soft text-down'
                    : 'text-subtle hover:text-ink-2'
                }`}
              >
                {item === 'buy' ? '买入' : '卖出'}
              </button>
            ))}
          </div>
        }
      />

      <form onSubmit={handleSubmit} className="space-y-3.5 px-5 py-4">
        <ScreenshotImport onImported={onImported} />

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className={labelClass} htmlFor="symbol">
              标的
            </label>
            <select
              id="symbol"
              value={symbol}
              onChange={(event) => setSymbol(event.target.value)}
              className={fieldClass}
            >
              <option value="">选择自选股</option>
              {watchlist.map((item) => (
                <option key={item.symbol} value={item.symbol}>
                  {item.symbol} {item.name ?? ''}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className={labelClass} htmlFor="price">
              {side === 'buy' ? '买入价' : '卖出价'}
            </label>
            <div className="relative">
              <input
                id="price"
                value={price}
                onChange={(event) => setPrice(event.target.value)}
                inputMode="decimal"
                className={`${fieldClass} tnum pr-12`}
                placeholder="0.00"
              />
              <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                {latestClose ? `现价 ${latestClose.toFixed(2)}` : '—'}
              </span>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className={labelClass} htmlFor="date">
              成交日期
            </label>
            <input
              id="date"
              type="date"
              value={tradeDate}
              onChange={(event) => setTradeDate(event.target.value)}
              className={`${fieldClass} tnum`}
            />
          </div>
          <div>
            <label className={labelClass} htmlFor="fee">
              手续费
            </label>
            <input
              id="fee"
              value={fee}
              onChange={(event) => setFee(event.target.value)}
              inputMode="decimal"
              className={`${fieldClass} tnum`}
              placeholder="0"
            />
          </div>
        </div>

        {/* 金额 / 股数双向同步输入；滑块只是「快捷填金额」，不是唯一入口 */}
        <div className="rounded-xl border border-line bg-soft p-3">
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className={labelClass} htmlFor="amount">
                {side === 'buy' ? '买入金额' : '卖出金额'}
              </label>
              <div className="relative">
                <input
                  id="amount"
                  value={qtyTyped != null ? (quantity > 0 && priceNum > 0 ? String(amount) : '') : amountInput}
                  onChange={(event) => onAmountChange(event.target.value)}
                  inputMode="decimal"
                  className={`${fieldClass} tnum pr-8`}
                  placeholder="0"
                />
                <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                  元
                </span>
              </div>
            </div>
            <div>
              <label className={labelClass} htmlFor="qty">
                股数{side === 'buy' ? '（100 股整数倍）' : '（可零股）'}
              </label>
              <div className="relative">
                <input
                  id="qty"
                  value={qtyTyped != null ? qtyInput : qtyFromAmount > 0 ? String(qtyFromAmount) : ''}
                  onChange={(event) => onQtyChange(event.target.value)}
                  inputMode="numeric"
                  className={`${fieldClass} tnum pr-8`}
                  placeholder="0"
                />
                <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                  股
                </span>
              </div>
            </div>
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-1">
            {side === 'buy'
              ? [10000, 20000, 50000].map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => applyAmount(value)}
                    className="rounded border border-line-2 px-1.5 py-0.5 text-[10px] text-subtle transition hover:border-line-3 hover:text-ink"
                  >
                    {value / 10000} 万
                  </button>
                ))
              : [50, 100].map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => applyPct(value)}
                    className="rounded border border-line-2 px-1.5 py-0.5 text-[10px] text-subtle transition hover:border-line-3 hover:text-ink"
                  >
                    {value === 100 ? '全部' : '半仓'}
                  </button>
                ))}
            <button
              type="button"
              onClick={() => applyAmount()}
              className="rounded border border-line-2 px-1.5 py-0.5 text-[10px] text-subtle transition hover:border-line-3 hover:text-ink"
            >
              {side === 'buy' ? '全仓' : '全部'}
            </button>
            <span className="ml-auto tnum text-[10.5px] text-faint">
              {quantity > 0 ? `${quantity} 股 × ${priceNum.toFixed(2)} = ${fmtMoney(amount)}` : '股数为 0'}
            </span>
          </div>

          <div className="mt-2.5 flex items-center gap-2">
            <span className="text-[10.5px] text-faint">
              {side === 'buy' ? '占可用' : '占持仓'}
            </span>
            <input
              type="range"
              min={0}
              max={100}
              step={1}
              value={sliderPct}
              onChange={(event) => applyPct(Number(event.target.value))}
              className="flex-1"
            />
            <span className="tnum w-9 text-right text-[11px] text-ink-2">{sliderPct}%</span>
          </div>

          <div className="mt-2 flex items-center justify-between gap-3 border-t border-line pt-2.5">
            {side === 'buy' ? (
              <label className="flex flex-1 items-center gap-1.5 text-[11px] text-subtle">
                可用资金
                <input
                  value={capital}
                  onChange={(event) => setCapital(Number(event.target.value.replace(/[^\d]/g, '')) || 0)}
                  inputMode="numeric"
                  className="tnum w-20 rounded border border-line-2 bg-input px-1.5 py-0.5 text-[11px] text-ink outline-none focus:border-rose-500/50"
                />
              </label>
            ) : (
              <span className="text-[11px] text-subtle">
                持仓 <span className="tnum text-ink-2">{positionQty}</span> 股
                {positionQty > 0 ? (
                  <span className="tnum text-faint"> · 市值 {fmtMoney(positionQty * priceNum)}</span>
                ) : null}
              </span>
            )}
            <span className="text-[11px] text-subtle">
              合计 <span className="tnum text-ink">{fmtMoney(amount)}</span>
            </span>
          </div>

          {side === 'buy' && priceNum > 0 && amountNum > 0 && quantity === 0 ? (
            <p className="mt-2 text-[10.5px] leading-relaxed text-warn">
              {fmtMoney(amountNum)} 买不满 1 手（100 股约 ¥
              {Math.round(priceNum * 100)}），请加大金额或改用别的标的。
            </p>
          ) : null}
        </div>

        <div>
          <label className={labelClass}>买入逻辑归因</label>
          <div className="flex flex-wrap gap-1.5">
            {REASON_PRESETS.map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => toggleTag(preset)}
                className={`rounded-full border px-2.5 py-1 text-[11px] transition ${
                  tags.includes(preset)
                    ? 'border-rose-500/40 bg-up-soft text-up'
                    : 'border-line-2 text-muted hover:border-line-3 hover:text-ink'
                }`}
              >
                {preset}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label className={labelClass} htmlFor="reason">
            逻辑说明 / 交代给自己
          </label>
          <textarea
            id="reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            rows={2}
            className={`${fieldClass} resize-none leading-relaxed`}
            placeholder="为什么买？触发条件是哪个信号？失效条件是什么？"
          />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className={labelClass}>当时情绪</label>
            <div className="flex flex-wrap gap-1">
              {EMOTIONS.map((item) => (
                <button
                  key={item}
                  type="button"
                  onClick={() => setEmotion(item)}
                  className={`rounded px-1.5 py-0.5 text-[11px] transition ${
                    emotion === item
                      ? 'bg-warn/15 text-warn'
                      : 'text-subtle hover:text-ink-2'
                  }`}
                >
                  {item}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className={labelClass} htmlFor="plan">
              止损 / 退出计划
            </label>
            <input
              id="plan"
              value={plan}
              onChange={(event) => setPlan(event.target.value)}
              className={fieldClass}
              placeholder="跌破 1650 止损"
            />
          </div>
        </div>

        {error ? (
          <div className="rounded-lg border border-rose-500/30 bg-up-soft px-3 py-2 text-[11.5px] text-up">
            {error}
          </div>
        ) : null}
        {ok ? (
          <div className="rounded-lg border border-emerald-500/30 bg-down-soft px-3 py-2 text-[11.5px] text-down">
            {ok}
          </div>
        ) : null}

        <button
          type="submit"
          disabled={submitting}
          className={`w-full rounded-lg py-2.5 text-[13px] font-medium text-white transition disabled:opacity-50 ${
            side === 'buy'
              ? 'bg-rose-600 hover:bg-rose-500'
              : 'bg-emerald-600 hover:bg-emerald-500'
          }`}
        >
          {submitting ? '提交中…' : side === 'buy' ? '记录买入' : '记录卖出'}
        </button>
      </form>
    </Card>
  )
}
