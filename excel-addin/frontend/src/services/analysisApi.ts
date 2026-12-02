import { tr, type AppLanguage } from './i18n'
import type { HistoryHeader, HistoryRecord, ReportData, ResultSheet } from '../types'

export const API_BASE = `http://127.0.0.1:${window.tabulaBackendPort ?? import.meta.env.VITE_BACKEND_PORT}`

export interface SseEvent {
  event: string
  data: any
}

/**
 * 后端给的产物路径多是相对的（如 /output/{tid}/script/x.zip），必须补成绝对 URL。
 *
 * ★ 为什么非补不可：插件里页面是被 ExcelAddin 的本机服务（127.0.0.1:33448）托管的，
 *   相对路径会解析到【那个服务】上，而它只发 WebContent，没有 /output —— 返回 404 页面，
 *   WebView2 报 ServerBadContent（现象：下载失败）。补成后端端口 才是后端真实产物地址。
 */
export const toAbsUrl = (u: string | null | undefined): string =>
  !u ? '' : u.startsWith('http') ? u : `${API_BASE}${u}`

/** 后端不可达 / 未响应。上层据此给出可读提示，而不是把 "Failed to fetch" 直接甩给用户。 */
export const BACKEND_DOWN = 'BACKEND_DOWN'

/** 建连超时（毫秒）。只管到响应头到达为止，不限制流本身的时长。 */
const CONNECT_TIMEOUT_MS = 8000
// /general discovers MCP tools before sending its SSE headers. A cold tool can take 60s.
const GENERAL_START_TIMEOUT_MS = 120_000

/**
 * 带建连超时的 fetch。
 *
 * ★ 为什么不能直接用 AbortSignal.timeout：/route 是 SSE 长连接，一次分析可以跑几分钟。
 *   给整个请求挂超时会在流中途把它掐掉。所以这里在【响应头到达后】就 clearTimeout，
 *   之后 body 的读取不再受限——超时只用来兜住"后端不在/不 accept"这种建连阶段的卡死。
 *
 * ★ 为什么需要它：端口被僵尸监听套接字占着时（父进程已死、子进程攥着句柄不 accept），
 *   TCP 层连得上但永远没有响应，裸 fetch 会无限期挂着，界面表现为"点了没反应"。
 */
async function fetchWithTimeout(
  url: string, init?: RequestInit, timeoutMs = CONNECT_TIMEOUT_MS, timeoutError = BACKEND_DOWN,
): Promise<Response> {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs)
  try {
    return await fetch(url, { ...init, signal: ctrl.signal })
  } catch (e) {
    console.warn('[analysisApi] 请求失败:', url, e)
    throw new Error(ctrl.signal.aborted ? timeoutError : BACKEND_DOWN)
  } finally {
    clearTimeout(timer)
  }
}

/**
 * 后端连通性探测。发送前调一次，能把"后端没起来"从一堆下游报错里提前分离出来。
 * 只关心能不能通，不解析内容；任何异常都当不通。
 */
