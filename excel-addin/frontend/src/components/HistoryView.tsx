import { tr } from '../services/i18n'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { deleteHistory, fetchReport, getHistory, listHistory } from '../services/analysisApi'
import { openDashboard } from '../services/dashboardViewer'
import type { ChatMessage, HistoryHeader, HistoryRecord, ReportData } from '../types'
import { groupConsecutiveSteps } from './ChatPane'
import {
  displayStatus,
  fmtGroupTime,
  fmtTime,
  groupBySession,
  INTENT_LABEL,
  STATUS_LABEL,
} from './historyShared'
import { BackIcon, TrashIcon } from './icons'
import { MessageItem } from './MessageItem'
import { ProgressGroup } from './ProgressGroup'
import { ActivityGroup } from './ActivityGroup'
import { ReportBody } from './ReportPane'

interface HistoryViewProps {
  onBack: () => void
  /** 从抽屉点进来时直接打开这条的详情；详情里「返回列表」回到本页列表 */
  initialThreadId?: string | null
  /** 当前窗格里正在跑的任务，用来区分「进行中」和「未完成」 */
  runningThreadId: string | null
}

export function HistoryView({ onBack, initialThreadId = null, runningThreadId }: HistoryViewProps) {
  const [items, setItems] = useState<HistoryHeader[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [deleting, setDeleting] = useState(false)
  const [openTid, setOpenTid] = useState<string | null>(initialThreadId)

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      const list = await listHistory()
      setItems(list)
      // 已经不在列表里的勾选项清掉，免得「删除所选」的计数对不上
      setChecked((prev) => new Set([...prev].filter((id) => list.some((h) => h.threadId === id))))
    } catch {
      setErr(tr("历史记录加载失败，请确认分析后端已启动"))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const groups = useMemo(() => groupBySession(items), [items])
  const allChecked = items.length > 0 && checked.size === items.length

  const toggleAll = () => {
    setChecked(allChecked ? new Set() : new Set(items.map((t) => t.threadId)))
  }

  const toggleOne = (id: string) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  // 只删历史记录，后端不动 output/ 里的产物
  const deleteSelected = async () => {
    setDeleting(true)
    const ids = [...checked]
    const results = await Promise.allSettled(ids.map((id) => deleteHistory(id)))
    const failed = results.filter((r) => r.status === 'rejected').length
    setDeleting(false)
    if (failed > 0) setErr(tr("有 {0} 条删除失败，请重试", failed))
    await load()
  }

  if (openTid) {
    return (
      <HistoryDetail
        threadId={openTid}
        runningThreadId={runningThreadId}
        onBack={() => {
          setOpenTid(null)
          // 详情里看的可能是正在跑的任务，回来时状态也许变了
          load()
        }}
      />
    )
  }

  return (
    <section className="pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}</button>
        <span className="view-title">{tr("历史任务")}</span>
        <button className="btn-soft hs-refresh" onClick={load} disabled={loading}>
          {tr("刷新")}</button>
      </div>
      <div className="history-toolbar">
        <label className="left">
          <input type="checkbox" checked={allChecked} onChange={toggleAll} disabled={items.length === 0} />
          {tr("全选（")}{checked.size}/{items.length}）
        </label>
        <button
          className="btn-danger-outline"
          disabled={checked.size === 0 || deleting}
          title={tr("只删除历史记录，不删除分析产物")}
          onClick={deleteSelected}
        >
          <TrashIcon />
          {deleting ? tr("删除中…") : tr("删除所选")}
        </button>
      </div>
      <div className="history-list">
        {err && <div className="hs-err">{err}</div>}
        {loading && items.length === 0 && <div className="empty-hint">{tr("正在加载…")}</div>}
        {!loading && !err && items.length === 0 && <div className="empty-hint">{tr("暂无历史任务")}</div>}
        {groups.map((g) => (
          <div key={g.key} className="hs-group">
            {/* 组标题：时间为主、最后一次提问为副——第一句往往是「你好」，说明不了这段对话 */}
            <div className="hs-group-h">
              <span className="hs-group-time">{fmtGroupTime(g.latest)}</span>
              <span className="hs-group-meta">{g.items.length} {tr("个任务")}</span>
            </div>
            <div className="hs-group-q">{tr("最后提问：")}{g.lastQuestion}</div>
            {g.items.map((t) => {
              const st = displayStatus(t, runningThreadId)
              return (
                <div key={t.threadId} className={`history-item${checked.has(t.threadId) ? ' checked' : ''}`}>
                  <input
                    type="checkbox"
                    aria-label={tr("选择 {0}", t.question)}
                    checked={checked.has(t.threadId)}
                    onChange={() => toggleOne(t.threadId)}
                  />
                  <button className="info hs-open" onClick={() => setOpenTid(t.threadId)}>
                    <span className="name">{t.question || tr("（无提问）")}</span>
                    <span className="meta">
                      {fmtTime(t.createdAt)}
                      {t.intent && ` · ${tr(INTENT_LABEL[t.intent] ?? t.intent)}`}
                    </span>
                  </button>
                  <span className={`status ${st}`}>{tr(STATUS_LABEL[st])}</span>
                </div>
              )
            })}
          </div>
        ))}
      </div>
    </section>
  )
}

/** 结果卡片：mining / script 的产物本来就在消息流里，详情页把它们提到最上面 */
const RESULT_KINDS = new Set<ChatMessage['kind']>(['mining_result', 'script_result', 'script_verified'])

/**
 * 历史详情：结果在上、过程折叠在下。
 *
 * ★ 回放不走 consume：那条路有副作用（review_choice 的 20 秒自动确认会对早已结束的
 *   thread 发 resume、done 时重拉产物、覆盖当前会话状态）。这里只拿快照逐条渲染，
 *   interrupt 一律按已答处理、onResume 为空函数。
 * ★ 分析报告不在快照里（它进的是报告视图，不是消息流），按 threadId 现拉。
 */
function HistoryDetail({
  threadId,
  runningThreadId,
  onBack,
}: {
  threadId: string
  runningThreadId: string | null
  onBack: () => void
}) {
  const [record, setRecord] = useState<HistoryRecord | null>(null)
  const [loadErr, setLoadErr] = useState<string | null>(null)
  const [report, setReport] = useState<ReportData | null>(null)
  const [reportState, setReportState] = useState<'idle' | 'loading' | 'missing'>('idle')
  const [processOpen, setProcessOpen] = useState(false)

  useEffect(() => {
    let alive = true
    getHistory(threadId)
      .then((r) => {
        if (!alive) return
        if (!r) setLoadErr(tr("这条历史记录已不存在"))
        else setRecord(r)
      })
      .catch(() => alive && setLoadErr(tr("历史记录加载失败，请确认分析后端已启动")))
    return () => {
      alive = false
    }
  }, [threadId])

  // 旧前端会把重试过但已交付报告的分析记为 failed。打开详情时也检查这类记录的产物。
  useEffect(() => {
    if (!record || record.intent !== 'analysis' || (record.status !== 'done' && record.status !== 'failed')) return
    let alive = true
    setReportState('loading')
    fetchReport(threadId)
      .then((r) => {
        if (!alive) return
        setReport(r)
        setReportState('idle')
      })
      .catch(() => alive && setReportState(record.status === 'done' ? 'missing' : 'idle'))
    return () => {
      alive = false
    }
  }, [record, threadId])

  const messages = useMemo<ChatMessage[]>(
    () =>
      (record?.messages ?? []).map((m) =>
        // 老记录兜底：快照里没收束的一律收束，没答的中断一律当已答
        m.kind === 'interrupt' && !m.answered
          ? { ...m, answered: true }
          : 'streaming' in m && m.streaming
            ? ({ ...m, streaming: false } as ChatMessage)
            : m,
      ),
    [record],
  )
  const results = useMemo(() => messages.filter((m) => RESULT_KINDS.has(m.kind)), [messages])
  const process = useMemo(
    () => groupConsecutiveSteps(messages.filter((m) => !RESULT_KINDS.has(m.kind))),
    [messages],
  )

  const st = record ? displayStatus(record, runningThreadId) : null
  const recoveredReport = st === 'failed' && !!report
  const noop = () => {}

  return (
    <section className="pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回列表")}</button>
        <span className="view-title">{tr("任务详情")}</span>
        {record?.intent === 'analysis' && report && (
          <button className="btn-outline hs-dash" onClick={() => openDashboard({ threadId })}>
            {tr("打开仪表盘")}</button>
        )}
      </div>
      <div className="report-scroll">
        {loadErr && <div className="empty-hint">{loadErr}</div>}
        {!record && !loadErr && <div className="empty-hint">{tr("正在加载…")}</div>}
        {record && st && (
          <>
            <div className="hs-head">
              <div className="hs-q">{record.question || tr("（无提问）")}</div>
              <div className="hs-meta">
                <span>{fmtTime(record.createdAt)}</span>
                {record.intent && <span>{tr(INTENT_LABEL[record.intent] ?? record.intent)}</span>}
                <span className={`hs-status${recoveredReport ? '' : ` ${st}`}`}>
                  {recoveredReport ? tr('报告可查看') : tr(STATUS_LABEL[st])}
                </span>
              </div>
              {!recoveredReport && reportState !== 'loading' && st !== 'done' && st !== 'running' && (
                <div className="hs-note">
                  {st === 'interrupted'
                    ? tr("任务停在了需要确认的地方，没有产物。中断已失效，不能在这里继续，请重新发起。")
                    : st === 'failed'
                      ? tr("任务没有跑完，没有产物。过程里可以看到出错的位置。")
                      : tr("任务没有跑完就中止了（例如中途关闭了窗格），没有产物。")}
                </div>
              )}
            </div>

            <div className="section-label">{tr("结果")}</div>
            {reportState === 'loading' && <div className="empty-hint">{tr("正在拉取报告…")}</div>}
            {reportState === 'missing' && <div className="empty-hint">{tr("这次分析的报告已不在后端")}</div>}
            {report && (
              <div className="hs-result">
                <ReportBody report={report} />
              </div>
            )}
            {results.length > 0 && (
              <div className="chat-scroll hs-msgs">
                {results.map((m) => (
                  <MessageItem key={m.id} msg={m} onResume={noop} />
                ))}
              </div>
            )}
            {!report && reportState === 'idle' && results.length === 0 && (
              <div className="empty-hint hs-empty">
                {record.status === 'done' ? tr("这类任务的结果就在对话过程里") : tr("没有产物")}
              </div>
            )}

            <button className="hs-proc-h" onClick={() => setProcessOpen((v) => !v)} aria-expanded={processOpen}>
              <span>{tr("完整过程（")}{messages.length} {tr("条）")}</span>
              <span className={`code-chevron${processOpen ? ' open' : ''}`}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <polyline points="6 9 12 15 18 9" />
                </svg>
              </span>
            </button>
            {processOpen && (
              <div className="chat-scroll hs-msgs">
                {process.map((item) =>
                  item.kind === 'activity' ? (
                    <ActivityGroup key={item.key} items={item.items} />
                  ) : item.kind === 'group' ? (
                    <ProgressGroup key={item.key} items={item.items} />
                  ) : (
                    <MessageItem key={item.msg.id} msg={item.msg} onResume={noop} />
                  ),
                )}
              </div>
            )}
          </>
        )}
      </div>
    </section>
  )
}
