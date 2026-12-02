import { useCallback, useEffect, useState } from 'react'
import {
  BACKEND_DOWN,
  LESSON_REBUILD_RUNNING,
  fetchLessonPattern,
  setLessonStatus,
  type LessonPatternDetail,
  type LessonStatus,
} from '../services/analysisApi'
import { tr, trCode } from '../services/i18n'
import { CloseIcon, SpinnerIcon } from './icons'
import { Markdown } from './Markdown'
import { EDGE_STYLE, KIND_COLOR, KIND_LABEL, STATUS_LABEL, effectText, generalScene, isInactive, scopeText } from './lessonGraphStyle'

interface Props {
  id: string
  rebuildRunning: boolean
  onClose: () => void
  onPickRelated: (id: string) => void
  onOpenHistory: (threadId: string) => void
  /** 改了状态：外层刷新图谱（置灰 / 恢复颜色） */
  onChanged: () => void
  labelOf: (id: string) => string
}

type Tab = 'instances' | 'versions' | 'relations'

/** versions[].change 是字符串：空串 = 新实例进来、规则重算；否则 JSON，解析失败显示原文 */
function changeText(raw: string) {
  if (!raw) return tr('新实例进来，规则重算')
  try {
    const c = JSON.parse(raw)
    const bits = [c.reason, c.mode && tr('方式 {0}', c.mode), c.model && tr('模型 {0}', c.model)].filter(Boolean)
    return bits.join(' · ') || raw
  } catch {
    return raw
  }
}

/**
 * 点开一个经验（对接文档第三、五节）。在图谱上方滑出的面板：
 * 上半部分标题 / kind / 状态 / 规则 / 效果；下半部分三个页签；底部手工标状态。
 */
