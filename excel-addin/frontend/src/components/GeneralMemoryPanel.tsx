import { tr, trCode } from '../services/i18n'
import { useCallback, useEffect, useState } from 'react'
import type { GeneralMemory } from '../services/analysisApi'
import { BACKEND_DOWN, clearGeneralMemories, deleteGeneralMemory, fetchGeneralMemories } from '../services/analysisApi'
import { openSettings } from '../services/settingsNav'
import { Hint } from './Hint'
import { SpinnerIcon, TrashIcon } from './icons'

const KIND_LABEL: Record<string, string> = {
  preference: '偏好',
  experience: '经验',
}

function humanError(e: unknown): string {
  const msg = (e as Error)?.message || String(e)
  if (msg === BACKEND_DOWN) return tr("连不上分析后端。请确认后端已启动。")
  return msg
}

/** epoch 秒 → MM-DD HH:mm；0 / 缺失返回空 */
function fmtTime(sec: number): string {
  if (!sec) return ''
  const d = new Date(sec * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/**
 * 「它记住了什么」（对接文档 10-14 4.6）。挂在 MCP 工坊页底部。
 *
 * 通用助手会记住用户让它记的偏好、以及成功任务里的工具经验，下次任务自动带上。
 * 隐私上用户必须能看到并删掉：单条删 + 全部清空（清空要二次确认，不可逆）。
 * 开关在设置页「MCP」分组（GENERAL_MEMORY），这里只读 enabled 做提示，不在这里改。
 */
export function GeneralMemoryPanel() {
  const [items, setItems] = useState<GeneralMemory[]>([])
  const [enabled, setEnabled] = useState(true)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [clearing, setClearing] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await fetchGeneralMemories()
      setItems(r.items)
      setEnabled(r.enabled)
      setErr(null)
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const remove = async (id: string) => {
    setDeleting(id)
    setErr(null)
    try {
      await deleteGeneralMemory(id)
      setItems((prev) => prev.filter((m) => m.id !== id))
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setDeleting(null)
    }
  }

  const clearAll = async () => {
    setClearing(true)
    setErr(null)
    try {
      await clearGeneralMemories()
      setItems([])
      setConfirmClear(false)
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setClearing(false)
    }
  }

  // 用户让记的排前面，同类里最近用过的在前
  const sorted = [...items].sort(
    (a, b) =>
      Number(b.source === 'user') - Number(a.source === 'user') ||
      (b.last_used_at || b.created_at) - (a.last_used_at || a.created_at),
  )

  return (
    <section className="gm-panel">
      <div className="gm-head">
        <span className="gm-title">{tr("通用助手记住了什么")}</span>
        <span className="gm-count">{items.length > 0 ? tr("条数 {0}", items.length) : ''}</span>
        <Hint alignRight text={tr("重新读取")}>
          <button className="link-btn gm-refresh" disabled={loading} onClick={() => void load()}>
            {loading ? <SpinnerIcon /> : tr("刷新")}
          </button>
        </Hint>
      </div>
      <p className="gm-lede">
        {tr("你让它记的偏好（如「记住我的仓库在 D:/code」）和做成功的任务里的工具经验，下次任务会自动带上。不想要的可以删掉。")}
      </p>

      {!enabled && (
        <div className="dm-alert">
          {tr("记忆功能已在设置里关闭：不会再记新的，已有的也不会被使用。")}
          <button className="mcp-inline-link" onClick={openSettings}>
            {tr("去设置")}
          </button>
        </div>
      )}
      {err && (
        <div className="dm-alert err">
          <button className="rm" title={tr("关闭")} onClick={() => setErr(null)}>
            ×
          </button>
          {err}
        </div>
      )}

      {!loading && !err && items.length === 0 && <div className="empty-hint">{tr("还没有记忆。")}</div>}

      {sorted.length > 0 && (
        <ul className="gm-list">
          {sorted.map((m) => (
            <li key={m.id} className="gm-item">
              <div className="gm-item-main">
                <div className="gm-tags">
                  <span className={`mcp-risk gm-kind k-${m.kind}`}>{trCode(KIND_LABEL, m.kind)}</span>
                  {m.server && <span className="gm-server">{m.server}</span>}
                  <span className="gm-src">{m.source === 'user' ? tr("你让记的") : tr("自动记录")}</span>
                </div>
                <div className="gm-content">{m.content}</div>
                <div className="gm-meta">
                  {fmtTime(m.created_at) && tr("记于 {0}", fmtTime(m.created_at))}
                  {m.uses > 0 && tr(" · 用过 {0} 次", m.uses)}
                  {m.uses > 0 && fmtTime(m.last_used_at) && tr("，最近 {0}", fmtTime(m.last_used_at))}
                </div>
              </div>
              <Hint alignRight text={tr("删除这条记忆")}>
                <button
                  className="vz-del"
                  aria-label={tr("删除这条记忆")}
                  disabled={deleting === m.id || clearing}
                  onClick={() => void remove(m.id)}
                >
                  {deleting === m.id ? <SpinnerIcon /> : <TrashIcon />}
                </button>
              </Hint>
            </li>
          ))}
        </ul>
      )}

      {items.length > 0 &&
        (confirmClear ? (
          <div className="mcp-del-confirm">
            <p>{tr("清空全部 {0} 条记忆？不可恢复。", items.length)}</p>
            <div className="mcp-actions">
              <button className="btn-soft" disabled={clearing} onClick={() => setConfirmClear(false)}>
                {tr("取消")}
              </button>
              <button className="btn-soft vz-del-go" disabled={clearing} onClick={() => void clearAll()}>
                {clearing ? tr("清空中…") : tr("确认清空")}
              </button>
            </div>
          </div>
        ) : (
          <div className="gm-foot">
            <button className="btn-soft" onClick={() => setConfirmClear(true)}>
              {tr("全部清空")}
            </button>
          </div>
        ))}
    </section>
  )
}
