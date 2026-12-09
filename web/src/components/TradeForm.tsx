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
  /** 最近的交易记录：用来「沿用上一笔逻辑 / 止损」，不额外发请求 */
  trades: Trade[]
  onCreated: (trade: Trade) => void
  onImported: (result: ScreenshotImportResult) => void
}

const REASON_PRESETS = ['突破买入', '回踩支撑', '超跌反弹', '放量突破', '消息驱动', '跟随趋势']
const EMOTIONS = ['冷静', '犹豫', '急躁', '贪婪', '恐惧']
const CAPITAL_KEY = 'my-stock:capital'
/** 单笔风险预算上限（占可用资金）：超过就标红，提醒仓位太重 */
const RISK_BUDGET_PCT = 2
/** 买入时自动预填的止损幅度（%）：漏填止损是纪律归因里最大的噪声源 */
const AUTO_STOP_PCT = 6

const fieldClass =
  'w-full rounded-lg border border-line-2 bg-input px-2.5 py-1.5 text-[12.5px] text-ink outline-none transition placeholder:text-faint focus:border-rose-500/60 focus:ring-2 focus:ring-rose-500/10'
const labelClass = 'mb-1 block text-[10.5px] text-subtle'
const chipClass = 'rounded-full border px-2 py-[3px] text-[10.5px] transition'
const miniBtnClass =
  'rounded border border-line-2 px-1.5 py-[1px] text-[10px] text-subtle transition hover:border-line-3 hover:text-ink'

