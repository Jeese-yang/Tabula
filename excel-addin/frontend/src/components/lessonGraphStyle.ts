import { tr, trCode } from '../services/i18n'

/**
 * 经验知识库图谱的配色与文案（对接文档第一、二节）。
 * 图谱页、列表兜底、详情页共用一份，免得三处颜色对不上。
 */

/** 以柔和的绿、红、黄区分三种经验。 */
export const KIND_COLOR: Record<string, string> = {
  practice: '#529b7a',
  anti_pattern: '#ce6d72',
  pitfall: '#b88d32',
}
export const KIND_LABEL: Record<string, string> = {
  practice: '有效做法',
  anti_pattern: '无效做法',
  pitfall: '已知陷阱',
}

export const DP_COLOR = '#6289cd'
export const SKILL_COLOR = '#9a80c5'
export const ABSORBER_COLOR = '#4e9f9a'
/** retired / absorbed 置灰：不再给模型看，但图里仍保留 */
export const INACTIVE_COLOR = '#a2a4a8'
export const DEFAULT_EDGE_COLOR = '#d6d8dd'

export const STATUS_LABEL: Record<string, string> = {
  active: '使用中',
  retired: '已停用',
  absorbed: '已吸收',
}

export const EDGE_STYLE: Record<string, { color: string; size: number; arrow?: boolean; label: string }> = {
  applies_at: { color: DEFAULT_EDGE_COLOR, size: 0.8, label: '用于环节' },
  about_skill: { color: '#e2dbea', size: 0.8, label: '涉及技能' },
  variant_of: { color: '#a7abb3', size: 1.6, label: '同根因变体' },
  // 用线宽和明度突出矛盾关系。
  conflicts_with: { color: '#bc7076', size: 2.1, label: '互相矛盾' },
  supersedes: { color: '#83878e', size: 1.4, arrow: true, label: '取代了' },
  absorbed_by: { color: ABSORBER_COLOR, size: 1.4, arrow: true, label: '被吸收进' },
}

export const INTENT_TABS: { id: string; label: string }[] = [
  { id: '', label: '全部' },
  { id: 'analysis', label: '数据分析' },
  { id: 'mining', label: '模型训练' },
  { id: 'script', label: '脚本生成' },
  // 11-10 第九节：通用助手的经验（全是 pitfall，effect 永远 n=0）
  { id: 'general', label: '通用助手' },
]

/**
 * 页签 = 固定几项 + stats.by_intent 里出现但前端还不认识的子系统（第九节：不认识的键不要丢）。
 * 未知的直接用原始键名当标题。
 */
export function intentTabs(byIntent: Record<string, number> | undefined) {
  const known = new Set(INTENT_TABS.map((t) => t.id))
  const extra = Object.keys(byIntent ?? {})
    .filter((k) => k && !known.has(k))
    .map((k) => ({ id: k, label: k }))
  return [...INTENT_TABS.map((tab) => ({ ...tab, label: tr(tab.label) })), ...extra]
}

const GENERAL_ERR_LABEL: Record<string, string> = {
  path_missing: '路径不存在',
  path_outside: '路径越出工作目录',
  permission: '权限不足 / 只读',
  bad_args: '参数缺失或类型错',
  encoding: '文件编码',
  timeout: '超时',
  cmd_not_found: '命令不存在',
  edit_no_match: '改文件时原文对不上',
  mcp_down: 'MCP 服务连接断开',
  other: '未归类',
}

/**
 * 通用助手经验的场景：signature 形如 general|tool_use|srv:<服务>|tool:<工具>|err:<错误类别>。
 * 不是 general 的、或拆不出来的返回 null。
 */
export function generalScene(signature: string | undefined) {
  if (!signature || !signature.startsWith('general|')) return null
  const seg: Record<string, string> = {}
  for (const part of signature.split('|')) {
    const i = part.indexOf(':')
    if (i > 0) seg[part.slice(0, i)] = part.slice(i + 1)
  }
  if (!seg.srv && !seg.tool && !seg.err) return null
  const srv = seg.srv === 'builtin' ? tr('内置工具') : seg.srv ? tr('MCP 服务 {0}', seg.srv) : ''
  let err = ''
  if (seg.err) {
    // other:<异常名> → 未归类（KeyError）
    const [cls, ...rest] = seg.err.split(':')
    const sub = rest.join(':')
    const category = trCode(GENERAL_ERR_LABEL, cls)
    err = sub ? tr('{0}（{1}）', category, sub) : category
  }
  return { srv, tool: seg.tool ?? '', err }
}

export function isInactive(status: string | undefined) {
  return status === 'retired' || status === 'absorbed'
}

export function scopeText(scope: string | undefined) {
  if (!scope) return ''
  if (scope === 'global') return tr('通用经验')
  if (scope.startsWith('schema:')) return tr('仅限特定表')
  return scope
}

/**
 * 效果读数。★ n=0 或 mean_delta=null 表示没有可比读数（analysis / script 的经验大多如此），
 * 不能显示成 0——那会被读成"试过了，没用"。
 */
export function effectText(e: { n: number; mean_delta: number | null; win_rate?: number | null; metric?: string } | null | undefined) {
  if (!e || !e.n || e.mean_delta === null || e.mean_delta === undefined) return tr('暂无可比读数')
  const d = e.mean_delta
  const sign = d >= 0 ? '+' : ''
  const delta = `${sign}${d.toFixed(3)}`
  const summary = typeof e.win_rate === 'number'
    ? tr('平均 {0}（样本数 {1}，胜率 {2}%）', delta, e.n, Math.round(e.win_rate * 100))
    : tr('平均 {0}（样本数 {1}）', delta, e.n)
  return e.metric ? `${e.metric} ${summary}` : summary
}