export function LessonDetail({ id, rebuildRunning, onClose, onPickRelated, onOpenHistory, onChanged, labelOf }: Props) {
  const [d, setD] = useState<LessonPatternDetail | null>(null)
  const [missing, setMissing] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('instances')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)
  const [absorbOpen, setAbsorbOpen] = useState(false)
  const [absorber, setAbsorber] = useState('')
  const [note, setNote] = useState('')

  const load = useCallback(async () => {
    setErr(null)
    setMissing(false)
    try {
      const r = await fetchLessonPattern(id)
      if (!r) setMissing(true)
      setD(r)
    } catch (e) {
      const m = (e as Error).message
      setErr(m === BACKEND_DOWN ? tr('连不上分析后端') : tr('加载失败：{0}', m))
    }
  }, [id])

  useEffect(() => {
    setD(null)
    setTab('instances')
    setNotice(null)
    setAbsorbOpen(false)
    load()
  }, [load])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const mark = async (status: LessonStatus) => {
    setSaving(true)
    setNotice(null)
    try {
      await setLessonStatus(id, {
        status,
        absorber: status === 'absorbed' ? absorber.trim() || undefined : undefined,
        note: note.trim() || undefined,
      })
      setAbsorbOpen(false)
      setNote('')
      setNotice({
        ok: true,
        text: status === 'active'
          ? tr('已恢复使用，下次任务起会再给模型参考')
          : tr('已标为{0}，不会再给模型看', trCode(STATUS_LABEL, status)),
      })
      await load()
      onChanged()
    } catch (e) {
      const m = (e as Error).message
      setNotice({
        ok: false,
        text:
          m === LESSON_REBUILD_RUNNING
            ? tr('知识库正在重建，稍后再改')
            : m === BACKEND_DOWN
              ? tr('连不上分析后端，没有修改')
              : tr('修改失败：{0}', m),
      })
    } finally {
      setSaving(false)
    }
  }

  const p = d?.pattern
  // 通用助手经验：从 signature 拆出「哪个服务的哪个工具、什么错」（第九节）
  const scene = generalScene(p?.signature)
  const scope = scopeText(p?.scope)
  const locked = saving || rebuildRunning

  return (
    <div className="lg-detail" role="dialog" aria-label={tr('经验详情')}>
      <div className="lg-detail-h">
        <span className="lg-detail-title">{p?.title ?? tr('经验详情')}</span>
        <button className="mcp-modal-x" onClick={onClose} aria-label={tr('关闭')}>
          <CloseIcon />
        </button>
      </div>
      <div className="lg-detail-b">
        {err && <div className="hs-err">{err}</div>}
        {missing && <div className="ds-empty">{tr('这条经验已不存在（可能刚被重建合并），请刷新图谱。')}</div>}
        {!err && !missing && !d && <div className="ds-empty">{tr('正在加载…')}</div>}

        {p && d && (
          <>
            <div className="lg-tags">
              <span className="lg-tag lg-kind">
                <i aria-hidden="true" style={{ background: KIND_COLOR[p.kind] ?? 'currentColor' }} />
                {trCode(KIND_LABEL, p.kind)}
              </span>
              <span className={`lg-tag${isInactive(p.status) ? ' off' : ' ok'}`}>{trCode(STATUS_LABEL, p.status)}</span>
              {d.manual_status && <span className="lg-tag">{tr('手工标注')}</span>}
              <span className="lg-tag">
                {p.intent_label} · {p.decision_point_label}
              </span>
              {scope && <span className="lg-tag">{scope}</span>}
            </div>

            <div className="lg-sec">
              <div className="lg-sec-h">{tr('规则')}</div>
              <p className="lg-rule">{p.rule || tr('（无正文）')}</p>
              {p.why && (
                <p className="lg-sub">
                  <b>{tr('原因：')}</b>
                  {p.why}
                </p>
              )}
              {p.instead && (
                <p className="lg-sub">
                  <b>{tr('改为：')}</b>
                  {p.instead}
                </p>
              )}
            </div>

            {d.trajectory_markdown?.trim() && (
              <div className="lg-sec">
                <div className="lg-sec-h">{tr('优化动作轨迹')}</div>
                <div className="lg-traj-wrap report-md">
                  <Markdown>{d.trajectory_markdown}</Markdown>
                </div>
              </div>
            )}

            <div className="lg-kv">
              {scene && (
                <>
                  <span>{tr('场景')}</span>
                  <b>{[scene.srv, scene.tool && tr('工具 {0}', scene.tool), scene.err && tr('出错：{0}', scene.err)].filter(Boolean).join(' · ')}</b>
                </>
              )}
              <span>{tr('效果')}</span>
              <b>{effectText(p.effect)}</b>
              <span>{tr('出现')}</span>
              <b>{tr('{0} 次，来自 {1} 条记录', p.stats.count, p.stats.instances)}</b>
              <span>{tr('注入 / 又犯')}</span>
              <b>
                {d.feedback.hit} / {d.feedback.relapse}
              </b>
              {p.skills.length > 0 && (
                <>
                  <span>{tr('技能')}</span>
                  <b>{p.skills.join(tr('、'))}</b>
                </>
              )}
              <span>{tr('版本')}</span>
              <b>
                v{p.version} · {p.updated_at}
                {p.text_source === 'llm' && ` · ${tr('模型润色')}`}
              </b>
              {d.manual_status && (
                <>
                  <span>{tr('手工标注')}</span>
                  <b>
                    {trCode(STATUS_LABEL, d.manual_status.status)}
                    {d.manual_status.absorber && tr('（{0}）', d.manual_status.absorber)} · {d.manual_status.at}
                    {d.manual_status.note ? ` · ${d.manual_status.note}` : ''}
                  </b>
                </>
              )}
            </div>

            <div className="lg-tabs" role="tablist">
              {(
                [
                  ['instances', tr('来源记录 {0}', d.instances_total)],
                  ['versions', tr('版本历史 {0}', d.versions.length)],
                  ['relations', tr('相关经验 {0}', d.relations.length)],
                ] as [Tab, string][]
              ).map(([k, label]) => (
                <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>
                  {label}
                </button>
              ))}
            </div>

            {tab === 'instances' && (
              <ul className="lg-rows">
                {d.instances.length === 0 && <li className="ds-empty">{tr('没有来源记录')}</li>}
                {d.instances.map((it) => (
                  <li key={it.event_id} className="lg-row">
                    <div className="lg-row-h">
                      <span>{it.created_at || tr('时间未知')}</span>
                      {it.stage && <span>{it.stage}</span>}
                      {it.thread_id && (
                        <button className="st-link" onClick={() => onOpenHistory(it.thread_id)}>
                          {tr('查看那次任务')}
                        </button>
                      )}
                    </div>
                    <p className="lg-row-t">{it.lesson}</p>
                    {it.user_raw && <p className="lg-row-m">{tr('用户原话：{0}', it.user_raw)}</p>}
                    {it.outcome && typeof it.outcome.before === 'number' && typeof it.outcome.after === 'number' && (
                      <p className="lg-row-m">
                        {tr('{0}：{1} → {2}', it.outcome.metric, it.outcome.before, it.outcome.after)}
                      </p>
                    )}
                    {it.columns.length > 0 && <p className="lg-row-m">{tr('列：{0}', it.columns.join(tr('、')))}</p>}
                  </li>
                ))}
                {d.instances_total > d.instances.length && (
                  <li className="ds-empty">{tr('只显示最近 {0} 条', d.instances.length)}</li>
                )}
              </ul>
            )}

            {tab === 'versions' && (
              <ul className="lg-rows">
                {d.versions.length === 0 && <li className="ds-empty">{tr('还没有历史版本')}</li>}
                {d.versions.map((v) => (
                  <li key={v.version} className="lg-row">
                    <div className="lg-row-h">
                      <span>v{v.version}</span>
                      <span>{v.created_at}</span>
                    </div>
                    <p className="lg-row-t">{changeText(v.change)}</p>
                    {typeof v.snapshot?.title === 'string' && <p className="lg-row-m">{tr('当时标题：{0}', v.snapshot.title)}</p>}
                  </li>
                ))}
              </ul>
            )}

            {tab === 'relations' && (
              <ul className="lg-rows">
                {d.relations.length === 0 && <li className="ds-empty">{tr('没有相关经验')}</li>}
                {d.relations.map((r, i) => {
                  const other = r.source === id ? r.target : r.source
                  const isPattern = other.startsWith('pat_')
                  const st = EDGE_STYLE[r.type]
                  return (
                    <li key={`${r.type}-${other}-${i}`} className={`lg-row${r.type === 'conflicts_with' ? ' bad' : ''}`}>
                      <div className="lg-row-h">
                        <span className="lg-rel-type">{st?.label ? tr(st.label) : r.type}</span>
                        <span>{r.source === id ? '→' : '←'}</span>
                      </div>
                      {isPattern ? (
                        <button className="lg-rel" onClick={() => onPickRelated(other)}>
                          {labelOf(other)}
                        </button>
                      ) : (
                        <p className="lg-row-t">{labelOf(other)}</p>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </>
        )}
      </div>

      {p && (
        <div className="lg-detail-f">
          {notice && <div className={`st-notice${notice.ok ? ' ok' : ' err'}`}>{notice.text}</div>}
          {rebuildRunning && <div className="st-notice">{tr('知识库正在重建，完成后才能修改状态')}</div>}
          {absorbOpen && (
            <div className="lg-absorb">
              <label>
                {tr('吸收它的基座技能或守卫函数（可留空）')}
                <input
                  className="st-input"
                  value={absorber}
                  maxLength={200}
                  onChange={(e) => setAbsorber(e.target.value)}
                  placeholder={p.skills[0] ?? tr('如 ann_classification')}
                  autoFocus
                />
              </label>
            </div>
          )}
          <input
            className="st-input lg-note"
            value={note}
            maxLength={500}
            onChange={(e) => setNote(e.target.value)}
            placeholder={tr('备注（选填）')}
            aria-label={tr('备注')}
          />
          <div className="lg-acts">
            {absorbOpen ? (
              <>
                <button className="btn-soft" onClick={() => setAbsorbOpen(false)} disabled={saving}>
                  {tr('取消')}
                </button>
                <button className="btn-primary" onClick={() => mark('absorbed')} disabled={locked}>
                  {saving && <SpinnerIcon />}{tr('确认已吸收')}
                </button>
              </>
            ) : (
              <>
                <button className="btn-soft" onClick={() => setAbsorbOpen(true)} disabled={locked || p.status === 'absorbed'}>
                  {tr('标为已吸收')}
                </button>
                <button className="btn-soft" onClick={() => mark('retired')} disabled={locked || p.status === 'retired'}>
                  {tr('停用')}
                </button>
                <button className="btn-primary" onClick={() => mark('active')} disabled={locked || p.status === 'active'}>
                  {saving && <SpinnerIcon />}{tr('恢复使用')}
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
