import type { ReactNode } from 'react'

export function Card({
  children,
  className = '',
}: {
  children: ReactNode
  className?: string
}) {
  return (
    <div
      className={`rounded-2xl border border-white/[0.06] bg-[#0e1014] shadow-[0_1px_0_0_rgba(255,255,255,0.04)_inset] ${className}`}
    >
      {children}
    </div>
  )
}

export function CardHeader({
  title,
  subtitle,
  right,
}: {
  title: string
  subtitle?: ReactNode
  right?: ReactNode
}) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-white/[0.06] px-5 py-3.5">
      <div className="min-w-0">
        <h2 className="text-[13px] font-semibold tracking-wide text-neutral-200">{title}</h2>
        {subtitle ? <div className="mt-0.5 text-[11px] text-neutral-500">{subtitle}</div> : null}
      </div>
      {right}
    </div>
  )
}

export function Dot({ status }: { status: 'online' | 'offline' | 'loading' }) {
  const color =
    status === 'online' ? 'bg-emerald-400' : status === 'offline' ? 'bg-rose-500' : 'bg-amber-400'
  return (
    <span className="relative flex h-1.5 w-1.5">
      <span className={`absolute inline-flex h-full w-full rounded-full ${color} opacity-75`} />
      <span className={`relative inline-flex h-1.5 w-1.5 rounded-full ${color}`} />
    </span>
  )
}
