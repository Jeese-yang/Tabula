/**
 * 插件内看图：极简订阅通道。
 *
 * 为什么不走 props：图片点击散落在 MessageItem（图表/截图/诊断图）、ReportPane、
 * DataModelsView 三处，层层往下传 onView 要改一串组件签名。这里用一个模块级订阅，
 * 调用方只 openImage(src)，Lightbox 挂在 App 顶层收。
 *
 * 原来这些地方是 window.open(src)——在 WebView2 里会弹系统浏览器，正是要消掉的行为。
 */

type Listener = (src: string | null) => void
const listeners = new Set<Listener>()

/** 打开大图查看 */
export function openImage(src: string) {
  for (const fn of listeners) fn(src)
}

/** 关闭 */
export function closeImage() {
  for (const fn of listeners) fn(null)
}

export function onImageChange(fn: Listener): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
