import { tr } from '../services/i18n'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { listHistory } from '../services/analysisApi'
import type { ChatMessage, HistoryHeader } from '../types'
import { displayStatus, fmtGroupTime, groupBySession, STATUS_LABEL } from './historyShared'
import { HistoryIcon, LessonGraphIcon, McpIcon, ModelIcon, NewChatIcon, SearchIcon, SettingsIcon, VizStudioIcon } from './icons'
import { Hint } from './Hint'

/** 抽屉可导航到的视图 id（与 App 的 ViewId 对齐，不含 welcome） */
export type NavViewId = 'chat' | 'report' | 'history' | 'models' | 'skills' | 'vizStudio' | 'mcpStudio' | 'lessons' | 'settings'

interface SidebarProps {
  open: boolean
  onClose: () => void
  /**
   * 当前视图，仅用于高亮。比 NavViewId 宽一档：
   * 'dashboard' 不是抽屉入口（它必须带 url 才有意义，只能从页面内的仪表盘链接进），
   * 但处在该视图时也要能正确传进来——此时没有任何条目高亮，符合预期。
   */
  current: NavViewId | 'dashboard'
  onNavigate: (view: NavViewId) => void
  onNewChat: () => void
  /** 当前会话消息，供搜索用 */
  messages: ChatMessage[]
  /** 跑流中：禁用「新聊天」，避免清空后晚到的事件灌进新会话 */
  busy: boolean
  /** 点抽屉底部历史里的某个任务：打开它的详情 */
  onOpenHistory: (threadId: string) => void
  /** 当前正在跑的任务（历史里显示「进行中」而不是「未完成」） */
  runningThreadId: string | null
  /** 必填配置是否齐全：不齐时配置中心入口带提示点 */
  settingsReady: boolean
}

/** 搜索结果条数上限，防止长会话下抽屉被刷爆 */
const MAX_HITS = 20
/** 命中处前后各截多少字做摘要 */
const SNIPPET_PAD = 40

interface Hit {
  id: string
  /** 展示用的类型标签 */
  label: string
  snippet: string
}

const KIND_LABEL: Record<string, string> = {
  user: '我',
  ai: '助手',
  report: '报告',
  step: '进度',
  activity: '进度',
  clarify: '反问',
}

/**
 * 从一条消息里取可搜索的明文。
 * 只认带明文的几类：user/ai/report/step 取 text，clarify 取 question。
 * 刻意跳过 code（大段代码噪声）、think（思考碎片）和结构化卡片
 * （shot/review/dashboard/mining_result/interrupt）。
 */
function plainTextOf(m: ChatMessage): string | null {
  switch (m.kind) {
    case 'user':
    case 'ai':
    case 'report':
    case 'step':
    case 'activity':
      return m.text
    case 'clarify':
      return m.question
    default:
      return null
  }
}

function buildHits(messages: ChatMessage[], query: string): Hit[] {
  const q = query.trim().toLowerCase()
  if (!q) return []
  const hits: Hit[] = []
  // 从新到旧：最近的消息更可能是用户在找的
  for (let i = messages.length - 1; i >= 0 && hits.length < MAX_HITS; i--) {
    const m = messages[i]
    const text = plainTextOf(m)
    if (!text) continue
    const at = text.toLowerCase().indexOf(q)
    if (at < 0) continue
    const from = Math.max(0, at - SNIPPET_PAD)
    const to = Math.min(text.length, at + q.length + SNIPPET_PAD)
    const snippet = `${from > 0 ? '…' : ''}${text.slice(from, to)}${to < text.length ? '…' : ''}`
    hits.push({ id: m.id, label: tr(KIND_LABEL[m.kind] ?? m.kind), snippet })
  }
  return hits
}

/**
 * 左侧悬浮抽屉导航。
 *
 * 为什么用悬浮而不是推开式分栏：面板最窄 300px，推开后聊天区只剩百余像素没法用。
 * 抽屉宽 min(272px, 86vw)，右侧永远留一条可点关闭的空白。
 *
 * 常挂不卸载，靠 is-open 类名切换——条件渲染的话关闭动画没机会播。
 */
