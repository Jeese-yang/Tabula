import { tr } from './services/i18n'

export const STAGE_NAMES: Record<string, string> = {
  data_loading: '数据加载',
  data_cleaning: '数据清洗',
  statistical_analysis: '统计分析',
  dashboard_layout: '仪表盘布局',
  visualization: '可视化',
}

export function stageName(stage: string): string {
  if (STAGE_NAMES[stage]) return tr(STAGE_NAMES[stage])
  const chart = /^viz_chart_(\d+)$/.exec(stage)
  return chart ? tr('图表 {0}', chart[1]) : stage
}

interface BaseMessage {
  id: string
}

export interface UserMessage extends BaseMessage {
  kind: 'user'
  text: string
}

export interface AiMessage extends BaseMessage {
  kind: 'ai'
  text: string
  streaming: boolean
}

/**
 * 思考流（对接文档 3.1/3.1a）：意图识别阶段模型逐字说明"为什么判成这个意图"。
 * think 碎片追加到同一气泡，think_done 收束。顺序固定在 route_decision 之前。
 * streaming=true 时展开显示打字机；收束后前端自动折叠成一行，可再展开。
 */
export interface ThinkMessage extends BaseMessage {
  kind: 'think'
  stage: string // 目前固定 'route'
  text: string
  streaming: boolean
}

export interface StepMessage extends BaseMessage {
  kind: 'step'
  text: string
  error?: boolean
  /** 附带的操作按钮。settings = 模型还没配（/route 412），给「去设置」 */
  action?: 'settings'
  detail?: string
}

/** 通用助手进度的七个板块（对接文档 10-14 第八节 progress.kind） */
export type ActivityKind = 'think' | 'plan' | 'read' | 'write' | 'run' | 'web' | 'verify'
export const ACTIVITY_KINDS: ReadonlySet<string> = new Set<ActivityKind>([
  'think', 'plan', 'read', 'write', 'run', 'web', 'verify',
])

export interface TodoItem {
  content: string
  /** pending / in_progress / completed */
  status: string
}

/**
 * 通用助手的一条活动（带 kind 的 progress）。
 *
 * 一次工具调用后端发两条（tool_call / tool_result，同一个 call_id），
 * 前端合成这一条：先 running，结果来了改成 done / failed。
 * 不带 kind 的 progress（分析、训练、脚本）仍是 StepMessage，不走这里。
 */
export interface ActivityMessage extends BaseMessage {
  kind: 'activity'
  activity: ActivityKind
  /** 后端给的人话 message（搜索、兜底展示用） */
  text: string
  callId?: string
  tool?: string
  /** tool_call 的 args_digest（可能被截断，不保证是合法 JSON） */
  args?: string
  /** tool_result 的 digest */
  result?: string
  /**
   * running 进行中 | done 完成 | failed 失败 | skipped 用户拒绝 | blocked 系统拦下
   * | waiting 停在确认卡片 | stopped 流结束时还没等到结果 | info 无状态（think / plan）
   */
  status: 'running' | 'done' | 'failed' | 'skipped' | 'blocked' | 'waiting' | 'stopped' | 'info'
  /** plan 专用：完整清单 */
  todos?: TodoItem[]
  /** verify 专用 */
  passed?: boolean
}

export interface ReportMessage extends BaseMessage {
  kind: 'report'
  text: string
  streaming: boolean
}

export interface CodeMessage extends BaseMessage {
  kind: 'code'
  stage: string
  text: string
  streaming: boolean
}

export interface ShotMessage extends BaseMessage {
  kind: 'shot'
  stage: string
  /** 实时流里直接带的截图。存历史时清空，改存 url（base64 一张就几百 KB） */
  base64: string
  /** 历史快照里的截图地址（后端在分析结束时落盘到 output/<tid>/screenshots/<stage>.png） */
  url?: string
}

export interface ReviewMessage extends BaseMessage {
  kind: 'review'
  reviewStatus?: 'completed' | 'unavailable' | 'unknown'
  stage: string
  passed: boolean
  score: number
  issues: string[]
}

export interface DashboardMessage extends BaseMessage {
  kind: 'dashboard'
  url: string
  /**
   * 该仪表盘所属任务。打开时按它现取地址，而不是直接用 url：
   * 后端会回收闲置仪表盘、再按需拉起，端口会变，旧 url 可能已指向别的任务。
   */
  threadId?: string
}

/** 路由置信度低时后端发来的反问；用户补充后重新打 /route。 */
export interface ClarifyMessage extends BaseMessage {
  kind: 'clarify'
  question: string
  reasoning?: string
}

/** ANN 训练产物（GET /mining/model 拉取后落成一条对话消息）。 */
export interface MiningResultMessage extends BaseMessage {
  kind: 'mining_result'
  report: string
  metrics: Record<string, any>
  charts: string[]
  artifacts: string[]
}

