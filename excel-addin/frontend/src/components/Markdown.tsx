import { tr } from '../services/i18n'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { toAbsUrl } from '../services/analysisApi'
import { openExternal } from '../services/hostBridge'
import { isLocalDashboardUrl, openDashboard } from '../services/dashboardViewer'

/**
 * 统一的 Markdown 渲染器。**所有 Markdown 都必须走这里，不要直接用 ReactMarkdown。**
 *
 * ★ 为什么非要它：报告正文里有后端写入的链接，比如
 *     **[交互式仪表盘](http://127.0.0.1:8510)**
 *   ReactMarkdown 默认渲染成普通 <a href>，在插件里点它就是一次【同页导航】——
 *   整个 SPA 被 streamlit 页面顶掉，window.__triggerView 一起消失，
 *   用户没有任何返回入口（现象：打开仪表盘就回不了对话工作区）。
 *
 *   注意这条路和已经拦掉的两条都不一样：
 *     - NewWindowRequested 只管 target="_blank" / window.open 这类【新窗口】
 *     - openExternal 是我们自己按钮的显式调用
 *   同页导航两者都不经过，所以必须在渲染层把 <a> 接管掉。
 *
 * 处理方式：外部链接（http/https）一律阻止默认行为，改用系统浏览器打开。
 * 仪表盘是完整网页应用，插件面板最窄 300px 本来也放不下（streamlit 左侧栏会被裁掉），
 * 外开既解决"回不去"，也解决"显示不全"。
 */

interface MarkdownProps {
  children: string
  /**
   * 这段 Markdown 属于哪个任务（报告正文）。给了的话，正文里的仪表盘裸链接
   * 按任务现取地址——链接里写死的端口在仪表盘被回收、重新拉起后可能已经变了。
   */
  dashboardThreadId?: string
}

export function Markdown({ children, dashboardThreadId }: MarkdownProps) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        a: ({ href, children: linkChildren, ...rest }) => {
          const url = typeof href === 'string' ? href : ''
          const isExternal = /^https?:\/\//i.test(url)

          // 后端产物的相对链接（如通用助手总结里的 /output/<tid>/general/workspace/x.md）：
          // ★ 必须补成后端端口 的绝对地址——插件页面托管在 33448，相对路径会解析到那边 → 404。
          //   加 download 走 WebView2 的 DownloadStarting（C# 存盘 + 下载提示条），不导航走面板。
          if (url.startsWith('/output/')) {
            return (
              <a href={toAbsUrl(url)} download title={tr("下载")} {...rest}>
                {linkChildren}
              </a>
            )
          }

          // 非 http(s)（锚点、mailto 等）保持原样：它们不会把面板导航走
          if (!isExternal) {
            return (
              <a href={url} {...rest}>
                {linkChildren}
              </a>
            )
          }

          // 本机仪表盘（8510-8600）：嵌在插件内的 dashboard 视图打开，带返回按钮。
          // 其它外部链接（联网检索结果等）仍走系统浏览器。
          const isDashboard = isLocalDashboardUrl(url)

          // href 照留，让用户能看到/右键复制真实地址；点击行为按目标改写
          return (
            <a
              href={url}
              title={isDashboard ? tr("在插件内打开仪表盘") : tr("在系统浏览器打开：{0}", url)}
              onClick={(e) => {
                e.preventDefault()
                if (isDashboard) openDashboard({ threadId: dashboardThreadId, url })
                else openExternal(url)
              }}
              {...rest}
            >
              {linkChildren}
            </a>
          )
        },
      }}
    >
      {children}
    </ReactMarkdown>
  )
}