export function Sidebar({
  open,
  onClose,
  current,
  onNavigate,
  onNewChat,
  messages,
  busy,
  onOpenHistory,
  runningThreadId,
  settingsReady,
}: SidebarProps) {
  const [query, setQuery] = useState('')
  const searchRef = useRef<HTMLInputElement>(null)

  // Esc 关闭 + 打开时聚焦搜索框
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    searchRef.current?.focus()
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const hits = useMemo(() => buildHits(messages, query), [messages, query])
  const searching = query.trim() !== ''

  const go = (view: NavViewId) => {
    onNavigate(view)
    onClose()
  }

  return (
    <div className={`drawer-root${open ? ' is-open' : ''}`}>
      <div className="drawer-scrim" onClick={onClose} aria-hidden="true" />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label={tr("导航菜单")}>
        <div className="drawer-search">
          <span className="ds-ico">
            <SearchIcon />
          </span>
          <input
            ref={searchRef}
            type="text"
            placeholder={tr("搜索当前会话消息")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>

        <div className="drawer-scroll">
          {searching ? (
            <div className="ds-results">
              {hits.length === 0 ? (
                <div className="ds-empty">{tr("没有匹配的消息")}</div>
              ) : (
                hits.map((h) => (
                  <button
                    key={h.id}
                    className="ds-hit"
                    onClick={() => {
                      // 本轮只回到对话视图，不滚动定位到该条（需要给 MessageItem
                      // 13 个分支透传 anchorId，留作后续）
                      go('chat')
                    }}
                  >
                    <span className="ds-hit-label">{h.label}</span>
                    <span className="ds-hit-text">{h.snippet}</span>
                  </button>
                ))
              )}
            </div>
          ) : (
            <nav className="drawer-nav">
              <button
                className="dn-item"
                disabled={busy}
                title={busy ? tr("当前任务进行中，结束后可新建") : tr("清空当前会话，重新开始")}
                onClick={() => {
                  onNewChat()
                  go('chat')
                }}
              >
                <span className="dn-ico">
                  <NewChatIcon />
                </span>
                {tr("新聊天")}</button>

              <div className="dn-sep" />

              <button
                className={`dn-item${current === 'models' ? ' is-active' : ''}`}
                onClick={() => go('models')}
              >
                <span className="dn-ico">
                  <ModelIcon />
                </span>
                {tr("查看数据模型")}</button>
              <Hint
                wide
                text={tr("图基工坊把每张图表 skill 跑一遍做可视化验证。这里的增删会影响数据分析智能体挑图、影响仪表盘长什么样，请合理规划。")}
              >
                <button
                  className={`dn-item${current === 'vizStudio' ? ' is-active' : ''}`}
                  onClick={() => go('vizStudio')}
                >
                  <span className="dn-ico">
                    <VizStudioIcon />
                  </span>
                  {tr("图基工坊")}</button>
              </Hint>
              <Hint
                wide
                text={tr("MCP 工坊接入外部工具包（读写本机目录、查 git 仓库……）。新增后自动验证，激活后才给通用助手用。")}
              >
                <button
                  className={`dn-item${current === 'mcpStudio' ? ' is-active' : ''}`}
                  onClick={() => go('mcpStudio')}
                >
                  <span className="dn-ico">
                    <McpIcon />
                  </span>
                  {tr("MCP 工坊")}</button>
              </Hint>
              {/* 图基工坊不是普通导航：动过的基座会改变分析智能体的选图结果，
                  所以入口就要把后果讲清楚，而不是等用户删完才发现仪表盘变了。 */}
              {/* 经验知识库：紧贴在历史记录上面 */}
              <Hint wide text={tr("系统从历次任务里归纳出的经验，以关系图展示。可以查看来源、标为已吸收或停用。")}>
                <button
                  className={`dn-item${current === 'lessons' ? ' is-active' : ''}`}
                  onClick={() => go('lessons')}
                >
                  <span className="dn-ico">
                    <LessonGraphIcon />
                  </span>
                  {tr("经验知识库")}</button>
              </Hint>
              {/* 历史记录紧跟在导航后面、随抽屉一起滚动，不钉在底部 */}
              <DrawerHistory
                open={open}
                active={current === 'history'}
                runningThreadId={runningThreadId}
                onManage={() => go('history')}
                onPick={(tid) => {
                  onOpenHistory(tid)
                  onClose()
                }}
              />
            </nav>
          )}
        </div>

        {/* 配置中心钉在抽屉底部：不随导航/历史滚走，没配好时也总能一眼找到 */}
        <div className="drawer-bottom">
          <button
            className={`dn-item${current === 'settings' ? ' is-active' : ''}`}
            onClick={() => go('settings')}
          >
            <span className="dn-ico">
              <SettingsIcon />
            </span>
            {tr("配置中心")}{!settingsReady && (
              <span className="dn-warn">
                {tr("待配置")}</span>
            )}
          </button>
        </div>
      </aside>
    </div>
  )
}

/**
 * 抽屉里的历史记录（紧跟图基工坊）：整块可折叠，里面按会话（一次「新聊天」）再分组、组也可折叠。
 * 点标题只展开不跳转；点到具体任务才打开详情。删除等批量操作在「管理」进的历史页里。
 *
 * 展开时才拉列表，抽屉每次重新打开也重拉一次（期间可能刚跑完一个任务）。
 */
function DrawerHistory({
  open,
  active,
  runningThreadId,
  onManage,
  onPick,
}: {
  open: boolean
  active: boolean
  runningThreadId: string | null
  onManage: () => void
  onPick: (threadId: string) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const [items, setItems] = useState<HistoryHeader[] | null>(null)
  const [err, setErr] = useState(false)
  // 展开的会话组。默认只展开最近那一组，其余收着，免得一展开就是一长串
  const [openGroups, setOpenGroups] = useState<Set<string> | null>(null)

  const load = useCallback(async () => {
    setErr(false)
    try {
      setItems(await listHistory())
    } catch {
      setErr(true)
    }
  }, [])

  useEffect(() => {
    if (open && expanded) load()
  }, [open, expanded, load])

  const groups = useMemo(() => groupBySession(items ?? []), [items])
  const isGroupOpen = (key: string, idx: number) => (openGroups ? openGroups.has(key) : idx === 0)
  const toggleGroup = (key: string) => {
    setOpenGroups((prev) => {
      // 还没手动操作过时，「当前展开」= 默认的最近一组
      const next = new Set(prev ?? (groups[0] ? [groups[0].key] : []))
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <div className={`drawer-history${expanded ? ' is-open' : ''}`}>
      <div className="dh-head">
        <button
          className={`dh-toggle${active ? ' is-active' : ''}`}
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          <span className="dn-ico">
            <HistoryIcon />
          </span>
          <span className="dh-title">{tr("历史记录")}</span>
          <Chevron open={expanded} />
        </button>
        {expanded && (
          <button className="dh-manage" onClick={onManage} title={tr("查看全部、批量删除")}>
            {tr("管理")}</button>
        )}
      </div>
      {expanded && (
        <div className="dh-body">
          {err && <div className="ds-empty">{tr("历史记录加载失败")}</div>}
          {!err && items === null && <div className="ds-empty">{tr("正在加载…")}</div>}
          {!err && items?.length === 0 && <div className="ds-empty">{tr("暂无历史记录")}</div>}
          {groups.map((g, idx) => {
            const gOpen = isGroupOpen(g.key, idx)
            return (
              <div key={g.key} className="dh-group">
                <button className="dh-group-h" aria-expanded={gOpen} onClick={() => toggleGroup(g.key)}>
                  <Chevron open={gOpen} />
                  <span className="dh-group-txt">
                    <span className="dh-group-time">{fmtGroupTime(g.latest)}</span>
                    <span className="dh-group-q">{g.lastQuestion}</span>
                  </span>
                  <span className="dh-group-n">{g.items.length}</span>
                </button>
                {gOpen &&
                  g.items.map((t) => {
                    const st = displayStatus(t, runningThreadId)
                    return (
                      <button key={t.threadId} className="dh-item" onClick={() => onPick(t.threadId)}>
                        <span className={`dh-dot ${st}`} title={tr(STATUS_LABEL[st])} aria-label={tr(STATUS_LABEL[st])} />
                        <span className="dh-item-q">{t.question || tr("（无提问）")}</span>
                      </button>
                    )
                  })}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function Chevron({ open }: { open: boolean }) {
  return (
    <span className={`code-chevron${open ? ' open' : ''}`}>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="6 9 12 15 18 9" />
      </svg>
    </span>
  )
}
