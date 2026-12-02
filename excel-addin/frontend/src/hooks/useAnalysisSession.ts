import { tr } from '../services/i18n'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ResumeValue, SseEvent } from '../services/analysisApi'
import {
  API_BASE,
  BACKEND_DOWN,
  SETTINGS_REQUIRED,
  fetchModelResult,
  fetchReport,
  fetchScriptArtifact,
  hasModelResult,
  putHistory,
  streamGeneral,
  streamResume,
  streamRoute,
  toAbsUrl,
} from '../services/analysisApi'
import { canInsertSheets, insertResultSheets } from '../services/hostBridge'
import { ACTIVITY_KINDS } from '../types'
import type {
  ActivityKind,
  ChatMessage,
  HistoryStatus,
  TodoItem,
  InterruptOption,
  ReportData,
  ResultSheet,
  ScriptRequirement,
  ScriptVerifyCase,
} from '../types'

let seq = 0
const nextId = () => `m${++seq}`

/** 路由出的意图，决定 *_token 往哪个气泡追加、done 后是否拉产物。 */
type Intent = 'chat' | 'analysis' | 'mining' | 'predict' | 'script' | 'general'

/**
 * 输入框的发送模式（对接文档 10-14）。
 *  - route  ：普通模式，POST /route，后端判意图
 *  - general：通用助手，POST /general，不走意图路由；用 MCP 工坊里已激活的工具干活
 */
export type ChatMode = 'route' | 'general'

