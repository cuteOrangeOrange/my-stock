import { useEffect, useMemo, useRef, useState } from 'react'
import type { SnapshotRow, StockName, WatchItem } from '../types'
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

  // 点击别处收起下拉
  useEffect(() => {
    function onDocClick(event: MouseEvent) {
      if (boxRef.current && !boxRef.current.contains(event.target as Node)) setOpen(false)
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
    if (/^\d{6}$/.test(text)) {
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
      options.length ? '从下拉里选一只，或直接输入 6 位代码' : '没有匹配的股票，换个关键词试试',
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
                placeholder="600519 / 贵州茅台"
                className="w-44 rounded-lg border border-white/[0.08] bg-black/30 px-2.5 py-1.5 text-[12px] text-neutral-200 outline-none placeholder:text-neutral-600 focus:border-rose-500/50"
              />
              <button
                type="button"
                onClick={() => void handleSubmit()}
                disabled={adding}
                className="shrink-0 rounded-lg bg-rose-500/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-rose-500 disabled:opacity-50"
              >
                {adding ? '添加中' : '添加'}
              </button>
            </div>

            {open ? (
              <ul className="absolute right-0 top-[calc(100%+6px)] z-30 max-h-64 w-56 overflow-auto rounded-lg border border-white/10 bg-[#12141a] py-1 shadow-xl shadow-black/60">
                {options.map((item, index) => (
                  <li key={item.symbol}>
                    <button
                      type="button"
                      onMouseEnter={() => setActive(index)}
                      onClick={() => void submit(item.symbol, item.name)}
                      className={`flex w-full items-center justify-between gap-3 px-3 py-1.5 text-left text-[12px] transition ${
                        index === active ? 'bg-white/[0.08] text-neutral-100' : 'text-neutral-300'
                      }`}
                    >
                      <span className="tnum text-neutral-400">{item.symbol}</span>
                      <span className="truncate">{item.name}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}

            {!open && searching ? (
              <div className="absolute right-0 top-[calc(100%+6px)] z-30 w-56 rounded-lg border border-white/10 bg-[#12141a] px-3 py-2 text-[11px] text-neutral-500 shadow-xl shadow-black/60">
                检索中…首次会加载股票名称库，约需几秒
              </div>
            ) : null}
          </div>
        }
      />

      {error ? (
        <div className="border-b border-rose-500/20 bg-rose-500/10 px-5 py-2 text-[11px] text-rose-300">
          {error}
        </div>
      ) : null}

      {items.length === 0 ? (
        <div className="px-5 py-10 text-center text-[12px] text-neutral-500">
          自选股为空，输入 6 位代码或股票名称添加（例如 600519 / 贵州茅台）
        </div>
      ) : (
        <div className="max-h-[268px] overflow-auto">
          <table className="w-full border-collapse text-[12px]">
            <thead className="sticky top-0 z-10 bg-[#0e1014] text-[11px] text-neutral-500">
              <tr className="[&>th]:whitespace-nowrap [&>th]:px-3 [&>th]:py-2 [&>th]:font-normal">
                <th className="pl-5 text-left">代码 / 名称</th>
                <th className="text-right">最新价</th>
                <th className="text-right">涨跌幅</th>
                <th className="text-right">涨跌额</th>
                <th className="text-right">量(万手)</th>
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
                    className={`group cursor-pointer border-t border-white/[0.04] transition ${
                      isActive ? 'bg-white/[0.06]' : 'hover:bg-white/[0.03]'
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
                          <div className="tnum font-medium text-neutral-200">{item.symbol}</div>
                          <div className="text-[10px] text-neutral-500">
                            {item.name ?? '未命名'}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className={`tnum py-2 text-right ${noData ? '' : trendColor(pct)}`}>
                      {!noData ? (
                        fmtPrice(row?.close)
                      ) : syncing ? (
                        <span className="text-[11px] text-amber-300/90">拉取中…</span>
                      ) : (
                        <span className="text-[11px] text-neutral-600">无行情</span>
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
                    <td className="tnum py-2 text-right text-neutral-400">
                      {fmtVolume(row?.volume)}
                    </td>
                    <td className="tnum py-2 text-right text-neutral-400">
                      {fmtAmount(row?.amount)}
                    </td>
                    <td className="py-2 pr-4 text-right">
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation()
                          void onRemove(item.symbol)
                        }}
                        className="rounded px-1.5 py-0.5 text-[11px] text-neutral-600 opacity-0 transition group-hover:opacity-100 hover:bg-rose-500/10 hover:text-rose-400"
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
