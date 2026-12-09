import { useEffect, useState } from 'react'
import type { PlanBlock, PlanItem, TradePlan } from '../types'
import { Card, CardHeader } from './ui'

interface Props {
  plan: TradePlan | null
  loading?: boolean
  error?: string | null
}

/** 折叠态每块只留最核心的几条；剩下的（含每块的 note）进「展开详情」 */
const CORE_ITEMS = 2

function price(value: number | null): string {
  return value == null ? '—' : value.toFixed(2)
}

/** 每条建议前面的类型标：条件 / 区间 / 止损 / 止盈 / 保护 / 纪律 / 说明 */
const KIND_LABEL: Record<PlanItem['kind'], string> = {
  trigger: '触发',
  zone: '区间',
  stop: '止损',
  target: '止盈',
  protect: '保护',
  risk: '风险',
  rule: '红线',
  note: '结构',
}

const KIND_TONE: Record<PlanItem['kind'], string> = {
  trigger: 'text-up border-up/30',
  zone: 'text-ink-2 border-line-2',
  stop: 'text-warn border-warn/35',
  target: 'text-up border-up/30',
  protect: 'text-warn border-warn/35',
  risk: 'text-warn border-warn/35',
  rule: 'text-down border-down/35',
  note: 'text-subtle border-line-2',
}

function Item({ item }: { item: PlanItem }) {
  return (
    <li className="flex items-start gap-1.5">
      <span
        className={`mt-[1px] shrink-0 rounded border px-1 py-[1px] text-[9px] leading-none ${KIND_TONE[item.kind]}`}
      >
        {KIND_LABEL[item.kind]}
      </span>
      <span className="min-w-0 text-[11.5px] leading-relaxed text-muted">{item.text}</span>
    </li>
  )
}

function Block({
  block,
  accent,
  expanded,
}: {
  block: PlanBlock
  accent: string
  expanded: boolean
}) {
  const items = expanded ? block.items : block.items.slice(0, CORE_ITEMS)
  const hidden = block.items.length - items.length
  return (
    <div className="min-w-0 rounded-lg border border-line bg-soft/40 px-2.5 py-2">
      <div className="mb-1.5 flex items-center gap-1.5">
        <span className={`h-1.5 w-1.5 rounded-full ${accent}`} />
        <h3 className="text-[11.5px] font-medium text-ink">{block.title}</h3>
        {hidden > 0 ? <span className="text-[9.5px] text-faint">+{hidden}</span> : null}
      </div>
      <ul className="space-y-1">
        {items.map((item, index) => (
          <Item key={`${item.kind}-${index}`} item={item} />
        ))}
      </ul>
      {/* 规则解释 / 补充说明只在展开时出现，折叠态保持三块齐平 */}
      {expanded ? (
        <p className="mt-1.5 border-t border-line/60 pt-1.5 text-[9.5px] leading-relaxed text-faint">
          {block.note}
        </p>
      ) : null}
    </div>
  )
}

/**
 * 买卖点建议：把「统计结论」落成今天要盯的价格。
 *
 * 三块固定顺序 —— 买点条件 → 卖点/止损 → 纪律红线。
 * 默认是精简摘要（每块 2 条、不带 note），点「展开详情」才铺开全部条目与规则解释。
 */
export function TradePlanPanel({ plan, loading = false, error = null }: Props) {
  const [expanded, setExpanded] = useState(false)

  // 换标的就回到摘要态：上一只票的展开状态没有意义
  useEffect(() => {
    setExpanded(false)
  }, [plan?.symbol])

  const position = plan?.position
  const chip = position?.has_position
    ? `${position.quantity} 股 · 成本 ${position.avg_cost?.toFixed(2) ?? '—'}${
        position.unrealized_pct == null
          ? ''
          : ` · 浮盈 ${position.unrealized_pct > 0 ? '+' : ''}${position.unrealized_pct.toFixed(2)}%`
      }`
    : '当前无持仓'

  const blocks = plan ? [plan.entry, plan.exit, plan.discipline] : []
  const hiddenCount = blocks.reduce(
    (sum, block) => sum + Math.max(0, block.items.length - CORE_ITEMS),
    0,
  )

  return (
    <Card>
      <CardHeader
        title={`买卖点建议${plan ? ` · ${plan.symbol} ${plan.name ?? ''}` : ''}`}
        subtitle={
          loading && !plan
            ? '计算中…'
            : plan
              ? `结合持仓与 K 线指标 · 收盘 ${price(plan.close)}${
                  plan.pct_change == null
                    ? ''
                    : `（${plan.pct_change > 0 ? '+' : ''}${plan.pct_change.toFixed(2)}%）`
                } · ${plan.meta.bars} 根日线`
              : '选一只标的看建议'
        }
        right={
          <span
            className={`shrink-0 rounded-md border px-2 py-0.5 text-[10px] ${
              position?.has_position ? 'border-line-2 text-ink-2' : 'border-line text-faint'
            }`}
          >
            {chip}
          </span>
        }
      />

      {error ? (
        <p className="px-4 py-3 text-[11px] text-warn">{error}</p>
      ) : !plan ? (
        <p className="px-4 py-3 text-[11px] text-faint">
          {loading ? '计算中…' : '选中自选股后自动生成'}
        </p>
      ) : (
        <>
          <div className="grid grid-cols-1 items-start gap-2 p-2.5 min-[1100px]:grid-cols-3">
            <Block block={plan.entry} accent="bg-up" expanded={expanded} />
            <Block block={plan.exit} accent="bg-warn" expanded={expanded} />
            <Block block={plan.discipline} accent="bg-down" expanded={expanded} />
          </div>

          {expanded ? (
            <p className="border-t border-line px-3 py-1.5 text-[9.5px] leading-relaxed text-faint">
              {plan.meta.note} 止损只认你自己填的价格；系统参考位只是结构参照。
            </p>
          ) : null}

          <div className="flex items-center justify-between gap-3 border-t border-line px-3 py-1.5">
            <button
              type="button"
              aria-expanded={expanded}
              onClick={() => setExpanded((value) => !value)}
              className="rounded border border-line-2 px-2 py-[2px] text-[10px] text-subtle transition hover:border-line-3 hover:text-ink"
            >
              {expanded ? '收起详情' : `展开详情${hiddenCount > 0 ? ` · 还有 ${hiddenCount} 条` : ''}`}
            </button>
            <span className="truncate text-[9.5px] text-faint">
              {expanded ? '点「收起详情」回到三块摘要' : '摘要：每块核心 2 条，价格可直接对照盘面'}
            </span>
          </div>
        </>
      )}
    </Card>
  )
}