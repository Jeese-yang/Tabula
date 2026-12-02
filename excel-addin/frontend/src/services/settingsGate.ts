import { tr } from './i18n'
import { useSyncExternalStore } from 'react'
import type { SettingsSnapshot } from './analysisApi'

/**
 * 发送门槛：除 Tavily 外的三组密钥（推理模型 / 视觉模型 / Daytona）都得配好，
 * 两个能测的模型还得【测试连接通过过】，才允许发消息。
 *
 * ★ 这是前端的交互门槛，不是安全边界：后端 /route 只拦「对话模型没配」（412），
 *   视觉模型和「测过没有」后端并不知道。
 *
 * 「测过」怎么记：后端不存测试结果，所以前端在 localStorage 记一份【测试通过时的配置指纹】
 * （地址 + 模型名 + 密钥打码值）。门槛检查时拿【已保存的配置】去比：
 *   - 测完改了地址/模型/Key → 指纹对不上 → 要重测
 *   - 测的是没保存的草稿 → 保存后打码值一致才算数
 * 指纹里只有打码值（sk-****1234，后端本来就会返回给页面），不存明文密钥。
 *
 * Daytona 没有测试接口（对接文档只给了 llm / vision 两个），只能检查「配了没有」。
 */

export type ProbeKind = 'llm' | 'vision'

interface Fingerprint {
  base_url: string
  model: string
  /** 密钥打码值 */
  key: string
}

const LS_KEY = 'analysis-agent.probe-pass.v1'

/** 各组的字段前缀（与 SettingsView 的 PROBE_GROUPS 对应） */
const PREFIX: Record<ProbeKind, string> = { llm: '', vision: 'VISION_' }
const GROUP_OF: Record<ProbeKind, string> = { llm: 'model', vision: 'vision' }

/** 与后端 settings_http.mask_secret 同一规则，用来给「刚输入还没保存」的 Key 算打码值 */
export function maskSecret(v: string): string {
  v = (v || '').trim()
  if (!v) return ''
  if (v.length < 12) return '****'
  return `${v.slice(0, 3)}****${v.slice(-4)}`
}

const normUrl = (u: string) => (u || '').trim().replace(/\/+$/, '').toLowerCase()
const same = (a: Fingerprint, b: Fingerprint) =>
  normUrl(a.base_url) === normUrl(b.base_url) && a.model.trim() === b.model.trim() && a.key === b.key

function read(): Partial<Record<ProbeKind, Fingerprint>> {
  try {
    return JSON.parse(localStorage.getItem(LS_KEY) || '{}') ?? {}
  } catch {
    return {}
  }
}

// ── 订阅：测试结果一变，门槛和配置页的标签都要重算 ──
let version = 0
const listeners = new Set<() => void>()
function emit() {
  version++
  for (const fn of listeners) fn()
}
function subscribe(fn: () => void) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
/** 在组件里用：测试记录变化时触发重渲染（返回值本身只是个版本号） */
export function useProbeVersion() {
  return useSyncExternalStore(subscribe, () => version)
}

/** 测试通过：记下这次测的配置 */
export function recordProbePass(kind: ProbeKind, fp: Fingerprint) {
  const all = read()
  all[kind] = fp
  localStorage.setItem(LS_KEY, JSON.stringify(all))
  emit()
}

/** 测试没通过：如果测的正是之前记下的那套，作废它（已知这套配置现在不行了） */
export function recordProbeFail(kind: ProbeKind, fp: Fingerprint) {
  const all = read()
  const prev = all[kind]
  if (prev && same(prev, fp)) {
    delete all[kind]
    localStorage.setItem(LS_KEY, JSON.stringify(all))
    emit()
  }
}

function itemValue(snap: SettingsSnapshot, key: string) {
  for (const g of snap.groups) {
    const it = g.items.find((i) => i.key === key)
    if (it) return it
  }
  return undefined
}

/** 已保存的这组配置是否齐全 */
function configured(snap: SettingsSnapshot, kind: ProbeKind) {
  const p = PREFIX[kind]
  return ['BASE_URL', 'API_KEY', 'MODEL_NAME'].every((k) => itemValue(snap, p + k)?.is_set)
}

/** 已保存的这组配置是否测试通过过 */
export function probePassed(snap: SettingsSnapshot, kind: ProbeKind): boolean {
  const rec = read()[kind]
  if (!rec || !configured(snap, kind)) return false
  const p = PREFIX[kind]
  const saved: Fingerprint = {
    base_url: String(itemValue(snap, p + 'BASE_URL')?.value ?? ''),
    model: String(itemValue(snap, p + 'MODEL_NAME')?.value ?? ''),
    key: String(itemValue(snap, p + 'API_KEY')?.value ?? ''),
  }
  return same(rec, saved)
}

export interface GateIssue {
  /** 对应配置页的分组 id */
  group: string
  text: string
  reason?: 'missing' | 'test'
}

/** 三个带 * 的分组：发消息前必须过的 */
export const GATED_GROUPS = new Set(['model', 'vision', 'services'])

/** 发送门槛。issues 为空 = 可以发 */
export function evaluateGate(snap: SettingsSnapshot): GateIssue[] {
  const issues: GateIssue[] = []
  const label: Record<ProbeKind, string> = { llm: tr("推理模型"), vision: tr("视觉模型") }
  for (const kind of ['llm', 'vision'] as ProbeKind[]) {
    if (!configured(snap, kind)) issues.push({ group: GROUP_OF[kind], text: tr("{0}没配全", label[kind]) })
    else if (!probePassed(snap, kind)) issues.push({ group: GROUP_OF[kind], reason: 'test', text: tr("{0}还没通过测试连接", label[kind]) })
  }
  if (!itemValue(snap, 'DAYTONA_API_KEY')?.is_set) issues.push({ group: 'services', text: tr("Daytona API Key 没填") })
  return issues
}
