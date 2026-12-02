import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { Bar, SnapshotRow, Trade, TradeStats, WatchItem } from './types'
import { api } from './api'
import { Header } from './components/Header'
import { WatchlistTable } from './components/WatchlistTable'
import { CandleChart } from './components/CandleChart'
import { TradeForm } from './components/TradeForm'
import { TradeLog } from './components/TradeLog'
import { StatsPanel } from './components/StatsPanel'
import { DiagnoseDrawer } from './components/DiagnoseDrawer'
import { todayISO } from './lib/format'
import { useTheme } from './hooks/useTheme'

export default function App() {
  const [watchlist, setWatchlist] = useState<WatchItem[]>([])
  const [rows, setRows] = useState<SnapshotRow[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [bars, setBars] = useState<Bar[]>([])
  const [trades, setTrades] = useState<Trade[]>([])
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [status, setStatus] = useState<'loading' | 'online' | 'offline'>('loading')
  const [banner, setBanner] = useState<string | null>(null)
  const [chartLoading, setChartLoading] = useState(false)
  const [chartError, setChartError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [chartVersion, setChartVersion] = useState(0)
  const [syncingSymbol, setSyncingSymbol] = useState<string | null>(null)
  const [diagnoseSymbol, setDiagnoseSymbol] = useState<string | null>(null)

  const { theme, toggle: toggleTheme } = useTheme()
  const today = todayISO()
  const selectedName = watchlist.find((item) => item.symbol === selected)?.name ?? ''

  const loadTrades = useCallback(async () => {
    const [list, stat] = await Promise.all([api.trades(today, today, 50), api.stats(undefined, today)])
    setTrades(list.items)
    setStats(stat)
  }, [today])

  const lastAutoSync = useRef(0)
  const refreshInFlight = useRef(false)

  /** 收盘后若库里最新 K 线还停在上一个交易日，先补当天行情；返回给用户看的提示 */
  const syncIfStale = useCallback(async (symbols: string[]): Promise<string | null> => {
    if (Date.now() - lastAutoSync.current < 60_000) return null
    try {
      const fresh = await api.freshness(symbols)
      if (!fresh.needs_sync) return null
      lastAutoSync.current = Date.now()
      const result = await api.sync(fresh.stale_symbols.length ? fresh.stale_symbols : symbols)
      if (result.error > 0) {
        return `${result.error} 只标的同步失败（上游可能限流），稍后再点刷新试试`
      }
      if (result.rows === 0) {
        // 没有新增说明已经是当天数据（或上游暂未放出），不打扰
        return null
      }
      const done = fresh.stale_symbols.length || symbols.length
      return `已同步 ${fresh.today} 收盘行情（${done} 只 / ${result.rows} 根）`
    } catch {
      return null // 新鲜度检查失败不影响读库
    }
  }, [])

  const refresh = useCallback(async () => {
    // StrictMode 会把首个 effect 跑两次，重入会重复触发同步
    if (refreshInFlight.current) return
    refreshInFlight.current = true
    setRefreshing(true)
    try {
      const { items } = await api.watchlist()
      setWatchlist(items)
      const symbols = items.map((item) => item.symbol)
      let note: string | null = null
      if (symbols.length > 0) {
        // 先把库补到最新交易日，再读快照，避免页面停在昨天
        note = await syncIfStale(symbols)
        const snapshot = await api.snapshot(symbols)
        setRows(snapshot.items)
        setSelected((prev) => (prev && symbols.includes(prev) ? prev : symbols[0]))
      } else {
        setRows([])
        setSelected(null)
      }
      await loadTrades()
      setStatus('online')
      setBanner(note)
      setChartVersion((version) => version + 1)
    } catch (error) {
      setStatus('offline')
      setBanner(error instanceof Error ? error.message : '加载失败，请检查后端')
    } finally {
      refreshInFlight.current = false
      setRefreshing(false)
    }
  }, [loadTrades, syncIfStale])

  // 首次加载
  useEffect(() => {
    void refresh()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // 切换标的重拉 K 线
  useEffect(() => {
    if (!selected) {
      setBars([])
      return
    }
    let cancelled = false
    setChartLoading(true)
    setChartError(null)
    api
      .bars(selected, 120)
      .then((series) => {
        if (!cancelled) setBars(series.bars)
      })
      .catch((error) => {
        if (!cancelled) {
          setBars([])
          setChartError(error instanceof Error ? error.message : '行情加载失败')
        }
      })
      .finally(() => {
        if (!cancelled) setChartLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [selected, chartVersion])

  const lastDate = useMemo(() => {
    if (!rows.length) return bars.length ? bars[bars.length - 1].trade_date : null
    return rows.reduce((latest, row) => (row.trade_date > latest ? row.trade_date : latest), '')
  }, [rows, bars])

  async function handleAdd(symbol: string, name?: string) {
    await api.addWatch(symbol, name)
    // 加自选只写 watchlist 表，不会自动带行情；这里顺手把这只的日线同步下来，
    // 否则新标的会一直显示「无行情」
    setSyncingSymbol(symbol)
    try {
      const result = await api.sync([symbol])
      const failed = result.results.find((item) => item.status === 'error')
      // skipped = 库里已是最新（新增重复标的时会出现），不是错误
      const allEmpty =
        result.results.length > 0 && result.results.every((item) => item.status === 'empty')
      if (failed) {
        setBanner(`${symbol} 已加入自选，但行情拉取失败：${failed.error.slice(0, 160)}`)
      } else if (allEmpty) {
        setBanner(`${symbol} 已加入自选，但上游没有返回数据（可能停牌、退市或代码有误）`)
      }
    } catch (error) {
      setBanner(
        `${symbol} 已加入自选，但行情拉取失败：${
          error instanceof Error ? error.message : '未知错误'
        }`,
      )
    } finally {
      setSyncingSymbol(null)
    }
    await refresh()
    setSelected(symbol)
  }

  async function handleRemove(symbol: string) {
    await api.removeWatch(symbol)
    await refresh()
  }

  async function handleCreated(trade: Trade) {
    setTrades((prev) => [trade, ...prev])
    try {
      const stat = await api.stats(undefined, today)
      setStats(stat)
    } catch {
      /* 统计刷新失败不影响录入结果 */
    }
  }

  async function handleDelete(id: number) {
    await api.deleteTrade(id)
    setTrades((prev) => prev.filter((trade) => trade.id !== id))
    try {
      const stat = await api.stats(undefined, today)
      setStats(stat)
    } catch {
      /* 同上 */
    }
  }

  return (
    <div className="min-h-full bg-bg">
      <Header
        status={status}
        lastDate={lastDate || null}
        refreshing={refreshing}
        onRefresh={() => void refresh()}
        overview={stats?.overview ?? null}
        theme={theme}
        onToggleTheme={toggleTheme}
      />

      <main className="mx-auto max-w-[1600px] px-4 pb-12 pt-4 sm:px-5">
        {banner ? (
          <div className="mb-4 flex items-center gap-3 rounded-xl border border-rose-500/25 bg-up-soft px-4 py-2.5 text-[12px] text-up">
            <span className="flex-1">{banner}</span>
            <button
              type="button"
              onClick={() => void refresh()}
              className="rounded-md border border-rose-500/30 px-2 py-1 text-[11px] transition hover:bg-up-soft"
            >
              重试
            </button>
          </div>
        ) : null}

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(380px,1fr)]">
          {/* 左：自选股行情 + K 线 */}
          <section className="flex min-w-0 flex-col gap-4">
            <WatchlistTable
              items={watchlist}
              rows={rows}
              selected={selected}
              loading={refreshing}
              onSelect={setSelected}
              onAdd={handleAdd}
              onRemove={handleRemove}
              syncingSymbol={syncingSymbol}
            />
            <CandleChart
              symbol={selected}
              name={selectedName}
              bars={bars}
              loading={chartLoading}
              error={chartError}
              onDiagnose={setDiagnoseSymbol}
            />
            <StatsPanel stats={stats} />
          </section>

          {/* 右：交易复盘记录 */}
          <aside className="flex min-w-0 flex-col gap-4">
            <TradeForm
              watchlist={watchlist}
              selected={selected}
              rows={rows}
              positions={stats?.positions ?? []}
              onCreated={handleCreated}
            />
            <TradeLog trades={trades} loading={refreshing} onDelete={handleDelete} />
          </aside>
        </div>

        <DiagnoseDrawer
          symbol={diagnoseSymbol}
          name={watchlist.find((item) => item.symbol === diagnoseSymbol)?.name ?? ''}
          onClose={() => setDiagnoseSymbol(null)}
        />

        <footer className="mt-6 flex flex-wrap items-center gap-x-4 gap-y-1 text-[10.5px] text-faint">
          <span>数据源：本地 SQLite（akshare 日线）</span>
          <span>API：FastAPI /api</span>
          <span>红涨绿跌</span>
          <span className="ml-auto">my-stock · 自用看板</span>
        </footer>
      </main>
    </div>
  )
}
