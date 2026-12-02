import type { ReactNode } from 'react'

/**
 * 灰底悬停说明。替代原生 title：系统 tooltip 在 WebView2 里是黑底白字，
 * 和工坊灰底按钮撞在一起很难看。用 CSS hover 浮层，颜色跟按钮同一套。
 *
 * 说明放在按钮下方；窄面板里靠左对齐，避免贴右边出屏。
 */
export function Hint({
  text,
  children,
  wide,
  alignRight,
}: {
  text?: string
  children: ReactNode
  /** 长文案用宽一些的浮层 */
  wide?: boolean
  /** 浮层右对齐：锚点贴着面板右边时用，否则会出屏 */
  alignRight?: boolean
}) {
  if (!text) return <>{children}</>
  return (
    <span className={`hint${wide ? ' is-wide' : ''}${alignRight ? ' is-right' : ''}`}>
      {children}
      <span className="hint-pop" role="tooltip">
        {text}
      </span>
    </span>
  )
}