/** 会话 id：点「新聊天」换一个，历史页按它分组。WebView2 下 127.0.0.1 是安全上下文，有 randomUUID */
const newSessionId = () =>
  typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`

/**
 * 录制中的一个任务（= 一个 threadId = 一条历史）。
 * 消息不单独存：任务的消息 = 从它的首条用户消息起、到下一个任务的首条用户消息之前。
 * resume 续程的回显和事件都落在这个区间里，自然算同一个任务。
 */
interface TaskMeta {
  threadId: string
  firstMsgId: string
  question: string
  createdAt: number
  intent: string
}

/**
 * 存历史前清洗快照：
 *  - 截图丢 base64 改存 url（一张几百 KB，后端单条上限 5MB，且分析结束时已落盘）
 *  - 流式气泡一律收束（回放时不该有打字机光标）
 *  - interrupt 一律标成已答（回放时按钮不能点、review_choice 的 20 秒自动确认不能再跑）
 */
function snapshotOf(msgs: ChatMessage[], threadId: string): ChatMessage[] {
  return msgs.map((m) => {
    switch (m.kind) {
      case 'shot':
        return {
          ...m,
          base64: '',
          url: m.url || `${API_BASE}/analysis/screenshots/${threadId}/${encodeURIComponent(m.stage)}`,
        }
      case 'ai':
      case 'report':
      case 'code':
      case 'think':
        return m.streaming ? { ...m, streaming: false } : m
      case 'interrupt':
        return m.answered ? m : { ...m, answered: true }
      case 'activity':
        // 回放时没有"进行中"：还在转圈的一律按没等到结果
        return m.status === 'running' || m.status === 'waiting' ? { ...m, status: 'stopped' } : m
      case 'script_result':
        return m.autoInsert?.status === 'pending' ? { ...m, autoInsert: undefined } : m
      default:
        return m
    }
  })
}

export function useAnalysisSession() {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [busy, setBusy] = useState(false)
  const [report, setReport] = useState<ReportData | null>(null)
  const threadIdRef = useRef<string | null>(null)
  // 反问后用户补充，需要把上一条被反问的输入重新拼进去（简单起见只记住最近一次文件）
  const lastFileRef = useRef<File | null>(null)

  // ===== 历史录制 =====
  const sessionIdRef = useRef<string>(newSessionId())
  // 本会话里已开始的任务，按发生顺序
  const tasksRef = useRef<TaskMeta[]>([])
  // send 刚 push 的用户消息：等 metadata 拿到 thread_id 后，它就是新任务的起点
  const pendingFirstRef = useRef<{ id: string; question: string; createdAt: number; intent?: string } | null>(null)
  // 待写的历史：threadId → 状态。由下面的 effect 在消息提交后统一写。
  //
  // ★ 为什么不在 consume 里直接写：patchLast/push 是异步 setState，consume 结束那一刻
  //   messagesRef 里还是旧消息（最后一段 token、收束标记都没提交）。
  //   和流式气泡收束的竞态是同一类坑。挪到 effect 里，读到的就是提交后的消息。
  const pendingSavesRef = useRef<Map<string, HistoryStatus>>(new Map())
  const [saveTick, setSaveTick] = useState(0)
  // 当前正在跑的任务（历史页据此把 unfinished 显示成「进行中」而不是「未完成」）
  const [runningThreadId, setRunningThreadId] = useState<string | null>(null)

  const requestSave = useCallback((threadId: string, status: HistoryStatus) => {
    pendingSavesRef.current.set(threadId, status)
    setSaveTick((t) => t + 1)
  }, [])

  // 消息列表的最新快照。resume 要读被答复的那张 interrupt 卡片（查 options 的 label、
  // 据 interruptKind 消歧 confirm 语义），但 resume 的 useCallback 若把 messages 收进依赖，
  // 每来一条消息都会重建函数、让 ChatPane 整棵子树白重渲。用 ref 读最新值绕开。
  const messagesRef = useRef<ChatMessage[]>([])
  messagesRef.current = messages

  useEffect(() => {
    if (pendingSavesRef.current.size === 0) return
    const saves = Array.from(pendingSavesRef.current)
    pendingSavesRef.current.clear()
    const tasks = tasksRef.current
    for (const [threadId, status] of saves) {
      const idx = tasks.findIndex((t) => t.threadId === threadId)
      if (idx < 0) continue
      const task = tasks[idx]
      const from = messages.findIndex((m) => m.id === task.firstMsgId)
      // 首条消息都找不到：会话已被「新聊天」清空，别拿空列表覆盖已存的记录
      if (from < 0) continue
      const next = tasks[idx + 1]
      const to = next ? messages.findIndex((m) => m.id === next.firstMsgId) : -1
      const slice = messages.slice(from, to > from ? to : undefined)
      // 录制失败只告警：不能因为存历史出错打断用户正在看的任务
      putHistory({
        threadId,
        sessionId: sessionIdRef.current,
        intent: task.intent,
        question: task.question,
        createdAt: task.createdAt,
        status,
        messages: snapshotOf(slice, threadId),
      }).catch((e) => console.warn('[history] 保存失败:', threadId, e))
    }
  }, [saveTick, messages])

  const push = useCallback((msg: ChatMessage) => {
    setMessages((prev) => [...prev, msg])
  }, [])

  const patchLast = useCallback(
    (predicate: (m: ChatMessage) => boolean, patch: (m: ChatMessage) => ChatMessage) => {
      setMessages((prev) => {
        for (let i = prev.length - 1; i >= 0; i--) {
          if (predicate(prev[i])) {
            const copy = prev.slice()
            copy[i] = patch(copy[i])
            return copy
          }
        }
        return prev
      })
    },
    [],
  )

  const loadReport = useCallback(async (threadId: string) => {
    try {
      const data = await fetchReport(threadId)
      setReport(data)
      return data
    } catch {
      push({ id: nextId(), kind: 'step', text: tr('报告拉取失败，请到历史记录重试'), error: true })
      return null
    }
  }, [push])

  // 训练结束后拉 /mining/model，把报告+指标+诊断图落成对话里的一条结果消息
  const loadModelResult = useCallback(async (threadId: string) => {
    try {
      const r = await fetchModelResult(threadId)
      if (!hasModelResult(r)) throw new Error('Incomplete model result')
      push({
        id: nextId(),
        kind: 'mining_result',
        report: r.report,
        metrics: r.metrics,
        charts: r.charts,
        artifacts: r.artifacts,
      })
      return true
    } catch {
      push({ id: nextId(), kind: 'step', text: tr("训练结果拉取失败"), error: true })
      return false
    }
  }, [push])

  /**
   * 脚本交付后用 GET 补 readme_text 全文与结果文件清单（对接文档 8.1/8.4）。
   *
   * ★ 只补充、不新建卡片：script_delivered 事件里已带 zip/script URL，
   *   交付卡片那时就已经渲染出来了（文档 8.4「可以立刻给下载按钮，不必等 GET」）。
   *   这里 GET 拉到的 readme_text 追加进去；拉不到就算了，不能让已能用的下载按钮消失。
   */
  const attachScriptReadme = useCallback(
    async (threadId: string) => {
      try {
        const a = await fetchScriptArtifact(threadId)
        if (!a) return
        // 事件里只有 result_count 没有结果 URL 清单（文档 8.4②），老任务的结果文件要靠这里补。
        // 已有的字段不覆盖成空：GET 失败的字段宁可留着事件里的值。
        patchLast(
          (m) => m.kind === 'script_result' && m.threadId === threadId,
          (m) =>
            m.kind === 'script_result'
              ? {
                  ...m,
                  readmeText: a.readme_text || m.readmeText,
                  results: a.results.length > 0 ? a.results : m.results,
                  resultXlsx: m.resultXlsx || a.result_xlsx,
                  resultSheets: m.resultSheets?.length ? m.resultSheets : a.result_sheets,
                }
              : m,
        )
      } catch {
        // 静默：readme 只是锦上添花，下载链接已经能用
      }
    },
    [patchLast],
  )

  /**
   * 消费一条 /route SSE 流（首程或 resume 续程共用）。
   * 按对接文档 3/4.1 的分流骨架：只有几类事件单独处理，其余全当进度行。
   * 返回本程识别到的 intent（resume 续程也会重发 route_decision，仍为 mining）。
   */
  const consume = useCallback(
    async (stream: AsyncGenerator<SseEvent>, knownIntent: Intent | null = null) => {
      // 当前意图决定 *_token 追加到哪个气泡 + done 后拉哪种产物。
      // 首程靠 route_decision 得到；resume 续程后端不重发 route_decision，
      // 由调用方按用户选择传入 knownIntent（pick 的意图 / missing_target 恒为 mining）。
      let intent: Intent | null = knownIntent
      // 本程是否被 clarify(重来)或 interrupt(暂停)打断：是则「还没有结果」，
      // done 时不拉产物。否则 mining 即使信息不足(needs_clarify)也会误拉 /mining/model → 404。
      let interrupted = false
      // 流式气泡的“打开中”id：来一条 token 就追加，切 stage/结束才关
      let aiId: string | null = null
      let reportId: string | null = null
      let codeId: string | null = null
      let codeStage: string | null = null
      // 思考气泡（对接文档 3.1）：think 碎片追加到同一气泡，think_done 收束
      let thinkId: string | null = null
      // 历史状态判定用的信号（见流结束后的判定）
      let sawDone = false
      let sawError = false
      let sawRouteError = false
      let failedHard = false
      // 产物是否真拿到了：「已完成」必须等于「点开有东西」，不能只看收没收到 done
      let productOk = false
      let sawScriptResult = false
      let lastEvent = ''
      let lastEventAt = new Date().toISOString()
      const diagnostic = () => `thread_id=${threadIdRef.current ?? ''}; last_event=${lastEvent}; time=${lastEventAt}`

      const appendTo = (kind: 'ai' | 'report' | 'code' | 'think', id: string, chunk: string) => {
        patchLast(
          (m) => m.kind === kind && m.id === id,
          (m) => (m.kind === kind ? ({ ...m, text: m.text + chunk } as ChatMessage) : m),
        )
      }

      // think：意图识别阶段的思考碎片，追加到同一个思考气泡
      const appendThink = (data: any) => {
        const chunk = data.content ?? ''
        if (!chunk) return
        if (!thinkId) {
          thinkId = nextId()
          push({ id: thinkId, kind: 'think', stage: (data.stage ?? 'route') as string, text: '', streaming: true })
        }
        appendTo('think', thinkId, chunk)
      }

      // think_done：收束思考气泡（关掉打字机，前端自动折叠）。
      // 关键：先把 id 存进 const 再置空 thinkId——patchLast 内部的 setMessages 是异步的，
      // 谓词若直接引用可变的 thinkId，等 React 执行时 thinkId 已被下面置成 null，匹配不到→永远不收束。
      const closeThink = () => {
        if (thinkId) {
          const id = thinkId
          patchLast(
            (m) => m.kind === 'think' && m.id === id,
            (m) => (m.kind === 'think' ? { ...m, streaming: false } : m),
          )
          thinkId = null
        }
      }

      // *_token：文档 4.1 三种 token 共用一套逻辑，按 type 决定追加到哪个气泡
      const appendStream = (data: any) => {
        const chunk = data.content ?? ''
        if (!chunk) return
        // 代码流：带 stage，切 stage 就新开一个代码块
        if (data.type === 'code_token') {
          if (!codeId || codeStage !== data.stage) {
            const stage = (data.stage ?? '') as string
            codeId = nextId()
            codeStage = stage
            push({ id: codeId, kind: 'code', stage, text: '', streaming: true })
          }
          appendTo('code', codeId, chunk)
          return
        }
        // 报告流：analysis 的正文
        if (data.type === 'report_token') {
          if (!reportId) {
            reportId = nextId()
            push({ id: reportId, kind: 'report', text: '', streaming: true })
          }
          appendTo('report', reportId, chunk)
          return
        }
        // 聊天流
        if (!aiId) {
          aiId = nextId()
          push({ id: aiId, kind: 'ai', text: '', streaming: true })
        }
        appendTo('ai', aiId, chunk)
      }

      // 收束所有流式气泡。同 closeThink：谓词必须捕获 id 的当前值（存进 const），
      // 不能直接引用可变的 aiId/reportId/... —— setMessages 异步执行时它们已被置 null，会匹配失败。
      const closeStreams = () => {
        if (aiId) { const id = aiId; patchLast((m) => m.kind === 'ai' && m.id === id, (m) => (m.kind === 'ai' ? { ...m, streaming: false, text: m.text || tr("(空回复)") } : m)) }
        if (reportId) { const id = reportId; patchLast((m) => m.kind === 'report' && m.id === id, (m) => (m.kind === 'report' ? { ...m, streaming: false } : m)) }
        if (codeId) { const id = codeId; patchLast((m) => m.kind === 'code' && m.id === id, (m) => (m.kind === 'code' ? { ...m, streaming: false } : m)) }
        if (thinkId) { const id = thinkId; patchLast((m) => m.kind === 'think' && m.id === id, (m) => (m.kind === 'think' ? { ...m, streaming: false } : m)) }
        aiId = null
        reportId = null
        codeId = null
        codeStage = null
        thinkId = null
      }

      // 通用助手：call_id → 合成气泡的消息 id（tool_call 先到，tool_result 来了原地更新）
      const callMsg = new Map<string, string>()

      const progressLine = (data: any) => {
        const txt = data.message ?? data.progress ?? ''
        // 带 kind 的是通用助手的分板块进度（对接文档 10-14 第八节）；不带的照旧是进度行
        if (typeof data.kind === 'string' && ACTIVITY_KINDS.has(data.kind)) {
          activityLine(data.kind as ActivityKind, txt, data.detail ?? {})
          return
        }
        if (txt) push({ id: nextId(), kind: 'step', text: txt })
      }

      const activityLine = (activity: ActivityKind, text: string, d: any) => {
        const callId = typeof d.call_id === 'string' && d.call_id ? (d.call_id as string) : undefined
        if (d.type === 'tool_call') {
          const id = nextId()
          if (callId) callMsg.set(callId, id)
          push({ id, kind: 'activity', activity, text, callId, tool: d.tool, args: d.args_digest ?? '', status: 'running' })
          return
        }
        if (d.type === 'tool_result') {
          const rejected = d.digest === '用户拒绝'
          const status = rejected ? 'skipped' : d.ok ? 'done' : 'failed'
          // 本程里找不到时再去已有消息里找：等确认的那次调用，结果在 resume 续程里才到
          const known =
            (callId && callMsg.get(callId)) ||
            (callId &&
              messagesRef.current.find((m) => m.kind === 'activity' && m.callId === callId && !m.result)?.id) ||
            undefined
          if (known) {
            // 合成到同一个气泡。板块沿用 tool_call 那条的（被拒绝时后端会把 kind 改成 think）
            patchLast(
              (m) => m.kind === 'activity' && m.id === known,
              (m) => (m.kind === 'activity' ? { ...m, status, result: d.digest ?? '' } : m),
            )
            return
          }
          push({ id: nextId(), kind: 'activity', activity, text, callId, tool: d.tool, result: d.digest ?? '', status })
          return
        }
        if (d.type === 'todos') {
          push({ id: nextId(), kind: 'activity', activity: 'plan', text, status: 'info', todos: (d.todos ?? []) as TodoItem[] })
          return
        }
        if (d.type === 'verification') {
          push({ id: nextId(), kind: 'activity', activity: 'verify', text, status: 'info', passed: !!d.passed })
          return
        }
        if (d.type === 'gate_reject') {
          push({ id: nextId(), kind: 'activity', activity: 'think', text, tool: d.tool, status: 'blocked' })
          return
        }
        if (text) push({ id: nextId(), kind: 'activity', activity, text, status: 'info' })
      }

      // 流结束还没等到结果的调用不能一直转圈：停在确认卡片 → 待确认（resume 后原地更新）；
      // 其余（断流、出错）→ 未完成
      const settleRunning = () => {
        if (callMsg.size === 0) return
        const ids = new Set(callMsg.values())
        callMsg.clear()
        const next = interrupted ? 'waiting' : 'stopped'
        setMessages((prev) =>
          prev.some((m) => m.kind === 'activity' && m.status === 'running' && ids.has(m.id))
            ? prev.map((m) =>
                m.kind === 'activity' && m.status === 'running' && ids.has(m.id) ? { ...m, status: next } : m,
              )
            : prev,
        )
      }

      try {
        for await (const evt of stream) {
          lastEvent = evt.event
          lastEventAt = new Date().toISOString()
          const p = evt.data
          switch (evt.event) {
            case 'metadata':
              if (p.thread_id) {
                threadIdRef.current = p.thread_id
                setRunningThreadId(p.thread_id)
                // 首程：本任务开录，先写一条 unfinished —— 中途关窗格就如实停在这个状态
                const first = pendingFirstRef.current
                if (!p.resumed && first) {
                  pendingFirstRef.current = null
                  tasksRef.current.push({
                    threadId: p.thread_id,
                    firstMsgId: first.id,
                    question: first.question,
                    createdAt: first.createdAt,
                    // /general 首程不发 route_decision，意图在发送时就定了
                    intent: first.intent ?? '',
                  })
                }
                if (tasksRef.current.some((t) => t.threadId === p.thread_id)) {
                  requestSave(p.thread_id, 'unfinished')
                }
              }
              break
            case 'think':
              // 思考碎片：追加到同一个思考气泡（对接文档 3.1a）
              appendThink(p)
              break
            case 'think_done':
              // 思考结束，收束气泡；紧接着会来 route_decision
              closeThink()
              break
            case 'route_decision':
              // 兜底：万一没收到 think_done 就先来了决策，也把思考气泡收束
              closeThink()
              intent = (p.intent as Intent) ?? 'chat'
              {
                const task = tasksRef.current.find((t) => t.threadId === threadIdRef.current)
                if (task) task.intent = intent
              }
              break
            case 'chat_token':
            case 'report_token':
            case 'code_token':
              appendStream({ ...p, type: evt.event })
              break
            case 'code_done':
              if (codeId) {
                const id = codeId
                patchLast((m) => m.kind === 'code' && m.id === id, (m) => (m.kind === 'code' ? { ...m, streaming: false } : m))
                codeId = null
                codeStage = null
              }
              break
            case 'clarify':
              // 重来：什么都没跑，用户补充后重发完整 /route。本程无产物可拉。
              // 收束思考气泡：clarify 后本程结束，不会再来 think_done。
              closeThink()
              interrupted = true
              push({ id: nextId(), kind: 'clarify', question: p.question ?? '', reasoning: p.reasoning })
              break
            case 'interrupt': {
              // 建模缺预测列，后端暂停等交互（对接文档 6）。落成一张可确认/改列的卡片，
              // 用户操作后走 resume。thread_id 以事件里的为准（resume 时必须原样带回）。
              const tid = (p.thread_id as string) ?? threadIdRef.current ?? ''
              if (tid) threadIdRef.current = tid
              // 收束思考气泡：中断后本程停在断点，resume 续程不会重跑 route_node，
              // 永远不再发 think_done，不收束思考气泡会一直卡在“思考中”。
              closeThink()
              // 暂停等交互：训练停在断点，本程无产物可拉，等 resume 续程结束再拉。
              interrupted = true
              push({
                id: nextId(),
                kind: 'interrupt',
                interruptKind: (p.kind as string) ?? 'missing_target',
                question: (p.question as string) ?? '',
                threadId: tid,
                answered: false,
                // ambiguous_intent / review_choice 共用：选项按钮（一律按数组顺序渲染）
                options: (p.options as InterruptOption[]) ?? [],
                // missing_target 专用：推测列 + 可选列
                guessedColumn: (p.guessed_column as string) ?? '',
                availableColumns: (p.available_columns as string[]) ?? [],
                // confirm_requirement 专用：结构化需求理解，供用户逐条核对
                summary: (p.summary as ScriptRequirement) ?? undefined,
                // review_choice 专用：终审打分/门槛/问题，让用户看懂为什么要重做
                score: typeof p.score === 'number' ? (p.score as number) : undefined,
                passScore: typeof p.pass_score === 'number' ? (p.pass_score as number) : undefined,
                issues: (p.issues as string[]) ?? [],
                // viz_skill_compare 专用：对比材料。管理页自己消费插入流，
                // 这里也收下，免得这条 interrupt 万一落到聊天时退化成缺预测列卡片。
                slot: (p.slot as string) ?? undefined,
                chartTypes: (p.chart_types as string[]) ?? undefined,
                existingExcerpt: (p.existing_excerpt as string) ?? undefined,
                incomingExcerpt: (p.incoming_excerpt as string) ?? undefined,
                lineage: (p.lineage as string[]) ?? undefined,
                lineageWarning: (p.lineage_warning as string) ?? undefined,
                // pick_sheet 专用：倒计时秒数
                autoConfirmSeconds:
                  typeof p.auto_confirm_seconds === 'number' ? (p.auto_confirm_seconds as number) : undefined,
              })
              break
            }
            case 'review_refined':
              // 用户给 review_choice 附了意见时的回执（对接文档 6.2d）。
              // 必须单独渲染：用户写了一段意见却看不到任何回应，会以为被吞了。
              push({
                id: nextId(),
                kind: 'review_refined',
                target: (p.target as string) ?? '',
                switched: !!p.switched,
                suggestion: (p.suggestion as string) ?? '',
                message: (p.message as string) ?? '',
              })
              break
            // ===== script 专属事件（对接文档 3.9）=====
            case 'script_intake_done':
              // 需求已结构化。紧接着就会来 confirm_requirement 中断把同样内容摊开让用户核对，
              // 所以这里只落一行进度，不重复渲染 steps（避免同样的内容连着出现两遍）。
              push({
                id: nextId(),
                kind: 'step',
                text: p.message || tr("需求已整理：{0}", p.script_name ?? ''),
              })
              break
            case 'lessons_consulted':
              // 三套子智能体共用：查阅历史经验的结果。0 条也要说一句，
              // 否则用户会以为「没查」（9-17 真机脚本两次 lessons=0 就是这样）。
              // 不展开教训正文 —— 那是给模型的。
              push({
                id: nextId(),
                kind: 'step',
                text: (p.message as string)
                  || (typeof p.total === 'number' && p.total > 0
                    ? tr("已查阅 {0} 条历史教训", p.total)
                    : tr("目前暂时没有可借鉴的历史经验")),
              })
              break
            case 'skill_generated': {
              // 脚本模板就绪。revised=true 说明上一版反复失败后重做过模板，值得让用户看见。
              // 教训条数改由 lessons_consulted 单独播报，这里不再夹 lessons_used，避免两行重复。
              const bits = [p.skill_name && tr("模板 {0}", p.skill_name), p.revised && tr("（已重做）")]
              push({
                id: nextId(),
                kind: 'step',
                text: bits.filter(Boolean).join('') || tr("脚本模板就绪"),
              })
              break
            }
            case 'model_kind_selected': {
              // 训练选了哪种模型（对接文档 10-22 摘要）。★ 不是预测侧的 model_selected，别合并。
              // 用户点名但不是推荐项时补一句推荐，让他知道还有别的选择（后端不拦，照用户的来）
              // 后端 message 是人话，优先用；没有才自己拼。推荐理由已在 think(stage=model_select) 里说过
              const label = (p.label as string) || (p.model_kind as string) || ''
              push({
                id: nextId(),
                kind: 'step',
                text: (p.message as string) || tr("本次训练使用：{0}{1}", label, p.named_by_user ? '（按你的指定）' : ''),
              })
              break
            }
            case 'script_verified':
              // 三遍验证结论：文档说这是用户判断脚本靠不靠谱的主要依据，单独渲染成卡片
              push({
                id: nextId(),
                kind: 'script_verified',
                allPassed: !!p.all_passed,
                cases: (p.cases ?? []) as ScriptVerifyCase[],
                outputFiles: (p.output_files ?? []) as string[],
                message: (p.message as string) ?? '',
                resultOk: typeof p.result_ok === 'boolean' ? (p.result_ok as boolean) : undefined,
                resultSheets: (p.result_sheets ?? undefined) as ResultSheet[] | undefined,
              })
              break
            case 'script_delivered': {
              // 交付完成。事件里已带 zip/script URL，立刻渲染下载卡片（文档 8.4），
              // readme_text 稍后由 done 阶段的 GET 补上。
              const tid = (p.thread_id as string) ?? threadIdRef.current ?? ''
              sawScriptResult = true
              const resultXlsx = toAbsUrl(p.result_xlsx as string)
              // 结果表自动插进当前工作簿：用户要的就是这张表，不再让他多点一下。
              // 只在实时交付时插一次——历史回放不走 consume，不会重复插。
              const autoInsert = !!resultXlsx && canInsertSheets()
              const resultMsgId = nextId()
              push({
                id: resultMsgId,
                kind: 'script_result',
                threadId: tid,
                // ★ 必须补绝对 URL：事件里给的是 /output/... 相对路径，
                // 在插件里会解析到本机静态服务(33448)而不是后端服务，
                // 那边没有 /output → 404 → WebView2 报 ServerBadContent（下载失败）
                zip: toAbsUrl(p.zip as string),
                script: toAbsUrl(p.script as string),
                results: ((p.results ?? []) as string[]).map(toAbsUrl),
                resultCount: (p.result_count as number) ?? 0,
                degraded: !!p.degraded,
                degradedNote: (p.degraded_note as string) ?? '',
                zipFailed: !!p.zip_failed,
                message: (p.message as string) ?? '',
                // ★ 主交付物（09-28）：一个结果 xlsx，按它的 sheet 插进当前工作簿
                resultXlsx,
                resultSheets: (p.result_sheets ?? []) as ResultSheet[],
                sourceSheet: (p.source_sheet as string) ?? '',
                autoInsert: autoInsert ? { status: 'pending' } : undefined,
              })
              if (autoInsert) {
                // 让出一帧先把卡片（「正在插入」）画出来：插入是同步桥接调用，
                // 下载 + Excel 打开复制要占住页面线程一两秒
                setTimeout(() => {
                  const r = insertResultSheets(resultXlsx)
                  patchLast(
                    (m) => m.kind === 'script_result' && m.id === resultMsgId,
                    (m) =>
                      m.kind === 'script_result'
                        ? {
                            ...m,
                            autoInsert:
                              'sheets' in r
                                ? { status: 'ok', sheets: r.sheets }
                                : { status: 'error', error: r.error },
                          }
                        : m,
                  )
                }, 30)
              }
              break
            }
            case 'screenshot':
              push({ id: nextId(), kind: 'shot', stage: p.stage, base64: p.data })
              break
            case 'visual_review':
              push({
                id: nextId(),
                kind: 'review',
                reviewStatus: p.result?.review_status === 'completed' || p.result?.review_status === 'unavailable'
                  ? p.result.review_status : p.result?.review_status === undefined ? undefined : 'unknown',
                stage: p.stage,
                passed: !!p.result?.passed,
                score: p.result?.score ?? 0,
                issues: p.result?.issues ?? [],
              })
              break
            case 'dashboard_ready':
              // 同样补绝对 URL（toAbsUrl 对已是 http 的原样返回，所以两种都安全）：
              // 仪表盘 url 若是相对路径，在插件里会指到本机静态服务而不是后端
              // 带上 threadId：打开时按它现取地址（后端会回收再拉起，端口会变）
              push({
                id: nextId(),
                kind: 'dashboard',
                url: toAbsUrl(p.url as string),
                threadId: threadIdRef.current ?? undefined,
              })
              break
            case 'chat_done':
              closeStreams()
              break
            case 'status':
              // 节点完成心跳，暂不展示
              break
            case 'error':
              sawError = true
              // /route 的终止异常用 { error }。分析和训练节点的 { type, message }
              // 可能是可重试的步骤失败，保留在过程里，任务状态再检查实际交付。
              if (typeof p.error === 'string' && !p.message) sawRouteError = true
              push({ id: nextId(), kind: 'step', text: p.message || p.error || tr("未知错误"), error: true })
              break
            case 'done':
              sawDone = true
              closeStreams()
              // 被 clarify/interrupt 打断的本程还没有产物，拉了必 404（就是「训练结果拉取失败」误报的来源）。
              // 只有真正跑到底才按意图拉产物：analysis→报告视图，mining→训练结果消息。
              if (!interrupted && !sawRouteError && (p.thread_id || threadIdRef.current) && intent === 'analysis') {
                productOk = (await loadReport(p.thread_id || threadIdRef.current)) !== null
              } else if (!interrupted && !sawRouteError && (p.thread_id || threadIdRef.current) && intent === 'mining') {
                productOk = await loadModelResult(p.thread_id || threadIdRef.current)
              } else if (!interrupted && p.thread_id && intent === 'script') {
                // 交付卡片在 script_delivered 时就渲染好了，这里只补 readme 全文
                await attachScriptReadme(p.thread_id)
              }
              break
            default:
              // 未识别 event（含降级的 kpi_cards/selectbox、里程碑/评审/告警）一律当进度行
              progressLine(p)
              break
          }
        }
      } catch (e) {
        const msg = (e as Error).message
        if (msg.startsWith(`${SETTINGS_REQUIRED}|`)) {
          // 模型没配：后端给的就是人话，附「去设置」按钮
          push({ id: nextId(), kind: 'step', text: msg.slice(SETTINGS_REQUIRED.length + 1), error: true, action: 'settings' })
          failedHard = true
        } else {
          // 裸 message 直接给用户看基本都是天书（"Failed to fetch"），已知情况翻成人话
          const text =
            msg === 'RESUME_EXPIRED'
              ? // 409 的两个来源：后端重启过，或刚在配置中心改了模型（后端重建智能体会清掉等待中的任务）
                tr("这个等待确认的任务已失效（后端重启过或刚改过模型配置），请重新发起。")
              : msg === BACKEND_DOWN
                ? tr("连不上分析后端。请确认后端已启动；若刚重启过后端，关闭再打开一次任务窗格即可。")
                : tr('连接已中断，请检查后端后重新发起任务。')
          // Do not copy request headers, keys or raw provider exceptions into persistent history.
          push({ id: nextId(), kind: 'step', text, detail: diagnostic(), error: true })
          failedHard = true
        }
      }

      closeStreams()
      settleRunning()
      if (!sawDone && !interrupted && !failedHard) {
        push({ id: nextId(), kind: 'step', text: tr('连接已中断，请检查后端后重新发起任务。'), detail: diagnostic(), error: true })
        failedHard = true
      }

      const taskFailed = failedHard || (intent === 'analysis' || intent === 'mining' ? sawRouteError : sawError)
      const analysisCompleted = sawDone && !interrupted && !taskFailed && productOk
      // 历史状态：决定后端有没有产物。
      //  - 流异常断开 → failed
      //  - clarify / interrupt → interrupted（没产物；resume 会过期，历史里也不能续跑）
      //  - 没收到 done 流就结束了 → failed（后端中途没了）
      //  - 有产物的意图：产物真拿到了才算 done，免得历史里「已完成」点开 404
      //  - 没产物的意图（chat / predict / general）：没报错即 done
      const tid = threadIdRef.current
      if (tid && tasksRef.current.some((t) => t.threadId === tid)) {
        let status: HistoryStatus
        if (taskFailed) status = 'failed'
        else if (interrupted) status = 'interrupted'
        else if (!sawDone) status = 'failed'
        else if (intent === 'analysis') status = analysisCompleted ? 'done' : 'failed'
        else if (intent === 'mining') status = productOk ? 'done' : 'failed'
        else if (intent === 'script') status = sawScriptResult ? 'done' : 'failed'
        else status = 'done'
        requestSave(tid, status)
      }
      setRunningThreadId(null)
      // 被 clarify/interrupt 打断的本程还没有产物——返回 null，避免上层据 intent 跳到
      // 尚未生成的报告页（ambiguous_intent 首程已发过 route_decision=analysis，
      // 若原样返回 intent 会误跳报告页）。真正的产物在 resume 续程结束后才拉。
      if (intent === 'analysis') return analysisCompleted ? intent : null
      if (intent === 'mining' && !productOk) return null
      return interrupted || taskFailed || !sawDone ? null : intent
    },
    [loadReport, loadModelResult, attachScriptReadme, patchLast, push, requestSave],
  )

  /**
   * 统一发送：文字 + 可选文件 → POST /route。首程。
   */
  const send = useCallback(
    async (text: string, file?: File | null, targetColumn?: string, mode: ChatMode = 'route', workDir = '') => {
      setBusy(true)
      threadIdRef.current = null
      if (file) lastFileRef.current = file
      const question = text || (file ? tr("分析文件: {0}", file.name) : '')
      if (mode === 'general') {
        // 通用助手：没有 route_decision，意图由前端定。done 时不拉任何产物（文档 10-14 三）
        const id = nextId()
        pendingFirstRef.current = { id, question, createdAt: Date.now(), intent: 'general' }
        push({ id, kind: 'user', text: question })
        // 带上会话 id：同一会话里能接着上一轮说；点「新聊天」换 id 后就是独立任务
        const intent = await consume(streamGeneral(text, file, sessionIdRef.current, workDir), 'general')
        setBusy(false)
        return intent
      }
      const id = nextId()
      // 任务起点：等 metadata 带来 thread_id 再正式开录
      pendingFirstRef.current = { id, question, createdAt: Date.now() }
      push({ id, kind: 'user', text: question })
      const intent = await consume(streamRoute(text, file, targetColumn))
      setBusy(false)
      return intent
    },
    [consume, push],
  )

  /**
   * 对建模中断的答复（对接文档 6.2）：带 thread_id + resume_value 续跑，不重传文件。
   * 答复后把对应的 interrupt 卡片标记为已处理（锁按钮），并回显用户选择。
   */
  const resume = useCallback(
    async (interruptId: string, threadId: string, value: ResumeValue) => {
      // 被答复的那张卡片：既要锁定，也要据它的 kind 决定回显文案和续程意图。
      // 用 find 而不是在 patchLast 里顺手取——patchLast 是异步 setState，拿不到返回值。
      const card = messagesRef.current.find(
        (m): m is Extract<ChatMessage, { kind: 'interrupt' }> =>
          m.kind === 'interrupt' && m.id === interruptId,
      )
      // 锁定该中断卡片，避免重复 resume
      patchLast(
        (m) => m.kind === 'interrupt' && m.id === interruptId,
        (m) => (m.kind === 'interrupt' ? { ...m, answered: true } : m),
      )

      // 回显文案。pick 的 label 从卡片的 options 里查——options 是动态的
      // （ambiguous_intent 2~4 项、review_choice 固定 2 项），硬编码文案会显示错。
      const labelOf = (v: string) => card?.options.find((o) => o.value === v)?.label ?? v
      // 两种 action 都能附意见，回显时缀在后面，让用户看到自己提的话进去了
      const withFb = (s: string, fb?: string) => (fb ? tr("{0}｜补充：{1}", s, fb) : s)

      let echo: string
      switch (value.action) {
        case 'pick':
          // pick 三种形态：ambiguous_intent 带 intent、review_choice 带 target、
          // viz_skill_compare 带 value。靠字段在不在区分，不能写成 else 默认 intent。
          echo =
            'target' in value
              ? withFb(tr("改选：{0}", labelOf(value.target)), value.feedback)
              : 'intent' in value
                ? tr("选择：{0}", labelOf(value.intent))
                : 'sheet' in value
                  ? tr("处理 sheet：{0}", value.sheet)
                  : card?.interruptKind === 'general_tool_approve'
                    ? value.value === 'approve'
                      ? tr("批准执行")
                      : tr("已拒绝")
                    : tr("选择：{0}", labelOf(value.value))
          break
        case 'confirm':
          // confirm 被三种 kind 共用，语义各不相同
          echo =
            card?.interruptKind === 'general_tool_approve'
              ? tr("批准执行")
              : card?.interruptKind === 'pick_sheet'
              ? tr("处理 sheet：{0}", card.options[0]?.value ?? '推荐项')
              : card?.interruptKind === 'confirm_requirement'
              ? tr("确认需求理解无误，开始写脚本")
              : card?.interruptKind === 'review_choice'
                ? withFb(tr("按建议重做：{0}", labelOf(card.options[0]?.value ?? '')), value.feedback)
                : tr("确认使用推测的预测列")
          break
        case 'edit':
          echo = tr("改用预测列：{0}", value.column)
          break
        case 'revise':
          echo = tr("需求要改：{0}", value.feedback)
          break
        case 'original':
          echo = tr("保留原版")
          break
        case 'new':
          echo = tr("用新版覆盖基座")
          break
      }
      push({ id: nextId(), kind: 'user', text: echo })
      setBusy(true)

      // resume 续程后端不重发 route_decision，这里据【卡片的 kind】告知 consume 本程意图。
      //
      // ★ 必须以 kind 为准、不能以 action 为准：confirm 被三种 kind 共用、pick 被两种共用，
      //   只看 action 会认错意图，done 时去拉错的产物接口（必 404）。
      //   踩过的原型：脚本确认被当成 mining 去拉 /mining/model。
      let knownIntent: Intent
      switch (card?.interruptKind) {
        case 'confirm_requirement':
        case 'pick_sheet':
          // 选 sheet 之后续程紧接着是 script_intake + confirm_requirement，仍是脚本
          knownIntent = 'script'
          break
        case 'review_choice':
          // 终审二选一：续程是重做图表/排版，跑完仍是一次完整的 analysis 交付
          knownIntent = 'analysis'
          break
        case 'ambiguous_intent':
          // 这一种的 pick 带的就是意图本身
          knownIntent = value.action === 'pick' && 'intent' in value ? (value.intent as Intent) : 'analysis'
          break
        case 'general_tool_approve':
          // 通用助手确认卡片（文档 10-14 四）：按 chat 处理，done 时不拉产物。
          // 不用 'general'：续程跑完就是一段总结，和闲聊回复走同一条路
          knownIntent = 'chat'
          break
        case 'viz_skill_compare':
          // 图基工坊续程：不拉分析/训练产物。正常应在管理页消费，这里只作兜底。
          knownIntent = 'chat'
          break
        default:
          // missing_target（缺预测列）→ 训练续跑
          knownIntent = 'mining'
          break
      }
      const intent = await consume(streamResume(threadId, value), knownIntent)
      setBusy(false)
      return intent
    },
    [consume, patchLast, push],
  )

  /**
   * 「新聊天」：清空会话，回到空态。
   *
   * ★ 局限：analysisApi 的 streamRoute/streamResume 没有 AbortController，
   *   所以本函数【掐不断正在跑的 SSE 流】——若在 busy 时清空，晚到的事件仍会
   *   push 进"新"会话，看起来像凭空冒出上一轮的进度。
   *   规避：调用方（Sidebar 的「新聊天」入口）在 busy 时禁用该按钮。
   *   要真正支持中途中断，得给 analysisApi 加 signal 参数（改接口契约，另开一轮）。
   */
  const reset = useCallback(() => {
    setMessages([])
    setReport(null)
    threadIdRef.current = null
    lastFileRef.current = null
    // 新会话：换 sessionId，旧任务的录制到此为止（已写的记录留在后端）
    sessionIdRef.current = newSessionId()
    tasksRef.current = []
    pendingFirstRef.current = null
    pendingSavesRef.current.clear()
  }, [])

  return {
    messages,
    busy,
    report,
    send,
    resume,
    reset,
    hasReport: report !== null,
    runningThreadId,
  }
}
