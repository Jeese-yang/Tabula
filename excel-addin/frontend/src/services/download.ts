import { tr } from './i18n'
/**
 * 后端产物下载的统一接管。
 *
 * ★ 为什么不能直接用 <a href download>：页面托管在 33448，产物在后端服务，是【跨源】。
 *   Chromium 对跨源链接无视 download 属性，点击变成一次普通的整页导航：
 *     - zip / pth / pkl 这类浏览器显示不了的，导航后再转成下载 —— 碰巧没事
 *     - json / png / txt 这类能显示的，整个 SPA 被那个文件顶掉，没有返回入口
 *       （现象：点「模型文件」里的 .json，面板变成 {"0":"0","1":"1"} + 「优质打印」，
 *        关掉面板再开也还是它，因为 WebView 没被销毁）
 *
 * 做法：先 fetch 成 blob，再用同源的 blob: 地址触发下载。blob 同源，download 属性生效，
 * 插件里照样走 WebView2 的 DownloadStarting（C# 存盘 + 下载提示条）。后端 CORS 是 *，fetch 能拿到。
 *
 * 接管点有两个：installDownloadInterceptor 全局捕获 <a download> 点击（主路径，
 * 各组件的下载链接不用逐个改）；C# 的 NavigationStarting 兜底拦下的导航经 download_request 回到这里。
 */
import { emitHostEvent, onHostEvent } from './hostBridge'
import { API_BASE } from './analysisApi'

const BACKEND_PORT = new URL(API_BASE).port

/** 是否是本机后端地址（127.0.0.1 / localhost 两种写法） */
function isBackendUrl(u: URL): boolean {
  return (u.hostname === '127.0.0.1' || u.hostname === 'localhost') && u.port === BACKEND_PORT
}

/** 从 URL 末段取文件名（产物路径里的中文是百分号编码的） */
function fileNameFromUrl(u: URL): string {
  const last = u.pathname.split('/').pop() || ''
  try {
    return decodeURIComponent(last) || tr("下载文件")
  } catch {
    return last || tr("下载文件")
  }
}

/** 拉取并以 blob 下载。失败时发一条 download/failed，让下载提示条显示原因 */
export async function downloadViaBlob(url: string, name?: string): Promise<void> {
  let u: URL
  try {
    u = new URL(url, window.location.href)
  } catch {
    return
  }
  const fileName = name || fileNameFromUrl(u)
  try {
    const res = await fetch(u.href)
    if (!res.ok) throw new Error(res.status === 404 ? tr("文件已不存在") : `HTTP ${res.status}`)
    const blob = await res.blob()
    const objUrl = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = objUrl
    a.download = fileName
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    a.remove()
    // 不能立刻 revoke：WebView2 的下载在 click 之后异步开始，过早释放会下到空文件
    setTimeout(() => URL.revokeObjectURL(objUrl), 60_000)
  } catch (e) {
    console.warn('[download] blob 下载失败:', u.href, e)
    const reason = e instanceof Error && e.message !== 'Failed to fetch' ? e.message : tr("连不上后端")
    emitHostEvent({ type: 'download', phase: 'failed', name: fileName, path: u.href, reason })
  }
}

let installed = false

/** 在 main.tsx 里调一次 */
export function installDownloadInterceptor() {
  if (installed) return
  installed = true

  // 捕获阶段：先于 React 的事件处理；已被组件自己 preventDefault 的不管
  document.addEventListener(
    'click',
    (e) => {
      if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
      const a = (e.target as Element | null)?.closest?.('a[download]') as HTMLAnchorElement | null
      if (!a || !a.href) return
      let u: URL
      try {
        u = new URL(a.href)
      } catch {
        return
      }
      // 只接管后端产物；同源 / blob: / data: 本来就能正常下载
      if (!isBackendUrl(u)) return
      e.preventDefault()
      void downloadViaBlob(u.href, a.getAttribute('download') || undefined)
    },
    true,
  )

  // C# 兜底拦下的导航
  onHostEvent((e) => {
    if (e.type === 'download_request' && e.url) void downloadViaBlob(e.url)
  })
}
