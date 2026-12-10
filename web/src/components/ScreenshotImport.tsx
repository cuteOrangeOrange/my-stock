import { useCallback, useEffect, useRef, useState } from 'react'
import type { ScreenshotImportResult, ScreenshotParseResponse, ScreenshotTrade } from '../types'
import { api } from '../api'
import { fmtSigned, signedAmount } from '../lib/format'

interface Props {
  onImported: (result: ScreenshotImportResult) => void
  /** 作为主路径嵌在表单里时直接展开；单独用时仍然默认收起 */
  defaultOpen?: boolean
}

/** 一行成交在列表里的唯一键（同一天可能同价同量多笔，用序号兜底） */
function rowKey(trade: ScreenshotTrade, index: number): string {
  return `${index}-${trade.side}-${trade.trade_date}-${trade.trade_time ?? ''}-${trade.price}-${trade.quantity}`
}

/** files / items 里同步就能拿到的图片：绝大多数「截图→复制」都走这里 */
function syncImageFile(data: DataTransfer | null): File | null {
  if (!data) return null
  for (const file of Array.from(data.files ?? [])) {
    if (file.type.startsWith('image/')) return file
  }
  // Safari 和部分输入法只填 items，files 是空的
  for (const item of Array.from(data.items ?? [])) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const blob = item.getAsFile()
      if (blob) return new File([blob], 'clipboard.png', { type: blob.type || 'image/png' })
    }
  }
  return null
}

async function urlAsFile(url: string): Promise<File | null> {
  try {
    const response = await fetch(url)
    if (!response.ok) return null
    const blob = await response.blob()
    if (!blob.type.startsWith('image/')) return null
    return new File([blob], 'clipboard.png', { type: blob.type })
  } catch {
    return null
  }
}

/**
 * 兜底通道：从微信、飞书、网页里复制图片时，剪贴板里常常没有 file，
 * 只有一段带 <img src> 的 HTML，或者干脆只有一个图片地址。
 */
async function fallbackImageFile(data: DataTransfer | null): Promise<File | null> {
  if (!data) return null
  const html = data.getData('text/html')
  if (html) {
    const match = html.match(/<img[^>]+src=["']([^"']+)["']/i)
    if (match) {
      const file = await urlAsFile(match[1])
      if (file) return file
    }
  }
  const text = data.getData('text/plain').trim()
  if (/^(https?:\/\/|data:image\/)/i.test(text)) return urlAsFile(text)
  return null
}