export async function checkHealth(): Promise<boolean> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/health`)
    return res.ok
  } catch {
    return false
  }
}

async function* parseSse(response: Response): AsyncGenerator<SseEvent> {
  if (!response.body) return
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let currentEvent = 'message'

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''

    for (const line of lines) {
      if (line.startsWith('event:')) {
        currentEvent = line.slice(6).trim()
        continue
      }
      if (!line.startsWith('data:')) continue
      const raw = line.slice(5).trim()
      if (!raw) continue
      try {
        yield { event: currentEvent, data: JSON.parse(raw) }
      } catch {
        // 后端偶发发出非 JSON 数据行，忽略即可，不中断整条流
      }
    }
  }
}

/**
 * 统一业务入口：POST /route（multipart/form-data）。
 * 后端主管图自动判意图（chat / analysis / mining / predict / script），过程与结果经 SSE 推回。
 * （10-20 起不再有 web_search：联网搜索只在通用助手里，见 10-14 对接文档第十节）
 * 前端不再自己判断走哪个接口——文字必带、文件可选、target_column 建模时可选。
 */
export async function* streamRoute(
  message: string,
  file?: File | null,
  targetColumn?: string,
): AsyncGenerator<SseEvent> {
  const form = new FormData()
  form.append('message', message)
  if (file) form.append('file', file)
  if (targetColumn) form.append('target_column', targetColumn)
  const res = await fetchWithTimeout(`${API_BASE}/route`, { method: 'POST', body: form })
  // 模型还没配（对接文档 9-29 六.2）：带上后端的人话，上层据此给「去设置」按钮
  if (res.status === 412) throw new Error(`${SETTINGS_REQUIRED}|${await errorOf(res)}`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  yield* parseSse(res)
}

/** 通用助手上传上限（对接文档 10-14 二）。前端先拦，省得传完 50MB 才被 400 */
export const GENERAL_MAX_UPLOAD = 50 * 1024 * 1024

/**
 * 通用助手首程：POST /general（对接文档 10-14）。字段同 /route 首程（message + 可选 file，任意类型）。
 * 不走意图路由，事件全是 /route 已有的形状；确认卡片的续跑照旧打 streamResume（POST /route）。
 *
 * 请求前错误：400 空消息/超 50MB、412 没配模型（同 /route）、429 已有 3 个任务在等确认。
 */
export async function* streamGeneral(
  message: string,
  file?: File | null,
  /**
   * 当前会话 id（历史记录用的那个 sessionId，文档 10-14 4.6/五）。
   * 同一会话里它能接着上一轮说（"刚才那个文件再加一行"）；不传 = 独立任务。
   */
  sessionId?: string,
  /**
   * 用户选的本机工作文件夹（10-16）：读、改、执行命令都在这里，出不去。
   * 不传 = 用任务自己的临时目录。不能用的目录后端回 400 bad_work_dir（error 是人话）。
   */
  workDir?: string,
): AsyncGenerator<SseEvent> {
  const form = new FormData()
  form.append('message', message)
  if (file) form.append('file', file)
  if (sessionId) form.append('session_id', sessionId)
  if (workDir) form.append('work_dir', workDir)
  const res = await fetchWithTimeout(
    `${API_BASE}/general`, { method: 'POST', body: form }, GENERAL_START_TIMEOUT_MS,
    tr("通用助手未在两分钟内完成启动。请在 MCP 工坊检查已启用工具的连接状态。"),
  )
  if (res.status === 412) throw new Error(`${SETTINGS_REQUIRED}|${await errorOf(res)}`)
  if (res.status === 404) throw new Error(tr("后端版本太旧，还没有通用助手接口"))
  // 400 / 429 的 error 本身就是人话，原样给用户
  if (!res.ok) throw new Error(await errorOf(res))
  yield* parseSse(res)
}

/** 通用助手的一条记忆（文档 10-14 4.6）。时间是 epoch 秒 */
export interface GeneralMemory {
  id: string
  /** preference = 用户让它记的偏好；experience = 做成功的任务里沉淀的工具经验 */
  kind: 'preference' | 'experience' | string
  server: string
  content: string
  /** user = 用户明确让记；auto = 自动沉淀 */
  source: 'user' | 'auto' | string
  created_at: number
  last_used_at: number
  uses: number
}

/** 记忆列表：GET /general/memories。enabled=false 表示设置里把「通用助手记忆」关了 */
export async function fetchGeneralMemories(): Promise<{ enabled: boolean; items: GeneralMemory[] }> {
  const res = await fetchWithTimeout(`${API_BASE}/general/memories`)
  if (res.status === 404) throw new Error(tr("后端版本太旧，还没有通用助手记忆接口"))
  if (!res.ok) throw new Error(await errorOf(res))
  const d = await res.json()
  return { enabled: Boolean(d.enabled), items: (d.items ?? []) as GeneralMemory[] }
}

/** 删一条记忆。已经不存在（404）也算删掉了——用户要的结果一样 */
export async function deleteGeneralMemory(id: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/general/memories/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  })
  if (!res.ok && res.status !== 404) throw new Error(await errorOf(res))
}

/** 清空全部记忆，返回删了几条 */
export async function clearGeneralMemories(): Promise<number> {
  const res = await fetchWithTimeout(`${API_BASE}/general/memories`, { method: 'DELETE' })
  if (!res.ok) throw new Error(await errorOf(res))
  const d = await res.json().catch(() => ({}))
  return Number((d as any).deleted ?? 0)
}

/**
 * 用户对中断的答复（对接文档 6.1/6.2）：
 *  - ambiguous_intent：pick 选意图（分析/训练）
 *  - missing_target：confirm 用推测列 / edit 改成别的列
 *  - review_choice：confirm 按推荐方向 / pick 改选另一个方向，两者都可附 feedback
 */
export type ResumeValue =
  | { action: 'pick'; intent: string }
  /**
   * review_choice 的「改选另一个重做方向」（对接文档 6.2d）。
   * ★ 字段名是 target 不是 intent —— 与 ambiguous_intent 的 pick 同名但语义不同：
   *   那个选的是意图（analysis/mining），这个选的是重做方向（skill/ui_design）。
   */
  | { action: 'pick'; target: string; feedback?: string }
  /**
   * confirm。三种 kind 共用，语义由中断卡片的 kind 决定：
   *   missing_target      → 用推测的预测列
   *   confirm_requirement → 需求理解无误
   *   review_choice       → 按模型推荐的重做方向（可附 feedback：认同方向但有具体想法）
   */
  | { action: 'confirm'; feedback?: string }
  | { action: 'edit'; column: string }
  /**
   * confirm_requirement 的「要改」（对接文档 6.2c）。
   * ★ feedback 为空时后端会当 confirm 处理（避免空转一轮），
   *   所以前端要在提交前就拦住空输入，别让用户以为提了修改意见却直接开跑。
   */
  | { action: 'revise'; feedback: string }
  /**
   * viz_skill_compare（对接文档 6.2e）。
   * 保留原版：{action:'original'} 或 {action:'confirm'}（空/超时也按原版）。
   * 用新版：  {action:'new'} 或 {action:'pick', value:'new'}。
   * ★ 与 review_choice 相反：空 resume = 不改 yaml，不是按推荐覆盖。
   */
  | { action: 'original' }
  | { action: 'new' }
  /**
   * 也用于 general_tool_approve（对接文档 10-14 四）：value 为 'approve' | 'reject'。
   * 后端认不出的答复一律按拒绝。
   */
  | { action: 'pick'; value: string }
  /**
   * pick_sheet（对接文档 6.2f）：用指定的 sheet。用推荐项发 {action:'confirm'}（倒计时到点也发这个）。
   * 后端容错：空 / 认不出 / sheet 名不存在一律按推荐项继续。
   */
  | { action: 'pick'; sheet: string }

/**
 * 续跑一个被中断的建模会话（对接文档 6.2）：再打一次 POST /route，
 * 但只带 thread_id + resume_value（JSON 字符串），不传 file / message。
 * 后端从断点接着跑，事件流与首程同一套 SSE。
 * 若中断已失效（服务重启 / 太久没答复），后端返回 409 → 抛出可识别错误让上层提示重新发起。
 */
export async function* streamResume(
  threadId: string,
  resumeValue: ResumeValue,
): AsyncGenerator<SseEvent> {
  const form = new FormData()
  form.append('thread_id', threadId)
  form.append('resume_value', JSON.stringify(resumeValue))
  const res = await fetchWithTimeout(`${API_BASE}/route`, { method: 'POST', body: form })
  if (res.status === 409) throw new Error('RESUME_EXPIRED')
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  yield* parseSse(res)
}

async function fetchScreenshots(threadId: string): Promise<string[]> {
  try {
    const res = await fetch(`${API_BASE}/analysis/screenshots/${threadId}`)
    if (!res.ok) return []
    const data = await res.json()
    return ((data.screenshots ?? []) as string[]).map((u) => `${API_BASE}${u}`)
  } catch {
    return []
  }
}

/** 取仪表盘地址的结果：成功给 url；失败区分「文件已不在」和「暂时起不来」，提示不同 */
export type DashboardFetch = { url: string } | { error: string; gone: boolean }

/**
 * 取某任务的仪表盘地址：GET /analysis/dashboard/{tid}。
 *
 * ★ 这个调用有副作用：仪表盘不在跑时后端会当场拉起一个 streamlit（冷启动约 2 秒，
 *   阻塞到端口就绪才返回），而且同时在跑的有上限（默认 3 个），超了会停掉最久没人看的。
 *   所以只能在用户【点打开仪表盘】时调，不能在拉报告时顺手调——否则翻几条历史
 *   就把正在看的仪表盘挤掉了。
 * ★ 不要缓存返回的 url：闲置回收后再拉起，端口可能变，旧 url 甚至会指到别的任务。
 */
export async function fetchDashboard(threadId: string): Promise<DashboardFetch> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}/analysis/dashboard/${threadId}`)
  } catch {
    return { error: tr("连不上分析后端，打不开仪表盘"), gone: false }
  }
  if (res.status === 404) return { error: tr("这次分析的仪表盘文件已不在，无法重新打开"), gone: true }
  if (!res.ok) {
    const d = await res.json().catch(() => ({}))
    return { error: (d as any).error || tr("仪表盘启动失败（HTTP {0}）", res.status), gone: false }
  }
  const data = await res.json().catch(() => ({}))
  const url = (data as any).dashboard_url as string | undefined
  return url ? { url: toAbsUrl(url) } : { error: tr("后端没有返回仪表盘地址"), gone: false }
}

/**
 * 拉分析报告。不含仪表盘地址（见 fetchDashboard 的说明：那个调用会拉起进程）。
 * 有没有仪表盘由界面按 threadId 在点击时再问。
 */
