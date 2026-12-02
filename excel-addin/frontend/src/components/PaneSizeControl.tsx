import { tr } from '../services/i18n'
import { useState } from 'react'
import { FullScreenIcon, HalfScreenIcon, ThirdScreenIcon } from './icons'

type Ratio = 1 | 0.5 | 0.33

// 半屏 -> 全屏 -> 1/3 屏 -> 半屏 循环
const SEQUENCE: { ratio: Ratio; label: string; Icon: () => JSX.Element }[] = [
  { ratio: 0.5, label: '半屏', Icon: HalfScreenIcon },
  { ratio: 1, label: '全屏', Icon: FullScreenIcon },
  { ratio: 0.33, label: '1/3 屏', Icon: ThirdScreenIcon },
]

export function PaneSizeControl() {
  // 默认半屏：与 Ribbon 打开面板时设置的初始宽度一致
  const [index, setIndex] = useState(0)
  const current = SEQUENCE[index]
  const next = SEQUENCE[(index + 1) % SEQUENCE.length]

  const handleClick = () => {
    const nextIndex = (index + 1) % SEQUENCE.length
    setIndex(nextIndex)
    // 仅在 Excel 任务窗格内存在；纯网页调试环境下没有该对象，点击只做视觉反馈
    window.PaneControlBridge?.SetPaneSizeRatio(SEQUENCE[nextIndex].ratio)
  }

  return (
    <button className="size-btn" title={tr("当前：{0} · 点击切换到 {1}", tr(current.label), tr(next.label))} onClick={handleClick}>
      <current.Icon />
    </button>
  )
}
