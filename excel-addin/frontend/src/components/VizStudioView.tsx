import { tr } from '../services/i18n'
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react'
import type { ResumeValue, SseEvent, VizDemoTable, VizSkillBase } from '../services/analysisApi'
import {
  BACKEND_DOWN,
  deleteVizSkill,
  fetchVizSkills,
  streamResume,
  streamVizGenerate,
  streamVizInsert,
  streamVizPreview,
  toAbsUrl,
  uploadVizDemoTable,
} from '../services/analysisApi'
import type { InterruptOption } from '../types'
import { Hint } from './Hint'
import { openSkillsFolder } from '../services/hostBridge'
import {
  AttachIcon,
  BackIcon,
  CameraIcon,
  CheckIcon,
  CloseIcon,
  PlusIcon,
  SendArrowIcon,
  SkillIcon,
  SpinnerIcon,
  TrashIcon,
} from './icons'

/** 顶栏三个按钮的悬停说明。用户视角写，不提 HTTP/yaml。 */
const GEN_TITLE =
  '说一句想要的图，比如「气泡图」「环形饼图」。生成后自动加入数据分析智能体的 skill 基座。'
const IMPORT_TITLE = '已经写好 .md 模板的话从这里传。普通用户用不到。'

interface VizStudioViewProps {
  onBack: () => void
}

interface LogLine {
  id: string
  text: string
  error?: boolean
}

interface CompareState {
  threadId: string
  question: string
  options: InterruptOption[]
  slot: string
  chartTypes: string[]
  existingExcerpt: string
  incomingExcerpt: string
  lineage: string[]
  lineageWarning: string
  answered: boolean
}

let seq = 0
const nid = () => `vz${++seq}`

function humanError(e: unknown): string {
  const msg = (e as Error)?.message || String(e)
  if (msg === BACKEND_DOWN) {
    return tr("连不上分析后端。请确认后端已启动。")
  }
  if (msg === 'RESUME_EXPIRED') {
    return tr("对比会话已失效，请重新上传这份模板。")
  }
  return msg
}

/** 同一 png 路径覆盖后浏览器会拿缓存。加查询串逼它重拉。 */
function bustCache(url: string): string {
  if (!url) return url
  const join = url.includes('?') ? '&' : '?'
  return `${url}${join}t=${Date.now()}`
}

/**
 * 图基工坊（对接文档第九节 + 6.2e + 9.4 + 9.5）。
 *
 * 管理页，不是聊天。列表 / 删除同步；插入走 POST /viz-skills SSE；
 * 生成走 POST /viz-skills/generate，同类对比 resume 打 POST /route，不要重打 generate。
 */