export async function fetchReport(threadId: string): Promise<ReportData> {
  const res = await fetch(`${API_BASE}/analysis/report/${threadId}`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const data = await res.json()
  if (typeof data.report !== 'string' || !data.report.trim()) throw new Error('Empty analysis report')
  const charts = ((data.charts ?? []) as string[]).map(toAbsUrl)
  const screenshots = await fetchScreenshots(threadId)
  return { threadId, markdown: data.report, charts, screenshots }
}

export interface ModelResult {
  report: string
  metrics: Record<string, any>
  charts: string[]
  artifacts: string[]
}

/** 训练中间目录也可能返回 200。交付结果需有报告和训练指标。 */
export function hasModelResult(result: Pick<ModelResult, 'report' | 'metrics'>): boolean {
  return typeof result.report === 'string' && result.report.trim().length > 0 &&
    Object.values(result.metrics ?? {}).some((value) => typeof value === 'number' && Number.isFinite(value))
}

/** 可用于预测的已训练模型（对接文档 7.1） */
export interface TrainedModel {
  model_id: string
  /** 这个模型预测哪一列 */
  target_column: string
  task_type: 'binary_cls' | 'multi_cls' | 'regression' | string
  /** 新数据必须齐备这些列（原始 Excel 列名，可直接跟用户表头比对） */
  required_columns: string[]
  /** 注意：这里混着 task_type 之类的字符串字段，不全是数字 */
  metrics: Record<string, unknown>
  /** usable | marginal（marginal = 未达标，谨慎用） */
  usability: 'usable' | 'marginal' | string
  created_at: string
  /** 10-22 起：ann | linear | random_forest（老模型为 ann；更老的后端没有这个字段） */
  model_kind?: string
}

/**
 * 拉可预测模型清单：GET /models（对接文档 7.1）。
 * 只返回产物齐备且通过交付前推理复核的模型——即真能拿去预测的那些。
 *
 * ★ 后端读注册表失败时返回的是 HTTP 200 + {"models": [], "error": "原因"}，
 *   不是 HTTP 5xx。所以不能只看 res.ok，必须看返回体字段。
 *   这里把 error 原样透出，让调用方决定是提示"暂无可用模型"还是显示原因。
 */
export async function fetchModels(): Promise<{ models: TrainedModel[]; error?: string }> {
  const res = await fetch(`${API_BASE}/models`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const data = await res.json()
  return {
    models: (data.models ?? []) as TrainedModel[],
    error: data.error,
  }
}

/** /predict 成功（对接文档 7.2） */
export interface PredictOk {
  status: 'ok'
  thread_id: string
  model_id: string
  target_column: string
  task: 'classification' | 'regression' | string
  n_rows: number
  /** 完整结果表下载地址（已补成绝对 URL） */
  result_url: string
  sheet_name: string
  result_sheets: ResultSheet[]
  /** 分类是各类计数，回归是 min / max / mean。 */
  distribution: Record<string, number> | null
  note: string
  forced: boolean
  /** 非空务必显示——未见类别 / 分布漂移直接影响结果可信度 */
  warnings: string[]
  /** 前 20 行（含预测列），可直接渲染表格 */
  preview: Record<string, unknown>[]
}

/** 匹配度接近，要用户选模型（need_pick=true） */
export interface PredictNeedPick {
  status: 'need_pick'
  message: string
  candidates: {
    model_id: string
    target_column: string
    score?: number
    reason?: string
    missing_columns?: string[]
  }[]
}

/**
 * 失败：数据校验不过（带 validation_message）或其它错误。
 * 仅在后端明确允许时才能带 force 重试校验失败的预测。
 */
export interface PredictFailed {
  status: 'failed'
  kind: 'validation' | 'error'
  message: string
  model_id?: string
  can_force?: boolean
}

export type PredictResult = PredictOk | PredictNeedPick | PredictFailed

/**
 * 同步预测：POST /predict（对接文档 7.2 / 7.4）。不走 SSE，秒级返回。
 *
 * ★ 三种"没成功"都是 HTTP 200，只看 res.ok 会把它们当成功处理，
 *   必须按返回体字段区分。判定顺序照文档 7.4：
 *     1) need_pick → 让用户选模型后带 model_id 重来
 *     2) error     → 有 validation_message 就是校验不过，否则是其它错误
 *   注意 error 必须放在 need_pick 之后判：need_pick 的响应里【也带 error 字段】
 *   （值是"有 3 个模型匹配度接近…"），先判 error 会把选模型分支误当失败。
 */
export async function runPredict(
  file: File,
  modelId?: string,
  message?: string,
  force?: boolean,
): Promise<PredictResult> {
  const form = new FormData()
  form.append('file', file)
  if (modelId) form.append('model_id', modelId)
  if (message) form.append('message', message)
  if (force !== undefined) form.append('force', String(force))

  const res = await fetch(`${API_BASE}/predict`, { method: 'POST', body: form })
  // 非 200 是真的传输/服务异常（文档说三种失败都是 200），直接抛给上层
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()

  if (d.need_pick) {
    return {
      status: 'need_pick',
      message: d.error ?? tr("有多个模型匹配度接近，请选择一个"),
      candidates: (d.candidates ?? []) as PredictNeedPick['candidates'],
    }
  }

  if (d.error) {
    return {
      status: 'failed',
      kind: d.validation_message ? 'validation' : 'error',
      message: d.validation_message || d.error,
      model_id: d.model_id,
      can_force: d.can_force === true,
    }
  }

  const abs = toAbsUrl
  return {
    status: 'ok',
    thread_id: d.thread_id ?? '',
    model_id: d.model_id ?? '',
    target_column: d.target_column ?? '',
    task: d.task ?? '',
    n_rows: d.n_rows ?? 0,
    result_url: abs(d.result_url),
    sheet_name: d.sheet_name ?? '',
    result_sheets: d.result_sheets ?? [],
    distribution: d.distribution ?? null,
    note: d.note ?? '',
    forced: d.forced === true,
    warnings: (d.warnings ?? []) as string[],
    preview: (d.preview ?? []) as Record<string, unknown>[],
  }
}

/** 脚本交付产物（对接文档 8.1），URL 已补成绝对地址 */
export interface ScriptArtifact {
  thread_id: string
  /** 主交付物压缩包；zip_failed 时为空串 */
  zip: string
  script: string
  results: string[]
  readme: string
  /** 使用说明全文（纯文本） */
  readme_text: string
  /** 主交付物结果表（已补绝对 URL）；老任务为空串 */
  result_xlsx: string
  result_sheets: ResultSheet[]
  /** true = 未通过完整评审但仍交付了（必须显著提示） */
  degraded: boolean
  /** true = 压缩包没打出来，引导用户下 script + results */
  zip_failed: boolean
}

/**
 * 拉脚本产物：GET /script/artifact/{thread_id}（对接文档 8.1）。
 *
 * 用途：script_delivered 事件里已经带了 zip/script URL，可以立刻给下载按钮，
 * 不必等这个 GET。这里主要用于补 readme_text 全文，或刷新页面后重新拉。
 *
 * ★ 404 = thread_id 错或本次没走到交付。返回 null 而不抛错——调用方是"锦上添花"
 *   地补 readme，拉不到不该让已经能用的下载按钮消失。
 */
export async function fetchScriptArtifact(threadId: string): Promise<ScriptArtifact | null> {
  const res = await fetch(`${API_BASE}/script/artifact/${encodeURIComponent(threadId)}`)
  if (res.status === 404) return null
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()
  if (d.error) return null
  const abs = toAbsUrl
  return {
    thread_id: d.thread_id ?? threadId,
    zip: abs(d.zip ?? ''),
    script: abs(d.script ?? ''),
    results: ((d.results ?? []) as string[]).map(abs),
    readme: abs(d.readme ?? ''),
    readme_text: d.readme_text ?? '',
    result_xlsx: abs(d.result_xlsx ?? ''),
    result_sheets: (d.result_sheets ?? []) as ResultSheet[],
    degraded: Boolean(d.degraded),
    zip_failed: Boolean(d.zip_failed),
  }
}

/** 删除单个模型的结果（对接文档 7.5） */
export interface DeleteModelResult {
  /** false 不一定是出错：重复删已删过的也返回 false（幂等），reason 里写原因 */
  ok: boolean
  model_id: string
  removed_from_registry?: boolean
  files_deleted?: boolean
  freed_mb?: number
  reason: string
}

/**
 * 删一个模型：DELETE /models/{model_id}（对接文档 7.5）。
 *
 * ★ 不可逆：移出可预测清单【并删掉磁盘上的模型文件】。调用方必须先做二次确认。
 * ★ 只删 output/{tid}/model/ 这一层，不动同目录的 predict/（历史预测结果）。
 * · 幂等：重复删返回 ok=false（不是 HTTP 错误），reason 说明「注册表里没有 xxx」。
 * · 删完应重新 fetchModels() 刷新清单。
 */
export async function deleteModel(modelId: string): Promise<DeleteModelResult> {
  const res = await fetch(`${API_BASE}/models/${encodeURIComponent(modelId)}`, {
    method: 'DELETE',
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()
  return {
    ok: Boolean(d.ok),
    model_id: d.model_id ?? modelId,
    removed_from_registry: d.removed_from_registry,
    files_deleted: d.files_deleted,
    freed_mb: d.freed_mb,
    reason: d.reason ?? (d.ok ? tr("已删除") : tr("删除未生效")),
  }
}

/** 残留模型目录：占磁盘但不在可预测清单里（训练失败/未达标/半成品） */
export interface OrphanEntry {
  thread_id: string
  artifacts_dir: string
  size_mb: number
  has_weights: boolean
  created_at: string
  reason: string
}

/**
 * 列出残留：GET /models/orphans（对接文档 7.5）。只报告不删。
 * 后端按占用降序返回，方便用户挑大的先删。
 */
export async function fetchOrphans(): Promise<{
  orphans: OrphanEntry[]
  count: number
  total_mb: number
}> {
  const res = await fetch(`${API_BASE}/models/orphans`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()
  return {
    orphans: (d.orphans ?? []) as OrphanEntry[],
    count: d.count ?? 0,
    total_mb: d.total_mb ?? 0,
  }
}

export interface CleanOrphansResult {
  deleted: string[]
  failed: string[]
  freed_mb: number
  count: number
  /** 后端拒绝时（如没带 confirm）返回的错误文案 */
  error?: string
  hint?: string
}

/**
 * 批量清理残留：DELETE /models/orphans?confirm=true（对接文档 7.5）。
 *
 * ★ 不可逆。必须带 confirm=true，否则后端拒绝并返回 error + hint。
 * ★ 只删【不在可预测清单里】的目录，正在用的模型一个不碰。
 * @param threadIds 传了就只删这几个；不传删全部残留。
 */
export async function deleteOrphans(threadIds?: string[]): Promise<CleanOrphansResult> {
  const params = new URLSearchParams({ confirm: 'true' })
  if (threadIds && threadIds.length > 0) {
    params.set('thread_ids', threadIds.join(','))
  }
  const res = await fetch(`${API_BASE}/models/orphans?${params}`, { method: 'DELETE' })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()
  return {
    deleted: (d.deleted ?? []) as string[],
    failed: (d.failed ?? []) as string[],
    freed_mb: d.freed_mb ?? 0,
    count: d.count ?? 0,
    error: d.error,
    hint: d.hint,
  }
}

/**
 * 拉取 ANN 训练产物：GET /mining/model/{tid}。
 * 返回报告 markdown、指标、诊断图 URL、模型资产文件 URL。相对路径补全为绝对 URL。
 */
export async function fetchModelResult(threadId: string): Promise<ModelResult> {
  const res = await fetch(`${API_BASE}/mining/model/${threadId}`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const data = await res.json()
  const abs = toAbsUrl
  return {
    report: data.report ?? '',
    metrics: data.metrics ?? {},
    charts: ((data.charts ?? []) as string[]).map(abs),
    artifacts: ((data.artifacts ?? []) as string[]).map(abs),
  }
}

/** 图基工坊：一条可视化基座（对接文档第九节 GET /viz-skills） */
export interface VizSkillBase {
  name: string
  file?: string
  chart_types: string[]
  when_to_use: string
  simple_when?: string
  has_md: boolean
  lineage: string[]
  /**
   * 预览图 URL（对接文档 9.1，2026-09-20）。
   * 相对路径在 fetch 时补成绝对地址。没有则卡片留白底。
   */
  preview?: string
  /** 给人看的短名（优先 yaml simple.title）。没有则前端去掉 viz_ 前缀兜底。 */
  label?: string
  /**
   * 叠加形态（GET /viz-skills 的 kind，2026-09-24）。
   * single = 单一图；overlay = 同一坐标系叠度量的复合图。
   * 旧基座不带这个字段，按单一图处理。
   */
  kind?: 'single' | 'overlay' | string
  /**
   * 仅 kind=single 有意义。非空（radar / waterfall）= 「加深单一」，
   * 仍是一张图，归在单一图下，不单开一类。
   */
  depth_role?: string
}

/**
 * 拉可视化基座清单：GET /viz-skills。
 * 管理页入口，不是聊天。失败按 HTTP 抛，让调用方显示原因。
 */
export async function fetchVizSkills(): Promise<{ skills_dir: string; bases: VizSkillBase[] }> {
  const res = await fetchWithTimeout(`${API_BASE}/viz-skills`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const d = await res.json()
  return {
    skills_dir: d.skills_dir ?? '',
    bases: ((d.bases ?? []) as VizSkillBase[]).map((b) => ({
      ...b,
      preview: toAbsUrl(b.preview),
    })),
  }
}

/**
 * 删一个可视化基座：DELETE /viz-skills/{name}。
 *
 * 409 = 有变体血缘（has_lineage），yaml 不动，必须当失败处理。
 * 404 = 槽不存在。
 */
export async function deleteVizSkill(name: string): Promise<{
  ok: boolean
  error?: string
  reason?: string
  status: number
}> {
  const res = await fetchWithTimeout(`${API_BASE}/viz-skills/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
  let d: Record<string, unknown> = {}
  try {
    d = (await res.json()) as Record<string, unknown>
  } catch {
    d = {}
  }
  return {
    ok: res.ok && Boolean(d.ok),
    error: typeof d.error === 'string' ? d.error : undefined,
    reason: typeof d.reason === 'string' ? d.reason : undefined,
    status: res.status,
  }
}

/**
 * 插入可视化基座首程：POST /viz-skills（multipart file=.md）。
 * SSE，事件形状与 /route 相同。同类 interrupt 后续走 streamResume，不要再打这里。
 */
export async function* streamVizInsert(file: File, sourceName?: string): AsyncGenerator<SseEvent> {
  const form = new FormData()
  form.append('file', file)
  if (sourceName) form.append('source_name', sourceName)
  const res = await fetchWithTimeout(`${API_BASE}/viz-skills`, { method: 'POST', body: form })
  if (res.status === 501) {
    let msg = tr("插入图未就绪")
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用默认文案 */
    }
    throw new Error(msg)
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用状态码 */
    }
    throw new Error(msg)
  }
  yield* parseSse(res)
}

/**
 * 给一张基座补拍海报：POST /viz-skills/{name}/preview（对接文档 9.4，2026-09-21）。
 *
 * SSE，无 body。没有 interrupt，不要 resume，也不要打 /route。
 * 一次约 30–60 秒。拍失败 yaml 和原海报都不动。
 *
 * done.preview 非空 = 拍成功（相对路径需 toAbsUrl，再加时间戳破缓存）；
 * 空 = 没拍到，卡片保持原样。
 */
export async function* streamVizPreview(name: string): AsyncGenerator<SseEvent> {
  const res = await fetchWithTimeout(
    `${API_BASE}/viz-skills/${encodeURIComponent(name)}/preview`,
    { method: 'POST' },
  )
  if (res.status === 501) {
    let msg = tr("海报预览未就绪（未配置沙箱）")
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用默认文案 */
    }
    throw new Error(msg)
  }
  if (res.status === 404) {
    const d = await res.json().catch(() => ({}))
    throw new Error(d?.error || tr("清单没有这个基座"))
  }
  if (res.status === 400) {
    let msg = tr("非法基座名")
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用默认文案 */
    }
    throw new Error(msg)
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用状态码 */
    }
    throw new Error(msg)
  }
  yield* parseSse(res)
}

/** 海报演示表形状（对接文档 9.3b POST /viz-skills/demo-table） */
export interface VizDemoTable {
  ok: boolean
  rows: number
  numeric: string[]
  category: string[]
  time: string[]
  warnings: string[]
  path?: string
  is_builtin?: boolean
  error?: string
}

function parseDemoTable(d: Record<string, unknown>): VizDemoTable {
  return {
    ok: Boolean(d.ok),
    rows: typeof d.rows === 'number' ? d.rows : 0,
    numeric: (d.numeric as string[]) ?? [],
    category: (d.category as string[]) ?? [],
    time: (d.time as string[]) ?? [],
    warnings: (d.warnings as string[]) ?? [],
    path: typeof d.path === 'string' ? d.path : undefined,
    is_builtin: typeof d.is_builtin === 'boolean' ? d.is_builtin : undefined,
    error: typeof d.error === 'string' ? d.error : undefined,
  }
}

/**
 * 上传海报演示表：POST /viz-skills/demo-table（对接文档 9.3b）。
 *
 * 路径固定一份演示表，覆盖上传。形状不达标只警告不拒收，
 * 所以 200 也要把 warnings 显示出来。坏表 400，已有的演示表不会被冲掉。
 *
 * 复位内置（DELETE）本前端不做。
 */
export async function uploadVizDemoTable(file: File): Promise<VizDemoTable> {
  const form = new FormData()
  form.append('file', file)
  const res = await fetchWithTimeout(`${API_BASE}/viz-skills/demo-table`, {
    method: 'POST',
    body: form,
  })
  let d: Record<string, unknown> = {}
  try {
    d = (await res.json()) as Record<string, unknown>
  } catch {
    d = {}
  }
  if (!res.ok) {
    throw new Error(
      (typeof d.error === 'string' && d.error) ||
        (res.status === 400 ? tr("演示表读不出来，原表未改") : `HTTP ${res.status}`),
    )
  }
  return parseDemoTable(d)
}

/**
 * 生成一份 viz skill：POST /viz-skills/generate（对接文档 9.5，09-23 可传图）。
 *
 * multipart：user_request 和/或 image，至少要有一个，否则 400。
 * 有文字按文字走、不看图；只有图时看成一句短意图。
 * 同类 interrupt 的 resume 打 POST /route，不要重打本接口。
 * done.generated=false = 没写成，yaml 不动。生成成功不自动拍海报。
 */
export async function* streamVizGenerate(
  userRequest: string,
  opts?: { sourceName?: string; image?: File | null },
): AsyncGenerator<SseEvent> {
  const form = new FormData()
  const text = userRequest.trim()
  if (text) form.append('user_request', text)
  if (opts?.sourceName) form.append('source_name', opts.sourceName)
  if (opts?.image) form.append('image', opts.image)
  const res = await fetchWithTimeout(`${API_BASE}/viz-skills/generate`, { method: 'POST', body: form })
  if (res.status === 501) {
    let msg = tr("生成图未就绪")
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用默认文案 */
    }
    throw new Error(msg)
  }
  if (res.status === 400) {
    let msg = tr("请写一句要生成什么样的图，或附一张参考图")
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用默认文案 */
    }
    throw new Error(msg)
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const d = await res.json()
      if (d?.error) msg = String(d.error)
    } catch {
      /* 用状态码 */
    }
    throw new Error(msg)
  }
  yield* parseSse(res)
}

// ===== MCP 工坊（后端 v2/mcp_studio/routes.py，对接文档 10-13）=====
//
// 新增 → 自动验证（SSE）→ 激活。全部接口只认本机来源，否则 403 forbidden_origin。
// ★ 凭证永远只拿到键名和"填没填"，前端也不在本地存任何值。

export type McpStatus = 'pending' | 'ok' | 'degraded' | 'failed'
/** write=写类（用时每次确认）/ read / read_guess=按名字猜的只读 / unknown=看不出（用时也确认） */
export type McpRisk = 'write' | 'read' | 'read_guess' | 'unknown'

export interface McpServer {
  name: string
  transport: string
  command: string
  url: string
  enabled: boolean
  status: McpStatus | string
  reason: string
  /** 非空 = 原来是激活的，重新验证失败后被自动停用 */
  auto_disabled_reason: string
  tools_total: number
  tools_ok: number
  tools_write: number
  /** 含写类工具（按规定不试调，不是错误） */
  unverified: string[]
  credentials: { key: string; filled: boolean }[]
  can_activate: boolean
  registered_at: string
  last_probe: { ok?: boolean; at?: string; latency_ms?: number; error?: string }
  verifying: boolean
}

export interface McpTool {
  name: string
  description: string
  risk: McpRisk | string
  required: string[] | null
  trial: {
    tried?: boolean
    ok?: boolean | null
    args?: unknown
    latency_ms?: number
    result_digest?: string
    error?: string
    skip_reason?: string
  } | null
}

export interface McpServerDetail extends McpServer {
  tools: McpTool[]
  /** 停用状态下现在点激活会被哪些原因拒（空 = 能激活） */
  activation_problems: string[]
  skill_md: string
}

export interface McpAddResult {
  ok: boolean
  added: { name: string; replaced: boolean; placeholders: string[] }[]
  failed: { name: string; reason: string }[]
  /** 整体失败（bad_json / too_large 等）时的人话 */
  error?: string
}

/** 统一把 MCP 接口的错误体转成人话。403 / 500 registry_broken 单独说清楚。 */
async function mcpErrorOf(res: Response): Promise<string> {
  const d = (await res.json().catch(() => ({}))) as Record<string, unknown>
  if (res.status === 403) {
    return (typeof d.reason === 'string' && d.reason) || tr("MCP 接口只接受插件本机页面调用（来源被拒）")
  }
  if (d.error === 'registry_broken') {
    return tr("MCP 注册表文件损坏，请人工检查后再试：{0}", String(d.reason ?? ''))
  }
  return (typeof d.reason === 'string' && d.reason) ||
    (typeof d.error === 'string' && d.error) ||
    `HTTP ${res.status}`
}

/**
 * 列表：GET /mcp-servers。
 * 500 registry_broken 必须抛错，★不能当成空列表——否则用户会以为配置全丢了又去重加一遍。
 */
export async function fetchMcpServers(): Promise<McpServer[]> {
  const res = await fetchWithTimeout(`${API_BASE}/mcp-servers`)
  if (res.status === 404) throw new Error(tr("后端版本太旧，还没有 MCP 工坊接口"))
  if (!res.ok) throw new Error(await mcpErrorOf(res))
  const d = await res.json()
  return (d.servers ?? []) as McpServer[]
}

/** 详情：GET /mcp-servers/{name}。404 = 已被删。 */
export async function fetchMcpServer(name: string): Promise<McpServerDetail> {
  const res = await fetchWithTimeout(`${API_BASE}/mcp-servers/${encodeURIComponent(name)}`)
  if (!res.ok) throw new Error(await mcpErrorOf(res))
  return (await res.json()) as McpServerDetail
}

/**
 * 新增：POST /mcp-servers，body 原样是用户粘的 JSON 文本（三种形态后端都收）。
 * 不验证、同步返回。全部失败是 400 但同样带 failed，所以 400 也要解析 body，不能直接抛。
 */
export async function addMcpServers(rawJson: string): Promise<McpAddResult> {
  const res = await fetchWithTimeout(`${API_BASE}/mcp-servers`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: rawJson,
  })
  if (res.status === 403 || res.status === 404 || res.status >= 500) {
    throw new Error(res.status === 404 ? tr("后端版本太旧，还没有 MCP 工坊接口") : await mcpErrorOf(res))
  }
  const d = (await res.json().catch(() => ({}))) as Record<string, unknown>
  const added = (d.added as McpAddResult['added']) ?? []
  const failed = (d.failed as McpAddResult['failed']) ?? []
  const err =
    !res.ok && added.length === 0 && failed.length === 0
      ? (typeof d.reason === 'string' && d.reason) || (typeof d.error === 'string' && d.error) || `HTTP ${res.status}`
      : undefined
  return { ok: res.ok && Boolean(d.ok), added, failed, error: err || undefined }
}

/** verify 撞上 409：同一个 server 正在验证。上层据此提示"正在验证"而不是报错。 */
export const MCP_BUSY = 'MCP_BUSY'

/**
 * 验证 / 重新验证：POST /mcp-servers/{name}/verify（SSE）。
 * 事件：metadata / mcp_step / mcp_trial / mcp_verified / error / done（done 一定会到）。
 * 前端断开不会中断后端验证，刷新列表即可看到结果。
 */
export async function* streamMcpVerify(name: string): AsyncGenerator<SseEvent> {
  const res = await fetchWithTimeout(`${API_BASE}/mcp-servers/${encodeURIComponent(name)}/verify`, {
    method: 'POST',
  })
  if (res.status === 409) throw new Error(MCP_BUSY)
  if (!res.ok) throw new Error(await mcpErrorOf(res))
  yield* parseSse(res)
}

export type McpToggleResult =
  | { ok: true; server: McpServer }
  | { ok: false; status: number; error: string; reason: string }

/**
 * 激活 / 停用：POST /mcp-servers/{name}/activate|deactivate。
 * 激活被拒是 409 gate，reason 原样给用户看（后端会重查，不信前端的 can_activate）。
 */
export async function toggleMcpServer(name: string, on: boolean): Promise<McpToggleResult> {
  const res = await fetchWithTimeout(
    `${API_BASE}/mcp-servers/${encodeURIComponent(name)}/${on ? 'activate' : 'deactivate'}`,
    { method: 'POST' },
  )
  if (res.status === 403) throw new Error(await mcpErrorOf(res))
  const d = (await res.json().catch(() => ({}))) as Record<string, unknown>
  if (res.ok && d.ok) return { ok: true, server: d.server as McpServer }
  return {
    ok: false,
    status: res.status,
    error: typeof d.error === 'string' ? d.error : '',
    reason:
      (typeof d.reason === 'string' && d.reason) ||
      (res.status === 409 ? tr("这个 MCP 正在验证中") : `HTTP ${res.status}`),
  }
}

/**
 * 删除：DELETE /mcp-servers/{name}。
 * .env 里的凭证不删，env_keys_left 非空要提示用户去设置页清空。
 */
export async function deleteMcpServer(name: string): Promise<{ envKeysLeft: string[] }> {
  const res = await fetchWithTimeout(`${API_BASE}/mcp-servers/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  })
  if (!res.ok) throw new Error(await mcpErrorOf(res))
  const d = (await res.json().catch(() => ({}))) as Record<string, unknown>
  return { envKeysLeft: (d.env_keys_left as string[]) ?? [] }
}

// ===== 历史记录（后端 infra/history_store.py）=====
//
// 后端原样存、原样返回，不理解 messages。tid 只认 uuid（/route 生成的就是 uuid）。
// 单条上限默认 5MB，超了 413 且不落盘——所以截图必须存 url 不存 base64。

/** 历史列表（只有头部字段）。给 sessionId 就只要该会话的；按 createdAt 倒序。 */
export async function listHistory(sessionId?: string): Promise<HistoryHeader[]> {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
  const res = await fetchWithTimeout(`${API_BASE}/history${q}`)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const data = await res.json()
  const items = (data.items ?? []) as HistoryHeader[]
  // 旧版训练遇到过步骤报错就会存 failed。列表只有头部，仅核对这些记录的快照。
  const candidates = items.filter((item) => item.intent === 'mining' && item.status === 'failed')
  const completed = new Set<string>()
  const batchSize = 6
  for (let i = 0; i < candidates.length; i += batchSize) {
    await Promise.all(candidates.slice(i, i + batchSize).map(async ({ threadId }) => {
      const record = await getHistory(threadId).catch(() => null)
      if (record?.status === 'done') completed.add(threadId)
    }))
  }
  return items.map((item) => completed.has(item.threadId) ? { ...item, status: 'done' } : item)
}

/** 取整条记录；不存在返回 null */
export async function getHistory(threadId: string): Promise<HistoryRecord | null> {
  const res = await fetchWithTimeout(`${API_BASE}/history/${threadId}`)
  if (res.status === 404) return null
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const record = (await res.json()) as HistoryRecord
  if (record.intent === 'mining' && record.status === 'failed') {
    const result = record.messages?.[record.messages.length - 1]
    if (result?.kind === 'mining_result' && hasModelResult(result)) return { ...record, status: 'done' }
  }
  return record
}

/** 写入或覆盖一条记录。失败抛错，由调用方决定是否只告警（录制失败不能打断任务本身） */
export async function putHistory(record: HistoryRecord): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/history/${record.threadId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(record),
  })
  if (!res.ok) {
    const d = await res.json().catch(() => ({}))
    throw new Error((d as any).error || `HTTP ${res.status}`)
  }
}

/** 只删历史记录，不删产物。已经不存在（404）也算删成功 */
export async function deleteHistory(threadId: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/history/${threadId}`, { method: 'DELETE' })
  if (!res.ok && res.status !== 404) throw new Error(`HTTP ${res.status}`)
}

// ===== 配置中心（后端 infra/settings_http.py，对接文档 9-29）=====
//
// 清单（分组、中文名、说明、类型、默认值、是否必填）全由后端给，前端照着渲染，
// 后端加减配置项前端不用改。★ 密钥永远只拿到打码值，前端也不在本地存任何密钥。

export type SettingType = 'str' | 'secret' | 'int' | 'float' | 'bool' | 'enum'

export interface SettingItem {
  key: string
  /** 所属分组 id */
  group: string
  label: string
  desc: string
  type: SettingType
  /** secret 没有这个字段 */
  default?: string | number | boolean
  /** 当前生效值（已按类型转好）；secret 是打码值，没设置时是空串 */
  value: string | number | boolean
  is_default?: boolean
  is_set: boolean
  /** .env 里写了非法值，代码实际用的是默认值；raw 是那个非法原文 */
  invalid: boolean
  raw?: string
  required: boolean
  advanced: boolean
  apply: 'live' | 'rebuild' | 'embedding'
  min: number | null
  max: number | null
  unit: string
  options?: string[]
  option_labels?: Record<string, string>
}

export interface SettingGroup {
  id: string
  label: string
  desc: string
  items: SettingItem[]
}

export interface SettingsSnapshot {
  ready: boolean
  app_lang?: AppLanguage
  revision?: number
  missing_required: { key: string; label: string; group: string }[]
  features: Record<string, boolean>
  env_file_exists: boolean
  groups: SettingGroup[]
}

/** 老版本后端不返回配置版本和语言，仍可检测连接状态。 */
export interface SettingsHealth {
  boot_id?: string
  settings_revision?: number
  app_lang?: AppLanguage
}

export async function fetchSettingsHealth(): Promise<SettingsHealth | null> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/health`, { cache: 'no-store' })
    if (!res.ok) return null
    const data = await res.json()
    return {
      boot_id: typeof data?.boot_id === 'string' ? data.boot_id : undefined,
      settings_revision: Number.isSafeInteger(data?.settings_revision) ? data.settings_revision : undefined,
      app_lang: data?.app_lang === 'zh' || data?.app_lang === 'en' ? data.app_lang : undefined,
    }
  } catch {
    return null
  }
}

/** 后端要求先配模型（POST /route 首程 412）。message 里跟着后端给的人话 */
export const SETTINGS_REQUIRED = 'SETTINGS_REQUIRED'

/** /health 的配置状态。后端不通时 reachable=false，此时 ready 不可信 */
export async function fetchSettingsReady(): Promise<{ reachable: boolean; ready: boolean; missing: string[] }> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/health`)
    if (!res.ok) return { reachable: false, ready: true, missing: [] }
    const d = await res.json()
    // 老后端没有这个字段：当已就绪，不误弹设置页
    return { reachable: true, ready: d.settings_ready !== false, missing: d.missing_required ?? [] }
  } catch {
    return { reachable: false, ready: true, missing: [] }
  }
}

// ── 开发日志 / 更新公告（对接文档 10-26 第十节）─────────────────

export interface ChangelogItem {
  /** 不带 v 的版本号，如 "0.2.0" */
  version: string
  /** 第一行 # 标题；没写时后端给 "v0.2.0" */
  title: string
  /** "YYYY-MM-DD" 或 null（没写日期，前端不显示） */
  date: string | null
  /** 正文 markdown，已去掉标题行和日期行 */
  content: string
}

/**
 * GET /changelog：items 已按版本号倒序（最新在前），前端不要再排。
 * 老后端没有这个接口（404）时返回空列表，不当错误。
 */
export async function fetchChangelog(): Promise<{ latest: string | null; items: ChangelogItem[] }> {
  const res = await fetchWithTimeout(`${API_BASE}/changelog`)
  if (res.status === 404) return { latest: null, items: [] }
  if (!res.ok) throw new Error(await errorOf(res))
  const d = await res.json()
  return { latest: d.latest ?? null, items: (d.items ?? []) as ChangelogItem[] }
}

async function errorOf(res: Response): Promise<string> {
  const d = await res.json().catch(() => ({}))
  return (d as any).error || `HTTP ${res.status}`
}

export async function fetchSettings(): Promise<SettingsSnapshot> {
  const res = await fetchWithTimeout(`${API_BASE}/settings`, { cache: 'no-store' })
  if (res.status === 404) throw new Error(tr("后端版本太旧，还没有配置接口"))
  if (!res.ok) throw new Error(await errorOf(res))
  return (await res.json()) as SettingsSnapshot
}

export type SaveSettingsResult =
  | {
      ok: true
      changed: string[]
      rebuilt: boolean
      restart_required?: boolean
      embedding_reset: boolean
      dropped_interrupts: number
      settings: SettingsSnapshot
    }
  /** 422：一项不合法就全部没保存；errors[key] 是写给用户看的话 */
  | { ok: false; error: string; errors: Record<string, string> }

/** 保存：只传改过的项。null = 恢复默认，"" = 清空可选项 */
export async function saveSettings(values: Record<string, unknown>): Promise<SaveSettingsResult> {
  const res = await fetchWithTimeout(`${API_BASE}/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ values }),
  })
  if (res.status === 422) {
    const d = await res.json().catch(() => ({}))
    return { ok: false, error: (d as any).error || tr("有配置项不合法，全部未保存"), errors: (d as any).errors ?? {} }
  }
  if (!res.ok) throw new Error(await errorOf(res))
  return { ok: true, ...(await res.json()) }
}

