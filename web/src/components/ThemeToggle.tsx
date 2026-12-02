import type { Theme } from '../hooks/useTheme'

interface Props {
  theme: Theme
  onToggle: () => void
}

const SunIcon = () => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <circle cx="12" cy="12" r="4.2" stroke="currentColor" strokeWidth="1.7" />
    <path
      d="M12 2.6v2.2M12 19.2v2.2M2.6 12h2.2M19.2 12h2.2M5.4 5.4l1.6 1.6M17 17l1.6 1.6M18.6 5.4 17 7M7 17l-1.6 1.6"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
    />
  </svg>
)

const MoonIcon = () => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <path
      d="M20 14.2A8.2 8.2 0 0 1 9.8 4a8.4 8.4 0 1 0 10.2 10.2Z"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinejoin="round"
    />
  </svg>
)

/**
 * 右上角的日/月切换。
 * 图标和文案都表示「点完会变成什么」：暗色时给太阳 + 亮色，亮色时给月亮 + 暗色。
 */
export function ThemeToggle({ theme, onToggle }: Props) {
  const next = theme === 'dark' ? '亮色' : '暗色'
  return (
    <button
      type="button"
      onClick={onToggle}
      title={`切换到${next}模式`}
      aria-label={`切换到${next}模式`}
      className="flex items-center gap-1.5 rounded-lg border border-line-2 bg-soft px-2 py-1.5 text-[12px] text-muted transition hover:border-line-3 hover:bg-hover hover:text-ink-2"
    >
      {theme === 'dark' ? <SunIcon /> : <MoonIcon />}
      <span className="hidden sm:inline">{next}</span>
    </button>
  )
}