/**
 * 建模中断（对接文档 6）：缺预测列时后端暂停，把推测列发来等用户确认/改列。
 * 与 clarify 不同——这是「原地等」：用户答复后带 thread_id + resume_value 续跑，不重传文件。
 * answered=true 后卡片锁定（禁用按钮），避免重复 resume。
 */
/**
 * 中断的可选项。两种 kind 共用这个结构，但语义不同：
 *  - ambiguous_intent（6.1）：value 是意图，'analysis' | 'mining' | 'predict' | 'script'
 *  - review_choice（6.2d）  ：value 是重做方向，'skill' | 'ui_design'
 * 两者都必须【按数组顺序渲染】，不要硬编码选项。
 */
export interface InterruptOption {
  value: string
  label: string
  /** review_choice 专用：true = 模型推荐的那一项（后端恒放在数组第一个） */
  recommended?: boolean
  /**
   * review_choice 专用：模型给的理由。
   *
   * ★ 非推荐项的 reason 恒为空串，这是后端【刻意】的：模型只评估了它推荐的那一个
   *   方向，硬要它给"换另一个会怎样"的理由容易编出假理由。所以 reason 为空时
   *   只显示 label，不要显示"（无理由）"之类的占位文字。
   */
  reason?: string
  /** pick_sheet 专用：该 sheet 的行列数与前几个表头（最多 8 个），帮用户认出是哪张 */
  rows?: number
  cols?: number
  columns?: string[]
}

/**
 * confirm_requirement 的结构化需求理解（对接文档 6.2c）。
 * 渲染成清单让用户逐条核对，比直接显示 question 大段文字好核。
 */
export interface ScriptRequirement {
  task_summary: string
  input_columns: string[]
  steps: string[]
  output_desc: string
  deps: string[]
}

export interface InterruptMessage extends BaseMessage {
  kind: 'interrupt'
  // 对接文档 6.0：七种 kind
  //  - 'ambiguous_intent'    路由歧义（选分析/训练/预测/脚本），用 options（动态 2~4 项）
  //  - 'missing_target'      建模缺预测列（确认/改列），用 guessedColumn + availableColumns
  //  - 'confirm_requirement' 脚本·确认需求理解，用 summary
  //    ★ 这一种是 intent=script 的【必经流程】，不是异常兜底。不实现则 script 卡死。
  //  - 'review_choice'       分析·终审判不合格，选重做方向，用 options + score/passScore/issues
  //    ★ 唯一发生在【重活之后】的中断（图已出完、报告已生成），所以带 20 秒自动确认。
  //  - 'viz_skill_compare'   图基工坊·插入 skill 与已有基座同类，二选一（对接文档 6.2e）
  //    ★ 首程走 POST /viz-skills，resume 走 POST /route。不是聊天意图。
  //    ★ 空 resume = 保留原版（不改 yaml），与 review_choice 相反。
  //  - 'pick_sheet'          脚本·文件里有多个有数据的 sheet，选处理哪一个（对接文档 6.2f）
  //    ★ 在 confirm_requirement 之前；沙箱已建好，带倒计时自动按推荐项继续。
  //  - 'general_tool_approve' 通用助手·执行命令 / MCP 写类工具前确认（对接文档 10-14 七、7.1）
  //    ★ 首程走 POST /general，resume 走 POST /route。不带自动确认倒计时。
  //  - 'pick_model' / 'invalid_input' 预测相关（本前端尚未接入，落到兜底分支）
  interruptKind: string
  question: string
  threadId: string
  answered: boolean
  // ambiguous_intent / review_choice / viz_skill_compare 共用（按数组顺序渲染）
  options: InterruptOption[]
  // missing_target 专用
  guessedColumn: string
  availableColumns: string[]
  // confirm_requirement 专用
  summary?: ScriptRequirement
  // review_choice 专用：终审打分 / 门槛 / 问题清单，让用户理解为什么要重做
  score?: number
  passScore?: number
  issues?: string[]
  // viz_skill_compare 专用（对接文档 6.2e）
  slot?: string
  chartTypes?: string[]
  existingExcerpt?: string
  incomingExcerpt?: string
  lineage?: string[]
  lineageWarning?: string
  // pick_sheet 专用：后端建议的倒计时秒数（缺省按 20）
  autoConfirmSeconds?: number
}

/**
 * "你的意见已被消化"的回执（对接文档 6.2d 的 review_refined 事件）。
 *
 * 只在 review_choice 中断里【带了 feedback】时才会有（没带意见后端省掉这次模型调用）。
 * 必须渲染出来：用户写了一段意见却看不到任何回应，会以为被吞了。
 */
