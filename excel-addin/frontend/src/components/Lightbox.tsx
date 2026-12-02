import { tr } from '../services/i18n'
import { useEffect, useState } from 'react'
import { closeImage, onImageChange } from '../services/imageViewer'
import { CloseIcon } from './icons'

/**
 * 插件内看大图。原来点图是 window.open(src)——在 WebView2 里会弹系统浏览器，
 * 现在改成本页浮层。点背景或按 Esc 关闭。
 *
 * 窄面板下图片可能仍然很小，所以支持点图片本身在「适应宽度」和「原始尺寸」间切换，
 * 原始尺寸时容器可滚动，方便看图表细节。
 */
export function Lightbox() {
  const [src, setSrc] = useState<string | null>(null)
  const [actual, setActual] = useState(false)

  useEffect(
    () =>
      onImageChange((s) => {
        setSrc(s)
        // 每次打开都回到「适应宽度」，避免上次的缩放状态串味
        setActual(false)
      }),
    [],
  )

  useEffect(() => {
    if (!src) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeImage()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [src])

  if (!src) return null

  return (
    <div className="lb-root" onClick={closeImage}>
      <button className="lb-close" title={tr("关闭（Esc）")} onClick={closeImage}>
        <CloseIcon />
      </button>
      <div className={`lb-body${actual ? ' is-actual' : ''}`} onClick={(e) => e.stopPropagation()}>
        <img
          src={src}
          alt={tr("查看图片")}
          title={actual ? tr("点击：适应宽度") : tr("点击：原始尺寸")}
          onClick={() => setActual((v) => !v)}
        />
      </div>
    </div>
  )
}
