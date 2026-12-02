import { useEffect, useMemo, useState } from 'react'
import type { Position, Side, SnapshotRow, Trade, WatchItem } from '../types'
import { api } from '../api'
import { fmtMoney, todayISO } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  watchlist: WatchItem[]
  selected: string | null
  rows: SnapshotRow[]
  positions: Position[]
  onCreated: (trade: Trade) => void
}

const REASON_PRESETS = ['突破买入', '回踩支撑', '超跌反弹', '放量突破', '消息驱动', '跟随趋势']
const EMOTIONS = ['冷静', '犹豫', '急躁', '贪婪', '恐惧']
const CAPITAL_KEY = 'my-stock:capital'

const fieldClass =
  'w-full rounded-lg border border-white/[0.08] bg-black/30 px-2.5 py-2 text-[12.5px] text-neutral-100 outline-none transition placeholder:text-neutral-600 focus:border-rose-500/60 focus:ring-2 focus:ring-rose-500/10'
const labelClass = 'mb-1.5 block text-[11px] text-neutral-500'

export function TradeForm({ watchlist, selected, rows, positions, onCreated }: Props) {
  const [symbol, setSymbol] = useState(selected ?? '')
  const [side, setSide] = useState<Side>('buy')
  const [price, setPrice] = useState('')
  const [capital, setCapital] = useState(() => Number(localStorage.getItem(CAPITAL_KEY) ?? 100000))
  const [pct, setPct] = useState(20)
  const [manual, setManual] = useState(false)
  const [manualQty, setManualQty] = useState('')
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

  const priceNum = Number(price)
  // A 股买入按 100 股一手取整；卖出允许零股（持仓可能不足一手）
  const autoQty =
    side === 'buy'
      ? priceNum > 0
        ? Math.floor((capital * pct) / 100 / priceNum / 100) * 100
        : 0
      : Math.floor((positionQty * pct) / 100)
  const quantity = manual ? Number(manualQty) || 0 : autoQty
  const amount = priceNum > 0 && quantity > 0 ? priceNum * quantity : 0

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
      return setError(side === 'buy' ? '按当前仓位算出 0 股，请调高仓位或改用「手动股数」' : '卖出数量为 0，请检查持仓或手动输入')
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
      setManualQty('')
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
        subtitle="买入价 / 仓位 / 逻辑归因，落库后可在复盘里被引用"
        right={
          <div className="flex rounded-lg border border-white/[0.08] bg-black/30 p-0.5 text-[11px]">
            {(['buy', 'sell'] as Side[]).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setSide(item)}
                className={`rounded-md px-2.5 py-1 transition ${
                  side === item
                    ? item === 'buy'
                      ? 'bg-rose-500/20 text-rose-300'
                      : 'bg-emerald-500/20 text-emerald-300'
                    : 'text-neutral-500 hover:text-neutral-300'
                }`}
              >
                {item === 'buy' ? '买入' : '卖出'}
              </button>
            ))}
          </div>
        }
      />

      <form onSubmit={handleSubmit} className="space-y-3.5 px-5 py-4">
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
              <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-neutral-600">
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

        {/* 仓位：滑块 + 可用资金，自动折算成 100 股整数倍 */}
        <div className="rounded-xl border border-white/[0.06] bg-black/20 p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-[11px] text-neutral-500">
              {side === 'buy' ? '仓位' : '卖出比例'}
            </span>
            <span className="tnum text-[12px] font-medium text-neutral-200">{pct}%</span>
          </div>
          <input
            type="range"
            min={5}
            max={100}
            step={5}
            value={pct}
            onChange={(event) => {
              setPct(Number(event.target.value))
              setManual(false)
            }}
            className="w-full"
          />

          <div className="mt-2.5 flex items-center justify-between gap-3">
            {side === 'buy' ? (
              <label className="flex flex-1 items-center gap-1.5 text-[11px] text-neutral-500">
                可用资金
                <input
                  value={capital}
                  onChange={(event) => setCapital(Number(event.target.value.replace(/[^\d]/g, '')) || 0)}
                  inputMode="numeric"
                  className="tnum w-20 rounded border border-white/[0.08] bg-black/30 px-1.5 py-0.5 text-[11px] text-neutral-200 outline-none focus:border-rose-500/50"
                />
              </label>
            ) : (
              <span className="text-[11px] text-neutral-500">
                持仓 <span className="tnum text-neutral-300">{positionQty}</span> 股
              </span>
            )}

            <button
              type="button"
              onClick={() => setManual((prev) => !prev)}
              className={`rounded border px-1.5 py-0.5 text-[10px] transition ${
                manual
                  ? 'border-rose-500/40 bg-rose-500/10 text-rose-300'
                  : 'border-white/[0.08] text-neutral-500 hover:text-neutral-300'
              }`}
            >
              {manual ? '手动股数' : '自动折算'}
            </button>
          </div>

          <div className="mt-2.5 flex items-center justify-between border-t border-white/[0.06] pt-2.5">
            {manual ? (
              <label className="flex items-center gap-1.5 text-[11px] text-neutral-500">
                股数
                <input
                  value={manualQty}
                  onChange={(event) => setManualQty(event.target.value.replace(/[^\d]/g, ''))}
                  inputMode="numeric"
                  className="tnum w-24 rounded border border-white/[0.08] bg-black/30 px-1.5 py-0.5 text-[11px] text-neutral-200 outline-none focus:border-rose-500/50"
                  placeholder="100"
                />
              </label>
            ) : (
              <span className="text-[11px] text-neutral-500">
                折算 <span className="tnum text-neutral-200">{quantity}</span> 股
              </span>
            )}
            <span className="text-[11px] text-neutral-500">
              金额 <span className="tnum text-neutral-200">{fmtMoney(amount)}</span>
            </span>
          </div>

          {side === 'buy' && priceNum > 0 && quantity === 0 ? (
            <p className="mt-2 text-[10.5px] leading-relaxed text-amber-400/80">
              当前资金买不满 1 手（100 股约 ¥
              {(priceNum * 100).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}），
              请提高仓位、加大可用资金，或切到「手动股数」。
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
                    ? 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                    : 'border-white/[0.08] text-neutral-400 hover:border-white/20 hover:text-neutral-200'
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
                      ? 'bg-amber-500/15 text-amber-300'
                      : 'text-neutral-500 hover:text-neutral-300'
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
          <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[11.5px] text-rose-300">
            {error}
          </div>
        ) : null}
        {ok ? (
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-[11.5px] text-emerald-300">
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
