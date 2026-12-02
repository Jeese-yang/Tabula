import { acceptLanguage, readLanguage, tr, updateBackendConnection, useLanguage } from './services/i18n'
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChatPane } from './components/ChatPane'
import { DashboardPane } from './components/DashboardPane'
import { DataModelsView } from './components/DataModelsView'
import { DownloadToast } from './components/DownloadToast'
import { HistoryView } from './components/HistoryView'
import { Lightbox } from './components/Lightbox'
import { McpStudioView } from './components/McpStudioView'
import { ReportPane } from './components/ReportPane'
import { Sidebar } from './components/Sidebar'
import { SettingsView } from './components/SettingsView'
import { SkillsView } from './components/SkillsView'
import { TopBar } from './components/TopBar'
import { VizStudioView } from './components/VizStudioView'
import { WelcomeScreen } from './components/WelcomeScreen'
import { useAnalysisSession, type ChatMode } from './hooks/useAnalysisSession'
import { fetchSettings, fetchSettingsHealth, saveSettings, type SettingsHealth, type SettingsSnapshot } from './services/analysisApi'
import { canRestartBackend, isBackendStarting, readAfterManualRestart, restartBackend, type SavedLanguageRestart } from './services/backendRestart'
import { evaluateGate, useProbeVersion } from './services/settingsGate'
import { onDashboardOpen, type DashboardRequest } from './services/dashboardViewer'
import { getActiveWorkbookDirectory, isHosted } from './services/hostBridge'
import { onOpenSettings } from './services/settingsNav'

// 知识库页带 WebGL 图谱库（sigma），体积大，进页面时才加载
const LessonsView = lazy(() => import('./components/LessonsView').then((m) => ({ default: m.LessonsView })))

type ViewId = 'chat' | 'report' | 'history' | 'models' | 'skills' | 'vizStudio' | 'mcpStudio' | 'lessons' | 'settings' | 'dashboard'
type RestartNotice = { phase: 'restarting' } | { phase: 'failed'; message: string } | { phase: 'complete'; dropped: number }

/**
 * C# Ribbon 可跳转的视图；不在集合里的 id 一律忽略，免得面板停在空白态。
 * dashboard 不在其中——它必须带着 url 才有意义，只能由页面内的仪表盘入口进。
 */
const TRIGGERABLE = new Set<ViewId>(['chat', 'report', 'history', 'models', 'skills', 'vizStudio', 'mcpStudio', 'lessons', 'settings'])

/**
 * 旧版 DLL 兼容：原「数据挖掘」三个子视图已合并进「数据模型」。
 * Ribbon XML 是编译进 AnalysisAgentAddin.dll 的，而前端 dist/ 是单独拷贝的——
 * 用户可能只更新了前端没重装插件，老 DLL 仍会发这三个 id，这里重定向而不是丢弃。
 */
const LEGACY_ALIAS: Record<string, ViewId> = {
  miningSelectModel: 'models',
  miningOptimize: 'models',
  miningPredict: 'models',
}

const WORK_DIR_KEY = 'general.workDir'
const ONLINE_HEARTBEAT_MS = 30_000
const OFFLINE_HEARTBEAT_MS = 5_000

