import { tr } from '../services/i18n'
import { useEffect, useState } from 'react'
import type { DownloadEvent } from '../services/hostBridge'
import { onHostEvent, openContainingFolder } from '../services/hostBridge'
import { CloseIcon } from './icons'

interface Item extends DownloadEvent {
  key: string
}

/** 完成后多久自动收起（失败的不自动收，让用户看清原因） */
const AUTO_HIDE_MS = 6000

/**
 * 下载提示条：插件里下载不再弹浏览器，改由 C# 存到「文档\数据分析助手\」，
 * 这里把进度和结果显示出来，并给一个「打开所在文件夹」。
 *
 * 纯网页调试环境下 onHostEvent 收不到任何消息（没有 WebView2），组件自然什么都不渲染。
 */
export function DownloadToast() {
  const [items, setItems] = useState<Item[]>([])

  useEffect(() => {
    return onHostEvent((e) => {
      if (e.type !== 'download') return
      setItems((prev) => {
        // 同一个 path 的后续阶段覆盖前一条，避免 start/done 各占一行
        const key = e.path || e.name
        const next = prev.filter((i) => i.key !== key)
        return [...next, { ...e, key }]
      })
    })
  }, [])

  // 完成的条目定时自动收起；失败的留着
  useEffect(() => {
    const done = items.filter((i) => i.phase === 'done')
    if (done.length === 0) return
    const timers = done.map((d) =>
      setTimeout(() => {
        setItems((prev) => prev.filter((i) => i.key !== d.key))
      }, AUTO_HIDE_MS),
    )
    return () => timers.forEach(clearTimeout)
  }, [items])

  if (items.length === 0) return null

  return (
    <div className="dl-toasts">
      {items.map((it) => (
        <div className={`dl-toast ${it.phase}`} key={it.key}>
          <div className="dl-main">
            <div className="dl-name">{it.name}</div>
            <div className="dl-sub">
              {it.phase === 'start' && tr("正在下载…")}
              {it.phase === 'done' && tr("已保存到 文档\\数据分析助手")}
              {it.phase === 'failed' && tr("下载失败{0}", it.reason ? `：${it.reason}` : '')}
            </div>
          </div>
          {it.phase === 'done' && (
            <button className="dl-act" onClick={() => openContainingFolder(it.path)}>
              {tr("打开文件夹")}</button>
          )}
          <button
            className="dl-close"
            title={tr("关闭")}
            onClick={() => setItems((prev) => prev.filter((i) => i.key !== it.key))}
          >
            <CloseIcon />
          </button>
        </div>
      ))}
    </div>
  )
}
