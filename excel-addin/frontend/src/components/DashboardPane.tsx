import { tr } from '../services/i18n'
import { useEffect, useRef, useState } from 'react'
import { fetchDashboard } from '../services/analysisApi'
import type { DashboardRequest } from '../services/dashboardViewer'
import { openExternal } from '../services/hostBridge'
import { BackIcon } from './icons'

interface DashboardPaneProps {
  request: DashboardRequest | null
  onBack: () => void
}

/**
 * 插件内嵌的 Streamlit 仪表盘。
 *
 * ★ 为什么必须有这个组件：仪表盘链接原来是普通 <a href>，点击 = 同页导航，
 *   整个 SPA 被 streamlit 页面顶掉，window.__triggerView 一起消失 ——
 *   用户没有任何返回入口（现象：打开仪表盘就回不了对话工作区）。
 *   现在改成 iframe 嵌在自己的视图里，外面那层顶栏和「返回」始终在 React 树上。
 *
 * ★ 关于"左边信息被遮挡"：仪表盘是 layout='wide' 的完整网页应用，
 *   插件面板最窄 300px，宽布局必然裁掉内容。所以工具栏提供两条出路：
 *     - 「加宽面板」：把任务窗格拉到 Excel 主窗口宽度（走已有的 PaneControlBridge）
 *     - 「用浏览器打开」：需要完整布局时的逃生门，属于用户主动选择
 *   iframe 里再套横向滚动条在 300px 下并不好用，先给这两个明确动作。
 */
export function DashboardPane({ request, onBack }: DashboardPaneProps) {
  /*
   * 先把请求解析成能打开的地址。
   * ★ 有 threadId 就一律向后端现取：后端会回收闲置仪表盘、再按需拉起（端口会变），
   *   手里的旧 url 可能已经失效，甚至指到另一个任务的仪表盘上。
   *   这一步冷启动约 2 秒（后端阻塞到端口就绪才返回），期间 iframe 还没有地址，
   *   所以要单独一个「正在启动」态——下面 iframe 的加载提示覆盖不到这段。
   * 离开本视图不发 /stop：用户常在报告和仪表盘之间来回切，停了回来又要冷启动。
   *   回收交给后端按连接数判闲置（iframe 卸载即断开连接）。
   */
  const [url, setUrl] = useState<string | null>(null)
  const [resolving, setResolving] = useState(false)
  const [resolveErr, setResolveErr] = useState<string | null>(null)
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    setResolveErr(null)
    if (!request) {
      setUrl(null)
      return
    }
    if (!request.threadId) {
      // 没有任务上下文（老快照）：只能用手里的地址碰碰运气
      setUrl(request.url ?? null)
      return
    }
    let alive = true
    setUrl(null)
    setResolving(true)
    fetchDashboard(request.threadId).then((r) => {
      if (!alive) return
      setResolving(false)
      if ('url' in r) setUrl(r.url)
      else setResolveErr(r.error)
    })
    return () => {
      alive = false
    }
  }, [request, retry])

  const [loading, setLoading] = useState(true)
  const [slow, setSlow] = useState(false)
  const frameRef = useRef<HTMLIFrameElement | null>(null)

  // url 变了要重新进入加载态（同一个组件可能先后展示不同会话的仪表盘）
  useEffect(() => {
    setLoading(true)
    setSlow(false)
  }, [url])

  /*
   * Streamlit 首次渲染要跑一遍脚本，冷启动几秒很常见。
   * 而 iframe 的 onLoad 只说明 HTML 到了，不代表图表画完了，
   * 所以这里不把"加载完"当成硬状态——超过 6 秒仍未 onLoad 就提示可能较慢，
   * 但不报错、不遮挡内容（说不准它已经能用了）。
   */
  useEffect(() => {
    if (!loading) return
    const t = setTimeout(() => setSlow(true), 6000)
    return () => clearTimeout(t)
  }, [loading, url])

  return (
    <section className="pane dashboard-pane">
      <div className="report-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回对话")}</button>
        <span className="dp-actions">
          {/* 仪表盘是 wide 布局，窄面板会裁掉左侧内容——给一个一键加宽 */}
          <button
            className="btn-outline"
            title={tr("把面板加宽到整个 Excel 窗口")}
            onClick={() => window.PaneControlBridge?.SetPaneSizeRatio?.(1)}
          >
            {tr("加宽面板")}</button>
          {url && (
            <button
              className="btn-outline"
              title={tr("在系统浏览器中打开，获得完整布局")}
              onClick={() => openExternal(url)}
            >
              {tr("用浏览器打开")}</button>
          )}
        </span>
      </div>

      <div className="dp-body">
        {resolving && (
          <div className="dp-loading">
            <span className="dp-spinner" />
            <span>{tr("正在启动仪表盘…")}</span>
          </div>
        )}
        {!resolving && resolveErr && <div className="empty-hint">{resolveErr} <button className="btn-outline" onClick={() => setRetry((n) => n + 1)}>{tr('重试')}</button></div>}
        {!resolving && !resolveErr && !url && <div className="empty-hint">{tr("暂无仪表盘")}</div>}

        {url && (
          <>
            {loading && (
              <div className="dp-loading">
                <span className="dp-spinner" />
                <span>{slow ? tr("仪表盘仍在启动，首次加载较慢…") : tr("正在加载仪表盘…")}</span>
              </div>
            )}
            {/*
              sandbox 不加：streamlit 依赖同源 WebSocket 与脚本执行，
              限制后图表根本不会渲染。它是本机自己起的服务，风险可接受。
            */}
            <iframe
              ref={frameRef}
              className="dp-frame"
              src={url}
              title={tr("数据分析仪表盘")}
              onLoad={() => setLoading(false)}
            />
          </>
        )}
      </div>
    </section>
  )
}
