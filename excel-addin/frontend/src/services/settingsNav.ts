/**
 * 跳转配置中心的模块级通道（同 dashboardViewer.ts 的做法）。
 * 「去设置」按钮出现在聊天流的错误行里（MessageItem 深处），层层传 callback 不划算。
 * 顺带广播配置是否就绪，抽屉上的提示点据此显示/消失。
 */
type Listener = () => void
const openers = new Set<Listener>()

export function openSettings() {
  for (const fn of openers) fn()
}

export function onOpenSettings(fn: Listener): () => void {
  openers.add(fn)
  return () => openers.delete(fn)
}
