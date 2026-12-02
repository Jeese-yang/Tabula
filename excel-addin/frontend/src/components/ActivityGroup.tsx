import { tr } from '../services/i18n'
import { useState } from 'react'
import type { ReactNode } from 'react'
import type { ActivityKind, ActivityMessage, TodoItem } from '../types'

/**
 * 通用助手的工作过程（对接文档 10-14 第八节 progress.kind）。
 *
 * 相邻的 activity 消息合成一条竖向时间线：左侧板块图标串成一根线，
 * 右侧一行标题；工具调用可点开看参数和结果。think 是一句话、plan 是清单、verify 是结论。
 * 分组只在渲染时临时合并，不改底层消息。
 */

const KIND_LABEL: Record<ActivityKind, string> = {
  think: '思考',
  plan: '计划',
  read: '读取',
  write: '写入',
  run: '执行',
  web: '联网',
  verify: '验证',
}

/** 已知工具的人话动作；MCP 工具按名字原样显示 */
const TOOL_VERB: Record<string, string> = {
  ls: '查看目录',
  read_file: '读取文件',
  glob: '查找文件',
  grep: '搜索内容',
  read_document: '读取文档',
  check_code: '语法检查',
  write_file: '新建文件',
  edit_file: '修改文件',
  execute: '执行命令',
  web_search: '联网搜索',
  remember: '记住偏好',
  submit_deliverable: '提交交付',
}

/** 参数里最能说明"对谁做"的那一项，按优先级取 */
const TARGET_KEYS = ['command', 'file_path', 'path', 'query', 'url', 'pattern', 'element', 'text', 'content']