export interface ReviewRefinedMessage extends BaseMessage {
  kind: 'review_refined'
  /** 最终采用的重做方向：'skill' | 'ui_design' */
  target: string
  /** true = 用户改选了非推荐方向 */
  switched: boolean
  /** 合成后的具体改进指令（后端截断到 500 字符） */
  suggestion: string
  message: string
}

/** 三遍沙箱验证的单个用例（对接文档 3.9 的 script_verified.cases） */
export interface ScriptVerifyCase {
  /** real=用你的真实文件跑 | missing_col=故意删一列 | empty=只有表头 */
  case: string
  passed: boolean
  reason?: string
  /**
   * 这一遍没过是否阻断交付（2026-09-28）。只有 real 是 true；
   * 缺列/空表没过只说明"以后复用不够稳"，本次结果照常交付。
   */
  blocking?: boolean
}

/** 结果表里的一个 sheet（script_verified / script_delivered 的 result_sheets） */
export interface ResultSheet {
  name: string
  rows: number
  cols: number
}

/**
 * 脚本三遍验证结论（对接文档 3.9）。
 * 文档说这是用户判断"脚本靠不靠谱"的主要依据，比任何"生成成功"提示都有说服力。
 */
export interface ScriptVerifiedMessage extends BaseMessage {
  kind: 'script_verified'
  allPassed: boolean
  cases: ScriptVerifyCase[]
  outputFiles: string[]
  message: string
  /** 结果表是否合格（本次能否交付的唯一依据）。老后端没这个字段时为 undefined */
  resultOk?: boolean
  resultSheets?: ResultSheet[]
}

/**
 * 脚本交付产物（对接文档 3.9 的 script_delivered + 第八节的 GET 补全）。
 * script_delivered 事件里已带 zip/script URL，可立刻给下载按钮，不必等 GET；
 * GET 用于补 readme_text 全文（异步补上，不阻塞下载）。
 */
export interface ScriptResultMessage extends BaseMessage {
  kind: 'script_result'
  threadId: string
  /** zip_failed 时为空串 */
  zip: string
  script: string
  results: string[]
  resultCount: number
  /** true = 未通过完整评审但仍交付了，必须显著提示（文档 8.3） */
  degraded: boolean
  degradedNote: string
  /** true = 压缩包没打出来，隐藏 zip 下载改为分别下载 script + results */
  zipFailed: boolean
  message: string
  /** GET /script/artifact 补全的使用说明全文（纯文本，不是 markdown） */
  readmeText?: string
  /**
   * ★ 主交付物（2026-09-28）：一个结果 .xlsx，把它每个 sheet 插进当前工作簿。
   * 老任务没有这个字段（空串），那时退回按 results 列表展示。
   */
  resultXlsx?: string
  resultSheets?: ResultSheet[]
  /** 本次处理的源 sheet（空串 = 文件只有一个 sheet / 未指定） */
  sourceSheet?: string
  /**
   * 结果表自动插入当前工作簿的结果（交付时插一次，不重复）。
   * 缺省 = 没插（不在插件里 / 老 DLL / 老任务没有 result_xlsx），卡片只给下载。
   */
  autoInsert?: { status: 'pending' } | { status: 'ok'; sheets: string[] } | { status: 'error'; error: string }
}

export type ChatMessage =
  | UserMessage
  | AiMessage
  | ThinkMessage
  | StepMessage
  | ActivityMessage
  | ReportMessage
  | CodeMessage
  | ShotMessage
  | ReviewMessage
  | DashboardMessage
  | ClarifyMessage
  | MiningResultMessage
  | InterruptMessage
  | ReviewRefinedMessage
  | ScriptVerifiedMessage
  | ScriptResultMessage

export interface ReportData {
  /** 报告所属任务。仪表盘按它现取地址（GET /analysis/dashboard/{tid} 会按需拉起进程） */
  threadId: string
  markdown: string
  charts: string[]
  screenshots: string[]
}

/** 历史记录状态：决定后端有没有产物 */
export type HistoryStatus = 'done' | 'interrupted' | 'failed' | 'unfinished'

/**
 * 一条历史 = 一个任务（首程 + 所有 resume 续程），后端原样存为 history/<threadId>.json。
 * 产物不进记录：打开时按 threadId + intent 去产物接口现拉。
 */
export interface HistoryRecord {
  threadId: string
  /** 点「新聊天」换一个，历史页按它分组 */
  sessionId: string
  /** route_decision 给出的意图；被 clarify 打断时可能为空串 */
  intent: string
  /** 用户首条提问 */
  question: string
  /** epoch 毫秒 */
  createdAt: number
  status: HistoryStatus
  /** 过程快照：收束后的气泡，截图存 url 不存 base64 */
  messages: ChatMessage[]
}

/** GET /history 列表只返回头部字段 */
export type HistoryHeader = Omit<HistoryRecord, 'messages'> & { sessionId: string | null }
