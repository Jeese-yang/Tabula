import { tr } from '../services/i18n'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { fetchChangelog, type ChangelogItem } from '../services/analysisApi'
import { CloseIcon } from './icons'
import { Markdown } from './Markdown'

/** 浮层外壳：遮罩 + 面板 + 标题栏。Esc / 点遮罩 / 关闭按钮都能关 */
function WelcomeSheet({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const closeRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    // 打开后焦点落在关闭按钮上，键盘用户能直接 Esc / Enter
    closeRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="wl-overlay" onClick={onClose}>
      <div
        className="wl-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="wl-sheet-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="wl-sheet-head">
          <h2 id="wl-sheet-title">{title}</h2>
          <button ref={closeRef} className="wl-close" onClick={onClose} aria-label={tr("关闭")}>
            <CloseIcon />
          </button>
        </div>
        <div className="wl-sheet-body">{children}</div>
      </div>
    </div>
  )
}

// ── 更新日志 ───────────────────────────────────────────────

const SEEN_KEY = 'changelog.seenLatest'

/**
 * 欢迎页顶部按钮要的数据：最新版本号 + 是否没看过。
 * ★ 是否"新"只比较相等，不比大小（对接文档 10.4：排序规则以后端为准）。
 * 拉不到（后端没起 / 老后端 404）时 latest 为 null，按钮退回写死的版本号、不亮「新」。
 */
export function useChangelogLatest() {
  const [latest, setLatest] = useState<string | null>(null)
  const [seen, setSeen] = useState(() => localStorage.getItem(SEEN_KEY))

  useEffect(() => {
    let alive = true
    fetchChangelog()
      .then((r) => alive && setLatest(r.latest))
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])

  const markSeen = () => {
    if (!latest) return
    localStorage.setItem(SEEN_KEY, latest)
    setSeen(latest)
  }

  return { latest, isNew: !!latest && latest !== seen, markSeen }
}

export function ChangelogPanel({ onClose }: { onClose: () => void }) {
  const [state, setState] = useState<
    { phase: 'loading' } | { phase: 'error'; error: string } | { phase: 'ok'; items: ChangelogItem[] }
  >({ phase: 'loading' })
  // 默认只展开最新一版，其余折叠
  const [open, setOpen] = useState<Set<string>>(new Set())

  useEffect(() => {
    let alive = true
    fetchChangelog()
      .then((r) => {
        if (!alive) return
        setState({ phase: 'ok', items: r.items })
        if (r.items[0]) setOpen(new Set([r.items[0].version]))
      })
      .catch((e) => {
        if (!alive) return
        const msg = e instanceof Error && e.message === 'BACKEND_DOWN' ? tr("连不上后端，稍后再试") : String(e?.message ?? e)
        setState({ phase: 'error', error: msg })
      })
    return () => {
      alive = false
    }
  }, [])

  const toggle = (v: string) =>
    setOpen((prev) => {
      const next = new Set(prev)
      if (next.has(v)) next.delete(v)
      else next.add(v)
      return next
    })

  return (
    <WelcomeSheet title={tr("更新日志")} onClose={onClose}>
      {state.phase === 'loading' && <div className="wl-hint">{tr("正在加载…")}</div>}
      {state.phase === 'error' && <div className="wl-hint err">{state.error}</div>}
      {state.phase === 'ok' && state.items.length === 0 && <div className="wl-hint">{tr("暂无更新日志")}</div>}
      {state.phase === 'ok' &&
        state.items.map((it, i) => {
          const isOpen = open.has(it.version)
          return (
            <section className={`cl-card${i === 0 ? ' latest' : ''}`} key={it.version}>
              <button className="cl-head" onClick={() => toggle(it.version)} aria-expanded={isOpen}>
                <div className="cl-meta">
                  <span className="cl-ver">v{it.version}</span>
                  {i === 0 && <span className="cl-latest">{tr("最新")}</span>}
                  {/* date 为 null 时不显示，别显示 "null" */}
                  {it.date && <span className="cl-date">{it.date}</span>}
                </div>
                <div className="cl-title-row">
                  <span className="cl-title">{it.title}</span>
                  <span className={`cl-chevron${isOpen ? ' open' : ''}`} aria-hidden="true">
                    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                      <path d="M4 6l4 4 4-4" />
                    </svg>
                  </span>
                </div>
              </button>
              {isOpen && (
                <div className="cl-body wl-md">
                  <Markdown>{it.content}</Markdown>
                </div>
              )}
            </section>
          )
        })}
    </WelcomeSheet>
  )
}

