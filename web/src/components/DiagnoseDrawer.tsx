import { useCallback, useEffect, useState } from 'react'
import type { DiagnoseResponse } from '../types'
import { api } from '../api'
import { fmtPct, fmtPrice, trendColor } from '../lib/format'

interface Props {
  /** 传 null 表示关闭 */
  symbol: string | null
  name?: string
  onClose: () => void
}

const TREND_TONE: Record<string, string> = {
  上升趋势: 'border-up/40 bg-up-soft text-up',
  下降趋势: 'border-down/40 bg-down-soft text-down',
  震荡整理: 'border-line-3 bg-soft-2 text-ink-2',
  趋势不明: 'border-warn/40 bg-warn/10 text-warn',
}

function Section({ index, title, hint }: { index: string; title: string; hint?: string }) {
  return (
    <div className="mb-2 flex items-baseline gap-2">
      <span className="grid h-[18px] w-[18px] shrink-0 place-items-center rounded bg-soft-2 text-[10px] text-muted">
        {index}
      </span>
      <span className="text-[12px] font-medium text-ink">{title}</span>
      {hint ? <span className="text-[10.5px] text-faint">{hint}</span> : null}
    </div>
  )
}

function LevelRow({ price, label, reason, tone }: {
  price: number | null
  label: string
  reason: string
  tone: 'up' | 'down'
}) {
  const color = tone === 'up' ? 'text-up' : 'text-down'
  return (
    <div className="flex items-start justify-between gap-2 border-b border-line py-1.5 last:border-0">
      <div className="min-w-0">
        <div className="text-[11.5px] text-ink-2">{label || '关键位'}</div>
        {reason ? <div className="mt-0.5 text-[10.5px] leading-snug text-faint">{reason}</div> : null}
      </div>
      <span className={`tnum shrink-0 text-[12.5px] font-medium ${color}`}>{fmtPrice(price)}</span>
    </div>
  )
}

/** 判定 → 配色：仍成立按涨色、失效按跌色、部分失效用警告色 */
const VERDICT_TONE: Record<string, string> = {
  逻辑仍成立: 'border-up/40 bg-up-soft text-up',
  逻辑部分失效: 'border-warn/40 bg-warn/10 text-warn',
  逻辑已失效: 'border-down/40 bg-down-soft text-down',
  无持仓: 'border-line-3 bg-soft-2 text-ink-2',
}

function money(value: number | null | undefined): string {
  if (value == null) return '—'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}

