import { useEffect, useLayoutEffect, useRef, useState } from 'react'

/**
 * 全局灰底悬停提示：接管页面上所有 title 属性。
 *
 * 为什么不逐个换成 <Hint>：WebView2 的原生 title 提示是系统黑底白字、改不了颜色，
 * 而 title 散落在三十多处（还会不断新增）。逐个包 Hint 要动布局，卡片里还会被 overflow 裁掉。
 * 这里在 document 上委托 mouseover：悬停到带 title 的元素时，把 title 暂存到 data-tip
 * 并移除（原生提示就不会出现），自己画一个 fixed 定位的灰色浮层；移出时把 title 还回去。
 *
 * ★ 移开时必须还原 title：图标按钮靠它当可访问名称，屏幕阅读器聚焦时要读到。
 * ★ 还原前先看元素上有没有新的 title：悬停期间 React 可能因状态变化重设了它（如发送按钮
 *   在「去配置」和「发送」之间切换），这时不能用旧值覆盖新值。
 */

/** 悬停多久后出现（和系统提示的节奏接近，免得鼠标划过时满屏闪） */
const SHOW_DELAY_MS = 400
const GAP = 6
const MARGIN = 6

interface Tip {
  text: string
  rect: DOMRect
}

export function GlobalTooltip() {
  const [tip, setTip] = useState<Tip | null>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)

  useEffect(() => {
    let cur: HTMLElement | null = null
    let timer: ReturnType<typeof setTimeout> | undefined

    const restore = () => {
      clearTimeout(timer)
      if (cur) {
        const t = cur.dataset.tip
        delete cur.dataset.tip
        if (t != null && !cur.hasAttribute('title')) cur.setAttribute('title', t)
        cur = null
      }
      setTip(null)
    }

    const over = (e: MouseEvent) => {
      const target = e.target as Element | null
      const el = target?.closest?.('[title]') as HTMLElement | null
      if (!el || el === cur) return
      // iframe 的 title 只是给读屏用的框架名，悬停不该弹提示
      if (el.tagName === 'IFRAME') return
      const text = el.getAttribute('title')
      restore()
      if (!text) return
      el.dataset.tip = text
      el.removeAttribute('title')
      cur = el
      timer = setTimeout(() => {
        if (cur === el && el.isConnected) setTip({ text, rect: el.getBoundingClientRect() })
      }, SHOW_DELAY_MS)
    }

    const out = (e: MouseEvent) => {
      if (!cur) return
      const to = e.relatedTarget as Node | null
      if (to && cur.contains(to)) return
      restore()
    }

    // 点击、滚动、按键都收起（点完按钮界面往往就变了，提示再留着会指错位置）
    const hide = () => {
      clearTimeout(timer)
      setTip(null)
    }

    document.addEventListener('mouseover', over)
    document.addEventListener('mouseout', out)
    document.addEventListener('mousedown', hide, true)
    document.addEventListener('keydown', hide, true)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('blur', restore)
    return () => {
      restore()
      document.removeEventListener('mouseover', over)
      document.removeEventListener('mouseout', out)
      document.removeEventListener('mousedown', hide, true)
      document.removeEventListener('keydown', hide, true)
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('blur', restore)
    }
  }, [])

  // 先渲染出来量尺寸，再定位：默认在元素下方左对齐，放不下就翻到上方，左右夹在视口内
  useLayoutEffect(() => {
    if (!tip || !popRef.current) {
      setPos(null)
      return
    }
    const { width, height } = popRef.current.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const r = tip.rect
    let top = r.bottom + GAP
    if (top + height > vh - MARGIN) top = Math.max(MARGIN, r.top - GAP - height)
    let left = r.left
    if (left + width > vw - MARGIN) left = vw - MARGIN - width
    left = Math.max(MARGIN, left)
    setPos({ left, top })
  }, [tip])

  if (!tip) return null
  return (
    <div
      ref={popRef}
      className="g-tip"
      role="tooltip"
      style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}
    >
      {tip.text}
    </div>
  )
}
