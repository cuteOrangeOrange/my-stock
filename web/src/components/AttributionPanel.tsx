import type { ActionItem, Attribution, AttributionRow } from '../types'
import { trendColor } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  data: Attribution | null
  loading?: boolean
}

/** 没打标签的买入后端统一归到「投机」；情绪没记仍单独成组，样式上弱化 */
const DEFAULT_TAG = '投机'
const NO_EMOTION = '未记情绪'

function money(value: number): string {
  if (value === 0) return '0'
  const sign = value > 0 ? '+' : '−'
  return `${sign}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}

/**
 * 一行 = 一个分组（一个买入逻辑标签 / 一种当时情绪）。
 *
 * 视觉上只回答两件事：这条「笔数多少、赢面多大、一共赚还是亏」。
 * 挣钱的组条形朝右（红），亏钱的朝左（绿），互相之间的长度以本维度最大绝对值归一，
 * 所以「哪类在贡献利润、哪类在制造亏损」不用读数字也能看出来。
 */
function Row({ item, maxAbs }: { item: AttributionRow; maxAbs: number }) {
  // 「投机」是默认分组，不是没归因：正常显示，只在名字后挂个「默认」小标
  const isDefaultTag = item.label === DEFAULT_TAG
  const fallback = item.label === NO_EMOTION
  const pending = item.closed_count === 0
  const width = maxAbs > 0 ? Math.min(100, (Math.abs(item.realized_pnl) / maxAbs) * 100) : 0
  const positive = item.realized_pnl >= 0
  return (
    <div
      className={`grid grid-cols-[minmax(0,1fr)_34px_40px_70px] items-center gap-1.5 px-3 py-[6px] ${
        item.small_sample ? 'opacity-65' : ''
      }`}
      title={[
        `${item.label}：已平仓 ${item.closed_count} 笔（${item.wins} 胜 / ${item.losses} 负${
          item.flat ? ` / ${item.flat} 平` : ''
        }）`,
        item.avg_pnl != null ? `平均每笔 ${money(item.avg_pnl)}` : null,
        item.avg_win != null ? `平均赚 ${money(item.avg_win)}` : null,
        item.avg_loss != null ? `平均亏 ${money(item.avg_loss)}` : null,
        item.open_count ? `持仓中 ${item.open_count} 笔（还没平仓，不进胜率）` : null,
        item.last_sell_date ? `最近平仓 ${item.last_sell_date}` : null,
        item.small_sample ? `样本不足 ${item.closed_count} 笔，胜率仅供参考` : null,
      ]
        .filter(Boolean)
        .join('\n')}
    >
      <div className="min-w-0">
        <div className="flex items-baseline gap-1.5">
          <span className={`truncate text-[12px] ${fallback ? 'text-subtle' : 'text-ink-2'}`}>
            {item.label}
          </span>
          {isDefaultTag ? (
            <span className="shrink-0 text-[9.5px] text-faint">默认</span>
          ) : null}
          {pending && item.open_count > 0 ? (
            <span className="shrink-0 text-[9.5px] text-faint">持仓 {item.open_count}</span>
          ) : null}
        </div>
        {/* 中轴对称的发散条：向右红＝贡献利润，向左绿＝制造亏损，长度按本维度最大绝对值归一 */}
        <div className="relative mt-1 h-1 w-full rounded-full bg-soft">
          {pending ? null : (
            <>
              <span className="absolute left-1/2 top-[-1px] h-[6px] w-px -translate-x-1/2 bg-line-2" />
              <div
                className={`absolute top-0 h-full rounded-full ${positive ? 'bg-up' : 'bg-down'}`}
                style={{
                  opacity: 0.85,
                  width: `${Math.max(width / 2, 1)}%`,
                  ...(positive ? { left: '50%' } : { right: '50%' }),
                }}
              />
            </>
          )}
        </div>
      </div>
      <div className="tnum text-right text-[11.5px] text-muted">
        {pending ? '—' : item.closed_count}
      </div>
      <div
        className={`tnum text-right text-[11.5px] ${
          pending || item.win_rate == null
            ? 'text-faint'
            : item.win_rate >= 0.5
              ? 'text-up'
              : 'text-down'
        }`}
      >
        {pending || item.win_rate == null ? '—' : `${Math.round(item.win_rate * 100)}%`}
      </div>
      <div
        className={`tnum text-right text-[12px] ${
          pending ? 'text-faint' : trendColor(item.realized_pnl)
        }`}
      >
        {pending ? '—' : money(item.realized_pnl)}
      </div>
    </div>
  )
}

function Section({
  title,
  hint,
  rows,
  maxAbs,
}: {
  title: string
  hint: string
  rows: AttributionRow[]
  /** 两个分组维度共用一个刻度，跨维度比长度才有意义 */
  maxAbs: number
}) {
  const closed = rows.filter((item) => item.closed_count > 0)
  const openOnly = rows.filter((item) => item.closed_count === 0)
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-2 px-3 pb-1">
        <span className="text-[11px] font-medium text-ink-2">{title}</span>
        <span className="shrink-0 text-[9.5px] text-faint">{hint}</span>
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)_34px_40px_70px] items-baseline gap-1.5 border-b border-line px-3 pb-1 text-[9.5px] text-faint">
        <span>分组</span>
        <span className="text-right">笔数</span>
        <span className="text-right">胜率</span>
        <span className="text-right">已实现盈亏</span>
      </div>
      {rows.length === 0 ? (
        <p className="px-3 py-3 text-[11px] text-faint">还没有可归因的平仓记录</p>
      ) : (
        <>
          {closed.map((item) => (
            <Row key={item.label} item={item} maxAbs={maxAbs} />
          ))}
          {/* 只持仓没平仓的组单独沉底，免得和「亏了钱」混在一起看 */}
          {openOnly.length > 0 ? (
            <div className="border-t border-line/60">
              {openOnly.map((item) => (
                <Row key={item.label} item={item} maxAbs={maxAbs} />
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  )
}

function pct(value: number | null): string {
  return value == null ? '—' : `${Math.round(value * 100)}%`
}

/** 建议语气：warn=纪律/覆盖率，up=可沿用（红），down=该停（绿），info=中性 */
const ACTION_TONE: Record<ActionItem['tone'], { dot: string; title: string; border: string }> = {
  warn: { dot: 'bg-warn', title: 'text-warn', border: 'border-warn/30' },
  up: { dot: 'bg-up', title: 'text-up', border: 'border-up/25' },
  down: { dot: 'bg-down', title: 'text-down', border: 'border-down/25' },
  info: { dot: 'bg-subtle', title: 'text-ink-2', border: 'border-line' },
}

/** 归因面板顶部：把数字翻成 2~3 条能照做的动作，排在最前面，不用先读表 */
function ActionBanner({ actions }: { actions: ActionItem[] }) {
  if (!actions.length) return null
  return (
    <div className="border-b border-line bg-soft/50 px-3 py-2.5">
      <div className="mb-2 flex items-baseline justify-between">
        <span className="text-[11px] font-medium text-ink-2">行动建议摘要</span>
        <span className="text-[9.5px] text-faint">按紧迫度排序 · 规则生成，可逐条核对</span>
      </div>
      <ul className="space-y-1">
        {actions.map((action) => {
          const tone = ACTION_TONE[action.tone] ?? ACTION_TONE.info
          return (
            <li
              key={action.title}
              className={`flex items-start gap-2 rounded-lg border bg-panel px-2.5 py-1.5 ${tone.border}`}
            >
              <span className={`mt-[6px] h-1.5 w-1.5 shrink-0 rounded-full ${tone.dot}`} />
              <div className="min-w-0">
                <div className="flex items-baseline gap-2">
                  <span className={`text-[11.5px] font-medium ${tone.title}`}>{action.title}</span>
                  {action.metric ? (
                    <span className="tnum shrink-0 text-[10px] text-faint">{action.metric}</span>
                  ) : null}
                </div>
                <p className="mt-0.5 text-[10.5px] leading-relaxed text-muted">{action.text}</p>
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function AttributionPanel({ data, loading = false }: Props) {
  const summary = data?.summary
  // 逻辑和情绪两块共用一个刻度：否则「标签 +4200」和「情绪 −4000」的条形看着一样长
  const maxAbs = [...(data?.tags ?? []), ...(data?.emotions ?? [])].reduce(
    (max, item) => Math.max(max, Math.abs(item.realized_pnl)),
    0,
  )
  const lowCoverage =
    summary?.tag_coverage != null && summary.tag_coverage < 0.5 && summary.buy_count > 0

  return (
    <Card>
      <CardHeader
        title="买卖点归因分析"
        subtitle="FIFO 已实现口径 · 按买入侧属性归因"
        right={
          <span className="text-[10px] text-faint">
            {summary ? `平仓 ${summary.closed_count} 笔 · ${money(summary.realized_pnl)}` : '—'}
          </span>
        }
      />

      {loading && !data ? (
        <p className="px-4 py-6 text-[11px] text-faint">加载中…</p>
      ) : (
        <>
          <ActionBanner actions={data?.actions ?? []} />

          {/* 两个归因维度并排：共用一套列宽和刻度，扫一眼就能横向对比 */}
          <div className="grid grid-cols-1 gap-x-4 gap-y-2 px-0 pt-2 sm:grid-cols-2 sm:divide-x sm:divide-line">
            <Section
              title="按买入逻辑归因"
              hint={`标签覆盖 ${pct(summary?.tag_coverage ?? null)}`}
              rows={data?.tags ?? []}
              maxAbs={maxAbs}
            />
            <Section
              title="按当时情绪"
              hint={`情绪覆盖 ${pct(summary?.emotion_coverage ?? null)}`}
              rows={data?.emotions ?? []}
              maxAbs={maxAbs}
            />
          </div>

          <p className="border-t border-line px-3 py-1.5 text-[9.5px] leading-relaxed text-faint">
            {lowCoverage
              ? `只有 ${pct(summary?.tag_coverage ?? null)} 的买入打了标签，其余按「投机」默认归组；补完标签再看结论更准。`
              : '一笔买入带多个标签时会在每个标签下各算一次，因此各组盈亏相加不等于账户总盈亏；未平仓只计笔数，不进胜率。'}
          </p>
        </>
      )}
    </Card>
  )
}