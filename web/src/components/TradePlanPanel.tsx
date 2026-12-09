import type { PlanBlock, PlanItem, TradePlan } from '../types'
import { Card, CardHeader } from './ui'

interface Props {
  plan: TradePlan | null
  loading?: boolean
  error?: string | null
}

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
    <li className="flex items-start gap-2">
      <span
        className={`mt-[1px] shrink-0 rounded border px-1 py-[1px] text-[9px] leading-none ${KIND_TONE[item.kind]}`}
      >
        {KIND_LABEL[item.kind]}
      </span>
      <span className="min-w-0 text-[11.5px] leading-relaxed text-muted">
        {item.text}
      </span>
    </li>
  )
}

function Block({ block, accent }: { block: PlanBlock; accent: string }) {
  return (
    <div className="min-w-0 rounded-xl border border-line bg-soft/40 p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className={`h-1.5 w-1.5 rounded-full ${accent}`} />
        <h3 className="text-[11.5px] font-medium text-ink">{block.title}</h3>
      </div>
      <ul className="space-y-1.5">
        {block.items.map((item, index) => (
          <Item key={`${item.kind}-${index}`} item={item} />
        ))}
      </ul>
      <p className="mt-2 border-t border-line/60 pt-1.5 text-[9.5px] leading-relaxed text-faint">
        {block.note}
      </p>
    </div>
  )
}

/**
 * 买卖点建议：把「统计结论」落成今天要盯的价格。
 *
 * 三块固定顺序 —— 买点条件 → 卖点/止损 → 纪律红线，
 * 每一条都带价格，能直接对着盘面核对；没有价格的条目才写纯文字。
 */
export function TradePlanPanel({ plan, loading = false, error = null }: Props) {
  const position = plan?.position
  const chip = position?.has_position
    ? `${position.quantity} 股 · 成本 ${position.avg_cost?.toFixed(2) ?? '—'}${
        position.unrealized_pct == null
          ? ''
          : ` · 浮盈 ${position.unrealized_pct > 0 ? '+' : ''}${position.unrealized_pct.toFixed(2)}%`
      }`
    : '当前无持仓'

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
              position?.has_position
                ? 'border-line-2 text-ink-2'
                : 'border-line text-faint'
            }`}
          >
            {chip}
          </span>
        }
      />

      {error ? (
        <p className="px-5 py-4 text-[11px] text-warn">{error}</p>
      ) : !plan ? (
        <p className="px-5 py-4 text-[11px] text-faint">
          {loading ? '计算中…' : '选中自选股后自动生成'}
        </p>
      ) : (
        <>
          <div className="grid grid-cols-1 items-start gap-2.5 p-3 min-[1100px]:grid-cols-3">
            <Block block={plan.entry} accent="bg-up" />
            <Block block={plan.exit} accent="bg-warn" />
            <Block block={plan.discipline} accent="bg-down" />
          </div>
          <p className="border-t border-line px-4 py-2 text-[9.5px] leading-relaxed text-faint">
            {plan.meta.note} 止损只认你自己填的价格；系统参考位只是结构参照。
          </p>
        </>
      )}
    </Card>
  )
}