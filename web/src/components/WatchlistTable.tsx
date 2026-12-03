import { useEffect, useMemo, useRef, useState } from 'react'
import type { HkConnectItem, SnapshotRow, StockName, WatchItem } from '../types'
import { api } from '../api'
import { fmtAmount, fmtPct, fmtPrice, fmtVolume, trendBg, trendColor } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  items: WatchItem[]
  rows: SnapshotRow[]
  selected: string | null
  loading: boolean
  onSelect: (symbol: string) => void
  onAdd: (symbol: string, name?: string) => Promise<void>
  onRemove: (symbol: string) => Promise<void>
  /** 正在拉行情的标的（加自选后自动同步，期间这一行显示"拉取中"） */
  syncingSymbol?: string | null
}

export function WatchlistTable({
  items,
  rows,
  selected,
  onSelect,
  onAdd,
  onRemove,
  syncingSymbol,
}: Props) {
  const [keyword, setKeyword] = useState('')
  const [options, setOptions] = useState<StockName[]>([])
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const [searching, setSearching] = useState(false)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const boxRef = useRef<HTMLDivElement | null>(null)

  // 港股通标的抽屉：列表在本地 SQLite 里，搜索不发网络请求
  const [ggtOpen, setGgtOpen] = useState(false)
  const [ggtQuery, setGgtQuery] = useState('')
  const [ggtItems, setGgtItems] = useState<HkConnectItem[]>([])
  const [ggtTotal, setGgtTotal] = useState(0)
  const [ggtUpdatedAt, setGgtUpdatedAt] = useState<string | null>(null)
  const [ggtLoading, setGgtLoading] = useState(false)
  const [ggtRefreshing, setGgtRefreshing] = useState(false)
  const [ggtError, setGgtError] = useState<string | null>(null)
  const ggtRef = useRef<HTMLDivElement | null>(null)

  const bySymbol = useMemo(() => {
    const map = new Map<string, SnapshotRow>()
    for (const row of rows) map.set(row.symbol, row)
    return map
  }, [rows])

  // 输入联想：代码和中文名走同一个搜索接口，250ms 防抖
  useEffect(() => {
    const text = keyword.trim()
    if (!text) {
      setOptions([])
      setOpen(false)
      setSearching(false)
      return
    }
    let cancelled = false
    setSearching(true)
    const timer = setTimeout(() => {
      api
        .searchStocks(text)
        .then((result) => {
          if (cancelled) return
          setOptions(result.items)
          setActive(0)
          setOpen(result.items.length > 0)
        })
        .catch(() => {
          if (!cancelled) setOptions([])
        })
        .finally(() => {
          if (!cancelled) setSearching(false)
        })
    }, 250)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [keyword])

  // 港股通名单：面板打开时按关键词过滤，纯本地查询
  useEffect(() => {
    if (!ggtOpen) return
    let cancelled = false
    setGgtLoading(true)
    const timer = setTimeout(() => {
      api
        .hkConnect(ggtQuery.trim(), 300)
        .then((result) => {
          if (cancelled) return
          setGgtItems(result.items)
          setGgtTotal(result.total)
          setGgtUpdatedAt(result.updated_at)
          setGgtError(null)
        })
        .catch((err) => {
          if (!cancelled) setGgtError(err instanceof Error ? err.message : '港股通名单读取失败')
        })
        .finally(() => {
          if (!cancelled) setGgtLoading(false)
        })
    }, 200)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [ggtOpen, ggtQuery])

  async function refreshGgt() {
    setGgtRefreshing(true)
    setGgtError(null)
    try {
      const result = await api.refreshHkConnect()
      setGgtTotal(result.count)
      setGgtUpdatedAt(result.updated_at)
      const list = await api.hkConnect(ggtQuery.trim(), 300)
      setGgtItems(list.items)
    } catch (err) {
      setGgtError(err instanceof Error ? err.message : '刷新失败')
    } finally {
      setGgtRefreshing(false)
    }
  }

  // 点击别处收起下拉
  useEffect(() => {
    function onDocClick(event: MouseEvent) {
      const target = event.target as Node
      if (boxRef.current && !boxRef.current.contains(target)) setOpen(false)
      if (ggtRef.current && !ggtRef.current.contains(target)) setGgtOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    return () => document.removeEventListener('mousedown', onDocClick)
  }, [])

  async function submit(symbol: string, name?: string) {
    setAdding(true)
    setError(null)
    try {
      await onAdd(symbol, name)
      setKeyword('')
      setOptions([])
      setOpen(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : '添加失败')
    } finally {
      setAdding(false)
    }
  }

  async function handleSubmit() {
    const text = keyword.trim()
    if (!text) {
      setError('请输入代码或股票名称')
      return
    }
    // 下拉里有高亮项就优先用它
    if (open && options[active]) {
      await submit(options[active].symbol, options[active].name)
      return
    }
    if (/^\d{5,6}$/.test(text)) {
      await submit(text)
      return
    }
    const exact = options.find((item) => item.name === text)
    if (exact) {
      await submit(exact.symbol, exact.name)
      return
    }
    if (options.length === 1) {
      await submit(options[0].symbol, options[0].name)
      return
    }
    setError(
      options.length ? '从下拉里选一只，或直接输入代码（A 股 6 位 / 港股 5 位）' : '没有匹配的股票，换个关键词试试',
    )
  }

  return (
    <Card>
      <CardHeader
        title="自选股"
        subtitle={`${items.length} 只 · 数据来自本地 SQLite`}
        right={
          <div className="relative" ref={boxRef}>
            <div className="flex items-center gap-2">
              <input
                value={keyword}
                onChange={(event) => {
                  setKeyword(event.target.value.slice(0, 20))
                  setError(null)
                }}
                onFocus={() => {
                  if (options.length) setOpen(true)
                }}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    void handleSubmit()
                  } else if (event.key === 'ArrowDown' && options.length) {
                    event.preventDefault()
                    setOpen(true)
                    setActive((index) => (index + 1) % options.length)
                  } else if (event.key === 'ArrowUp' && options.length) {
                    event.preventDefault()
                    setOpen(true)
                    setActive((index) => (index - 1 + options.length) % options.length)
                  } else if (event.key === 'Escape') {
                    setOpen(false)
                  }
                }}
                placeholder="600519 / 00700 / 贵州茅台"
                className="w-44 rounded-lg border border-line-2 bg-input px-2.5 py-1.5 text-[12px] text-ink outline-none placeholder:text-faint focus:border-rose-500/50"
              />
              <button
                type="button"
                onClick={() => void handleSubmit()}
                disabled={adding}
                className="shrink-0 rounded-lg bg-rose-500/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-rose-500 disabled:opacity-50"
              >
                {adding ? '添加中' : '添加'}
              </button>
              <div className="relative" ref={ggtRef}>
                <button
                  type="button"
                  onClick={() => {
                    setGgtOpen((value) => !value)
                    setGgtError(null)
                  }}
                  className={`shrink-0 rounded-lg border px-2.5 py-1.5 text-[12px] transition ${
                    ggtOpen
                      ? 'border-rose-500/50 bg-up-soft text-up'
                      : 'border-line-2 bg-soft/60 text-ink-2 hover:text-ink'
                  }`}
                  title="港股通标的名单（深交所官方口径，约 700 只）"
                >
                  港股通
                </button>

                {ggtOpen ? (
                  <div className="absolute right-0 top-[calc(100%+6px)] z-30 w-[360px] overflow-hidden rounded-lg border border-line-2 bg-pop shadow-[0_16px_40px_-12px_var(--shadow)]">
                    <div className="flex items-center gap-2 border-b border-line px-3 py-2">
                      <input
                        value={ggtQuery}
                        onChange={(event) => setGgtQuery(event.target.value.slice(0, 20))}
                        placeholder="港股通标的内搜索：腾讯 / 00700"
                        autoFocus
                        className="min-w-0 flex-1 rounded-md border border-line-2 bg-input px-2 py-1 text-[11.5px] text-ink outline-none placeholder:text-faint focus:border-rose-500/50"
                      />
                      <button
                        type="button"
                        onClick={() => void refreshGgt()}
                        disabled={ggtRefreshing}
                        className="shrink-0 whitespace-nowrap rounded-md border border-line-2 px-1.5 py-1 text-[10.5px] text-subtle transition hover:text-ink disabled:opacity-50"
                        title="重新从深交所拉全量名单"
                      >
                        {ggtRefreshing ? '刷新中' : '刷新'}
                      </button>
                    </div>

                    {ggtError ? (
                      <div className="border-b border-rose-500/20 bg-up-soft px-3 py-1.5 text-[10.5px] text-up">
                        {ggtError}
                      </div>
                    ) : null}

                    <ul className="max-h-72 overflow-auto py-1">
                      {ggtLoading && !ggtItems.length ? (
                        <li className="px-3 py-2 text-[11px] text-subtle">读取中…</li>
                      ) : null}
                      {!ggtLoading && !ggtItems.length ? (
                        <li className="px-3 py-2 text-[11px] text-subtle">
                          {ggtTotal ? '没有匹配的标的' : '名单还是空的，点右上角「刷新」拉一次'}
                        </li>
                      ) : null}
                      {ggtItems.map((item) => {
                        const inPool = items.some((watch) => watch.symbol === item.symbol)
                        return (
                          <li key={item.symbol}>
                            <button
                              type="button"
                              disabled={inPool || adding}
                              onClick={() => void submit(item.symbol, item.name)}
                              className={`flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-[12px] transition ${
                                inPool
                                  ? 'cursor-default text-faint'
                                  : 'text-ink-2 hover:bg-active hover:text-ink'
                              }`}
                            >
                              <span className="tnum text-muted">{item.symbol}</span>
                              <span className="flex-1 truncate">{item.name}</span>
                              <span className="shrink-0 text-[10px] text-faint">
                                {inPool ? '已在自选' : '加入'}
                              </span>
                            </button>
                          </li>
                        )
                      })}
                    </ul>

                    <div className="border-t border-line px-3 py-1.5 text-[10px] text-faint">
                      共 {ggtTotal} 只{ggtUpdatedAt ? ` · 更新于 ${ggtUpdatedAt.slice(0, 16).replace('T', ' ')}` : ''}
                    </div>
                  </div>
                ) : null}
              </div>
            </div>

            {open ? (
              <ul className="absolute right-0 top-[calc(100%+6px)] z-30 max-h-64 w-56 overflow-auto rounded-lg border border-line-2 bg-pop py-1 shadow-[0_16px_40px_-12px_var(--shadow)]">
                {options.map((item, index) => (
                  <li key={item.symbol}>
                    <button
                      type="button"
                      onMouseEnter={() => setActive(index)}
                      onClick={() => void submit(item.symbol, item.name)}
                      className={`flex w-full items-center justify-between gap-3 px-3 py-1.5 text-left text-[12px] transition ${
                        index === active ? 'bg-active text-ink' : 'text-ink-2'
                      }`}
                    >
                      <span className="tnum text-muted">{item.symbol}</span>
                      <span className="truncate">{item.name}</span>
                      {item.market === 'hk' ? (
                        <span className="shrink-0 rounded bg-soft px-1 py-0.5 text-[9.5px] text-subtle">
                          HK
                        </span>
                      ) : null}
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}

            {!open && searching ? (
              <div className="absolute right-0 top-[calc(100%+6px)] z-30 w-56 rounded-lg border border-line-2 bg-pop px-3 py-2 text-[11px] text-subtle shadow-[0_16px_40px_-12px_var(--shadow)]">
                检索中…首次会加载股票名称库，约需几秒
              </div>
            ) : null}
          </div>
        }
      />

      {error ? (
        <div className="border-b border-rose-500/20 bg-up-soft px-5 py-2 text-[11px] text-up">
          {error}
        </div>
      ) : null}

      {items.length === 0 ? (
        <div className="px-5 py-10 text-center text-[12px] text-subtle">
          自选股为空，输入代码或名称添加（A 股如 600519，港股如 00700，也可按名称搜）
        </div>
      ) : (
        /* 行高 45px，315 = 整 7 行：更多的滚动，但不会切出半行 */
        <div className="max-h-[315px] overflow-auto">
          <table className="w-full border-collapse text-[12px]">
            <thead className="sticky top-0 z-10 bg-panel text-[11px] text-subtle">
              <tr className="[&>th]:whitespace-nowrap [&>th]:px-3 [&>th]:py-2 [&>th]:font-normal">
                <th className="pl-5 text-left">代码 / 名称</th>
                <th className="text-right">最新价</th>
                <th className="text-right">涨跌幅</th>
                <th className="text-right">涨跌额</th>
                <th className="text-right">成交量</th>
                <th className="text-right">成交额</th>
                <th className="pr-4 text-right" />
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const row = bySymbol.get(item.symbol)
                const pct = row?.pct_change ?? null
                const isActive = selected === item.symbol
                const syncing = syncingSymbol === item.symbol
                const noData = !row?.close
                return (
                  <tr
                    key={item.symbol}
                    onClick={() => onSelect(item.symbol)}
                    className={`group cursor-pointer border-t border-line transition ${
                      isActive ? 'bg-hover' : 'hover:bg-soft-2'
                    }`}
                  >
                    <td className="py-2 pl-5">
                      <div className="flex items-center gap-2">
                        <span
                          className={`h-3.5 w-[2px] rounded-full ${
                            isActive ? 'bg-rose-500' : 'bg-transparent'
                          }`}
                        />
                        <div className="leading-tight">
                          <div className="tnum font-medium text-ink">{item.symbol}</div>
                          <div className="flex items-center gap-1 text-[10px] text-subtle">
                            <span className="truncate">{item.name ?? '未命名'}</span>
                            {item.market === 'hk' ? (
                              <span
                                className="shrink-0 rounded bg-soft px-1 text-[9px] leading-4 text-subtle"
                                title="港股（5 位代码）"
                              >
                                HK
                              </span>
                            ) : null}
                            {item.hk_connect ? (
                              <span
                                className="shrink-0 rounded bg-up-soft px-1 text-[9px] leading-4 text-up"
                                title="港股通标的，可通过沪深港通买卖"
                              >
                                通
                              </span>
                            ) : null}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className={`tnum py-2 text-right ${noData ? '' : trendColor(pct)}`}>
                      {!noData ? (
                        fmtPrice(row?.close)
                      ) : syncing ? (
                        <span className="text-[11px] text-warn/90">拉取中…</span>
                      ) : (
                        <span className="text-[11px] text-faint">无行情</span>
                      )}
                    </td>
                    <td className="py-2 text-right">
                      <span
                        className={`tnum inline-block rounded px-1.5 py-0.5 ${trendBg(pct)}`}
                      >
                        {fmtPct(pct)}
                      </span>
                    </td>
                    <td className={`tnum py-2 text-right ${trendColor(pct)}`}>
                      {row?.change == null ? '—' : fmtPrice(row.change)}
                    </td>
                    <td className="tnum py-2 text-right text-muted">
                      {fmtVolume(row?.volume, item.market)}
                    </td>
                    <td className="tnum py-2 text-right text-muted">
                      {fmtAmount(row?.amount)}
                    </td>
                    <td className="py-2 pr-4 text-right">
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation()
                          void onRemove(item.symbol)
                        }}
                        className="rounded px-1.5 py-0.5 text-[11px] text-faint opacity-0 transition group-hover:opacity-100 hover:bg-up-soft hover:text-up"
                        title="移出自选股"
                      >
                        移除
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
