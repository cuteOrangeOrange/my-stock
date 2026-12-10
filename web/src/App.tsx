import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type {
  Attribution,
  Bar,
  PairSummary,
  ScreenshotImportResult,
  SignalPoint,
  SignalStats,
  SnapshotRow,
  TagStats,
  Trade,
  TradePair,
  TradePlan,
  TradeStats,
  WatchItem,
} from './types'
import { api } from './api'
import { Header } from './components/Header'
import { WatchlistTable } from './components/WatchlistTable'
import { CandleChart } from './components/CandleChart'
import { TradeForm } from './components/TradeForm'
import { TradeLog } from './components/TradeLog'
import { StatsPanel } from './components/StatsPanel'
import { TagStatsPanel } from './components/TagStatsPanel'
import { AttributionPanel } from './components/AttributionPanel'
import { TradePlanPanel } from './components/TradePlanPanel'
import { DiagnoseDrawer } from './components/DiagnoseDrawer'
import { daysAgoISO, todayISO } from './lib/format'
import { useTheme } from './hooks/useTheme'

export default function App() {
  const [watchlist, setWatchlist] = useState<WatchItem[]>([])
  const [rows, setRows] = useState<SnapshotRow[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [bars, setBars] = useState<Bar[]>([])
  /** MA5×MA20 战法信号（后端按全量历史算好的买卖点）与胜率统计 */
  const [signals, setSignals] = useState<SignalPoint[]>([])
  const [signalStats, setSignalStats] = useState<SignalStats | null>(null)
  const [trades, setTrades] = useState<Trade[]>([])
  /** 当前 K 线标的的全部交易，用来在图上打买 / 卖点 */
  const [symbolTrades, setSymbolTrades] = useState<Trade[]>([])
  /** FIFO 配对（买入批次 ↔ 卖出）：K 线连线和卖点收益率 */
  const [pairs, setPairs] = useState<TradePair[]>([])
  const [pairSummary, setPairSummary] = useState<PairSummary | null>(null)
  /** 点 K 线标记后要定位的成交：id + 触发时刻（同一笔连点两次也要重新滚一次） */
  const [focusTrade, setFocusTrade] = useState<{ id: number; at: number } | null>(null)
  const [tradeVersion, setTradeVersion] = useState(0)
  const [tradeTotal, setTradeTotal] = useState(0)
  const [tradeLimit, setTradeLimit] = useState(50)
  const [stats, setStats] = useState<TradeStats | null>(null)
  /** 头部的「今日成交」：只统计当天录入的成交笔数 */
  const [todayTradeCount, setTodayTradeCount] = useState(0)
  /** 按买入标签拆的战法战绩 */
  const [tagStats, setTagStats] = useState<TagStats | null>(null)
  const [attribution, setAttribution] = useState<Attribution | null>(null)
  /** 当前标的的买卖点建议（规则版，随标的与成交变化重算） */
  const [plan, setPlan] = useState<TradePlan | null>(null)
  const [planLoading, setPlanLoading] = useState(false)
  const [planError, setPlanError] = useState<string | null>(null)
  const [status, setStatus] = useState<'loading' | 'online' | 'offline'>('loading')
  const [banner, setBanner] = useState<string | null>(null)
  const [chartLoading, setChartLoading] = useState(false)
  const [chartError, setChartError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [chartVersion, setChartVersion] = useState(0)
  const [syncingSymbol, setSyncingSymbol] = useState<string | null>(null)
  const [diagnoseSymbol, setDiagnoseSymbol] = useState<string | null>(null)
  // K 线显示窗口：0 = 全部历史；默认 3 年，选过就记住
  const [range, setRange] = useState<number>(() => {
    const saved = localStorage.getItem('my-stock:range')
    const parsed = saved == null ? Number.NaN : Number(saved)
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : 750
  })

  const { theme, toggle: toggleTheme } = useTheme()
  const today = todayISO()
  const selectedName = watchlist.find((item) => item.symbol === selected)?.name ?? ''

  // 不再只拉「今天」：默认最近 50 笔，按日期倒序，面板里按天分组展示
  const loadTrades = useCallback(async () => {
    const since = daysAgoISO(30)
    const [list, stat, todayStat, byTag, byAttribution] = await Promise.all([
      api.trades(undefined, undefined, tradeLimit),
      // 「近 30 日表现」用真正的 30 天窗口，持仓由后端按全量成交还原
      api.stats(since, today),
      // 头部的「今日成交」只算当天，不能拿全期笔数冒充
      api.stats(today, today),
      api.tagStats(),
      // 归因面板挂了也不能拖垮整页刷新：只是少一块图，交易记录还能看
      api.attribution().catch(() => null),
    ])
    setTrades(list.items)
    setTradeTotal(list.total)
    setStats(stat)
    setTodayTradeCount(todayStat.overview.trade_count)
    setTagStats(byTag)
    setAttribution(byAttribution)
  }, [today, tradeLimit])

  const lastAutoSync = useRef(0)
  const refreshInFlight = useRef(false)
  // 空标的补过数据的时刻：上游确实没数据（停牌/退市/代码错）时别每次刷新都全量重拉
  const coldTriedAt = useRef<Record<string, number>>({})

  /** 收盘后若库里最新 K 线还停在上一个交易日，先补当天行情；返回给用户看的提示 */
  const syncIfStale = useCallback(async (symbols: string[]): Promise<string | null> => {
    try {
      const fresh = await api.freshness(symbols)
      // 完全没有数据的标的（新加自选 / 截图导入）必须马上补，不受节流限制；
      // 但同一只 10 分钟内只试一次，避免上游真没数据时每次刷新都全量重拉
      const cold = (fresh.empty_symbols ?? []).filter(
        (item) => Date.now() - (coldTriedAt.current[item] ?? 0) > 10 * 60_000,
      )
      const stale = fresh.stale_symbols ?? []
      const targets = Array.from(new Set([...cold, ...stale]))
      if (!targets.length) return null
      if (!cold.length && Date.now() - lastAutoSync.current < 60_000) return null
      for (const item of cold) coldTriedAt.current[item] = Date.now()

      lastAutoSync.current = Date.now()
      const result = await api.sync(targets)
      if (result.error > 0) {
        return `${result.error} 只标的同步失败（上游可能限流），稍后再点刷新试试`
      }
      if (cold.length) {
        return `已拉取 ${cold.length} 只新标的的历史行情（${result.rows} 根）`
      }
      if (result.rows === 0) {
        // 没有新增说明已经是当天数据（或上游暂未放出），不打扰
        return null
      }
      return `已同步 ${fresh.today} 收盘行情（${stale.length} 只 / ${result.rows} 根）`
    } catch {
      return null // 新鲜度检查失败不影响读库
    }
  }, [])

  const refresh = useCallback(async () => {
    // StrictMode 会把首个 effect 跑两次，重入会重复触发同步
    if (refreshInFlight.current) return
    refreshInFlight.current = true
    setRefreshing(true)

    let symbols: string[] = []
    try {
      const { items } = await api.watchlist()
      setWatchlist(items)
      symbols = items.map((item) => item.symbol)
      if (symbols.length > 0) {
        // 先读本地库出数：快照和成交都在 SQLite 里，没理由陪着上游限流一起等
        const snapshot = await api.snapshot(symbols)
        setRows(snapshot.items)
        setSelected((prev) => (prev && symbols.includes(prev) ? prev : symbols[0]))
      } else {
        setRows([])
        setSelected(null)
      }
      await loadTrades()
      setStatus('online')
      setBanner(null)
      setChartVersion((version) => version + 1)
    } catch (error) {
      setStatus('offline')
      setBanner(error instanceof Error ? error.message : '加载失败，请检查后端')
      return
    } finally {
      refreshInFlight.current = false
      setRefreshing(false)
    }

    // 补行情放后台：东财限流时 9 只标的要十几秒，串在首屏里就是「整页没数据」
    if (!symbols.length) return
    void (async () => {
      const note = await syncIfStale(symbols)
      if (!note) return
      setBanner(note)
      try {
        const snapshot = await api.snapshot(symbols)
        setRows(snapshot.items)
        setChartVersion((version) => version + 1)
        await loadTrades()
      } catch {
        /* 补完读库失败就保持现有画面，等下次刷新 */
      }
    })()
  }, [loadTrades, syncIfStale])

  // 首次加载
  useEffect(() => {
    void refresh()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // 切换标的重拉 K 线
  useEffect(() => {
    if (!selected) {
      setBars([])
      setSignals([])
      setSignalStats(null)
      return
    }
    let cancelled = false
    setChartLoading(true)
    setChartError(null)
    api
      .bars(selected, range)
      .then((series) => {
        if (cancelled) return
        setBars(series.bars)
        setSignals(series.signals ?? [])
        setSignalStats(series.signal_stats ?? null)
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
  }, [selected, chartVersion, range])

  // 买卖点建议：和 K 线同一批数据算出来的，换标的 / 补成交 / 刷新行情都要跟着变
  useEffect(() => {
    if (!selected) {
      setPlan(null)
      setPlanError(null)
      return
    }
    let cancelled = false
    setPlanLoading(true)
    setPlanError(null)
    api
      .plan(selected)
      .then((data) => {
        if (!cancelled) setPlan(data)
      })
      .catch((error) => {
        if (!cancelled) {
          setPlan(null)
          setPlanError(error instanceof Error ? error.message : '买卖点建议生成失败')
        }
      })
      .finally(() => {
        if (!cancelled) setPlanLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [selected, tradeVersion, chartVersion])

  // 换标的 / 交易增删后，重拉该标的的全部成交用于 K 线打点
  useEffect(() => {
    if (!selected) {
      setSymbolTrades([])
      setPairs([])
      setPairSummary(null)
      return
    }
    let cancelled = false
    Promise.all([
      api.trades(undefined, undefined, 500, selected),
      // 配对失败不该把 K 线一起拖挂：退化成只有 B/S 点
      api.pairs(selected).catch(() => null),
    ])
      .then(([list, paired]) => {
        if (cancelled) return
        setSymbolTrades(list.items.filter((item) => item.symbol === selected))
        setPairs(paired?.pairs ?? [])
        setPairSummary(paired?.summary ?? null)
      })
      .catch(() => {
        if (!cancelled) {
          setSymbolTrades([])
          setPairs([])
          setPairSummary(null)
        }
      })
    return () => {
      cancelled = true
    }
  }, [selected, tradeVersion, chartVersion])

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

  /** 截图批量导入后：自选可能新增，交易列表也变了，整体刷新一次 */
  async function handleImported(result: ScreenshotImportResult) {
    const codes = result.symbols?.map((item) => item.symbol)
      ?? (result.symbol ? [result.symbol] : [])
    let syncNote = ''
    // 新入池的标的库里一行行情都没有，得马上补，否则 K 线是空的。
    // 多标的交割单一次可能有十来只，逐只同步太慢，交给 refresh 里的补数流程处理。
    if (result.watchlist_added && codes.length === 1) {
      try {
        const synced = await api.sync(codes)
        const failed = synced.results.find((item) => item.status === 'error')
        syncNote = failed
          ? '，历史行情拉取失败，可点 K 线上的「立即同步」重试'
          : `，已补 ${synced.rows} 根日线`
      } catch {
        syncNote = '，历史行情拉取失败，可点 K 线上的「立即同步」重试'
      }
    } else if (result.watchlist_added) {
      syncNote = '，行情会在后台补齐'
    }
    await refresh()
    if (codes.length === 1) setSelected(codes[0])
    const skippedNote = result.skipped_count
      ? `，${result.skipped_count} 笔已在库里跳过`
      : ''
    const title = codes.length > 1
      ? `已从截图记录 ${result.created} 笔（${codes.length} 只标的）`
      : `已从截图记录 ${result.created} 笔 ${result.symbol} ${result.name ?? ''}`
    setBanner(`${title}${skippedNote}${result.watchlist_added ? '，并加入自选池' : ''}${syncNote}`)
  }

  /** K 线空着时手动拉一次该标的的历史日线 */
  async function handleSyncSymbol(target: string) {
    setSyncingSymbol(target)
    try {
      const result = await api.sync([target])
      const failed = result.results.find((item) => item.status === 'error')
      if (failed) {
        setBanner(`${target} 行情同步失败：${failed.error.slice(0, 160)}`)
      } else if (result.rows === 0) {
        setBanner(`${target} 上游没有返回数据（可能停牌、退市或代码有误）`)
      } else {
        setBanner(`${target} 已同步 ${result.rows} 根日线`)
      }
    } catch (error) {
      setBanner(`${target} 行情同步失败：${error instanceof Error ? error.message : '未知错误'}`)
    } finally {
      setSyncingSymbol(null)
    }
    await refresh()
  }

  async function handleCreated(_trade: Trade) {
    // 重新拉一次，保证按日期分组、计数和合计都跟库里一致
    setTradeVersion((version) => version + 1)
    try {
      await loadTrades()
    } catch {
      /* 列表刷新失败不影响录入结果 */
    }
  }

  async function handleDelete(id: number) {
    await api.deleteTrade(id)
    setTrades((prev) => prev.filter((trade) => trade.id !== id))
    setTradeVersion((version) => version + 1)
    try {
      await loadTrades()
    } catch {
      /* 同上 */
    }
  }

  async function handleLoadMore() {
    // 原来只改 tradeLimit，列表并不会真的变长（loadTrades 只在刷新时调用）
    const next = tradeLimit + 50
    setTradeLimit(next)
    try {
      const list = await api.trades(undefined, undefined, next)
      setTrades(list.items)
      setTradeTotal(list.total)
    } catch {
      /* 加载更多失败就保持现状，顶部的刷新还能救 */
    }
  }

  /** 点 K 线的 B/S 标记：把右侧「交易记录」滚到那一笔并高亮 */
  function handleSelectTrade(id: number | undefined) {
    if (id == null) return
    setFocusTrade({ id, at: Date.now() })
  }

  return (
    <div className="min-h-full bg-bg">
      <Header
        status={status}
        lastDate={lastDate || null}
        refreshing={refreshing}
        onRefresh={() => void refresh()}
        overview={stats?.overview ?? null}
        todayCount={todayTradeCount}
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
              trades={symbolTrades}
              pairs={pairs}
              pairSummary={pairSummary}
              onSelectTrade={handleSelectTrade}
              focusTradeId={focusTrade?.id ?? null}
              signals={signals}
              signalStats={signalStats}
              loading={chartLoading}
              error={chartError}
              onDiagnose={setDiagnoseSymbol}
              onSync={handleSyncSymbol}
              syncing={syncingSymbol === selected}
              range={range}
              onRange={(value) => {
                localStorage.setItem('my-stock:range', String(value))
                setRange(value)
              }}
            />
            <TradePlanPanel plan={plan} loading={planLoading} error={planError} />
            {/* 归因占整行宽度，逻辑/情绪才并得下双列 */}
            <AttributionPanel data={attribution} loading={refreshing} />
            {/* 「近 30 日表现」和「战法胜率」并排；窄屏自动摞起来 */}
            <div className="grid grid-cols-1 items-start gap-4 min-[1380px]:grid-cols-[minmax(300px,340px)_minmax(0,1fr)]">
              <StatsPanel stats={stats} />
              <TagStatsPanel stats={tagStats} loading={refreshing} />
            </div>
          </section>

          {/* 右：交易复盘记录 */}
          <aside className="flex min-w-0 flex-col gap-4">
            <TradeForm
              watchlist={watchlist}
              selected={selected}
              rows={rows}
              positions={stats?.positions ?? []}
              trades={trades}
              onCreated={handleCreated}
              onImported={handleImported}
            />
            <TradeLog
              trades={trades}
              total={tradeTotal}
              loading={refreshing}
              hasMore={trades.length < tradeTotal}
              onDelete={handleDelete}
              onLoadMore={() => void handleLoadMore()}
              focus={focusTrade}
            />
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