export interface ProbeStep {
  name: string
  label: string
  /** null = 没测（前一步失败了）——没测不代表没问题 */
  ok: boolean | null
  code: string
  message: string
  elapsed_ms?: number
  detail?: Record<string, unknown>
}

export interface ProbeResult {
  ok: boolean
  model?: string
  message: string
  steps: ProbeStep[]
  /** 400 key_required 等请求级错误（没发出测试） */
  code?: string
}

/**
 * 测试连接（测的是输入框里当前的值，不保存）。字段留空 = 用已保存的值。
 * ★ 一次 2~5 秒，最长 timeout 秒；这里不能套 8 秒的建连超时之外再加限制，
 *   fetchWithTimeout 只管到响应头，而这个接口响应头就是测完才回——所以单独给足时间。
 */
export async function testModel(
  kind: 'llm' | 'vision',
  body: { base_url?: string; api_key?: string; model?: string; timeout?: number },
): Promise<ProbeResult> {
  const timeout = body.timeout ?? 30
  const ctrl = new AbortController()
  // 后端每步各有 timeout，最多三步，再留点余量
  const timer = setTimeout(() => ctrl.abort(), (timeout * 3 + 10) * 1000)
  let res: Response
  try {
    res = await fetch(`${API_BASE}/settings/test/${kind}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, timeout }),
      signal: ctrl.signal,
    })
  } catch (e) {
    console.warn('[analysisApi] 测试连接失败:', e)
    throw new Error(BACKEND_DOWN)
  } finally {
    clearTimeout(timer)
  }
  if (res.status === 400) {
    const d = await res.json().catch(() => ({}))
    return { ok: false, message: (d as any).error || tr("请求有误"), steps: [], code: (d as any).code }
  }
  if (!res.ok) throw new Error(await errorOf(res))
  return (await res.json()) as ProbeResult
}

// ── 经验知识库（对接文档 11 月《前端对接文档_经验知识库》）────────────────
//
// ★ 图谱和详情里有用户数据（列名、用户原话、原始记录正文），只在本页面里展示，
//   不要转发到任何外部服务，也不要写进可分享的导出文件（文档第八节）。

export type LessonKind = 'practice' | 'anti_pattern' | 'pitfall'
export type LessonStatus = 'active' | 'retired' | 'absorbed'
/** 11-10 起多了 general（通用助手）；以后还可能加，所以节点里的 intent 仍按 string 收 */
export type LessonIntent = 'analysis' | 'mining' | 'script' | 'general'

/** 效果读数：n=0 或 mean_delta=null 表示没有可比读数，不能显示成 0 */
export interface LessonEffect {
  n: number
  mean_delta: number | null
  win_rate?: number | null
  metric?: string
}

export interface LessonPatternNode {
  id: string
  type: 'pattern'
  label: string
  kind: LessonKind | string
  intent: string
  decision_point: string
  status: LessonStatus | string
  scope: string
  weight: number
  instances: number
  hit_count: number
  relapse_count: number
  effect: LessonEffect | null
  skills: string[]
  text_source: string
  updated_at: string
}

export interface LessonOtherNode {
  id: string
  type: 'decision_point' | 'skill' | 'absorber'
  label: string
  intent?: string
  decision_point?: string
}

export type LessonNode = LessonPatternNode | LessonOtherNode

export type LessonEdgeType =
  | 'applies_at'
  | 'about_skill'
  | 'variant_of'
  | 'conflicts_with'
  | 'supersedes'
  | 'absorbed_by'

export interface LessonEdge {
  source: string
  target: string
  type: LessonEdgeType | string
}

export interface LessonGraphStats {
  patterns: number
  events: number
  dedupe_ratio?: number
  by_kind: Record<string, number>
  by_status: Record<string, number>
  by_intent: Record<string, number>
  last_compiled_at?: string | null
  truncated?: boolean
  shown: { patterns: number; nodes: number; edges: number }
}

export interface LessonGraph {
  nodes: LessonNode[]
  edges: LessonEdge[]
  /** 永远是全库统计，不受过滤参数影响 */
  stats: LessonGraphStats
  /** 库为空时才有 */
  empty_reason?: 'no_db' | 'no_patterns'
}

export async function fetchLessonGraph(params: {
  intent?: string
  decision_point?: string
  status?: string
  limit?: number
} = {}): Promise<LessonGraph> {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== '') q.set(k, String(v))
  const qs = q.toString()
  const res = await fetchWithTimeout(`${API_BASE}/lessons/graph${qs ? `?${qs}` : ''}`)
  if (res.status === 404) throw new Error(tr('后端版本太旧，还没有经验知识库接口'))
  if (!res.ok) throw new Error(await errorOf(res))
  const d = await res.json()
  return { nodes: d.nodes ?? [], edges: d.edges ?? [], stats: d.stats, empty_reason: d.empty_reason }
}

export interface LessonVersion {
  version: number
  created_at: string
  /** 空串 = 新实例进来、规则重算；否则是 JSON 字符串（含 reason/model/mode），解析失败显示原文 */
  change: string
  snapshot: Record<string, unknown>
}

export interface LessonInstance {
  event_id: string
  /** 可跳到历史记录里那次任务；可能为空串 */
  thread_id: string
  created_at: string
  lesson: string
  skill: string
  count: number
  outcome: { metric?: string; before?: number; after?: number; direction?: string } | null
  user_raw: string
  columns: string[]
  stage: string
}

export interface LessonPatternDetail {
  pattern: {
    id: string
    signature?: string
    intent: string
    intent_label: string
    decision_point: string
    decision_point_label: string
    kind: string
    status: string
    scope: string
    title: string
    rule: string
    why: string
    instead: string
    effect: LessonEffect | null
    examples: string[]
    skills: string[]
    stats: {
      count: number
      instances: number
      hit_count: number
      relapse_count: number
      first_seen?: string
      last_seen?: string
    }
    version: number
    updated_at: string
    text_source: string
  }
  versions: LessonVersion[]
  relations: LessonEdge[]
  instances: LessonInstance[]
  instances_total: number
  feedback: { hit: number; relapse: number }
  manual_status: { status: string; absorber: string; note: string; at: string } | null
  /** 轨迹快照型经验（decision_point=planning）的优化动作轨迹 Markdown 表格；普通经验为空或省略 */
  trajectory_markdown?: string | null
  /** 可选的结构化轨迹摘要（对接 A3） */
  trajectory?: Record<string, unknown> | null
}

/** 不存在的 id 返回 null（404） */
export async function fetchLessonPattern(id: string, instanceLimit = 50): Promise<LessonPatternDetail | null> {
  const res = await fetchWithTimeout(
    `${API_BASE}/lessons/pattern/${encodeURIComponent(id)}?instance_limit=${instanceLimit}`,
  )
  if (res.status === 404) return null
  if (!res.ok) throw new Error(await errorOf(res))
  return (await res.json()) as LessonPatternDetail
}

export interface LessonRebuildState {
  state: 'idle' | 'running' | 'done' | 'failed'
  started_at: string | null
  finished_at: string | null
  result: { patterns?: number; compiled?: number; dedupe_ratio?: number; [k: string]: unknown } | null
  error: string | null
}

/** 启动重建。已在跑（409）不算错，返回当前状态，调用方照常轮询 */
export async function startLessonRebuild(): Promise<LessonRebuildState> {
  const res = await fetchWithTimeout(`${API_BASE}/lessons/rebuild`, { method: 'POST' })
  if (res.status === 202 || res.status === 409) return (await res.json()) as LessonRebuildState
  if (res.status === 404) throw new Error(tr('后端版本太旧，还没有经验知识库接口'))
  throw new Error(await errorOf(res))
}

export async function fetchLessonRebuild(): Promise<LessonRebuildState> {
  const res = await fetchWithTimeout(`${API_BASE}/lessons/rebuild`)
  if (!res.ok) throw new Error(await errorOf(res))
  return (await res.json()) as LessonRebuildState
}

/** 重建进行中不能改状态：调用方据此提示"稍后再试" */
export const LESSON_REBUILD_RUNNING = 'LESSON_REBUILD_RUNNING'

export async function setLessonStatus(
  id: string,
  body: { status: LessonStatus; absorber?: string; note?: string },
): Promise<{ pattern_id: string; status: string; absorber: string | null }> {
  const res = await fetchWithTimeout(`${API_BASE}/lessons/pattern/${encodeURIComponent(id)}/status`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (res.status === 409) throw new Error(LESSON_REBUILD_RUNNING)
  if (!res.ok) throw new Error(await errorOf(res))
  return await res.json()
}
