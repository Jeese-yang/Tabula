import { tr } from '../services/i18n'
import type { HistoryHeader, HistoryStatus } from '../types'

/** 历史页和抽屉共用的展示口径 */

export const STATUS_LABEL: Record<HistoryStatus | 'running', string> = {
  done: '已完成',
  interrupted: '已中断',
  failed: '失败',
  unfinished: '未完成',
  running: '进行中',
}

export const INTENT_LABEL: Record<string, string> = {
  analysis: '数据分析',
  mining: '模型训练',
  predict: '预测',
  script: '脚本生成',
  // 10-20 后端已删这个意图；留着只为老历史记录能显示标签
  web_search: '联网检索',
  chat: '聊天',
  general: '通用助手',
}

/**
 * 展示用状态。unfinished 有两种真实含义：正在跑（本窗格里的当前任务），
 * 或中途关了窗格再也没跑完。只有前者能叫「进行中」。
 */
export function displayStatus(h: { threadId: string; status: HistoryStatus }, runningThreadId: string | null) {
  return h.status === 'unfinished' && h.threadId === runningThreadId ? 'running' : h.status
}

const pad = (n: number) => String(n).padStart(2, '0')

/** 完整时间：2026-09-28 15:33 */
export function fmtTime(ms: number) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) return ''
  const d = new Date(ms)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 分组标题用的相对时间：今天 15:33 / 昨天 15:33 / 09-26 15:33 / 跨年带年份 */
export function fmtGroupTime(ms: number) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) return tr("时间未知")
  const d = new Date(ms)
  const now = new Date()
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  const dayStart = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const diffDays = Math.round((dayStart(now) - dayStart(d)) / 86400000)
  if (diffDays === 0) return tr("今天 {0}", hm)
  if (diffDays === 1) return tr("昨天 {0}", hm)
  if (d.getFullYear() === now.getFullYear()) return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`
}

export interface SessionGroup {
  key: string
  /** 会话最近一次活动时间（组标题的主体） */
  latest: number
  /** 会话里最后一次提问（组标题的副行：比第一句更能说明这段对话最后在干什么） */
  lastQuestion: string
  /** 组内按时间正序：读起来就是对话的顺序 */
  items: HistoryHeader[]
}

/**
 * 按 sessionId（一次「新聊天」）分组，组间按最近活动倒序。
 * 没有 sessionId 的记录各自成组，不硬塞到一起。
 */
export function groupBySession(items: HistoryHeader[]): SessionGroup[] {
  const map = new Map<string, HistoryHeader[]>()
  for (const h of items) {
    const key = h.sessionId || `solo:${h.threadId}`
    const arr = map.get(key)
    if (arr) arr.push(h)
    else map.set(key, [h])
  }
  const groups: SessionGroup[] = []
  for (const [key, arr] of map) {
    arr.sort((a, b) => (a.createdAt ?? 0) - (b.createdAt ?? 0))
    const last = arr[arr.length - 1]
    groups.push({
      key,
      latest: last.createdAt ?? 0,
      lastQuestion: last.question || tr("（无提问）"),
      items: arr,
    })
  }
  return groups.sort((a, b) => b.latest - a.latest)
}