/** 右侧抽屉：展示 /api/analyze/{symbol} 的结构化诊断。 */
export function DiagnoseDrawer({ symbol, name, onClose }: Props) {
  const [data, setData] = useState<DiagnoseResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(
    async (refresh: boolean) => {
      if (!symbol) return
      setLoading(true)
      setError(null)
      try {
        const response = await api.analyze(symbol, { refresh, lookback: 250 })
        setData(response)
      } catch (err) {
        setData(null)
        setError(err instanceof Error ? err.message : '诊断失败')
      } finally {
        setLoading(false)
      }
    },
    [symbol],
  )

  // 切换标的：清掉旧结论再拉新的，避免抽屉里闪一眼上一只的数据
  useEffect(() => {
    if (!symbol) {
      setData(null)
      setError(null)
      return
    }
    setData(null)
    void load(false)
  }, [symbol, load])

  // Esc 关闭 + 抽屉打开时锁滚动
  useEffect(() => {
    if (!symbol) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = previous
    }
  }, [symbol, onClose])

  if (!symbol) return null

  const result = data?.result
  const metrics = data?.metrics
  const position = data?.position
  const view = result?.position_view
  const hasView = Boolean(view && (view.verdict || view.cost_comment || view.stop_note || view.advice?.length))
  const trendClass = TREND_TONE[result?.trend.label ?? ''] ?? 'border-line-3 bg-soft-2 text-ink-2'

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div
        className="absolute inset-0 bg-overlay backdrop-blur-[2px]"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        role="dialog"
        aria-label="AI 行情诊断"
        className="drawer-panel relative flex h-full w-full max-w-[460px] flex-col border-l border-line bg-panel shadow-2xl"
      >
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-[13px] font-semibold text-ink">
                {symbol} {name ?? data?.name ?? ''}
              </h2>
              <span className="shrink-0 rounded border border-rose-500/30 bg-up-soft px-1.5 py-[1px] text-[10px] text-up">
                AI 诊断
              </span>
            </div>
            <div className="mt-1 text-[10.5px] text-faint">
              {data
                ? `基于 ${data.bars} 根日线 · 截至 ${data.trade_date}` +
                  (position?.has_trades ? ` · 已带入 ${position.trade_count} 笔成交` : ' · 账本无此标的成交')
                : '读取日线、持仓与买卖记录…'}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="grid h-7 w-7 shrink-0 place-items-center rounded-md border border-line-2 text-muted transition hover:bg-hover hover:text-ink"
          >
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
              <path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
            </svg>
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {loading ? (
            <div className="space-y-3">
              <div className="h-[52px] animate-pulse rounded-xl bg-soft-2" />
              <div className="h-[92px] animate-pulse rounded-xl bg-soft-2" />
              <div className="h-[132px] animate-pulse rounded-xl bg-soft-2" />
              <p className="pt-1 text-center text-[10.5px] text-faint">
                正在组装 250 根日线（约一年）并调用模型，首次分析约需 5~20 秒…
              </p>
            </div>
          ) : error ? (
            <div className="rounded-xl border border-rose-500/30 bg-up-soft px-3.5 py-3 text-[11.5px] leading-relaxed text-up">
              <div className="font-medium">诊断失败</div>
              <div className="mt-1 break-words">{error}</div>
              <button
                type="button"
                onClick={() => void load(true)}
                className="mt-2.5 rounded-md border border-rose-500/40 px-2 py-1 text-[11px] transition hover:bg-up-soft"
              >
                重试
              </button>
            </div>
          ) : result ? (
            <div className="space-y-4">
              {data?.degraded ? (
                <div className="rounded-lg border border-warn/30 bg-warn/10 px-3 py-2 text-[10.5px] leading-relaxed text-warn">
                  {data.meta?.error
                    ? `模型调用失败（${data.meta.error}），以下是按均线与量能生成的规则结论。`
                    : '大模型未启用（未配置 LLM_API_KEY），以下是按均线与量能生成的规则结论。'}
                </div>
              ) : null}

              {result.one_line ? (
                <div className="rounded-xl border border-rose-500/25 bg-up-soft px-3.5 py-2.5">
                  <div className="text-[10px] text-up/80">一句话结论</div>
                  <div className="mt-1 text-[13px] font-medium leading-snug text-ink">
                    {result.one_line}
                  </div>
                </div>
              ) : null}

              {/* ⓪ 我的持仓：先把「我这一笔」的位置摆清楚，再看结构 */}
              {position?.has_trades ? (
                <section>
                  <Section index="①" title="我的持仓" hint="来自交易账本，与下面结论同源" />
                  <div className="rounded-xl border border-line bg-soft px-3 py-2.5">
                    {position.has_position ? (
                      <>
                        <div className="flex items-baseline justify-between gap-2">
                          <div className="text-[11.5px] text-ink-2">
                            {position.quantity} 股 · 成本{' '}
                            <span className="tnum text-ink">{fmtPrice(position.avg_cost)}</span>
                          </div>
                          <div
                            className={`tnum text-[12.5px] font-medium ${trendColor(
                              position.unrealized_pnl ?? 0,
                            )}`}
                          >
                            {money(position.unrealized_pnl)}
                            <span className="ml-1 text-[10.5px]">
                              {fmtPct(position.unrealized_pct)}
                            </span>
                          </div>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-muted">
                          {position.stop_loss ? (
                            <span className="flex items-center gap-1">
                              <span className="rounded border border-up/40 bg-up-soft px-1 text-[9px] text-up">
                                预设止损
                              </span>
                              <span className="tnum text-ink-2">{fmtPrice(position.stop_loss)}</span>
                              <span className="text-faint">
                                （距现价 {fmtPct(position.stop_from_close_pct)}）
                              </span>
                            </span>
                          ) : (
                            <span className="flex items-center gap-1">
                              <span className="rounded border border-warn/40 bg-warn/10 px-1 text-[9px] text-warn">
                                未设止损
                              </span>
                              {position.reference_stop ? (
                                <span className="text-subtle">
                                  系统参考 {position.reference_stop.label}{' '}
                                  <span className="tnum text-ink-2">
                                    {fmtPrice(position.reference_stop.price)}
                                  </span>
                                  <span className="text-faint">
                                    （{fmtPct(position.reference_stop.from_close_pct)}，仅参照）
                                  </span>
                                </span>
                              ) : (
                                <span className="text-faint">无可参照支撑</span>
                              )}
                            </span>
                          )}
                          {position.target_price ? (
                            <span>
                              目标 <span className="tnum text-ink-2">{fmtPrice(position.target_price)}</span>
                              <span className="text-faint">
                                （距现价 {fmtPct(position.target_from_close_pct)}）
                              </span>
                            </span>
                          ) : null}
                          {position.hold_days != null ? (
                            <span className="text-faint">持有 {position.hold_days} 天</span>
                          ) : null}
                          <span className="text-faint">
                            已平仓 {position.closed_count} 次 · 胜率{' '}
                            {position.win_rate == null
                              ? '—'
                              : `${Math.round(position.win_rate * 100)}%`}
                          </span>
                        </div>
                      </>
                    ) : (
                      <div className="text-[11.5px] text-ink-2">
                        当前空仓
                        <span className="ml-1.5 text-[10.5px] text-faint">
                          该标的共 {position.trade_count} 笔成交，已平仓 {position.closed_count} 次，
                          累计 {money(position.realized_pnl)}
                        </span>
                      </div>
                    )}
                    {position.protect?.active && position.protect.suggest_price ? (
                      <div className="mt-1.5 rounded-lg border border-warn/30 bg-warn/10 px-2 py-1.5 text-[10.5px] leading-relaxed text-warn">
                        浮盈 {fmtPct(position.protect.unrealized_pct)} 已超{' '}
                        {position.protect.threshold}%：建议把退出线上移到{' '}
                        <span className="tnum font-medium">
                          {fmtPrice(position.protect.suggest_price)}
                        </span>
                        （{position.protect.basis}），收盘跌破就走。
                      </div>
                    ) : null}
                    {position.reason ? (
                      <div className="mt-1.5 border-t border-line pt-1.5 text-[10.5px] leading-relaxed text-subtle">
                        当时逻辑：{position.reason}
                        {position.reason_date ? (
                          <span className="ml-1 text-faint">（{position.reason_date}）</span>
                        ) : null}
                        {position.plan ? (
                          <span className="ml-1 text-faint">· 计划：{position.plan}</span>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </section>
              ) : null}

              {/* ② 结合持仓的判断 */}
              {hasView ? (
                <section>
                  <Section index="②" title="结合我的持仓" hint="原逻辑是否还成立" />
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded-md border px-2 py-[3px] text-[12px] font-medium ${
                          VERDICT_TONE[view?.verdict ?? ''] ?? VERDICT_TONE['无持仓']
                        }`}
                      >
                        {view?.verdict || '未判定'}
                      </span>
                      {position?.has_position && position.avg_cost ? (
                        <span className="tnum text-[10.5px] text-faint">
                          成本 {fmtPrice(position.avg_cost)} · 现价 {fmtPrice(metrics?.close)}
                        </span>
                      ) : null}
                    </div>
                    {view?.cost_comment ? (
                      <p className="rounded-lg border border-line bg-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-muted">
                        {view.cost_comment}
                      </p>
                    ) : null}
                    {view?.stop_note ? (
                      <p className="rounded-lg border border-line bg-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-muted">
                        {view.stop_note}
                      </p>
                    ) : null}
                    {view?.advice?.length ? (
                      <ul className="space-y-1">
                        {view.advice.map((item) => (
                          <li
                            key={item}
                            className="flex gap-1.5 text-[11.5px] leading-relaxed text-ink-2"
                          >
                            <span className="mt-[2px] shrink-0 text-[10px] text-faint">→</span>
                            <span>{item}</span>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                </section>
              ) : null}

              {/* ③ 趋势判断 */}
              <section>
                <Section index="③" title="趋势判断" hint="基于均线排列与区间位置" />
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`rounded-md border px-2 py-[3px] text-[12px] font-medium ${trendClass}`}>
                    {result.trend.label || '未判定'}
                  </span>
                  {result.trend.strength ? (
                    <span className="text-[10.5px] text-faint">强度 {result.trend.strength}</span>
                  ) : null}
                  {metrics ? (
                    <span className="tnum ml-auto text-[10.5px] text-faint">
                      近 20 日 {fmtPct(metrics.ret_20)} · 区间{' '}
                      {metrics.range_position_20 != null ? `${metrics.range_position_20}%` : '—'} 分位
                    </span>
                  ) : null}
                </div>
                {result.trend.reasons.length ? (
                  <ul className="mt-2 space-y-1">
                    {result.trend.reasons.map((reason) => (
                      <li key={reason} className="flex gap-1.5 text-[11.5px] leading-relaxed text-muted">
                        <span className="mt-[6px] h-1 w-1 shrink-0 rounded-full bg-line-3" />
                        <span>{reason}</span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </section>

              {/* ② 关键支撑与压力 */}
              <section>
                <Section index="④" title="关键支撑与压力" hint="价格来自均线与区间高低点" />
                <div className="grid grid-cols-2 gap-3">
                  <div className="rounded-xl border border-line bg-soft px-2.5 py-2">
                    <div className="mb-1 flex items-center justify-between text-[10.5px] text-down">
                      <span>支撑</span>
                      <span className="tnum text-faint">{result.levels.support.length}</span>
                    </div>
                    {result.levels.support.length ? (
                      result.levels.support.map((level) => (
                        <LevelRow
                          key={`${level.label}-${level.price}`}
                          price={level.price}
                          label={level.label}
                          reason={level.reason}
                          tone="down"
                        />
                      ))
                    ) : (
                      <div className="py-2 text-[10.5px] text-faint">下方暂无明确支撑</div>
                    )}
                  </div>
                  <div className="rounded-xl border border-line bg-soft px-2.5 py-2">
                    <div className="mb-1 flex items-center justify-between text-[10.5px] text-up">
                      <span>压力</span>
                      <span className="tnum text-faint">{result.levels.resistance.length}</span>
                    </div>
                    {result.levels.resistance.length ? (
                      result.levels.resistance.map((level) => (
                        <LevelRow
                          key={`${level.label}-${level.price}`}
                          price={level.price}
                          label={level.label}
                          reason={level.reason}
                          tone="up"
                        />
                      ))
                    ) : (
                      <div className="py-2 text-[10.5px] text-faint">上方暂无明确压力</div>
                    )}
                  </div>
                </div>
              </section>

              {/* ③ 量价配合 */}
              <section>
                <Section index="⑤" title="量价配合" hint="量比 = 当日量 / 前 5 日均量" />
                <div className="rounded-xl border border-line bg-soft px-3 py-2.5">
                  <div className="flex items-center gap-2">
                    <span className="rounded border border-line-2 px-1.5 py-[1px] text-[11px] text-ink-2">
                      {result.volume_price.verdict || '未评价'}
                    </span>
                    {metrics?.volume_ratio != null ? (
                      <span className="tnum text-[10.5px] text-faint">量比 {metrics.volume_ratio}</span>
                    ) : null}
                  </div>
                  <p className="mt-1.5 text-[11.5px] leading-relaxed text-muted">
                    {result.volume_price.comment || '—'}
                  </p>
                </div>
              </section>

              {result.watch.length ? (
                <section>
                  <Section index="·" title="后续观察信号" />
                  <ul className="space-y-1">
                    {result.watch.map((item) => (
                      <li key={item} className="flex gap-1.5 text-[11.5px] leading-relaxed text-muted">
                        <span className="mt-[6px] h-1 w-1 shrink-0 rounded-full bg-info" />
                        <span>{item}</span>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {result.risk.length ? (
                <section>
                  <Section index="!" title="风险提示" />
                  <ul className="space-y-1">
                    {result.risk.map((item) => (
                      <li key={item} className="flex gap-1.5 text-[11.5px] leading-relaxed text-warn">
                        <span className="mt-[6px] h-1 w-1 shrink-0 rounded-full bg-warn" />
                        <span>{item}</span>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {metrics ? (
                <section>
                  <Section index="#" title="数据快照" hint="可复核，非模型生成" />
                  <div className="grid grid-cols-2 gap-x-3 gap-y-1 rounded-xl border border-line bg-soft px-3 py-2 text-[10.5px]">
                    {[
                      ['收盘', fmtPrice(metrics.close)],
                      ['当日', fmtPct(metrics.pct_change)],
                      ['MA5', fmtPrice(metrics.ma5)],
                      ['MA20', fmtPrice(metrics.ma20)],
                      ['MA60', fmtPrice(metrics.ma60)],
                      ['MA120', fmtPrice(metrics.ma120)],
                      ['MA250', fmtPrice(metrics.ma250)],
                      ['20 日高', fmtPrice(metrics.high_20)],
                      ['20 日低', fmtPrice(metrics.low_20)],
                      ['20 日涨幅', fmtPct(metrics.ret_20)],
                      ['一年高', fmtPrice(metrics.high_250)],
                      ['一年低', fmtPrice(metrics.low_250)],
                      ['一年涨幅', fmtPct(metrics.ret_250)],
                      ['区间分位', metrics.range_position_250 == null ? '—' : `${metrics.range_position_250}%`],
                      ['最大回撤', fmtPct(metrics.max_drawdown)],
                    ].map(([label, value]) => (
                      <div key={label} className="flex justify-between gap-2">
                        <span className="text-faint">{label}</span>
                        <span className="tnum text-ink-2">{value}</span>
                      </div>
                    ))}
                  </div>
                </section>
              ) : null}

              <p className="text-[10px] leading-relaxed text-faint">
                {result.disclaimer || '以上为技术面结构解读，不构成投资建议。'}
              </p>
            </div>
          ) : null}
        </div>

        <footer className="flex items-center justify-between gap-3 border-t border-line px-5 py-3">
          <span className="min-w-0 truncate text-[10px] text-faint">
            {data
              ? `${data.degraded ? '规则降级' : '模型'} ${data.model}`
                + `${data.meta?.fallback_used ? '（首选不可用，已切备用）' : ''}`
                + `${data.cached ? ' · 缓存' : ' · 新生成'}`
              : '—'}
          </span>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={() => void load(true)}
              disabled={loading}
              className="rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-muted transition hover:border-line-3 hover:text-ink disabled:opacity-50"
            >
              {loading ? '分析中…' : '重新生成'}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-md bg-rose-600 px-3 py-1 text-[11px] font-medium text-white transition hover:bg-rose-500"
            >
              关闭
            </button>
          </div>
        </footer>
      </aside>
    </div>
  )
}
