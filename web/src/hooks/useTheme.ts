import { useCallback, useEffect, useState } from 'react'

export type Theme = 'dark' | 'light'

/** 和 index.html 里的预执行脚本共用同一个 key，避免首屏闪一下再切 */
const STORAGE_KEY = 'my-stock:theme'
const DEFAULT_THEME: Theme = 'dark'

function readStored(): Theme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored === 'light' || stored === 'dark') return stored
  } catch {
    /* 隐私模式下 localStorage 可能直接抛错，忽略 */
  }
  return DEFAULT_THEME
}

/**
 * 暗色/亮色切换：状态写进 <html data-theme>，CSS 变量随之改变。
 * 选择存 localStorage，刷新后保持；首次访问沿用原来的暗色。
 */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(readStored)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem(STORAGE_KEY, theme)
    } catch {
      /* 存不进去也不影响本次会话 */
    }
  }, [theme])

  const toggle = useCallback(() => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'))
  }, [])

  return { theme, setTheme, toggle }
}
