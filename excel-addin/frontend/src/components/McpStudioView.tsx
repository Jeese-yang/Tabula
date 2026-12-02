import { tr, trCode } from '../services/i18n'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { McpServer, McpServerDetail, McpTool } from '../services/analysisApi'
import {
  BACKEND_DOWN,
  MCP_BUSY,
  addMcpServers,
  deleteMcpServer,
  fetchMcpServer,
  fetchMcpServers,
  streamMcpVerify,
  toggleMcpServer,
} from '../services/analysisApi'
import { openSettings } from '../services/settingsNav'
import { GeneralMemoryPanel } from './GeneralMemoryPanel'
import { Hint } from './Hint'
import { BackIcon, CheckIcon, CloseIcon, PlusIcon, SpinnerIcon, TrashIcon } from './icons'

interface McpStudioViewProps {
  onBack: () => void
}

/** 列表里有正在验证的行时，隔多久重拉一次（弹窗关掉后靠它看到最终结果） */
const POLL_MS = 3000

const PASTE_EXAMPLE = `{"mcpServers": {"time": {"command": "uvx", "args": ["mcp-server-time"]}}}`

const STATUS_LABEL: Record<string, string> = {
  pending: '待验证',
  ok: '可用',
  degraded: '部分可用',
  failed: '不可用',
}

/** 后端 step 名 → 给人看的话。未知 step 照样显示原名 + detail（对接文档 3.4）。 */
const STEP_LABEL: Record<string, string> = {
  connect: '连接',
  list_tools: '列出工具',
  classify_risk: '判断读写风险',
  plan_trials: '规划试调参数',
  run_trials: '试调只读工具',
  skill_write: '生成说明书',
  skill_validate: '校验说明书',
}

const RISK_LABEL: Record<string, string> = {
  write: '写类',
  read: '只读',
  read_guess: '只读（按名字推测）',
  unknown: '看不出读写',
}

function humanError(e: unknown): string {
  const msg = (e as Error)?.message || String(e)
  if (msg === BACKEND_DOWN) return tr("连不上分析后端。请确认后端已启动。")
  if (msg === MCP_BUSY) return tr("这个 MCP 正在验证中，请等它结束")
  return msg
}

/* ---------------- 验证过程（弹窗里画的那条时间线） ---------------- */

interface StepRow {
  step: string
  status: string
  detail: string
}

interface TrialRow {
  tool: string
  risk: string
  ok: boolean
  latency_ms?: number
  error?: string
}

interface Verdict {
  status: string
  reason: string
  tools_ok: number
  tools_failed: number
  tools_skipped: number
  diff: { added?: string[]; removed?: string[] }
  auto_disabled: boolean
}

interface VerifyRun {
  name: string
  /** metadata.llm=false：没配对话模型，有参数的工具会跳过试调 */
  noLlm: boolean
  steps: StepRow[]
  trials: TrialRow[]
  verdict: Verdict | null
  errors: string[]
  finished: boolean
}

const emptyRun = (name: string): VerifyRun => ({
  name,
  noLlm: false,
  steps: [],
  trials: [],
  verdict: null,
  errors: [],
  finished: false,
})

/** 弹窗的两种形态：粘贴配置 / 看验证进度（新增后自动进入，或从行上「重新验证」进入） */
type DialogState =
  | { mode: 'paste' }
  | { mode: 'verify'; runs: VerifyRun[]; notes: { text: string; openSettings?: boolean }[]; failed: { name: string; reason: string }[] }

/**
 * MCP 工坊（对接文档 10-13）。
 *
 * 管理页，不进聊天：新增 → 自动验证（SSE）→ 列表上手动激活。
 * 通用助手本期不接主对话，这里只管工具包本身。
 *
 * ★ 验证跑在后端独立 task 里，前端断开 SSE 不会中断它。所以关弹窗只是不再看进度：
 *   流在后台继续读完（状态更新丢弃），列表靠 verifying 轮询拿到最终结果。
 */