export default function App() {
  const language = useLanguage()
  const { messages, busy, report, send, resume, reset, runningThreadId } = useAnalysisSession()
  const [view, setView] = useState<ViewId>('chat')
  // 输入框发送模式。放在 App 而非 Composer：切去报告/设置页再回来，ChatPane 会重挂载，模式不能丢
  const [chatMode, setChatMode] = useState<ChatMode>('route')
  // 没有可用的工作簿目录时，沿用已记住的手动选择。工作簿目录变更时重置对它的手动覆盖。
  const [manualWorkDir, setManualWorkDir] = useState(() => localStorage.getItem(WORK_DIR_KEY) ?? '')
  const [workbookWorkDir, setWorkbookWorkDir] = useState({ directory: '', override: '' })
  const refreshWorkbookDirectory = useCallback(() => {
    const directory = getActiveWorkbookDirectory()
    setWorkbookWorkDir((current) => current.directory === directory ? current : { directory, override: '' })
    return directory
  }, [])
  const workDirFor = (directory: string) => {
    if (!directory) return manualWorkDir
    return directory === workbookWorkDir.directory ? workbookWorkDir.override || directory : directory
  }
  const workDir = workDirFor(workbookWorkDir.directory)
  const setWorkDir = (directory: string) => {
    const workbookDirectory = getActiveWorkbookDirectory()
    setWorkbookWorkDir({ directory: workbookDirectory, override: workbookDirectory ? directory : '' })
    if (workbookDirectory) return
    setManualWorkDir(directory)
    if (directory) localStorage.setItem(WORK_DIR_KEY, directory)
    else localStorage.removeItem(WORK_DIR_KEY)
  }
  // 首屏显示欢迎页，进入工作区后卸载背景着色器。
  const [showWelcome, setShowWelcome] = useState(true)
  const [navOpen, setNavOpen] = useState(false)
  // 当前在插件内展示的仪表盘（任务 id 优先，见 DashboardRequest）。回对话后保留。
  const [dashboardReq, setDashboardReq] = useState<DashboardRequest | null>(null)
  // 从哪个视图进的仪表盘——「返回」要回到那里，而不是一律回对话
  const [dashboardFrom, setDashboardFrom] = useState<ViewId>('chat')
  // 从抽屉底部历史点进来的任务：历史页直接打开它的详情。nonce 让重复点同一条也能重新打开
  const [historyOpen, setHistoryOpen] = useState<{ tid: string | null; nonce: number }>({ tid: null, nonce: 0 })
  // 用最近一次配置检查发送门槛，配置页则跟随已应用的语言快照。
  // 启动还没拿到配置时，由发送请求本身报告连接问题。
  const settingsSnap = language.pendingSettings ?? language.settings
  const settingsSync = useRef({ next: 0, published: 0, saving: false, restarting: false, epoch: 0, latest: null as SettingsSnapshot | null })
  const lastHealth = useRef<SettingsHealth | null>(null)
  const savedRestart = useRef<SavedLanguageRestart | null>(null)
  const [restartNotice, setRestartNotice] = useState<RestartNotice | null>(null)
  const restartSupported = canRestartBackend()
  const loadSettings = useCallback(async (applyPending = false, isActive?: () => boolean) => {
    const sync = settingsSync.current
    const request = ++sync.next
    const snapshot = await fetchSettings()
    if (sync.saving || sync.restarting || isActive?.() === false) return null
    // 手动刷新、心跳刷新和保存都使用同一份快照，迟到的读取不能覆盖已发布的新结果。
    if (request > sync.published) {
      sync.published = request
      sync.latest = snapshot
      acceptLanguage(snapshot, applyPending ? 'apply' : undefined)
    } else if (applyPending && sync.latest) {
      acceptLanguage(sync.latest, 'apply')
    }
    return sync.latest
  }, [])
  const writeSettings = useCallback(async (values: Record<string, unknown>) => {
    const sync = settingsSync.current
    if (sync.saving || sync.restarting) throw new Error(tr('配置正在保存，请稍后再试。'))
    sync.saving = true
    try {
      const result = await saveSettings(values)
      if (result.ok) {
        sync.published = ++sync.next
        sync.latest = result.settings
        if (result.restart_required === true) {
          savedRestart.current = {
            lang: readLanguage(result.settings),
            bootId: lastHealth.current?.boot_id,
            droppedInterrupts: result.dropped_interrupts,
          }
        }
        acceptLanguage(result.settings, result.restart_required === true || result.changed.includes('APP_LANG') ? 'defer' : undefined)
      }
      return result
    } finally {
      sync.saving = false
    }
  }, [])
  const restartAndReload = useCallback(async () => {
    const sync = settingsSync.current
    if (sync.restarting || sync.saving) return false
    const request = savedRestart.current
    const hosted = canRestartBackend()
    if (!hosted && !request) return false
    sync.restarting = true
    sync.epoch++
    setRestartNotice(hosted ? { phase: 'restarting' } : null)
    try {
      const before = hosted && request ? await fetchSettingsHealth() : null
      const { health, snapshot } = hosted
        ? await restartBackend(before?.boot_id ?? request?.bootId ?? lastHealth.current?.boot_id, request?.lang)
        : await readAfterManualRestart(request!)
      sync.published = ++sync.next
      sync.latest = snapshot
      lastHealth.current = health
      savedRestart.current = null
      acceptLanguage(snapshot, request ? 'apply' : undefined)
      setRestartNotice(request?.droppedInterrupts ? { phase: 'complete', dropped: request.droppedInterrupts } : null)
      return true
    } catch (error) {
      setRestartNotice({ phase: 'failed', message: (error as Error).message })
      return false
    } finally {
      sync.restarting = false
    }
  }, [])
  const probeVersion = useProbeVersion()
  // 发送门槛：见 services/settingsGate.ts。依赖 probeVersion：测试连接一通过就解锁
  const gateIssues = useMemo(
    () => (settingsSnap ? evaluateGate(settingsSnap) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settingsSnap, probeVersion, language.lang],
  )
  const settingsReady = gateIssues.length === 0
  // 从哪个视图进的配置中心，「返回」回那里
  const [settingsFrom, setSettingsFrom] = useState<ViewId>('chat')
  // 知识库页顶部提示用：classic 时知识库照常编译，但检索不用它
  const lessonEngine = useMemo(() => {
    const it = settingsSnap?.groups.flatMap((g) => g.items).find((i) => i.key === 'LESSON_ENGINE')
    return it ? String(it.value) : null
  }, [settingsSnap])

  useEffect(() => {
    if (chatMode !== 'general' || view !== 'chat' || showWelcome || busy || !isHosted()) return
    refreshWorkbookDirectory()
    // 用户可以在 Excel 切换工作簿或另存为，窗格此时可能没有收到焦点事件。
    const timer = window.setInterval(() => {
      if (!document.hidden) refreshWorkbookDirectory()
    }, 1000)
    return () => window.clearInterval(timer)
  }, [chatMode, view, showWelcome, busy, refreshWorkbookDirectory])

  // 供 C# Ribbon 调用跳转视图。
  // ★ 这个 effect 必须留在顶层（[] deps、在 showWelcome 提前 return 之上）：
  //   挪到 return 之下的话，欢迎页期间 window.__triggerView 是 undefined，
  //   会白烧掉 C# 那 80×100ms 的重试窗口（见 WebViewTaskPane.cs 的 TriggerView）。
  useEffect(() => {
    window.__triggerView = (viewId: string) => {
      if (viewId === 'welcome') {
        // Tabula 选项卡和「打开助手」都回到欢迎页。
        setShowWelcome(true)
        setNavOpen(false)
        return
      }
      const target = LEGACY_ALIAS[viewId] ?? (viewId as ViewId)
      // 未知 id 静默忽略：重试循环分不清"还没就绪"和"id 不对"，这里不能抛错
      if (!TRIGGERABLE.has(target)) return
      setShowWelcome(false)
      setNavOpen(false)
      setView(target)
    }
    return () => {
      delete window.__triggerView
    }
  }, [])

  /*
   * 仪表盘入口订阅。三个地方会触发（报告工具栏按钮、dashboard 卡片、
   * 以及报告 Markdown 正文里的裸链接），统一收在这里切视图。
   *
   * ★ 必须和上面那个 effect 一样留在 showWelcome 提前 return 之上：
   *   欢迎页期间也得挂着，否则订阅时机取决于用户什么时候点「开始对话」。
   * 依赖 view：进仪表盘前要记住当前视图，返回时回到原处。
   */
  useEffect(() => {
    return onDashboardOpen((req) => {
      setDashboardReq(req)
      setDashboardFrom(view === 'dashboard' ? dashboardFrom : view)
      setNavOpen(false)
      setShowWelcome(false)
      setView('dashboard')
    })
  }, [view, dashboardFrom])

  /*
   * 启动时查一次配置是否就绪（对接文档 9-29 二.1）。没配好就在点「开始对话」后
   * 直接进配置中心——不配模型连聊天都不行，停在对话页只会让第一句话报错。
   * 只在启动时自动跳一次；之后靠抽屉入口的「待配置」和聊天里的「去设置」按钮。
   * ★ 同样留在 showWelcome 提前 return 之上。
   */
  const [autoSettings, setAutoSettings] = useState(false)
  useEffect(() => {
    let alive = true
    let running = false
    let timer: number | undefined
    let previousHealth: SettingsHealth | null = null
    let needsSnapshot = true
    const refresh = async (first = false) => {
      if (!alive || running || (!first && document.hidden)) return
      window.clearTimeout(timer)
      running = true
      const sync = settingsSync.current
      const epoch = sync.epoch
      const active = () => alive && !sync.restarting && sync.epoch === epoch
      const readSnapshot = () => loadSettings(false, active).catch(() => null)
      try {
        if (!active()) return
        const [health, initialSnapshot] = await Promise.all([
          fetchSettingsHealth(),
          first ? readSnapshot() : null,
        ])
        if (!active()) return

        if (!health || !previousHealth || health.boot_id !== previousHealth.boot_id) {
          needsSnapshot = true
        } else if (health.settings_revision !== previousHealth.settings_revision || health.app_lang !== previousHealth.app_lang) {
          const latest = settingsSync.current.latest
          // 配置页可能已经拿到了 PUT 返回的这一版。
          needsSnapshot ||= !latest ||
            (health.settings_revision !== undefined && latest.revision !== health.settings_revision) ||
            (health.app_lang !== undefined && readLanguage(latest) !== health.app_lang)
        }
        previousHealth = health
        if (health) lastHealth.current = health
        if (first || (health && needsSnapshot && !document.hidden)) {
          const snapshot = first ? initialSnapshot : await readSnapshot()
          if (!active()) return
          // 启动时两个请求并发，配置快照可能早于心跳所报告的版本。
          needsSnapshot = !snapshot || !health ||
            (health.settings_revision !== undefined && snapshot.revision !== undefined && snapshot.revision < health.settings_revision) ||
            (health.app_lang !== undefined && readLanguage(snapshot) !== health.app_lang)
          if (first && snapshot && evaluateGate(snapshot).length > 0) setAutoSettings(true)
        }
        updateBackendConnection(health !== null)
      } finally {
        running = false
        if (alive && !document.hidden) {
          timer = window.setTimeout(() => void refresh(), previousHealth ? ONLINE_HEARTBEAT_MS : OFFLINE_HEARTBEAT_MS)
        }
      }
    }
    const onFocus = () => void refresh()
    const onVisibilityChange = () => {
      if (document.hidden) window.clearTimeout(timer)
      else onFocus()
    }
    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onVisibilityChange)
    // StrictMode 会重放 effect，等当前挂载完成后只发一次启动请求。
    queueMicrotask(() => void refresh(true))
    return () => {
      alive = false
      window.clearTimeout(timer)
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [loadSettings])

  // 离开欢迎页后才跳（health 可能比「开始对话」先回，也可能后回，两种顺序都走这里）
  useEffect(() => {
    if (!autoSettings || showWelcome) return
    setAutoSettings(false)
    setSettingsFrom('chat')
    setView('settings')
  }, [autoSettings, showWelcome])

  // 「去设置」按钮（聊天里 412 错误行）
  useEffect(() => {
    return onOpenSettings(() => {
      setSettingsFrom(view === 'settings' ? settingsFrom : view === 'dashboard' ? 'chat' : view)
      setNavOpen(false)
      setShowWelcome(false)
      setView('settings')
    })
  }, [view, settingsFrom])

  if (language.connection === 'loading') {
    return <div className="ds-empty" role="status">正在读取语言设置 / Loading language settings…</div>
  }
  const connectionNotice = (
    <ConnectionNotice
      connection={language.connection}
      restart={restartNotice}
      canRestart={restartSupported}
      onRestart={restartAndReload}
      onDismiss={() => setRestartNotice(null)}
    />
  )
  if (showWelcome) {
    // 开场页 = 邪眼着色器版（WelcomeScreen）。
    // ★ 这里必须是「卸载式」切换而不是隐藏：邪眼是 WebGL，常驻会一直占 GPU 跑
    //   requestAnimationFrame。卸载时 EvilEye 的 cleanup 会 loseContext 释放掉。
    //   （视频版 WelcomeHero 仍留在仓库里，换回去只需改这一行 + 上面的 import。）
    return (
      <div className="welcome-layout">
        {connectionNotice}
        <WelcomeScreen onStart={() => {
          setView('chat')
          setShowWelcome(false)
        }} />
      </div>
    )
  }

  return (
    <div className="app">
      {connectionNotice}
      <TopBar onMenu={() => setNavOpen(true)} />
      <div className="stage">
        {view === 'chat' && (
          <ChatPane
            messages={messages}
            busy={busy}
            gateIssues={gateIssues}
            mode={chatMode}
            onModeChange={setChatMode}
            workDir={workDir}
            usesWorkbookDirectory={Boolean(workbookWorkDir.directory && workDir === workbookWorkDir.directory)}
            onWorkDirChange={setWorkDir}
            onSend={async (text, file) => {
              const sendWorkDir = chatMode === 'general' ? workDirFor(refreshWorkbookDirectory()) : ''
              const intent = await send(text, file, undefined, chatMode, sendWorkDir)
              // 只有数据分析产出报告，自动切到报告视图；其余意图留在对话流。
              // 被 clarify/interrupt 打断的本程返回 null，不跳转（产物在 resume 续程后才有）。
              if (intent === 'analysis') setView('report')
            }}
            onResume={async (id, threadId, value) => {
              // resume 续程跑完才有产物：analysis 续程结束再跳报告视图
              const intent = await resume(id, threadId, value)
              if (intent === 'analysis') setView('report')
            }}
          />
        )}
        {view === 'report' && <ReportPane report={report} onBack={() => setView('chat')} />}
        {view === 'history' && (
          <HistoryView
            key={historyOpen.nonce}
            initialThreadId={historyOpen.tid}
            onBack={() => setView('chat')}
            runningThreadId={runningThreadId}
          />
        )}
        {view === 'models' && <DataModelsView onBack={() => setView('chat')} />}
        {view === 'skills' && <SkillsView onBack={() => setView('chat')} />}
        {view === 'vizStudio' && <VizStudioView onBack={() => setView('chat')} />}
        {view === 'mcpStudio' && <McpStudioView onBack={() => setView('chat')} />}
        {view === 'lessons' && (
          <Suspense fallback={<div className="ds-empty">{tr("正在加载知识库…")}</div>}>
            <LessonsView
              onBack={() => setView('chat')}
              lessonEngine={lessonEngine}
              onOpenHistory={(tid) => {
                setHistoryOpen((h) => ({ tid, nonce: h.nonce + 1 }))
                setView('history')
              }}
            />
          </Suspense>
        )}
        {view === 'settings' && (
          <SettingsView
            onBack={() => setView(settingsFrom)}
            onReturnToWorkspace={() => setView((current) => current === 'settings' ? 'chat' : current)}
            onLoadSettings={loadSettings}
            onSaveSettings={writeSettings}
            needsBackendRestart={Boolean(savedRestart.current)}
            restartSupported={restartSupported}
            restarting={restartNotice?.phase === 'restarting'}
            onRestartBackend={restartAndReload}
          />
        )}
        {/* 仪表盘嵌在自己的视图里，顶栏和「返回」始终在树上 —— 不再被同页导航顶掉 */}
        {view === 'dashboard' && (
          <DashboardPane request={dashboardReq} onBack={() => setView(dashboardFrom)} />
        )}
      </div>
      <Sidebar
        open={navOpen}
        onClose={() => setNavOpen(false)}
        current={view}
        onNavigate={(v) => {
          // 「管理」进历史页：进列表，不带上次打开的详情
          if (v === 'history') setHistoryOpen((h) => ({ tid: null, nonce: h.nonce + 1 }))
          if (v === 'settings') setSettingsFrom(view === 'settings' || view === 'dashboard' ? 'chat' : view)
          setView(v)
        }}
        onNewChat={reset}
        messages={messages}
        busy={busy}
        runningThreadId={runningThreadId}
        settingsReady={settingsReady}
        onOpenHistory={(tid) => {
          setHistoryOpen((h) => ({ tid, nonce: h.nonce + 1 }))
          setShowWelcome(false)
          setView('history')
        }}
      />
      {/* 看大图浮层：替代原来的 window.open(图片)，那在 WebView2 里会弹系统浏览器 */}
      <Lightbox />
      {/* 下载提示条：插件内下载由 C# 存盘，这里显示进度和「打开文件夹」 */}
      <DownloadToast />
    </div>
  )
}

function ConnectionNotice({ connection, restart, canRestart, onRestart, onDismiss }: {
  connection: ReturnType<typeof useLanguage>['connection']
  restart: RestartNotice | null
  canRestart: boolean
  onRestart: () => Promise<boolean>
  onDismiss: () => void
}) {
  if (restart?.phase === 'restarting') {
    return <div className="language-connection" role="status">{tr('正在重启后端…')}</div>
  }
  const offline = connection === 'offline'
  const starting = offline && !restart && canRestart && isBackendStarting()
  if (starting) {
    return <div className="language-connection" role="status">{tr('正在启动后端…')}</div>
  }
  if (!restart && !offline && connection !== 'settings-unavailable') return null
  let message = tr(offline ? '后端未连接；当前语言配置尚未确认。' : '暂时无法读取后端配置，当前语言尚未确认。')
  if (restart?.phase === 'failed') message = restart.message
  if (restart?.phase === 'complete') message = tr('有 {0} 个等待确认的任务需要重新发起。', restart.dropped)
  return (
    <div className="language-connection">
      <span role={restart?.phase === 'failed' ? 'alert' : 'status'}>{message}</span>
      {offline && canRestart && (
        <button type="button" className="btn-soft" onClick={() => void onRestart()}>{tr('重启后端')}</button>
      )}
      {restart && <button type="button" className="btn-soft" onClick={onDismiss}>{tr('关闭')}</button>}
    </div>
  )
}