export function VizStudioView({ onBack }: VizStudioViewProps) {
  const [bases, setBases] = useState<VizSkillBase[]>([])
  const [skillsDir, setSkillsDir] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [confirmDel, setConfirmDel] = useState<string | null>(null)

  const [logs, setLogs] = useState<LogLine[]>([])
  const [think, setThink] = useState<{ text: string; streaming: boolean; stage?: string } | null>(null)
  const [genPrompt, setGenPrompt] = useState('')
  const [genOpen, setGenOpen] = useState(false)
  const [genImage, setGenImage] = useState<File | null>(null)
  const [thinkOpen, setThinkOpen] = useState(true)
  // 日志中台整体可折叠。新一轮开始时展开，处理完默认收起——状态行始终留着。
  const [pipeOpen, setPipeOpen] = useState(true)
  const [compare, setCompare] = useState<CompareState | null>(null)
  const [busy, setBusy] = useState(false)
  const [shooting, setShooting] = useState<string | null>(null)
  const [demo, setDemo] = useState<VizDemoTable | null>(null)
  const [demoBusy, setDemoBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const demoRef = useRef<HTMLInputElement>(null)
  const genInputRef = useRef<HTMLInputElement>(null)
  const genImageRef = useRef<HTMLInputElement>(null)
  const thinkBuf = useRef('')

  /** 在资源管理器里打开图基目录。不展示路径，只给一个按钮。 */
  const browseDir = () => {
    if (!skillsDir) return
    if (!openSkillsFolder(skillsDir)) {
      setErr(tr("当前环境打不开文件夹。请在 Excel 插件里使用，并确认插件已更新。"))
    }
  }

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      const r = await fetchVizSkills()
      setBases(r.bases)
      setSkillsDir(r.skills_dir)
    } catch (e) {
      setErr(humanError(e))
      setBases([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const pushLog = (text: string, error = false) => {
    setLogs((prev) => [...prev, { id: nid(), text, error }])
  }

  /**
   * 消费插入 SSE（首程或 resume 续程共用）。
   * 只认 progress / think / interrupt / error / done，其余当进度行。
   * 不往聊天会话里塞消息——这条链路不是对话。
   */
  const consume = useCallback(async (stream: AsyncGenerator<SseEvent>) => {
    let interrupted = false
    // 生成路径：done.generated=false 表示没写成。插入路径没有这个字段，当 null。
    let generated: boolean | null = null
    try {
      for await (const ev of stream) {
        const p = ev.data ?? {}
        switch (ev.event) {
          case 'metadata':
            break
          case 'think': {
            const chunk = (p.content as string) ?? ''
            if (!chunk) break
            thinkBuf.current += chunk
            const snap = thinkBuf.current
            const stage = (p.stage as string) || undefined
            setThink((t) => ({ text: snap, streaming: true, stage: stage ?? t?.stage }))
            setThinkOpen(true)
            break
          }
          case 'think_done':
            setThink((t) => (t ? { ...t, streaming: false } : t))
            setThinkOpen(false)
            break
          case 'interrupt': {
            interrupted = true
            setThink((t) => (t ? { ...t, streaming: false } : t))
            const opts = (p.options as InterruptOption[]) ?? []
            setCompare({
              threadId: (p.thread_id as string) ?? '',
              question: (p.question as string) ?? '',
              options: opts,
              slot: (p.slot as string) ?? '',
              chartTypes: (p.chart_types as string[]) ?? [],
              existingExcerpt: (p.existing_excerpt as string) ?? '',
              incomingExcerpt: (p.incoming_excerpt as string) ?? '',
              lineage: (p.lineage as string[]) ?? [],
              lineageWarning: (p.lineage_warning as string) ?? '',
              answered: false,
            })
            break
          }
          case 'error':
            pushLog((p.message as string) || (p.error as string) || tr("未知错误"), true)
            break
          case 'done':
            if (p.generated === false) generated = false
            else if (p.generated === true) generated = true
            break
          default: {
            const text = (p.message as string) || (p.error as string) || ''
            if (text) pushLog(text, ev.event === 'error')
            break
          }
        }
      }
    } catch (e) {
      pushLog(humanError(e), true)
    }
    return { interrupted, generated }
  }, [])

  const startInsert = async (file: File) => {
    setBusy(true)
    setLogs([])
    setThink(null)
    setCompare(null)
    setPipeOpen(true)
    thinkBuf.current = ''
    pushLog(tr("正在审阅 {0}…", file.name))
    const { interrupted } = await consume(streamVizInsert(file, file.name))
    setBusy(false)
    if (!interrupted) {
      // 全新图型或坏模板：流水线跑完。刷新列表——insert 成功才看得见新槽。
      await load()
    }
  }

  /**
   * 一句话或一张图生成 skill（对接文档 9.5，09-23 可传图）。
   * 有文字按文字走、不看图；只有图时看成一句短意图。
   * 同类 interrupt 之后 resume 打 /route，不要重打 generate。
   * 成功不自动拍海报。
   */
  const startGenerate = async () => {
    const text = genPrompt.trim()
    if ((!text && !genImage) || busy || shooting) return
    setBusy(true)
    setLogs([])
    setThink(null)
    setCompare(null)
    setPipeOpen(true)
    thinkBuf.current = ''
    pushLog(text ? tr("正在根据描述生成 skill…") : tr("正在根据参考图生成 skill…"))
    const { interrupted, generated } = await consume(
      streamVizGenerate(text, { image: genImage }),
    )
    setBusy(false)
    if (interrupted) return
    if (generated === false) {
      pushLog(tr("没写成，清单未改"), true)
      return
    }
    setGenPrompt('')
    setGenImage(null)
    if (genImageRef.current) genImageRef.current.value = ''
    setGenOpen(false)
    await load()
  }

  // 点开输入条就聚焦，省一次点击。收起时不抢焦点。
  useEffect(() => {
    if (genOpen) genInputRef.current?.focus()
  }, [genOpen])

  const resumeCompare = async (value: ResumeValue) => {
    if (!compare || compare.answered) return
    setCompare((c) => (c ? { ...c, answered: true } : c))
    setBusy(true)
    const { interrupted } = await consume(streamResume(compare.threadId, value))
    setBusy(false)
    if (!interrupted) {
      setCompare(null)
      await load()
    }
  }

  const doDelete = async (name: string) => {
    setDeleting(name)
    setErr(null)
    try {
      const r = await deleteVizSkill(name)
      if (!r.ok) {
        const why = r.reason || r.error || tr("删除未生效")
        setErr(r.status === 409 ? why : why)
      }
      setConfirmDel(null)
      await load()
    } catch (e) {
      setErr(humanError(e))
    } finally {
      setDeleting(null)
    }
  }

  const onPickFile = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (!/\.md$/i.test(f.name)) {
      setErr(tr("只接受成品 .md 模板"))
      return
    }
    void startInsert(f)
  }

  const DEMO_TITLE =
    tr("只影响封面图长什么样，用来验证图能不能画出来，不影响分析结果。换表后要重新生成封面才会生效。")

  const onPickDemo = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (!/\.xlsx?$/i.test(f.name)) {
      setErr(tr("只接受 .xlsx / .xls"))
      return
    }
    setDemoBusy(true)
    setErr(null)
    try {
      const r = await uploadVizDemoTable(f)
      setDemo(r)
      const bits = demoSummary(r)
      pushLog(bits ? tr("演示表已更新：{0}", bits) : tr("演示表已更新"))
      for (const w of r.warnings) pushLog(w)
    } catch (err) {
      setErr(humanError(err))
    } finally {
      setDemoBusy(false)
    }
  }

  /**
   * 给一张卡补拍海报（对接文档 9.4）。
   * 独立 SSE，无 interrupt。页面上一次只拍一张：进度都写进同一条流水线，
   * 并行会把两份 progress 搅在一起。同一张卡拍的时候也禁用重复点。
   */
  const shootPoster = async (name: string) => {
    if (busy || shooting) return
    setShooting(name)
    setErr(null)
    setPipeOpen(true)
    pushLog(tr("正在为 {0} 生成海报…", name))
    let preview = ''
    try {
      for await (const ev of streamVizPreview(name)) {
        const p = ev.data ?? {}
        if (ev.event === 'progress') {
          const text = (p.message as string) || (p.error as string) || ''
          if (text) pushLog(text)
        } else if (ev.event === 'error') {
          pushLog((p.message as string) || (p.error as string) || tr("截图失败"), true)
        } else if (ev.event === 'done') {
          preview = (p.preview as string) ?? ''
        }
      }
    } catch (e) {
      pushLog(humanError(e), true)
      setErr(humanError(e))
    } finally {
      setShooting(null)
    }
    if (preview) {
      const url = bustCache(toAbsUrl(preview))
      setBases((prev) => prev.map((b) => (b.name === name ? { ...b, preview: url } : b)))
    }
    // preview 为空：原海报和清单都没动，不要清空卡片
  }

  const pipelineOpen = logs.length > 0 || think !== null || compare !== null || busy || shooting !== null

  return (
    <section className="pane">
      <div className="view-toolbar vz-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}
        </button>
        <span className="view-title">{tr("图基工坊")}</span>
        <Hint text={tr("刷新当前基座清单")}>
          <button
            className="link-btn vz-tool"
            disabled={loading || busy || shooting !== null}
            onClick={() => void load()}
          >
            {loading ? <SpinnerIcon /> : tr("刷新")}
          </button>
        </Hint>
        <Hint wide text={tr(GEN_TITLE)}>
          <button
            className="btn-soft vz-gen-open"
            disabled={busy || shooting !== null}
            onClick={() => setGenOpen((v) => !v)}
          >
            <SkillIcon />
            {tr("AI 生成skill")}
          </button>
        </Hint>
        {skillsDir && (
          <Hint text={tr("在资源管理器里打开基座所在的文件夹")}>
            <button type="button" className="btn-soft vz-path-btn" onClick={browseDir}>
              {tr("浏览 skill")}
            </button>
          </Hint>
        )}
        <Hint wide text={tr(IMPORT_TITLE)}>
          <button
            className="btn-soft vz-insert-btn"
            disabled={busy || shooting !== null}
            onClick={() => fileRef.current?.click()}
          >
            <PlusIcon />
            {tr("导入skill")}
          </button>
        </Hint>
        <Hint wide text={DEMO_TITLE}>
          <button
            className="btn-soft vz-demo-btn"
            disabled={busy || shooting !== null || demoBusy}
            onClick={() => demoRef.current?.click()}
          >
            {demoBusy ? <SpinnerIcon /> : <AttachIcon />}
            {tr("更新验证excel表")}
          </button>
        </Hint>
      </div>

      <input
        ref={fileRef}
        type="file"
        accept=".md,text/markdown"
        style={{ display: 'none' }}
        onChange={onPickFile}
      />
      <input
        ref={demoRef}
        type="file"
        accept=".xlsx,.xls"
        style={{ display: 'none' }}
        onChange={(e) => void onPickDemo(e)}
      />

      <div className="view-scroll vz-scroll">
        <p className="view-lede">
          {tr("数据分析智能体画图用的基座。这里增删会改变它挑哪种图、仪表盘长什么样，请合理规划。与现有图同类时会停下来让你选留哪一版。")}
        </p>

        {err && (
          <div className="dm-alert err">
            {err}
            <button className="rm" title={tr("关闭")} onClick={() => setErr(null)}>
              ×
            </button>
          </div>
        )}
        {demo && demo.warnings.length > 0 && (
          <div className="dm-alert">
            {demo.warnings.map((w) => (
              <div key={w}>{w}</div>
            ))}
          </div>
        )}

        {/* 点过「AI 生成skill」才出现的输入条。形态照聊天输入框：
            左附件、中文本、右发送。附件走 image 字段（png/jpg/webp/gif，≤8MB）。
            有文字按文字走、不看图；只有图时看成一句短意图。
            放在日志中台之上：中台是这轮的产出，输入是发起它的地方。 */}
        {genOpen && (
          <div className="vz-gen">
            <input
              ref={genImageRef}
              type="file"
              accept="image/png,image/jpeg,image/webp,image/gif,.png,.jpg,.jpeg,.webp,.gif"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0]
                e.target.value = ''
                if (!f) return
                if (f.size > 8 * 1024 * 1024) {
                  setErr(tr("参考图不能超过 8MB"))
                  return
                }
                if (!/^image\/(png|jpeg|webp|gif)$/i.test(f.type) && !/\.(png|jpe?g|webp|gif)$/i.test(f.name)) {
                  setErr(tr("只接受 png / jpg / webp / gif"))
                  return
                }
                setGenImage(f)
              }}
            />
            <Hint text={tr("附一张参考图。有文字时按文字生成，不看图；只附图时看成一句想要的图。")}>
              <button
                className={`vz-gen-attach${genImage ? ' has-file' : ''}`}
                disabled={busy || shooting !== null}
                onClick={() => genImageRef.current?.click()}
              >
                <AttachIcon />
              </button>
            </Hint>
            <input
              ref={genInputRef}
              className="vz-gen-input"
              type="text"
              placeholder={tr("说一句想要的图，比如「气泡图」「环形饼图」")}
              value={genPrompt}
              disabled={busy || shooting !== null}
              onChange={(e) => setGenPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  setGenOpen(false)
                  return
                }
                if (e.key !== 'Enter') return
                if (e.nativeEvent.isComposing) return
                e.preventDefault()
                void startGenerate()
              }}
            />
            <Hint text={tr("生成后自动加入数据分析智能体的 skill 基座")}>
              <button
                className="vz-gen-send"
                disabled={busy || shooting !== null || (!genPrompt.trim() && !genImage)}
                onClick={() => void startGenerate()}
              >
                {busy ? <SpinnerIcon /> : <SendArrowIcon />}
              </button>
            </Hint>
          </div>
        )}
        {genOpen && genImage && (
          <div className="vz-gen-chip">
            <span className="name">{genImage.name}</span>
            <button
              className="rm"
              title={tr("移除参考图")}
              onClick={() => {
                setGenImage(null)
                if (genImageRef.current) genImageRef.current.value = ''
              }}
            >
              <CloseIcon />
            </button>
          </div>
        )}

        {pipelineOpen && (
          <div className={`vz-pipe${pipeOpen ? '' : ' is-folded'}`}>
            <button className="vz-pipe-h" onClick={() => setPipeOpen((v) => !v)}>
              <span className="vz-pipe-status">
                {busy ? tr("智能体处理中") : shooting ? tr("正在生成海报") : compare ? tr("等待选择") : tr("处理完毕")}
                {!busy && !shooting && !compare && <CheckIcon />}
              </span>
              <span className={`code-chevron${pipeOpen ? ' open' : ''}`}>
                <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                  <path d="M4 6l4 4 4-4" />
                </svg>
              </span>
            </button>
            {pipeOpen && logs.length > 0 && (
              <ol className="vz-logs">
                {logs.map((l) => (
                  <li key={l.id} className={l.error ? 'err' : undefined}>
                    {l.text}
                  </li>
                ))}
              </ol>
            )}
            {pipeOpen && think && (
              <div className={`vz-think${think.streaming ? ' live' : ''}`}>
                <button className="vz-think-h" onClick={() => setThinkOpen((v) => !v)}>
                  <span>
                    {think.streaming
                      ? think.stage === 'viz_gen'
                        ? tr("正在仿写模板")
                        : tr("归类思考")
                      : think.stage === 'viz_gen'
                        ? tr("仿写依据")
                        : tr("归类依据")}
                  </span>
                  <span className={`code-chevron${thinkOpen ? ' open' : ''}`}>
                    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                      <path d="M4 6l4 4 4-4" />
                    </svg>
                  </span>
                </button>
                {thinkOpen && (
                  <div className="vz-think-b">
                    {think.text}
                    {think.streaming && <span className="code-cursor" />}
                  </div>
                )}
              </div>
            )}
            {pipeOpen && compare && <ComparePanel state={compare} busy={busy} onPick={resumeCompare} />}
          </div>
        )}

        {loading && bases.length === 0 && !err && (
          <div className="empty-hint">{tr("正在读取基座清单…")}</div>
        )}
        {!loading && bases.length === 0 && !err && (
          <div className="empty-hint">{tr("还没有可视化基座。用「AI 生成skill」说一句想要的图，或「导入skill」上传成品 .md。")}</div>
        )}

        <div className="vz-groups">
          {groupBases(bases).map((g) => (
            <div className={`vz-group vz-group--${g.key}`} key={g.key}>
              <div className="vz-group-h">
                {g.title}
                <span className="vz-group-n">{g.items.length}</span>
              </div>
              <div className="vz-grid">
                {g.items.map((b) => (
                  <SkillCard
                    key={b.name}
                    base={b}
                    confirming={confirmDel === b.name}
                    deleting={deleting === b.name}
                    shooting={shooting === b.name}
                    disabled={busy}
                    onAskDelete={() => setConfirmDel(b.name)}
                    onCancel={() => setConfirmDel(null)}
                    onConfirm={() => void doDelete(b.name)}
                    onShoot={() => void shootPoster(b.name)}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

function groupBases(bases: VizSkillBase[]): { key: string; title: string; items: VizSkillBase[] }[] {
  // kind 来自 GET /viz-skills：overlay = 同一坐标系叠度量的复合图，其余（含
  // depth_role 非空的「加深单一」，以及旧基座缺字段的）都是单一图。
  // 空组不渲染，免得清单里一种都没有时留一个空标题。
  const single = bases.filter((b) => b.kind !== 'overlay')
  const overlay = bases.filter((b) => b.kind === 'overlay')
  return [
    { key: 'single', title: tr("单一图"), items: single },
    { key: 'overlay', title: tr("复合图"), items: overlay },
  ].filter((g) => g.items.length > 0)
}

function demoSummary(d: VizDemoTable): string {
  const parts: string[] = []
  if (d.rows) parts.push(tr("行数 {0}", d.rows))
  if (d.numeric.length) parts.push(tr("数值列 {0}", d.numeric.length))
  if (d.category.length) parts.push(tr("分类列 {0}", d.category.length))
  if (d.time.length) parts.push(tr("时间列 {0}", d.time.length))
  return parts.join('，')
}

function SkillCard({
  base,
  confirming,
  deleting,
  shooting,
  disabled,
  onAskDelete,
  onCancel,
  onConfirm,
  onShoot,
}: {
  base: VizSkillBase
  confirming: boolean
  deleting: boolean
  shooting: boolean
  disabled: boolean
  onAskDelete: () => void
  onCancel: () => void
  onConfirm: () => void
  onShoot: () => void
}) {
  const [open, setOpen] = useState(false)
  const blocked = base.lineage.length > 0
  const title = base.label || base.name.replace(/^viz_/, '').replace(/_/g, ' ')
  const keepOpen = confirming || shooting

  return (
    <article
      className={`vz-card${deleting ? ' is-busy' : ''}${open ? ' is-open' : ''}${base.preview ? ' has-preview' : ''}`}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => {
        if (!keepOpen) setOpen(false)
      }}
    >
      <button
        type="button"
        className="vz-poster"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {base.preview ? (
          <img className="vz-shot" src={base.preview} alt="" />
        ) : (
          <div className="vz-shot-ph" aria-hidden="true" />
        )}
        <span className="vz-caption">{title}</span>
        {shooting && (
          <span className="vz-shooting">
            <SpinnerIcon />
            {tr("生成海报中")}
          </span>
        )}
      </button>

      <div
        className={`vz-info${open || keepOpen ? ' is-on' : ''}${confirming ? ' is-confirm' : ''}`}
        onClick={() => {
          if (!keepOpen) setOpen(false)
        }}
      >
        {confirming ? (
          <div className="vz-del-confirm" onClick={(e) => e.stopPropagation()}>
            <div className="vz-del-copy">
              <p>{tr("删除 {0}？从列表移除，连封面一起删，不可逆。", base.name)}</p>
              {blocked && (
                <p className="vz-lineage">{tr("变体仍指向此槽：{0}", base.lineage.slice(0, 4).join(tr("、")))}</p>
              )}
            </div>
            <div className="vz-del-actions">
              <button className="btn-soft" disabled={deleting} onClick={onCancel}>
                {tr("取消")}
              </button>
              <button className="btn-soft vz-del-go" disabled={deleting} onClick={onConfirm}>
                {deleting ? tr("删除中…") : tr("确认删除")}
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="vz-info-name">{base.name}</div>
            {base.when_to_use && (
              <div className="vz-use-scroll">
                <p className="vz-use">{base.when_to_use}</p>
              </div>
            )}
            {base.chart_types.length > 0 && (
              <div className="vz-types">
                {base.chart_types.map((t) => (
                  <span className="vz-pill" key={t}>
                    {t}
                  </span>
                ))}
              </div>
            )}
            {!base.has_md && <span className="vz-pill warn">{tr("缺正文")}</span>}
            {blocked && (
              <p className="vz-lineage">{tr("变体仍指向此槽：{0}", base.lineage.slice(0, 4).join(tr("、")))}</p>
            )}
            <div className="vz-card-actions" onClick={(e) => e.stopPropagation()}>
              <Hint
                wide
                text={tr("对这张图做可视化验证：在沙箱里真跑一遍再截图，可以看出初版效果。约半分钟。")}
              >
                <button
                  className="btn-soft vz-shot-btn"
                  disabled={disabled || shooting || deleting}
                  onClick={onShoot}
                >
                  {shooting ? <SpinnerIcon /> : <CameraIcon />}
                  {base.preview ? tr("重新生成封面") : tr("生成封面")}
                </button>
              </Hint>
              <Hint text={blocked ? tr("还有变体指向这个槽，删不掉") : tr("从列表移除，连封面一起删")}>
                <button
                  className="vz-del"
                  disabled={disabled || blocked || deleting || shooting}
                  onClick={onAskDelete}
                >
                  <TrashIcon />
                </button>
              </Hint>
            </div>
          </>
        )}
      </div>
    </article>
  )
}

function ComparePanel({
  state,
  busy,
  onPick,
}: {
  state: CompareState
  busy: boolean
  onPick: (v: ResumeValue) => void
}) {
  const options =
    state.options.length > 0
      ? state.options
      : [
          { value: 'original', label: tr("保留原版"), recommended: true, reason: tr("默认不覆盖生产基座") },
          { value: 'new', label: tr("用新版覆盖"), recommended: false, reason: '' },
        ]
  const rec = options.find((o) => o.recommended)
  return (
    <div className="vz-cmp">
      <div className="vz-cmp-q">{state.question}</div>
      {state.slot && (
        <div className="vz-cmp-meta">
          {state.slot}
          {state.chartTypes.length > 0 && <span> · {state.chartTypes.join(' / ')}</span>}
        </div>
      )}
      {rec?.reason && <div className="vz-cmp-hint">{rec.reason}</div>}
      {state.lineageWarning && <div className="vz-lineage">{state.lineageWarning}</div>}
      {(state.existingExcerpt || state.incomingExcerpt) && (
        <div className="vz-excerpts">
          <Excerpt title={tr("原版")} text={state.existingExcerpt} />
          <Excerpt title={tr("来稿")} text={state.incomingExcerpt} />
        </div>
      )}
      <div className="vz-cmp-actions">
        {options.map((opt) => (
          <button
            key={opt.value}
            className={`btn-soft${opt.recommended ? ' is-rec' : ''}`}
            disabled={state.answered || busy}
            onClick={() =>
              onPick(opt.value === 'new' ? { action: 'new' } : { action: 'original' })
            }
          >
            {opt.label}
          </button>
        ))}
      </div>
      {state.answered && <div className="it-done">{tr("已提交，继续…")}</div>}
    </div>
  )
}

function Excerpt({ title, text }: { title: string; text: string }) {
  const [open, setOpen] = useState(false)
  if (!text) return null
  return (
    <div className="vz-ex">
      <button className="vz-ex-h" onClick={() => setOpen((v) => !v)}>
        {title}
        <span className={`code-chevron${open ? ' open' : ''}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>
      {open && <pre className="vz-ex-b">{text}</pre>}
    </div>
  )
}