/** args_digest 可能被截断成不合法的 JSON：先整段解析，不行再用正则捞字段 */
function targetOf(args?: string): string {
  if (!args) return ''
  try {
    const o = JSON.parse(args)
    if (o && typeof o === 'object') {
      for (const k of TARGET_KEYS) {
        const v = (o as Record<string, unknown>)[k]
        if (typeof v === 'string' && v) return v
      }
    }
    return ''
  } catch {
    for (const k of TARGET_KEYS) {
      const m = args.match(new RegExp(`"${k}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)`))
      if (m && m[1]) return m[1].replace(/\\n/g, ' ').replace(/\\"/g, '"').replace(/\\\\/g, '\\')
    }
    return ''
  }
}

function toolTitle(m: ActivityMessage): string {
  const tool = m.tool ?? ''
  if (TOOL_VERB[tool]) return tr(TOOL_VERB[tool])
  // playwright_browser_navigate → browser navigate；其余 MCP 工具保留原名
  return tool.replace(/^[a-z0-9-]+_(browser_)/i, '$1').replace(/_/g, ' ') || tr(KIND_LABEL[m.activity])
}

const STATUS_LABEL: Partial<Record<ActivityMessage['status'], string>> = {
  failed: '失败',
  skipped: '已跳过',
  blocked: '已拦下',
  waiting: '待确认',
  stopped: '未完成',
}

export function KindIcon({ kind }: { kind: ActivityKind }) {
  const p = { viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', strokeWidth: 1.4, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const }
  switch (kind) {
    case 'think':
      return (
        <svg {...p}>
          <path d="M8 2.5v1.2M8 12.3v1.2M2.5 8h1.2M12.3 8h1.2M4.1 4.1l.85.85M11.05 11.05l.85.85M4.1 11.9l.85-.85M11.05 4.95l.85-.85" />
          <circle cx="8" cy="8" r="2" />
        </svg>
      )
    case 'plan':
      return (
        <svg {...p}>
          <path d="M2.5 4.5l1 1 2-2M2.5 10.5l1 1 2-2M8 4.5h5.5M8 10.5h5.5" />
        </svg>
      )
    case 'read':
      return (
        <svg {...p}>
          <path d="M4 1.8h5l3 3v9.4H4z" />
          <path d="M9 1.8v3h3M6 8.5h4M6 11h4" />
        </svg>
      )
    case 'write':
      return (
        <svg {...p}>
          <path d="M10.5 2.5l3 3-7.5 7.5H3v-3z" />
          <path d="M9 4l3 3" />
        </svg>
      )
    case 'run':
      return (
        <svg {...p}>
          <rect x="1.8" y="2.8" width="12.4" height="10.4" rx="2" />
          <path d="M4.5 6.5L6.5 8l-2 1.5M8 10h3" />
        </svg>
      )
    case 'web':
      return (
        <svg {...p}>
          <circle cx="8" cy="8" r="6" />
          <path d="M2 8h12M8 2c1.7 1.7 2.5 3.7 2.5 6S9.7 12.3 8 14C6.3 12.3 5.5 10.3 5.5 8S6.3 3.7 8 2z" />
        </svg>
      )
    case 'verify':
      return (
        <svg {...p}>
          <path d="M8 1.8l5 2v4c0 3-2.2 5.3-5 6.4-2.8-1.1-5-3.4-5-6.4v-4z" />
          <path d="M5.6 8.1l1.7 1.7 3.2-3.3" />
        </svg>
      )
  }
}

function StatusMark({ status, passed }: { status: ActivityMessage['status']; passed?: boolean }) {
  if (status === 'running') return <span className="act-spin" aria-label={tr("进行中")} />
  if (status === 'info' && passed === undefined) return null
  const ok = status === 'done' || (status === 'info' && passed)
  if (ok)
    return (
      <svg className="act-mark ok" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-label={tr("完成")}>
        <path d="M3.5 8.5l3 3 6-6.5" />
      </svg>
    )
  return <span className={`act-tag ${status === 'failed' || status === 'info' ? 'bad' : 'muted'}`}>{status === 'info' ? tr("未通过") : tr(STATUS_LABEL[status] ?? status)}</span>
}

function PlanList({ todos }: { todos: TodoItem[] }) {
  const done = todos.filter((t) => t.status === 'completed').length
  return (
    <div className="act-plan">
      <div className="act-plan-meta">
        {done}/{todos.length} {tr("已完成")}</div>
      <ul>
        {todos.map((t, i) => (
          <li key={i} className={`act-todo ${t.status}`}>
            <span className="act-todo-box" aria-hidden>
              {t.status === 'completed' && (
                <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
                  <path d="M4 8.5l2.5 2.5L12 5.5" />
                </svg>
              )}
            </span>
            <span className="act-todo-text">{t.content}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** 时间线上的一行 */
function ActivityRow({ msg, last }: { msg: ActivityMessage; last: boolean }) {
  const [open, setOpen] = useState(false)
  const isTool = !!msg.tool && msg.status !== 'blocked' && msg.activity !== 'think'
  const isSkip = msg.status === 'skipped' || msg.status === 'blocked'
  // 被拒绝/拦下时后端把 kind 改成 think，图标沿用 think，但仍是一次"没做成的操作"
  const cls = `act-row k-${msg.activity}${msg.status === 'running' ? ' is-running' : ''}${msg.status === 'failed' ? ' is-failed' : ''}${isSkip ? ' is-skip' : ''}${last ? ' is-last' : ''}`

  let body: ReactNode
  if (msg.activity === 'plan' && msg.todos && msg.todos.length > 0) {
    body = (
      <>
        <div className="act-line">
          <span className="act-title">{tr("更新计划")}</span>
        </div>
        <PlanList todos={msg.todos} />
      </>
    )
  } else if (msg.activity === 'verify' && !msg.tool) {
    // 后端 message 形如"验证通过：读回核对"，冒号后才是方法
    const method = msg.text.replace(/^验证(通过|未通过)[：:]\s*/, '')
    body = (
      <div className="act-line">
        <span className="act-title">{msg.passed ? tr("验证通过") : tr("验证未通过")}</span>
        <span className="act-target plain">{method}</span>
        <StatusMark status={msg.status} passed={msg.passed} />
      </div>
    )
  } else if (isTool) {
    const target = targetOf(msg.args)
    const hasDetail = !!(msg.args || msg.result)
    body = (
      <>
        <button
          type="button"
          className="act-line act-btn"
          onClick={() => hasDetail && setOpen((v) => !v)}
          aria-expanded={hasDetail ? open : undefined}
          disabled={!hasDetail}
        >
          <span className="act-title">{toolTitle(msg)}</span>
          {target && <span className={`act-target${msg.activity === 'run' ? ' code' : ''}`}>{target}</span>}
          <StatusMark status={msg.status} />
          {hasDetail && (
            <span className={`act-chev${open ? ' open' : ''}`} aria-hidden>
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                <path d="M6 4l4 4-4 4" />
              </svg>
            </span>
          )}
        </button>
        {open && (
          <div className="act-detail">
            {msg.args && (
              <>
                <div className="act-detail-k">{tr("参数")}</div>
                <pre>{msg.args}</pre>
              </>
            )}
            {msg.result && (
              <>
                <div className="act-detail-k">{tr("结果")}</div>
                <pre>{msg.result}</pre>
              </>
            )}
          </div>
        )}
      </>
    )
  } else {
    // think：一句话。被拦下/跳过的说明也在这里
    body = (
      <div className="act-line">
        <span className="act-say">{msg.text}</span>
        {isSkip && <StatusMark status={msg.status} />}
      </div>
    )
  }

  return (
    <li className={cls}>
      <span className="act-rail" aria-hidden>
        <span className="act-icon" title={tr(KIND_LABEL[msg.activity])}>
          <KindIcon kind={msg.activity} />
        </span>
      </span>
      <div className="act-body">{body}</div>
    </li>
  )
}

/** 头部摘要：动作次数按板块计（think 不计） */
function summaryOf(items: ActivityMessage[]): string {
  const n = items.filter((m) => m.tool && m.activity !== 'think').length
  const failed = items.filter((m) => m.status === 'failed').length
  const parts = [n > 0 ? tr("{0} 个操作", n) : tr("{0} 步", items.length)]
  if (failed > 0) parts.push(tr("{0} 个失败", failed))
  return parts.join(' · ')
}

export function ActivityGroup({ items, live }: { items: ActivityMessage[]; live?: boolean }) {
  const running = items.some((m) => m.status === 'running')
  // 默认：正在跑 / 还是最后一组时展开，跑完被后面的消息顶上去后收起；用户点过就听用户的
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  const open = userOpen ?? (running || !!live)
  const current = [...items].reverse().find((m) => m.status === 'running')

  return (
    <div className={`act-group${open ? ' open' : ''}`}>
      <button type="button" className="act-head" onClick={() => setUserOpen(!open)} aria-expanded={open}>
        {running ? <span className="act-spin" aria-hidden /> : <span className="act-head-dot" aria-hidden />}
        <span className="act-head-title">{running ? tr("正在处理") : tr("工作过程")}</span>
        <span className="act-head-sub">
          {!open && current ? `${toolTitle(current)} ${targetOf(current.args)}` : summaryOf(items)}
        </span>
        <span className={`act-head-chev${open ? ' open' : ''}`} aria-hidden>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>
      {open && (
        <ol className="act-list">
          {items.map((m, i) => (
            <ActivityRow key={m.id} msg={m} last={i === items.length - 1} />
          ))}
        </ol>
      )}
    </div>
  )
}