export function McpStudioView({ onBack }: McpStudioViewProps) {
  const [servers, setServers] = useState<McpServer[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [notice, setNotice] = useState<{ text: string; settings?: boolean } | null>(null)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  const [paste, setPaste] = useState('')
  const [adding, setAdding] = useState(false)
  // 正在调激活/停用/删除的行，防重复点
  const [acting, setActing] = useState<string | null>(null)
  const [confirmDel, setConfirmDel] = useState<string | null>(null)
  const [openRow, setOpenRow] = useState<string | null>(null)
  // 自动停用的提示只显眼地提示一次：看过（点掉）的记下来
  const [seenAutoOff, setSeenAutoOff] = useState<Set<string>>(new Set())
  // 每开一次弹窗换一个令牌；关掉后旧流的事件按令牌丢弃，不再写进新弹窗
  const runToken = useRef(0)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true)
    try {
      const list = await fetchMcpServers()
      if (!mounted.current) return
      setServers(list)
      setErr(null)
    } catch (e) {
      if (!mounted.current) return
      // ★ 注册表坏了（500 registry_broken）也走这里：清空列表并报错，
      //   不能把它当成"还没加过"，否则用户会去重加一遍
      setErr(humanError(e))
      if (!quiet) setServers([])
    } finally {
      if (mounted.current && !quiet) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  // 有行在验证（可能是关掉弹窗后的后台验证）就轮询，结束自然停
  const anyVerifying = servers.some((s) => s.verifying)
  useEffect(() => {
    if (!anyVerifying) return
    const t = setInterval(() => void load(true), POLL_MS)
    return () => clearInterval(t)
  }, [anyVerifying, load])

  /** 改弹窗里某个 run。令牌不对（弹窗已关或换了一轮）就丢弃。 */
  const patchRun = (token: number, name: string, fn: (r: VerifyRun) => VerifyRun) => {
    if (token !== runToken.current || !mounted.current) return
    setDialog((d) => (d && d.mode === 'verify' ? { ...d, runs: d.runs.map((r) => (r.name === name ? fn(r) : r)) } : d))
  }

  /** 跑一个 server 的验证 SSE，进度写进弹窗。done 一定会到；409 = 已在验证。 */
  const runVerify = async (token: number, name: string) => {
    try {
      for await (const ev of streamMcpVerify(name)) {
        const p = ev.data ?? {}
        switch (ev.event) {
          case 'metadata':
            if (p.llm === false) patchRun(token, name, (r) => ({ ...r, noLlm: true }))
            break
          case 'mcp_step': {
            const row: StepRow = {
              step: String(p.step ?? ''),
              status: String(p.status ?? ''),
              detail: String(p.detail ?? ''),
            }
            // 同一步会先 running 再 ok/fail：原位更新，不追加
            patchRun(token, name, (r) => {
              const i = r.steps.findIndex((s) => s.step === row.step)
              const steps = i >= 0 ? r.steps.map((s, j) => (j === i ? row : s)) : [...r.steps, row]
              return { ...r, steps }
            })
            break
          }
          case 'mcp_trial':
            patchRun(token, name, (r) => ({
              ...r,
              trials: [
                ...r.trials,
                {
                  tool: String(p.tool ?? ''),
                  risk: String(p.risk ?? ''),
                  ok: p.ok === true,
                  latency_ms: typeof p.latency_ms === 'number' ? p.latency_ms : undefined,
                  error: typeof p.error === 'string' ? p.error : undefined,
                },
              ],
            }))
            break
          case 'mcp_verified':
            patchRun(token, name, (r) => ({
              ...r,
              verdict: {
                status: String(p.status ?? ''),
                reason: String(p.reason ?? ''),
                tools_ok: Number(p.tools_ok ?? 0),
                tools_failed: Number(p.tools_failed ?? 0),
                tools_skipped: Number(p.tools_skipped ?? 0),
                diff: (p.diff as Verdict['diff']) ?? {},
                auto_disabled: p.auto_disabled === true,
              },
            }))
            break
          case 'error':
            patchRun(token, name, (r) => ({ ...r, errors: [...r.errors, String(p.error ?? p.message ?? tr("验证异常"))] }))
            break
          case 'done':
            break
        }
      }
    } catch (e) {
      patchRun(token, name, (r) => ({ ...r, errors: [...r.errors, humanError(e)] }))
    } finally {
      patchRun(token, name, (r) => ({ ...r, finished: true }))
      // 弹窗关没关都刷新：列表要反映最终状态
      if (mounted.current) void load(true)
    }
  }

  /** 依次验证（不并行：一次一个 npx/uvx 冷启动已经够慢，并行只会互相抢） */
  const verifyAll = async (token: number, names: string[]) => {
    for (const n of names) {
      if (!mounted.current) return
      await runVerify(token, n)
    }
  }

  const submitPaste = async () => {
    const text = paste.trim()
    if (!text || adding) return
    // 本地先粗查一遍 JSON：省一次往返，报错也更直接
    try {
      JSON.parse(text)
    } catch (e) {
      setErr(tr("不是合法的 JSON：{0}", (e as Error).message))
      return
    }
    setAdding(true)
    setErr(null)
    try {
      const r = await addMcpServers(text)
      if (r.error) {
        setErr(r.error)
        return
      }
      if (r.added.length === 0) {
        setErr(r.failed.map((f) => tr("{0}：{1}", f.name || tr("（无名）"), f.reason)).join(tr("；")) || tr("没有可新增的配置"))
        return
      }
      const notes: { text: string; openSettings?: boolean }[] = []
      for (const a of r.added) {
        if (a.replaced) notes.push({ text: tr("{0} 覆盖了同名旧配置，已重置为待验证、停用", a.name) })
        if (a.placeholders.length > 0) {
          notes.push({
            text: tr("{0} 的 {1} 还是占位值，没有保存。请先去「设置」填好再重新验证", a.name, a.placeholders.join(tr("、"))),
            openSettings: true,
          })
        }
      }
      const token = ++runToken.current
      setPaste('')
      setDialog({ mode: 'verify', runs: r.added.map((a) => emptyRun(a.name)), notes, failed: r.failed })
      void load(true)
      void verifyAll(
        token,
        r.added.map((a) => a.name),
      )
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setAdding(false)
    }
  }

  const reverify = (name: string) => {
    const token = ++runToken.current
    setErr(null)
    setDialog({ mode: 'verify', runs: [emptyRun(name)], notes: [], failed: [] })
    // 乐观置灰：后端已经开始验证，别等下一次轮询
    setServers((prev) => prev.map((s) => (s.name === name ? { ...s, verifying: true } : s)))
    void runVerify(token, name)
  }

  const closeDialog = () => {
    // 换令牌 = 丢弃旧流后续的事件。流本身在后台读完，后端照常跑完写回
    runToken.current++
    setDialog(null)
    void load(true)
  }

  const toggle = async (s: McpServer, on: boolean) => {
    setActing(s.name)
    setErr(null)
    try {
      const r = await toggleMcpServer(s.name, on)
      if (r.ok) {
        setServers((prev) => prev.map((x) => (x.name === s.name ? r.server : x)))
      } else {
        // 409 gate：后端重查后拒了，reason 原样展示
        setErr(on
          ? tr("激活 {0} 失败：{1}", s.name, r.reason)
          : tr("停用 {0} 失败：{1}", s.name, r.reason))
        void load(true)
      }
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setActing(null)
    }
  }

  const doDelete = async (name: string) => {
    setActing(name)
    setErr(null)
    try {
      const r = await deleteMcpServer(name)
      setConfirmDel(null)
      if (openRow === name) setOpenRow(null)
      if (r.envKeysLeft.length > 0) {
        setNotice({
          text: tr("已删除 {0}。相关密钥 {1} 仍保存在设置里，如不再需要可去设置页清空。", name, r.envKeysLeft.join(tr("、"))),
          settings: true,
        })
      } else {
        setNotice({ text: tr("已删除 {0}", name) })
      }
      await load(true)
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setActing(null)
    }
  }

  // 自动停用：没被点掉的才提示
  const autoOff = servers.filter((s) => s.auto_disabled_reason && !seenAutoOff.has(s.name))

  return (
    <section className="pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}
        </button>
        <span className="view-title">{tr("MCP 工坊")}</span>
        <Hint text={tr("刷新 MCP 列表")}>
          <button className="link-btn vz-tool mcp-refresh" disabled={loading} onClick={() => void load()}>
            {loading ? <SpinnerIcon /> : tr("刷新")}
          </button>
        </Hint>
        <Hint wide alignRight text={tr("粘贴 MCP 配置（JSON）。新增后会自动连通、试调只读工具、生成说明书，验证完先停用，由你手动激活。")}>
          <button className="btn-soft mcp-add-btn" onClick={() => setDialog({ mode: 'paste' })}>
            <PlusIcon />
            {tr("新增 MCP")}
          </button>
        </Hint>
      </div>

      <div className="view-scroll">
        <p className="view-lede">
          {tr("MCP 是外部工具包（读写本机目录、查 git 仓库……）。新增后自动验证：只读工具会真调一次，写类工具绝不试调。验证完先停用，点「激活」才给通用助手使用。")}
        </p>

        {err && (
          <div className="dm-alert err">
            <button className="rm" title={tr("关闭")} onClick={() => setErr(null)}>
              ×
            </button>
            {err}
          </div>
        )}
        {notice && (
          <div className="dm-alert">
            <button className="rm" title={tr("关闭")} onClick={() => setNotice(null)}>
              ×
            </button>
            {notice.text}
            {notice.settings && (
              <button className="mcp-inline-link" onClick={openSettings}>
                {tr("去设置")}
              </button>
            )}
          </div>
        )}
        {autoOff.map((s) => (
          <div key={s.name} className="dm-alert err mcp-autooff">
            <button
              className="rm"
              title={tr("知道了")}
              onClick={() => setSeenAutoOff((prev) => new Set(prev).add(s.name))}
            >
              ×
            </button>
            <b>{tr("{0} 已被自动停用", s.name)}</b>
            {' '}{tr("重新验证没通过。")}{' '}{s.auto_disabled_reason}
          </div>
        ))}

        {loading && servers.length === 0 && !err && <div className="empty-hint">{tr("正在读取 MCP 列表…")}</div>}
        {!loading && servers.length === 0 && !err && (
          <div className="empty-hint">{tr("还没有 MCP。点「新增 MCP」粘贴一段配置。")}</div>
        )}

        <div className="mcp-list">
          {servers.map((s) => (
            <ServerRow
              key={s.name}
              server={s}
              open={openRow === s.name}
              acting={acting === s.name}
              confirming={confirmDel === s.name}
              onToggleOpen={() => setOpenRow((v) => (v === s.name ? null : s.name))}
              onActivate={() => void toggle(s, true)}
              onDeactivate={() => void toggle(s, false)}
              onReverify={() => reverify(s.name)}
              onAskDelete={() => setConfirmDel(s.name)}
              onCancelDelete={() => setConfirmDel(null)}
              onConfirmDelete={() => void doDelete(s.name)}
            />
          ))}
        </div>

        {/* 通用助手的记忆（文档 10-14 4.6）：它用的就是这里的工具，记忆也放在这一页管 */}
        <GeneralMemoryPanel />
      </div>

      {dialog && (
        <div className="mcp-modal-root" role="dialog" aria-modal="true" aria-label={tr("新增 MCP")}>
          <div className="mcp-modal-scrim" onClick={dialog.mode === 'paste' && !adding ? closeDialog : undefined} />
          <div className="mcp-modal">
            <div className="mcp-modal-h">
              <span>{dialog.mode === 'paste' ? tr("新增 MCP") : tr("验证进度")}</span>
              <Hint alignRight text={dialog.mode === 'verify' ? tr("关掉不影响验证，后台会跑完") : tr("关闭")}>
                <button className="mcp-modal-x" onClick={closeDialog} disabled={adding}>
                  <CloseIcon />
                </button>
              </Hint>
            </div>
            {dialog.mode === 'paste' ? (
              <div className="mcp-modal-b">
                <p className="mcp-modal-tip">
                  {tr("粘贴 MCP 配置 JSON。支持 {0}、省略外层、或单个 {1}。真实凭证写进设置，列表里不回显。", '{"mcpServers": {...}}', '{"name": ..., "command": ...}')}
                </p>
                <textarea
                  className="mcp-paste"
                  spellCheck={false}
                  placeholder={PASTE_EXAMPLE}
                  value={paste}
                  disabled={adding}
                  autoFocus
                  onChange={(e) => setPaste(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape' && !adding) closeDialog()
                    // Ctrl+Enter 提交；普通回车是换行（JSON 本来就多行）
                    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
                      e.preventDefault()
                      void submitPaste()
                    }
                  }}
                />
                <div className="mcp-modal-actions">
                  <button className="btn-soft" disabled={adding} onClick={closeDialog}>
                    {tr("取消")}
                  </button>
                  <button
                    className="btn-soft is-rec"
                    disabled={adding || !paste.trim()}
                    onClick={() => void submitPaste()}
                  >
                    {adding ? <SpinnerIcon /> : null}
                    {tr("新增并验证")}
                  </button>
                </div>
              </div>
            ) : (
              <div className="mcp-modal-b">
                {dialog.notes.map((n) => (
                  <div key={n.text} className="dm-alert">
                    {n.text}
                    {n.openSettings && (
                      <button className="mcp-inline-link" onClick={openSettings}>
                        {tr("去设置")}
                      </button>
                    )}
                  </div>
                ))}
                {dialog.failed.length > 0 && (
                  <div className="dm-alert err">
                    {dialog.failed.map((f) => (
                      <div key={`${f.name}-${f.reason}`}>
                        {tr("没加上 {0}：{1}", f.name || tr("（无名）"), f.reason)}
                      </div>
                    ))}
                  </div>
                )}
                {dialog.runs.map((r) => (
                  <RunPanel key={r.name} run={r} />
                ))}
                <div className="mcp-modal-actions">
                  <button className="btn-soft" onClick={closeDialog}>
                    {dialog.runs.every((r) => r.finished) ? tr("完成") : tr("关闭（后台继续验证）")}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  )
}

/* ---------------- 列表行 ---------------- */

function StatusBadge({ status, reason }: { status: string; reason: string }) {
  const badge = <span className={`mcp-badge st-${status}`}>{trCode(STATUS_LABEL, status)}</span>
  // 部分可用：悬停看原因（对接文档第二节）。不可用的原因直接摊在行上，不藏起来
  if (status === 'degraded' && reason) return <Hint wide text={reason}>{badge}</Hint>
  return badge
}

function ServerRow({
  server: s,
  open,
  acting,
  confirming,
  onToggleOpen,
  onActivate,
  onDeactivate,
  onReverify,
  onAskDelete,
  onCancelDelete,
  onConfirmDelete,
}: {
  server: McpServer
  open: boolean
  acting: boolean
  confirming: boolean
  onToggleOpen: () => void
  onActivate: () => void
  onDeactivate: () => void
  onReverify: () => void
  onAskDelete: () => void
  onCancelDelete: () => void
  onConfirmDelete: () => void
}) {
  const locked = s.verifying || acting
  // 只有 ok / degraded 出激活按钮；pending / failed 不给（后端也会再拦一次）
  const activatable = !s.enabled && (s.status === 'ok' || s.status === 'degraded')
  const missingCreds = s.credentials.filter((c) => !c.filled)

  return (
    <article className={`mcp-row${open ? ' is-open' : ''}${s.enabled ? ' is-on' : ''}`}>
      <button className="mcp-row-h" aria-expanded={open} onClick={onToggleOpen}>
        <span className="mcp-name">{s.name}</span>
        {s.verifying ? (
          <span className="mcp-badge st-pending">
            <SpinnerIcon />
            {tr("验证中")}
          </span>
        ) : (
          <StatusBadge status={s.status} reason={s.reason} />
        )}
        {s.enabled && <span className="mcp-badge st-on">{tr("已激活")}</span>}
        <span className={`code-chevron${open ? ' open' : ''}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>

      <div className="mcp-meta">
        {s.tools_total > 0 ? (
          <>
            {tr("工具 成功 {0} / 共 {1}", s.tools_ok, s.tools_total)}
            {s.tools_write > 0 && <span>{tr(" · 写类 {0}", s.tools_write)}</span>}
          </>
        ) : (
          <>{tr("还没有工具记录")}</>
        )}
        <span> · {s.transport === 'stdio' ? tr("本机命令") : s.transport}</span>
      </div>

      {s.status === 'failed' && s.reason && !s.verifying && <div className="mcp-reason">{s.reason}</div>}
      {missingCreds.length > 0 && (
        <div className="mcp-cred-warn">
          {tr("凭证未填：{0}", missingCreds.map((c) => c.key).join(tr("、")))}
          <button className="mcp-inline-link" onClick={openSettings}>
            {tr("去设置")}
          </button>
        </div>
      )}

      {confirming ? (
        <div className="mcp-del-confirm">
          <p>{tr("删除 {0}？连说明书一起删，不可逆。设置里保存的凭证不会删。", s.name)}</p>
          <div className="mcp-actions">
            <button className="btn-soft" disabled={acting} onClick={onCancelDelete}>
              {tr("取消")}
            </button>
            <button className="btn-soft vz-del-go" disabled={acting} onClick={onConfirmDelete}>
              {acting ? tr("删除中…") : tr("确认删除")}
            </button>
          </div>
        </div>
      ) : (
        <div className="mcp-actions">
          {s.enabled ? (
            <button className="btn-soft" disabled={locked} onClick={onDeactivate}>
              {tr("停用")}
            </button>
          ) : (
            activatable && (
              <Hint text={tr("交给通用助手使用")}>
                <button className="btn-soft is-rec" disabled={locked} onClick={onActivate}>
                  {acting ? <SpinnerIcon /> : <CheckIcon />}
                  {tr("激活")}
                </button>
              </Hint>
            )
          )}
          <Hint text={s.verifying ? tr("正在验证中") : tr("重新连通、试调并生成说明书。首次下载包可能要 10–60 秒")}>
            <button className="btn-soft" disabled={locked} onClick={onReverify}>
              {s.verifying ? <SpinnerIcon /> : null}
              {tr("重新验证")}
            </button>
          </Hint>
          <Hint alignRight text={s.verifying ? tr("验证中不能删除") : tr("删除这个 MCP")}>
            <button className="vz-del" disabled={locked} onClick={onAskDelete}>
              <TrashIcon />
            </button>
          </Hint>
        </div>
      )}

      {/* 详情：展开才拉。verifying 变化后重拉，免得看的是验证前的旧工具表 */}
      {open && <ServerDetail name={s.name} refreshKey={`${s.status}|${s.verifying}|${s.enabled}`} />}
    </article>
  )
}

/* ---------------- 详情 ---------------- */

function ServerDetail({ name, refreshKey }: { name: string; refreshKey: string }) {
  const [d, setD] = useState<McpServerDetail | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [mdOpen, setMdOpen] = useState(false)

  useEffect(() => {
    let alive = true
    setErr(null)
    fetchMcpServer(name)
      .then((r) => alive && setD(r))
      .catch((e) => alive && setErr(humanError(e)))
    return () => {
      alive = false
    }
  }, [name, refreshKey])

  if (err) return <div className="mcp-detail"><div className="mcp-reason">{err}</div></div>
  if (!d) return <div className="mcp-detail"><div className="empty-hint">{tr("正在读取详情…")}</div></div>

  return (
    <div className="mcp-detail">
      <div className="mcp-kv">
        <span className="k">{d.transport === 'stdio' ? tr("命令") : tr("地址")}</span>
        <code className="v">{d.transport === 'stdio' ? d.command : d.url}</code>
      </div>
      {d.last_probe?.at && (
        <div className="mcp-kv">
          <span className="k">{tr("上次验证")}</span>
          <span className="v">
            {d.last_probe.ok ? tr("连通") : tr("连接失败")}
            {typeof d.last_probe.latency_ms === 'number' && ` · ${d.last_probe.latency_ms} ms`}
          </span>
        </div>
      )}
      {d.credentials.length > 0 && (
        <div className="mcp-kv">
          <span className="k">{tr("凭证")}</span>
          <span className="v">
            {d.credentials.map((c) => (
              <span key={c.key} className={`vz-pill${c.filled ? '' : ' warn'}`}>
                {c.key}
                {c.filled ? tr(" 已填") : tr(" 未填")}
              </span>
            ))}
          </span>
        </div>
      )}
      {d.reason && d.status !== 'failed' && <div className="mcp-note">{d.reason}</div>}
      {!d.enabled && d.activation_problems.length > 0 && (
        <div className="mcp-problems">
          <div className="mcp-sub-h">{tr("现在还不能激活：")}</div>
          <ul>
            {d.activation_problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      {d.tools.length > 0 && (
        <>
          <div className="mcp-sub-h">{tr("工具（{0}）", d.tools.length)}</div>
          <ul className="mcp-tools">
            {d.tools.map((t) => (
              <ToolItem key={t.name} tool={t} />
            ))}
          </ul>
        </>
      )}

      {d.skill_md && (
        <div className="vz-ex">
          <button className="vz-ex-h" onClick={() => setMdOpen((v) => !v)}>
            {tr("说明书（SKILL.md）")}
            <span className={`code-chevron${mdOpen ? ' open' : ''}`}>
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                <path d="M4 6l4 4 4-4" />
              </svg>
            </span>
          </button>
          {mdOpen && <pre className="vz-ex-b">{d.skill_md}</pre>}
        </div>
      )}
    </div>
  )
}

/**
 * 一个工具的试调结果。
 * ★ 写类 / 看不出读写的工具按规定不试调——显示成"使用时需确认"，绝不能显示成"验证失败"。
 */
function ToolItem({ tool: t }: { tool: McpTool }) {
  const trial = t.trial ?? {}
  const needsConfirm = t.risk === 'write' || t.risk === 'unknown'
  let state: 'ok' | 'fail' | 'skip' | 'confirm'
  let text: string
  if (trial.ok === true) {
    state = 'ok'
    text = typeof trial.latency_ms === 'number' ? tr("试调通过 · {0} ms", trial.latency_ms) : tr("试调通过")
  } else if (trial.tried) {
    state = 'fail'
    text = tr("试调失败：{0}", trial.error || tr("未知原因"))
  } else if (needsConfirm) {
    state = 'confirm'
    text = tr("不试调 · 使用时需确认")
  } else {
    state = 'skip'
    text = trial.skip_reason ? tr("未试调：{0}", trial.skip_reason) : tr("未试调")
  }

  return (
    <li className={`mcp-tool t-${state}`}>
      <div className="mcp-tool-h">
        <span className="mcp-tool-name">{t.name}</span>
        <span className={`mcp-risk r-${t.risk}`}>{trCode(RISK_LABEL, t.risk)}</span>
      </div>
      {t.description && <div className="mcp-tool-desc">{t.description}</div>}
      <div className="mcp-tool-trial">{text}</div>
    </li>
  )
}

/* ---------------- 验证进度面板 ---------------- */

function RunPanel({ run }: { run: VerifyRun }) {
  const last = run.steps[run.steps.length - 1]
  const v = run.verdict
  return (
    <div className="vz-pipe mcp-run">
      <div className="vz-pipe-h mcp-run-h">
        <span className="mcp-name">{run.name}</span>
        <span className="vz-pipe-status">
          {!run.finished ? (
            <>
              <SpinnerIcon />
              {tr("验证中")}
            </>
          ) : v ? (
            <span className={`mcp-badge st-${v.status}`}>{trCode(STATUS_LABEL, v.status)}</span>
          ) : (
            tr("已结束")
          )}
        </span>
      </div>

      {run.noLlm && (
        <div className="mcp-note">{tr("没配对话模型：有参数的工具会跳过试调，结果多半是「部分可用」。")}</div>
      )}
      {!run.finished && run.steps.length === 0 && (
        <div className="mcp-note">{tr("正在启动。首次用 npx / uvx 要下载包，可能要 10–60 秒。")}</div>
      )}

      {run.steps.length > 0 && (
        <ol className="mcp-steps">
          {run.steps.map((s) => {
            // running 只在它还是最后一步、且流没结束时转圈；后面的步骤到了就算它过了
            const live = s.status === 'running' && s === last && !run.finished
            const st = s.status === 'fail' ? 'fail' : live ? 'live' : 'ok'
            return (
              <li key={s.step} className={`s-${st}`}>
                <span className="mcp-step-ico">{st === 'live' ? <SpinnerIcon /> : st === 'fail' ? '✕' : <CheckIcon />}</span>
                <span className="mcp-step-name">{trCode(STEP_LABEL, s.step)}</span>
                {s.detail && <span className="mcp-step-detail">{s.detail}</span>}
              </li>
            )
          })}
        </ol>
      )}

      {run.trials.length > 0 && (
        <ul className="mcp-trials">
          {run.trials.map((t, i) => (
            <li key={`${t.tool}-${i}`} className={t.ok ? 'ok' : 'fail'}>
              <span className="mcp-step-ico">{t.ok ? <CheckIcon /> : '✕'}</span>
              <span className="mcp-tool-name">{t.tool}</span>
              {typeof t.latency_ms === 'number' && <span className="mcp-step-detail">{t.latency_ms} ms</span>}
              {!t.ok && t.error && <span className="mcp-step-detail err">{t.error}</span>}
            </li>
          ))}
        </ul>
      )}

      {run.errors.map((e) => (
        <div key={e} className="mcp-reason">
          {e}
        </div>
      ))}

      {v && (
        <div className={`mcp-verdict st-${v.status}`}>
          <div>
            {tr("试调成功 {0} 个", v.tools_ok)}
            {v.tools_failed > 0 && tr("，失败 {0} 个", v.tools_failed)}
            {v.tools_skipped > 0 && tr("，未试调 {0} 个（写类按规定不试调）", v.tools_skipped)}
          </div>
          {v.reason && <div className="mcp-verdict-reason">{v.reason}</div>}
          {(v.diff.added?.length || v.diff.removed?.length) ? (
            <div className="mcp-verdict-reason">
              {tr("工具有变化：")}
              {v.diff.added?.length ? tr("新增 {0}", v.diff.added.join(tr("、"))) : ''}
              {v.diff.added?.length && v.diff.removed?.length ? tr("；") : ''}
              {v.diff.removed?.length ? tr("移除 {0}", v.diff.removed.join(tr("、"))) : ''}
            </div>
          ) : null}
          {v.auto_disabled && <div className="mcp-verdict-reason err">{tr("原来是激活的，这次没通过，已自动停用。")}</div>}
          {(v.status === 'ok' || v.status === 'degraded') && !v.auto_disabled && (
            <div className="mcp-verdict-reason">{tr("已入表但停用，回到列表点「激活」后通用助手才能用。")}</div>
          )}
        </div>
      )}
    </div>
  )
}