export function ScreenshotImport({ onImported, defaultOpen = false }: Props) {
  const [parsing, setParsing] = useState(false)
  const [importing, setImporting] = useState(false)
  const [parsed, setParsed] = useState<ScreenshotParseResponse | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [ok, setOk] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  // 默认收起：手动录单才是主路径，截图只是「有就顺手用」的旁路。
  // 收起时粘贴监听与隐藏的 file input 仍然挂着，⌘V / 拖拽随时可用，一识别就自动展开。
  const [open, setOpen] = useState(defaultOpen)
  const fileRef = useRef<HTMLInputElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)

  const parse = useCallback(async (file: File) => {
    setError(null)
    setOk(null)
    if (!file.type.startsWith('image/')) {
      setError('请选择图片文件（PNG / JPEG / WebP）')
      return
    }
    if (file.size > 8 * 1024 * 1024) {
      setError(`图片 ${(file.size / 1024 / 1024).toFixed(1)}MB，超过 8MB 上限`)
      return
    }
    setOpen(true)
    setParsing(true)
    setParsed(null)
    try {
      const result = await api.parseScreenshot(file)
      setParsed(result)
      // 已在库里的默认不勾，避免重复写入
      const initial = new Set<string>()
      result.trades.forEach((trade, index) => {
        if (!trade.duplicate_of) initial.add(rowKey(trade, index))
      })
      setPicked(initial)
      boxRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    } catch (err) {
      setError(err instanceof Error ? err.message : '识别失败')
    } finally {
      setParsing(false)
    }
  }, [])

  // 页面任意位置（包括输入框里）按 ⌘/Ctrl+V：只要剪贴板里有图片就当成交割单，
  // 没有图片就完全不动，普通文本粘贴照旧。
  useEffect(() => {
    function onPaste(event: ClipboardEvent) {
      const data = event.clipboardData
      // files/items 能同步拿到，先 preventDefault，避免图片被粘进输入框
      const direct = syncImageFile(data)
      if (direct) {
        event.preventDefault()
        event.stopPropagation()
        void parse(direct)
        return
      }
      // HTML / 图片链接只能异步取回，这类内容粘进输入框也无害
      void fallbackImageFile(data).then((file) => {
        if (file) void parse(file)
      })
    }
    document.addEventListener('paste', onPaste, true)
    return () => document.removeEventListener('paste', onPaste, true)
  }, [parse])

  /** 有些环境（如只读剪贴板、拖拽被拦）用按钮显式读一次剪贴板 */
  async function pasteFromClipboard() {
    setOpen(true)
    setError(null)
    setOk(null)
    const board = navigator.clipboard as
      | (Clipboard & { read?: () => Promise<ClipboardItem[]> })
      | undefined
    if (!board?.read) {
      setError('这个浏览器不支持按钮读剪贴板，直接在页面按 ⌘/Ctrl+V 就行')
      return
    }
    try {
      const items = await board.read()
      for (const item of items) {
        const type = item.types.find((value) => value.startsWith('image/'))
        if (type) {
          const blob = await item.getType(type)
          await parse(new File([blob], 'clipboard.png', { type }))
          return
        }
      }
      setError('剪贴板里没有图片，复制截图后再点一次')
    } catch {
      setError('浏览器没给剪贴板权限，请直接在页面按 ⌘/Ctrl+V 粘贴')
    }
  }

  async function handleImport() {
    if (!parsed) return
    const trades = parsed.trades.filter((trade, index) => picked.has(rowKey(trade, index)))
    if (!trades.length) {
      setError('至少勾选一笔再导入')
      return
    }
    setImporting(true)
    setError(null)
    try {
      const result = await api.importTrades({
        symbol: parsed.symbol || null,
        name: parsed.name,
        trades,
        add_to_watchlist: true,
      })
      const skippedNote = result.skipped_count
        ? `，跳过 ${result.skipped_count} 笔已在库中的重复成交`
        : ''
      const symbolCount = result.symbols?.length ?? (result.symbol ? 1 : 0)
      const symbolNote = symbolCount > 1 ? `（${symbolCount} 只标的）` : ''
      const added = result.watchlist_added_symbols ?? []
      const addedNote = added.length
        ? `，${added.length > 1 ? `${added.length} 只标的` : (result.name ?? added[0])} 已加入自选池`
        : result.watchlist_added
          ? `，${result.name ?? result.symbol} 已加入自选池`
          : ''
      setOk(
        `${result.created ? `已记录 ${result.created} 笔${symbolNote}` : '没有新增成交'}${skippedNote}${addedNote}`,
      )
      setParsed(null)
      setPicked(new Set())
      onImported(result)
    } catch (err) {
      setError(err instanceof Error ? err.message : '导入失败')
    } finally {
      setImporting(false)
    }
  }

  const pickedCount = parsed
    ? parsed.trades.filter((trade, index) => picked.has(rowKey(trade, index))).length
    : 0

  return (
    <div
      ref={boxRef}
      className={`rounded-xl border border-dashed border-line-2 bg-input/40 ${
        open ? 'p-3' : 'px-2.5 py-1.5'
      }`}
    >
      <div className="flex items-center gap-2">
        <span className={`text-[11px] ${open ? 'font-medium text-ink-2' : 'text-subtle'}`}>
          交割单截图
        </span>
        {open ? (
          <span className="text-[10px] text-faint">页面任意位置按 ⌘/Ctrl+V 粘贴 · 已入库的默认跳过</span>
        ) : (
          <span className="text-[10px] text-faint">粘贴即识别（旁路，不影响下面手填）</span>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          {open ? (
            <button
              type="button"
              onClick={() => void pasteFromClipboard()}
              disabled={parsing}
              className="rounded-md border border-rose-500/40 bg-up-soft px-2 py-1 text-[11px] text-up transition hover:border-rose-500/70 disabled:opacity-50"
            >
              粘贴
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className={`rounded-md border border-line-2 bg-panel text-[11px] text-ink-2 transition hover:border-rose-500/40 hover:text-ink ${
              open ? 'px-2 py-1' : 'px-1.5 py-0.5'
            }`}
          >
            {parsing ? '识别中…' : '选择图片'}
          </button>
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
            className={`rounded-md border border-line-2 text-[10.5px] text-subtle transition hover:border-line-3 hover:text-ink ${
              open ? 'px-2 py-1' : 'px-1.5 py-0.5'
            }`}
          >
            {open ? '收起' : '展开'}
          </button>
        </div>
      </div>

      <input
        ref={fileRef}
        type="file"
        accept="image/png,image/jpeg,image/webp"
        className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0]
          if (file) void parse(file)
          event.target.value = ''
        }}
      />

      {open && !parsed ? (
        <div
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            const file = Array.from(event.dataTransfer.files).find((item) =>
              item.type.startsWith('image/'),
            )
            if (file) void parse(file)
          }}
          onClick={() => fileRef.current?.click()}
          className={`mt-2 cursor-pointer rounded-lg border px-3 py-2.5 text-center text-[11px] transition ${
            dragging
              ? 'border-rose-500/60 bg-up-soft text-up'
              : 'border-line-2 text-faint hover:border-rose-500/30'
          }`}
        >
          {parsing
          ? '正在让模型读图，通常 3–8 秒…'
          : '按 ⌘/Ctrl+V 粘贴截图（手机复制也行）· 拖入 · 或点这里选文件'}
        </div>
      ) : null}

      {error ? <div className="mt-2 rounded-md bg-down-soft px-2 py-1.5 text-[11px] text-down">{error}</div> : null}
      {ok ? <div className="mt-2 rounded-md bg-up-soft px-2 py-1.5 text-[11px] text-up">{ok}</div> : null}

      {open && parsed ? (
        <div className="mt-2.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px]">
            {parsed.symbol ? (
              <span className="font-medium text-ink">
                {parsed.symbol} {parsed.name ?? ''}
              </span>
            ) : (
              <span className="font-medium text-ink">
                识别到 {parsed.symbols?.length ?? 0} 只标的
              </span>
            )}
            <span className="text-faint">· {parsed.trades.length} 笔成交</span>
            {parsed.duplicates > 0 ? (
              <span className="rounded bg-soft-2 px-1.5 py-0.5 text-[10.5px] text-warn">
                {parsed.duplicates} 笔已在库中，默认跳过
              </span>
            ) : null}
            {!parsed.symbol && (parsed.symbols?.length ?? 0) > 1 ? (
              <span className="rounded bg-up-soft px-1.5 py-0.5 text-[10.5px] text-up">
                不在自选池的标的导入时自动加入
              </span>
            ) : !parsed.in_watchlist ? (
              <span className="rounded bg-up-soft px-1.5 py-0.5 text-[10.5px] text-up">
                不在自选池，导入时自动加入
              </span>
            ) : null}
            <span className="ml-auto text-[10px] text-faint">{parsed.engine}</span>
          </div>

          <div className="mt-1.5 max-h-[190px] space-y-1 overflow-y-auto pr-0.5">
            {parsed.trades.map((trade, index) => {
              const key = rowKey(trade, index)
              const duplicate = Boolean(trade.duplicate_of)
              const checked = picked.has(key) && !duplicate
              return (
                <label
                  key={key}
                  title={
                    duplicate
                      ? trade.duplicate_match === 'split'
                        ? `券商把这一笔拆成了几笔下单，交易记录 #${trade.duplicate_of} 已按合计录过，导入会跳过`
                        : `这笔已在交易记录 #${trade.duplicate_of} 里，重复导入会被跳过`
                      : undefined
                  }
                  className={`flex items-center gap-2 rounded-md border px-2 py-1.5 text-[11.5px] transition ${
                    duplicate
                      ? 'cursor-default border-transparent bg-panel/30 opacity-55'
                      : checked
                        ? 'cursor-pointer border-line-2 bg-panel'
                        : 'cursor-pointer border-transparent bg-panel/40 opacity-55'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={duplicate}
                    onChange={() => {
                      if (duplicate) return
                      setPicked((prev) => {
                        const next = new Set(prev)
                        if (next.has(key)) next.delete(key)
                        else next.add(key)
                        return next
                      })
                    }}
                    className="size-3.5 accent-rose-500"
                  />
                  <span className="tnum w-[52px] shrink-0 text-ink-2">{trade.symbol}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10.5px] ${
                      trade.side === 'buy' ? 'bg-up-soft text-up' : 'bg-down-soft text-down'
                    }`}
                  >
                    {trade.side === 'buy' ? '买入' : '卖出'}
                  </span>
                  <span className="tnum text-ink-2">
                    {trade.trade_date} {trade.trade_time?.slice(0, 5) ?? '—'}
                  </span>
                  <span className="tnum ml-auto text-ink">{trade.price.toFixed(3)}</span>
                  <span className="tnum w-16 text-right text-subtle">{trade.quantity} 股</span>
                  {/* 与交易记录同一口径：买入 +（钱花出去）、卖出 −（钱收回来） */}
                  <span className="tnum w-20 text-right text-ink-2">
                    {fmtSigned(signedAmount(trade.price * trade.quantity, trade.side))}
                  </span>
                  {duplicate ? (
                    <span className="shrink-0 rounded bg-soft-2 px-1 py-0.5 text-[10px] text-warn">
                      {trade.duplicate_match === 'split' ? '拆单已记' : '已存在'}
                    </span>
                  ) : null}
                </label>
              )
            })}
          </div>

          {parsed.warnings.length ? (
            <ul className="mt-1.5 space-y-0.5 text-[10.5px] text-subtle">
              {parsed.warnings.map((item) => (
                <li key={item}>· {item}</li>
              ))}
            </ul>
          ) : null}

          <div className="mt-2 flex gap-2">
            <button
              type="button"
              onClick={() => void handleImport()}
              disabled={importing || pickedCount === 0}
              className="flex-1 rounded-lg bg-rose-500 px-3 py-1.5 text-[11.5px] font-medium text-white transition hover:bg-rose-600 disabled:opacity-50"
            >
              {importing
                ? '导入中…'
                : pickedCount > 0
                  ? `导入 ${pickedCount} 笔`
                  : parsed.duplicates > 0
                    ? '这 ' + parsed.duplicates + ' 笔都已在库中'
                    : '导入 0 笔'}
            </button>
            <button
              type="button"
              onClick={() => {
                setParsed(null)
                setPicked(new Set())
              }}
              className="rounded-lg border border-line-2 px-3 py-1.5 text-[11.5px] text-subtle transition hover:text-ink"
            >
              取消
            </button>
          </div>
        </div>
      ) : null}
    </div>
  )
}
