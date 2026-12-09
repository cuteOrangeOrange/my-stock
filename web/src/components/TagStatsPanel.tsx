import type { TagAdvice, TagScore, TagStats } from '../types'
import { trendColor } from '../lib/format'
import { Card, CardHeader } from './ui'

interface Props {
  stats: TagStats | null
  loading?: boolean
}

function pct(value: number | null): string {
  return value == null ? '—' : `${(value * 100).toFixed(0)}%`
}

function ratio(value: number | null): string {
  return value == null ? '—' : value.toFixed(2)
}

function money(value: number | null): string {
  if (value == null) return '—'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`
}

/** 结论词 → 徽章配色。「低效慎用」最抢眼，样本不足刻意弱化。 */
const ADVICE_TONE: Record<TagAdvice['level'], string> = {
  track: 'text-up border-up/40 bg-up-soft',
  hold: 'text-ink-2 border-line-2 bg-soft-2',
  watch: 'text-warn border-warn/35 bg-soft-2',
  avoid: 'text-warn border-warn/55 bg-soft-2',
  sample: 'text-faint border-line bg-transparent',
  pending: 'text-faint border-line bg-transparent',
}

const COLS = 'grid-cols-[minmax(0,1fr)_44px_40px_60px_54px_96px]'

/** 一条战法：标签 + 胜率条 + 关键数字 + 结论词。样本不足的整行压暗。 */
function Row({ item }: { item: TagScore }) {
  const winRate = item.win_rate
  const pending = item.closed_count === 0
  return (
    <div
      className={`grid ${COLS} items-center gap-1.5 px-3 py-1.5 ${
        item.small_sample ? 'opacity-70' : ''
      }`}
      title={[
        `${item.tag}：买入 ${item.buy_count} 笔，已平仓 ${item.closed_count} 笔`,
        `胜 ${item.wins} / 负 ${item.losses}`,
        item.avg_win != null ? `平均赚 ${money(item.avg_win)}` : null,
        item.avg_loss != null ? `平均亏 ${money(item.avg_loss)}` : null,
        item.avg_hold_days != null ? `平均持仓 ${item.avg_hold_days} 天` : null,
        item.best != null ? `最好 ${money(item.best)} / 最差 ${money(item.worst)}` : null,
        item.open_count ? `持仓中 ${item.open_count} 笔（成本 ${money(item.open_cost)}）` : null,
        item.small_sample ? `样本不足 ${item.closed_count} 笔，胜率仅供参考` : null,
      ]
        .filter(Boolean)
        .join('\n')}
    >
      <div className="min-w-0">
        <div className="truncate text-[12px] text-ink-2">{item.tag}</div>
        <div className="mt-0.5 flex items-center gap-1.5">
          <div className="h-1 w-full max-w-[92px] overflow-hidden rounded-full bg-soft">
            <div
              className={winRate != null && winRate >= 0.5 ? 'h-full bg-up' : 'h-full bg-down'}
              style={{ width: `${Math.round((winRate ?? 0) * 100)}%` }}
            />
          </div>
          <span className="shrink-0 text-[9.5px] text-faint">
            {pending
              ? item.open_count
                ? `持仓中 ${item.open_count} 笔`
                : '待平仓'
              : `${item.wins}胜${item.losses}负`}
          </span>
        </div>
      </div>
      <div className="tnum text-right text-[12px] text-ink">{pct(winRate)}</div>
      <div className="tnum text-right text-[12px] text-ink-2">{ratio(item.payoff_ratio)}</div>
      <div className={`tnum text-right text-[12px] ${pending ? 'text-faint' : trendColor(item.total_pnl)}`}>
        {/* 全是持仓时 total_pnl 恒为 0，写 0 会被看成「不赚不亏」 */}
        {pending ? '—' : money(item.total_pnl)}
      </div>
      <div className="tnum text-right text-[10.5px] text-faint">
        {pending ? `${item.buy_count} 买` : `${item.buy_count}买/${item.closed_count}平`}
      </div>
      <div className="flex justify-end">
        <span
          className={`cursor-help rounded border px-1.5 py-[1px] text-[9.5px] leading-none ${
            ADVICE_TONE[item.advice?.level ?? 'sample']
          }`}
          title={item.advice?.reason ?? ''}
        >
          {item.advice?.label ?? '—'}
        </span>
      </div>
    </div>
  )
}

export function TagStatsPanel({ stats, loading }: Props) {
  const tags = stats?.tags ?? []
  const overview = stats?.overview
  const coverage = overview?.tag_coverage
  const untagged = stats?.untagged

  return (
    <Card>
      <CardHeader
        title="战法胜率 · 按买入标签"
        subtitle={
          loading
            ? '统计中…'
            : `标签覆盖 ${overview?.tagged_buy_count ?? 0}/${overview?.buy_count ?? 0} 笔买入${
                coverage == null ? '' : `（${(coverage * 100).toFixed(0)}%）`
              } · FIFO 归因 · 含手续费`
        }
        right={
          <span
            className="text-[10px] text-faint"
            title={`账户已平仓 ${
              overview?.closed_count ?? 0
            } 次，其中买入时打了标签、能归因到战法的 ${overview?.tagged_closed_count ?? 0} 次`}
          >
            归因 {overview?.tagged_closed_count ?? 0}/{overview?.closed_count ?? 0} 次平仓
          </span>
        }
      />

      {tags.length === 0 ? (
        <div className="px-5 py-4 text-[11.5px] text-subtle">
          还没有带标签的买入。右侧「交易复盘记录」里勾上『买入逻辑归因』（突破买入 / 回踩支撑…），
          下次平仓后这里就会按战法拆出胜率与盈亏比。
        </div>
      ) : (
        <>
          <div className={`grid ${COLS} gap-1.5 border-b border-line px-3 py-1 text-[9.5px] text-faint`}>
            <span>战法</span>
            <span className="text-right">胜率</span>
            <span className="text-right">盈亏比</span>
            <span className="text-right">累计盈亏</span>
            <span className="text-right">买入/平仓</span>
            <span className="text-right" title="按笔数、胜率、盈亏比与累计盈亏自动判定">
              战法建议
            </span>
          </div>
          <div className="divide-y divide-line/70">
            {tags.map((item) => (
              <Row key={item.tag} item={item} />
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line px-4 py-2 text-[10px] text-faint">
            <span>盈亏比 = 平均赚 ÷ 平均亏</span>
            <span>
              建议：不足 5 笔「样本不足」· 胜率过半且盈亏比 ≥1.5「重点跟踪」· 亏钱且赢面小「低效慎用」（悬停看依据）
            </span>
            {untagged && untagged.closed_count > 0 ? (
              <span>
                {untagged.tag}（默认）{untagged.closed_count} 次平仓 · 胜率 {pct(untagged.win_rate)}
              </span>
            ) : null}
            <span className="ml-auto">
              一笔买入多标签会在多个战法各算一次，各组相加 ≠ 账户总盈亏
            </span>
          </div>
        </>
      )}
    </Card>
  )
}
