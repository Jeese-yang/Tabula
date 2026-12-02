import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  BACKEND_DOWN,
  fetchLessonGraph,
  type LessonGraph,
  type LessonNode,
  type LessonPatternNode,
} from '../services/analysisApi'
import { tr, trCode } from '../services/i18n'
import { useLessonRebuild } from '../services/lessonRebuild'
import { openSettings } from '../services/settingsNav'
import { BackIcon, SearchIcon, SpinnerIcon } from './icons'
import { LessonDetail } from './LessonDetail'
import { LessonGraphCanvas, type GraphCanvasHandle } from './LessonGraphCanvas'
import {
  ABSORBER_COLOR,
  DP_COLOR,
  EDGE_STYLE,
  INACTIVE_COLOR,
  KIND_COLOR,
  KIND_LABEL,
  SKILL_COLOR,
  STATUS_LABEL,
  effectText,
  intentTabs,
  isInactive,
} from './lessonGraphStyle'
import './LessonsView.css'

interface Props {
  onBack: () => void
  /** 来源记录里点 thread_id：跳到历史记录里那次任务 */
  onOpenHistory: (threadId: string) => void
  /** /settings 里 LESSON_ENGINE 的当前值；拿不到时为 null（不提示） */
  lessonEngine: string | null
}

const STATUS_FILTERS: { id: string; label: string }[] = [
  { id: 'active', label: '只看使用中' },
  { id: '', label: '全部状态' },
]

/**
 * 经验知识库：知识关系图（对接文档《前端对接文档_经验知识库》第二、六节）。
 * 版式参照 llm_wiki 的「知识关系图」：顶部标题+计数徽标+工具按钮，右侧缩放，左下角图例。
 */
