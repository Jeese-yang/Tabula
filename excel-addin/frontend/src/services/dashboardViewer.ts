/**
 * 插件内打开仪表盘：模块级订阅通道。
 *
 * 为什么不走 props：仪表盘链接出现在三个层级——ReportPane 的工具栏按钮、
 * MessageItem 的 dashboard 卡片、以及**报告 Markdown 正文里的裸链接**
 * （`[交互式仪表盘](http://127.0.0.1:8510)`，渲染在 Markdown.tsx 内部）。
 * 最后那个嵌在 ReactMarkdown 的 components 覆盖里，层层传 callback 要改一串签名。
 * 沿用 imageViewer.ts 已有的做法。
 */

/**
 * 打开仪表盘的请求。
 *
 * ★ 优先给 threadId：后端会回收闲置的仪表盘、再按需拉起，端口会变——
 *   快照里存的旧 url 可能已经失效，甚至已被另一个任务的仪表盘占用（点开看到的是别人的结果，
 *   还不报错）。有 threadId 时 DashboardPane 会调 GET /analysis/dashboard/{tid} 现取地址。
 *   url 只作为没有 threadId 时的退路（老快照、报告正文里的裸链接又拿不到上下文时）。
 */
export interface DashboardRequest {
  threadId?: string
  url?: string
}

type Listener = (req: DashboardRequest) => void
const listeners = new Set<Listener>()

/** 在插件内打开仪表盘（切到 dashboard 视图） */
export function openDashboard(req: DashboardRequest) {
  if (!req.threadId && !req.url) return
  for (const fn of listeners) fn(req)
}

export function onDashboardOpen(fn: Listener): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

/**
 * 是否是本机仪表盘地址。
 *
 * ★ 端口不能写死 8510：后端 `_find_free_port(start=8510, end=8600)` 是**动态分配**的，
 *   同时开多个分析会得到 8511、8512…。按范围判断。
 *
 * 只有匹配的才嵌入插件内展示；其它外部链接（联网检索结果等）仍走系统浏览器。
 */
export function isLocalDashboardUrl(url: string): boolean {
  try {
    const u = new URL(url)
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return false
    if (u.hostname !== '127.0.0.1' && u.hostname !== 'localhost') return false
    const port = Number(u.port)
    return port >= 8510 && port <= 8600
  } catch {
    return false
  }
}