export function TradeForm({
  watchlist,
  selected,
  rows,
  positions,
  trades,
  onCreated,
  onImported,
}: Props) {
  const [symbol, setSymbol] = useState(selected ?? '')
  const [side, setSide] = useState<Side>('buy')
  const [price, setPrice] = useState('')
  const [capital, setCapital] = useState(() => Number(localStorage.getItem(CAPITAL_KEY) ?? 100000))
  // 金额（元）是主输入；用户直接改股数时以股数为准，金额跟着反算
  const [amountInput, setAmountInput] = useState('')
  const [qtyInput, setQtyInput] = useState('')
  const [tags, setTags] = useState<string[]>([])
  const [reason, setReason] = useState('')
  // 默认留空：想留空白就空白，不再偷偷记成「冷静」污染情绪归因
  const [emotion, setEmotion] = useState('')
  const [plan, setPlan] = useState('')
  const [fee, setFee] = useState('0')
  const [stopLoss, setStopLoss] = useState('')
  // 自动预填的止损被用户改过之后就不再覆盖（stopAuto=false）
  const [stopAuto, setStopAuto] = useState(true)
  const [ma20, setMa20] = useState<number | null>(null)
  const [low20, setLow20] = useState<number | null>(null)
  const [targetPrice, setTargetPrice] = useState('')
  const [tradeDate, setTradeDate] = useState(todayISO())
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  // 日常都是粘贴交割单，手填只是补录：默认折叠，点开才占地方
  const [manualOpen, setManualOpen] = useState(false)

  const latestClose = useMemo(
    () => rows.find((row) => row.symbol === symbol)?.close ?? null,
    [rows, symbol],
  )
  const positionQty = useMemo(
    () => positions.find((item) => item.symbol === symbol)?.quantity ?? 0,
    [positions, symbol],
  )

  // 台账里最近一笔填过东西的记录：优先同一只标的，其次是全账户最新一笔
  const previous = useMemo(() => {
    const filled = trades.filter(
      (trade) =>
        Boolean(trade.reason || trade.plan || trade.stop_loss || trade.target_price) ||
        (trade.tags?.length ?? 0) > 0 ||
        Boolean(trade.emotion),
    )
    if (!filled.length) return null
    return filled.find((trade) => trade.symbol === symbol) ?? filled[0]
  }, [trades, symbol])

  // 点自选 / 换标的时跟着走：表单永远指向当前看的那只票
  useEffect(() => {
    if (selected) setSymbol(selected)
  }, [selected])

  useEffect(() => {
    if (latestClose != null) setPrice(latestClose.toFixed(2))
  }, [latestClose, symbol])

  useEffect(() => {
    localStorage.setItem(CAPITAL_KEY, String(capital))
  }, [capital])

  // 拉一下这只票的 MA20 与 20 日低点，作为止损的两种结构选项
  useEffect(() => {
    setMa20(null)
    setLow20(null)
    if (!symbol) return
    let alive = true
    api
      .bars(symbol, 40)
      .then((series) => {
        if (!alive) return
        const bars = series.bars
        const last = bars[bars.length - 1]
        setMa20(last?.ma20 ?? null)
        const lows = bars.slice(-20).map((bar) => bar.low).filter((value) => value != null)
        setLow20(lows.length ? Math.min(...lows) : null)
      })
      .catch(() => {
        if (alive) {
          setMa20(null)
          setLow20(null)
        }
      })
    return () => {
      alive = false
    }
  }, [symbol])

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

  // ---- 风险预算：止损价 + 目标价 → 潜在亏损 / 占可用资金 / 盈亏比 ----
  const stopNum = Number(stopLoss) || 0
  const targetNum = Number(targetPrice) || 0
  // 每股风险（买入价 − 止损价）；止损价为空或高于买入价时算不出，按 0 处理并提示
  const riskPerShare = priceNum > 0 && stopNum > 0 ? priceNum - stopNum : 0
  const feeNum = Number(fee) || 0
  // 潜在亏损含买入手续费：真跌到止损位卖出，这笔钱是实打实没的
  const riskAmount = riskPerShare > 0 ? riskPerShare * quantity + (quantity > 0 ? feeNum : 0) : 0
  const riskPct = capital > 0 && riskAmount > 0 ? (riskAmount / capital) * 100 : 0
  const rewardPerShare = priceNum > 0 && targetNum > 0 ? targetNum - priceNum : 0
  const rrRatio = riskPerShare > 0 && rewardPerShare > 0 ? rewardPerShare / riskPerShare : null
  const stopAbovePrice = stopNum > 0 && priceNum > 0 && stopNum >= priceNum
  const targetBelowPrice = targetNum > 0 && priceNum > 0 && targetNum <= priceNum
  const riskOverBudget = riskPct > RISK_BUDGET_PCT

  // 买入价变化 → 自动预填 −6% 止损（只在用户手改过之前生效）
  useEffect(() => {
    if (side !== 'buy' || !stopAuto) return
    if (!(priceNum > 0)) {
      setStopLoss('')
      return
    }
    setStopLoss((priceNum * (1 - AUTO_STOP_PCT / 100)).toFixed(2))
  }, [priceNum, side, stopAuto])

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

  /** 买入按 100 股一手：敲完再对齐，边敲边改会把用户的数字抢走 */
  function onQtyBlur() {
    if (side !== 'buy' || qtyTyped == null || qtyTyped <= 0) return
    const snapped = Math.floor(qtyTyped / 100) * 100
    if (snapped !== qtyTyped) setQtyInput(snapped > 0 ? String(snapped) : '')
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

  function useStop(value: number | null) {
    if (!value) return
    setStopAuto(false)
    setStopLoss(value.toFixed(2))
  }

  /** 一键沿用上一笔的逻辑 / 止损 / 情绪，把重复劳动压成一次点击 */
  function applyPrevious() {
    if (!previous) return
    setTags(previous.tags ?? [])
    setReason(previous.reason ?? '')
    setPlan(previous.plan ?? '')
    if (previous.emotion) setEmotion(previous.emotion)
    if (previous.stop_loss) {
      setStopAuto(false)
      setStopLoss(String(previous.stop_loss))
    }
    if (previous.target_price) setTargetPrice(String(previous.target_price))
    setNotice(
      `已沿用 ${previous.symbol} ${previous.trade_date} 的${
        previous.stop_loss ? `逻辑与止损 ${previous.stop_loss.toFixed(2)}` : '逻辑'
      }（价格与股数仍按当前标的算）`,
    )
    window.setTimeout(() => setNotice(null), 5000)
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
    if (side === 'buy') {
      if (stopAbovePrice) return setError('止损价要低于买入价，否则算不出潜在亏损')
      if (targetBelowPrice) return setError('目标价要高于买入价，否则算不出盈亏比')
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
        // 卖出单没有「止损/目标」概念：只有买入才落库，避免把上一只票的计划带过去
        stop_loss: side === 'buy' && stopNum > 0 ? Number(stopNum.toFixed(2)) : null,
        target_price: side === 'buy' && targetNum > 0 ? Number(targetNum.toFixed(2)) : null,
        reason: reason.trim() || (tags.length ? tags.join('、') : null),
        plan: plan.trim() || null,
        // 没点情绪就留空（归因里会显示「未记情绪」），不硬塞一个「冷静」
        emotion: emotion || null,
        tags,
      })
      onCreated(trade)
      setOk(`已记录：${side === 'buy' ? '买入' : '卖出'} ${symbol} ${quantity} 股 @ ${priceNum.toFixed(2)}`)
      setTags([])
      setReason('')
      setPlan('')
      setStopLoss('')
      setStopAuto(true)
      setTargetPrice('')
      setEmotion('')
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
        subtitle="粘贴交割单即入账；要手填就在下面点「展开」"
        right={
          manualOpen ? (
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
          ) : null
        }
      />

      <form onSubmit={handleSubmit} className="space-y-2 px-4 py-3">
        {/* 主路径：粘贴 / 选图，进来就能用 */}
        <ScreenshotImport onImported={onImported} defaultOpen />

        <div className="rounded-xl border border-line-2 bg-soft/50">
          <button
            type="button"
            aria-expanded={manualOpen}
            onClick={() => setManualOpen((value) => !value)}
            className="flex w-full items-center gap-2 px-2.5 py-2 text-left"
          >
            <span className="shrink-0 text-[11.5px] font-medium text-ink-2">手动录入</span>
            <span className="min-w-0 truncate text-[10px] text-faint">
              {symbol
                ? `${symbol} ${watchlist.find((item) => item.symbol === symbol)?.name ?? ''} · ${
                    priceNum > 0 ? priceNum.toFixed(2) : '—'
                  } · ${side === 'buy' ? '买入' : '卖出'}`
                : '补录单笔：选标的、填价格、记止损'}
            </span>
            <span className="ml-auto shrink-0 rounded border border-line-2 px-1.5 py-[1px] text-[10px] text-subtle">
              {manualOpen ? '收起' : '展开'}
            </span>
          </button>

          {manualOpen ? (
            <div className="space-y-2.5 border-t border-line px-2.5 pb-2.5 pt-2">

        <div className="grid grid-cols-2 gap-2.5">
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

        <div className="grid grid-cols-2 gap-2.5">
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
        <div className="rounded-xl border border-line bg-soft px-2.5 py-2">
          <div className="grid grid-cols-2 gap-2">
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
                  className={`${fieldClass} tnum pr-7`}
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
                  onBlur={onQtyBlur}
                  inputMode="numeric"
                  className={`${fieldClass} tnum pr-7`}
                  placeholder="0"
                />
                <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                  股
                </span>
              </div>
            </div>
          </div>

          <div className="mt-1.5 flex flex-wrap items-center gap-1">
            {side === 'buy'
              ? [10000, 20000, 50000].map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => applyAmount(value)}
                    className={miniBtnClass}
                  >
                    {value / 10000} 万
                  </button>
                ))
              : [50, 100].map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => applyPct(value)}
                    className={miniBtnClass}
                  >
                    {value === 100 ? '全部' : '半仓'}
                  </button>
                ))}
            <button type="button" onClick={() => applyAmount()} className={miniBtnClass}>
              {side === 'buy' ? '全仓' : '全部'}
            </button>
            <span className="ml-auto tnum text-[10.5px] text-faint">
              {quantity > 0 ? `${quantity} 股 × ${priceNum.toFixed(2)} = ${fmtMoney(amount)}` : '股数为 0'}
            </span>
          </div>

          <div className="mt-1.5 flex items-center gap-2">
            <span className="text-[10px] text-faint">{side === 'buy' ? '占可用' : '占持仓'}</span>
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

          <div className="mt-1.5 flex items-center justify-between gap-3 border-t border-line pt-1.5">
            {side === 'buy' ? (
              <label className="flex flex-1 items-center gap-1.5 text-[10.5px] text-subtle">
                可用资金
                <input
                  value={capital}
                  onChange={(event) => setCapital(Number(event.target.value.replace(/[^\d]/g, '')) || 0)}
                  inputMode="numeric"
                  className="tnum w-20 rounded border border-line-2 bg-input px-1.5 py-0.5 text-[11px] text-ink outline-none focus:border-rose-500/50"
                />
              </label>
            ) : (
              <span className="text-[10.5px] text-subtle">
                持仓 <span className="tnum text-ink-2">{positionQty}</span> 股
                {positionQty > 0 ? (
                  <span className="tnum text-faint"> · 市值 {fmtMoney(positionQty * priceNum)}</span>
                ) : null}
              </span>
            )}
            <span className="text-[10.5px] text-subtle">
              合计 <span className="tnum text-ink">{fmtMoney(amount)}</span>
            </span>
          </div>

          {side === 'buy' && priceNum > 0 && amountNum > 0 && quantity === 0 ? (
            <p className="mt-1.5 text-[10.5px] leading-relaxed text-warn">
              {fmtMoney(amountNum)} 买不满 1 手（100 股约 ¥
              {Math.round(priceNum * 100)}），请加大金额或改用别的标的。
            </p>
          ) : null}
        </div>

        {/* 止损 / 目标：只对买入有意义，卖出单不显示 */}
        {side === 'buy' ? (
          <div className="rounded-xl border border-line bg-soft px-2.5 py-2">
            <div className="mb-1 flex items-baseline justify-between">
              <span className="text-[10.5px] text-subtle">止损 / 目标（可选，用来算这笔的风险预算）</span>
              <span className="text-[10px] text-faint">风险预算 {RISK_BUDGET_PCT}%</span>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className={labelClass} htmlFor="stopLoss">
                  止损价
                </label>
                <div className="relative">
                  <input
                    id="stopLoss"
                    value={stopLoss}
                    onChange={(event) => {
                      setStopAuto(false)
                      setStopLoss(event.target.value.replace(/[^\d.]/g, ''))
                    }}
                    inputMode="decimal"
                    className={`${fieldClass} tnum pr-14`}
                    placeholder="跌破就止损"
                  />
                  <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                    {stopNum > 0 && priceNum > 0 && riskPerShare > 0
                      ? `−${((riskPerShare / priceNum) * 100).toFixed(1)}%`
                      : '—'}
                  </span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[10px] text-faint">
                  <span>{stopAuto ? `−${AUTO_STOP_PCT}%` : '手改'}</span>
                  {ma20 ? (
                    <button type="button" onClick={() => useStop(ma20)} className={miniBtnClass}>
                      MA20 {ma20.toFixed(2)}
                    </button>
                  ) : null}
                  {low20 ? (
                    <button type="button" onClick={() => useStop(low20)} className={miniBtnClass}>
                      20 日低点 {low20.toFixed(2)}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    onClick={() => {
                      setStopAuto(false)
                      setStopLoss('')
                    }}
                    className={miniBtnClass}
                  >
                    清空
                  </button>
                </div>
              </div>
              <div>
                <label className={labelClass} htmlFor="targetPrice">
                  目标价
                </label>
                <div className="relative">
                  <input
                    id="targetPrice"
                    value={targetPrice}
                    onChange={(event) => setTargetPrice(event.target.value.replace(/[^\d.]/g, ''))}
                    inputMode="decimal"
                    className={`${fieldClass} tnum pr-14`}
                    placeholder="涨到就止盈"
                  />
                  <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-faint">
                    {targetNum > 0 && priceNum > 0 && rewardPerShare > 0
                      ? `+${((rewardPerShare / priceNum) * 100).toFixed(1)}%`
                      : '—'}
                  </span>
                </div>
              </div>
            </div>

            <div className="mt-1.5 grid grid-cols-3 gap-2 border-t border-line pt-1.5">
              <div>
                <div className="text-[10px] text-faint">潜在亏损</div>
                <div className={`tnum text-[12px] ${riskAmount > 0 ? 'text-up' : 'text-faint'}`}>
                  {riskAmount > 0
                    ? `−¥${riskAmount.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
                    : '—'}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-faint">占可用资金</div>
                <div
                  className={`tnum text-[12px] ${
                    riskOverBudget
                      ? 'font-medium text-up'
                      : riskAmount > 0
                        ? 'text-ink-2'
                        : 'text-faint'
                  }`}
                >
                  {riskAmount > 0 ? `${riskPct.toFixed(2)}%` : '—'}
                  {riskOverBudget ? <span className="ml-1 text-[10px]">超 2%</span> : null}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-faint">盈亏比</div>
                <div className={`tnum text-[12px] ${rrRatio != null ? 'text-ink' : 'text-faint'}`}>
                  {rrRatio != null ? `${rrRatio.toFixed(2)} : 1` : '—'}
                </div>
              </div>
            </div>

            {stopAbovePrice || targetBelowPrice || riskOverBudget || !stopNum ? (
              <p className="mt-1 text-[10px] leading-relaxed text-warn">
                {stopAbovePrice
                  ? '止损价不低于买入价，先改对方向才能算风险。'
                  : targetBelowPrice
                    ? '目标价不高于买入价，先改对方向才能算盈亏比。'
                    : riskOverBudget
                      ? `这笔最大亏损约占可用资金 ${riskPct.toFixed(2)}%，超过 ${RISK_BUDGET_PCT}% 的风险预算，建议减小仓位或收紧止损。`
                      : '止损留空 = 记为「未设止损」，之后只能看系统参考位。'}
              </p>
            ) : null}
          </div>
        ) : null}

        <div>
          <div className="mb-1 flex items-center justify-between">
            <label className={`${labelClass} mb-0`}>买入逻辑归因（可留空）</label>
            <button
              type="button"
              onClick={applyPrevious}
              disabled={!previous}
              title={
                previous
                  ? `沿用 ${previous.symbol} ${previous.trade_date} 的${
                      previous.tags?.length ? `标签「${previous.tags.join('、')}」` : '记录'
                    }${previous.stop_loss ? `、止损 ${previous.stop_loss}` : ''}`
                  : '台账里还没有可沿用的记录'
              }
              className="rounded border border-line-2 px-1.5 py-[1px] text-[10px] text-subtle transition hover:border-line-3 hover:text-ink disabled:opacity-40"
            >
              沿用上一笔
            </button>
          </div>
          <div className="flex flex-wrap gap-1">
            {REASON_PRESETS.map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => toggleTag(preset)}
                className={`${chipClass} ${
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
            逻辑说明 / 交代给自己（可留空）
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

        <div className="grid grid-cols-2 gap-2.5">
          <div>
            <label className={`${labelClass} mb-1`}>当时情绪（可留空）</label>
            <div className="flex flex-wrap gap-0.5">
              {EMOTIONS.map((item) => (
                <button
                  key={item}
                  type="button"
                  onClick={() => setEmotion((prev) => (prev === item ? '' : item))}
                  className={`rounded px-1.5 py-[2px] text-[10.5px] transition ${
                    emotion === item ? 'bg-warn/15 text-warn' : 'text-subtle hover:text-ink-2'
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
              placeholder="持有条件 / 分批计划（止损价上面单独填）"
            />
          </div>
        </div>

        {notice ? (
          <div className="rounded-lg border border-line-2 bg-soft px-2.5 py-1.5 text-[10.5px] text-ink-2">
            {notice}
          </div>
        ) : null}
        {error ? (
          <div className="rounded-lg border border-rose-500/30 bg-up-soft px-2.5 py-1.5 text-[11.5px] text-up">
            {error}
          </div>
        ) : null}
        {ok ? (
          <div className="rounded-lg border border-emerald-500/30 bg-down-soft px-2.5 py-1.5 text-[11.5px] text-down">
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
            </div>
          ) : null}
        </div>
      </form>
    </Card>
  )
}