export function LessonsView({ onBack, onOpenHistory, lessonEngine }: Props) {
  const [intent, setIntent] = useState('')
  const [status, setStatus] = useState('active')
  const [showMinor, setShowMinor] = useState(false)
  const [labelsVisible, setLabelsVisible] = useState(false)
  const [graph, setGraph] = useState<LessonGraph | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const [legendOpen, setLegendOpen] = useState(true)
  const [pickedId, setPickedId] = useState<string | null>(null)
  // WebGL 起不来时退回列表，不能白屏
  const [noWebgl, setNoWebgl] = useState(false)
  const [listMode, setListMode] = useState(false)
  const canvasRef = useRef<GraphCanvasHandle>(null)
  const rebuild = useLessonRebuild()

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      setGraph(await fetchLessonGraph({ intent: intent || undefined, status: status || undefined }))
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setLoading(false)
    }
  }, [intent, status])

  useEffect(() => {
    load()
  }, [load])

  // 重建完成后自动刷新图谱
  const lastSeq = useRef(rebuild.finishSeq)
  useEffect(() => {
    if (rebuild.finishSeq !== lastSeq.current) {
      lastSeq.current = rebuild.finishSeq
      load()
    }
  }, [rebuild.finishSeq, load])

  // skill / absorber 节点默认隐藏（文档第六节），连着它们的边一起去掉
  const view = useMemo(() => {
    if (!graph) return null
    const nodes = showMinor ? graph.nodes : graph.nodes.filter((n) => n.type === 'pattern' || n.type === 'decision_point')
    const ids = new Set(nodes.map((n) => n.id))
    const edges = graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target))
    return { nodes, edges, hidden: graph.nodes.length - nodes.length }
  }, [graph, showMinor])

  const patterns = useMemo(
    () => (view?.nodes.filter((n) => n.type === 'pattern') ?? []) as LessonPatternNode[],
    [view],
  )
  const conflicts = view?.edges.filter((e) => e.type === 'conflicts_with').length ?? 0
  const stats = graph?.stats
  const empty = graph?.empty_reason

  const pick = (n: LessonNode) => {
    if (n.type === 'pattern') setPickedId(n.id)
  }

  const resetAll = () => {
    setQuery('')
    setSearchOpen(false)
    setIntent('')
    setStatus('active')
    setShowMinor(false)
    setLabelsVisible(false)
    canvasRef.current?.reset()
  }

  const kindCounts = useMemo(() => {
    const c: Record<string, number> = { practice: 0, anti_pattern: 0, pitfall: 0, inactive: 0 }
    for (const p of patterns) {
      if (isInactive(p.status)) c.inactive++
      else c[p.kind] = (c[p.kind] ?? 0) + 1
    }
    return c
  }, [patterns])

  return (
    <section className="pane lg-pane">
      <div className="view-toolbar lg-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr('返回')}
        </button>
        <span className="view-title">{tr('知识关系图')}</span>
        {stats && (
          <span className="lg-chips">
            <span className="lg-chip">
              {tr('{0}/{1} 经验', view ? patterns.length : 0, stats.patterns)}
            </span>
            <span className="lg-chip">{tr('链接 {0}', view?.edges.length ?? 0)}</span>
            {!!view?.hidden && <span className="lg-chip">{tr('{0} 已隐藏', view.hidden)}</span>}
            {conflicts > 0 && <span className="lg-chip bad">{tr('矛盾 {0}', conflicts)}</span>}
          </span>
        )}
        <span className="lg-tools">
          <button
            className={`lg-tool${searchOpen ? ' on' : ''}`}
            title={tr('搜索经验')}
            aria-label={tr('搜索经验')}
            aria-pressed={searchOpen}
            onClick={() => setSearchOpen((v) => !v)}
          >
            <SearchIcon />
          </button>
          <button className={`lg-tool${showMinor ? ' on' : ''}`} title={tr('显示技能 / 吸收者节点')} aria-pressed={showMinor} onClick={() => setShowMinor((v) => !v)}>
            {tr('技能')}
          </button>
          {!noWebgl && !listMode && (
            <button
              className={`lg-tool${labelsVisible ? ' on' : ''}`}
              type="button"
              title={tr('显示节点名称')}
              aria-pressed={labelsVisible}
              onClick={() => setLabelsVisible((v) => !v)}
            >
              {tr('节点名称')}
            </button>
          )}
          <button className={`lg-tool${listMode ? ' on' : ''}`} title={tr('以列表查看')} aria-pressed={listMode} onClick={() => setListMode((v) => !v)}>
            {tr('列表')}
          </button>
          <button className="lg-tool" title={tr('重置筛选和视角')} onClick={resetAll}>
            {tr('重置')}
          </button>
          <button className="lg-tool" title={tr('重新读取图谱')} aria-label={tr('刷新')} onClick={load} disabled={loading}>
            {loading ? <SpinnerIcon /> : tr('刷新')}
          </button>
          <button
            className="lg-tool"
            title={tr('按原始记录全量重算模式库，不会删除任何原始记录')}
            onClick={rebuild.start}
            disabled={rebuild.running}
          >
            {rebuild.running ? (
              <>
                <SpinnerIcon />
                {tr('重建中…')}
              </>
            ) : (
              tr('重建知识库')
            )}
          </button>
        </span>
      </div>

      <div className="lg-filters">
        <div className="lg-seg" role="tablist" aria-label={tr('子系统')}>
          {intentTabs(stats?.by_intent).map((t) => (
            <button
              key={t.id || 'all'}
              role="tab"
              aria-selected={intent === t.id}
              className={intent === t.id ? 'on' : ''}
              onClick={() => setIntent(t.id)}
            >
              {t.label}
              {t.id && stats?.by_intent?.[t.id] ? <span className="lg-seg-n">{stats.by_intent[t.id]}</span> : null}
            </button>
          ))}
        </div>
        <select className="lg-select" value={status} onChange={(e) => setStatus(e.target.value)} aria-label={tr('状态筛选')}>
          {STATUS_FILTERS.map((s) => (
            <option key={s.id || 'all'} value={s.id}>
              {tr(s.label)}
            </option>
          ))}
        </select>
      </div>

      {searchOpen && (
        <div className="lg-search">
          <input
            autoFocus
            type="text"
            placeholder={tr('按标题搜索经验')}
            aria-label={tr('按标题搜索经验')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Escape' && (setQuery(''), setSearchOpen(false))}
          />
        </div>
      )}

      {lessonEngine === 'classic' && (
        <div className="lg-banner">
          {tr('当前使用原有检索方式，知识库里的经验暂未生效。')}
          <button className="st-link" onClick={openSettings}>
            {tr('去设置')}
          </button>
        </div>
      )}
      {rebuild.state?.state === 'failed' && (
        <div className="lg-banner err">{tr('重建失败：{0}，可以再试一次。', rebuild.state.error || tr('未知原因'))}</div>
      )}
      {rebuild.err && (
        <div className="lg-banner err">
          {rebuild.err === BACKEND_DOWN ? tr('连不上分析后端，没能启动重建') : tr('没能启动重建：{0}', rebuild.err)}
        </div>
      )}
      {stats?.truncated && <div className="lg-banner">{tr('经验太多，只显示了出现次数最多的一部分。可以先选一个子系统再看。')}</div>}

      <div className="lg-stage">
        {err && (
          <div className="hs-err lg-center">
            {err === BACKEND_DOWN ? tr('连不上分析后端，请确认后端已启动') : tr('知识库加载失败：{0}', err)}
          </div>
        )}
        {!err && loading && !graph && <div className="ds-empty lg-center">{tr('正在加载知识库…')}</div>}

        {!err && empty === 'no_db' && (
          <div className="lg-empty">
            <p>{tr('还没有建立经验知识库。')}</p>
            <button className="btn-primary" onClick={rebuild.start} disabled={rebuild.running}>
              {rebuild.running && <SpinnerIcon />}
              {rebuild.running ? tr('正在建立…') : tr('立即建立')}
            </button>
          </div>
        )}
        {!err && empty === 'no_patterns' && (
          <div className="lg-empty">
            <p>{tr('知识库里暂时还没有经验。完成几次分析 / 训练 / 脚本任务后会自动积累。')}</p>
          </div>
        )}
        {/* ★ 第九节：empty_reason 按全库算，别的子系统有经验时它不出现，general 没经验要自己判 */}
        {!err && !empty && view && view.nodes.length === 0 && intent === 'general' && !stats?.by_intent?.general && (
          <div className="lg-empty">
            <p>{tr('通用助手还没有积累经验。任务里工具调用出错又改对之后会自动记下来。')}</p>
          </div>
        )}
        {!err && !empty && view && view.nodes.length === 0 && !(intent === 'general' && !stats?.by_intent?.general) && (
          <div className="lg-empty">
            <p>{tr('当前筛选下没有经验。')}</p>
            <button className="btn-soft" onClick={resetAll}>
              {tr('清除筛选')}
            </button>
          </div>
        )}

        {!err && !empty && view && view.nodes.length > 0 && (
          <>
            {noWebgl || listMode ? (
              <PatternList
                patterns={patterns}
                query={query}
                onPick={(id) => setPickedId(id)}
                note={noWebgl ? tr('当前环境无法绘制关系图，已改用列表展示。') : ''}
              />
            ) : (
              <>
                <LessonGraphCanvas
                  ref={canvasRef}
                  nodes={view.nodes}
                  edges={view.edges}
                  query={query}
                  labelsVisible={labelsVisible}
                  onPick={pick}
                  onFail={() => setNoWebgl(true)}
                />
                <div className="lg-zoom">
                  <button title={tr('放大')} aria-label={tr('放大')} onClick={() => canvasRef.current?.zoomIn()}>
                    +
                  </button>
                  <button title={tr('缩小')} aria-label={tr('缩小')} onClick={() => canvasRef.current?.zoomOut()}>
                    −
                  </button>
                  <button title={tr('适应窗口')} aria-label={tr('适应窗口')} onClick={() => canvasRef.current?.reset()}>
                    ⤢
                  </button>
                </div>
                <div className={`lg-legend${legendOpen ? ' open' : ''}`}>
                  <button className="lg-legend-h" aria-expanded={legendOpen} onClick={() => setLegendOpen((v) => !v)}>
                    {tr('节点类型')} <span aria-hidden="true">{legendOpen ? '▾' : '▸'}</span>
                  </button>
                  {legendOpen && (
                    <ul>
                      {(['practice', 'anti_pattern', 'pitfall'] as const).map((k) => (
                        <li key={k}>
                          <i style={{ background: KIND_COLOR[k] }} />
                          {trCode(KIND_LABEL, k)}
                          <b>{kindCounts[k] ?? 0}</b>
                        </li>
                      ))}
                      {kindCounts.inactive > 0 && (
                        <li>
                          <i style={{ background: INACTIVE_COLOR }} />
                          {tr('已停用 / 已吸收')}
                          <b>{kindCounts.inactive}</b>
                        </li>
                      )}
                      <li>
                        <i style={{ background: DP_COLOR }} />
                        {tr('决策环节')}
                      </li>
                      {showMinor && (
                        <>
                          <li>
                            <i style={{ background: SKILL_COLOR }} />
                            {tr('技能')}
                          </li>
                          <li>
                            <i style={{ background: ABSORBER_COLOR }} />
                            {tr('吸收者')}
                          </li>
                        </>
                      )}
                      <li className="lg-legend-edge">
                        <i className="line" style={{ background: EDGE_STYLE.conflicts_with.color }} />
                        {tr(EDGE_STYLE.conflicts_with.label)}
                      </li>
                    </ul>
                  )}
                </div>
              </>
            )}
          </>
        )}

        {pickedId && (
          <LessonDetail
            id={pickedId}
            rebuildRunning={rebuild.running}
            onClose={() => setPickedId(null)}
            onPickRelated={(id) => setPickedId(id)}
            onOpenHistory={onOpenHistory}
            onChanged={load}
            labelOf={(id) => graph?.nodes.find((n) => n.id === id)?.label ?? id}
          />
        )}
      </div>
    </section>
  )
}

/** 列表兜底（WebGL 不可用）/ 用户手动切列表 */
function PatternList({
  patterns,
  query,
  onPick,
  note,
}: {
  patterns: LessonPatternNode[]
  query: string
  onPick: (id: string) => void
  note: string
}) {
  const q = query.trim().toLowerCase()
  const shown = [...patterns]
    .filter((p) => !q || p.label.toLowerCase().includes(q))
    .sort((a, b) => (b.weight || 0) - (a.weight || 0))
  return (
    <div className="lg-list">
      {note && <div className="lg-banner">{note}</div>}
      {shown.length === 0 && <div className="ds-empty">{tr('没有匹配的经验')}</div>}
      {shown.map((p) => (
        <button key={p.id} className={`lg-item${isInactive(p.status) ? ' off' : ''}`} onClick={() => onPick(p.id)}>
          <span className="lg-item-dot" style={{ background: isInactive(p.status) ? INACTIVE_COLOR : KIND_COLOR[p.kind] }} />
          <span className="lg-item-b">
            <span className="lg-item-t">{p.label}</span>
            <span className="lg-item-m">
              {trCode(KIND_LABEL, p.kind)} · {trCode(STATUS_LABEL, p.status)} · {tr('出现次数 {0}', p.weight)} · {effectText(p.effect)}
            </span>
          </span>
        </button>
      ))}
    </div>
  )
}
