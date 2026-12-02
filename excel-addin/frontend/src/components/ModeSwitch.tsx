import { tr } from '../services/i18n'
import type { ChatMode } from '../hooks/useAnalysisSession'

interface ModeSwitchProps {
  mode: ChatMode
  onChange: (mode: ChatMode) => void
}

const OPTIONS: { id: ChatMode; title: string; desc: string }[] = [
  { id: 'route', title: 'Tabula', desc: '分析 · 建模 · 脚本' },
  { id: 'general', title: '通用 AI', desc: '目录 · git · 开放任务' },
]

/**
 * 聊天空态中间的二选一：Tabula（/route 判意图）/ 通用 AI（/general）。
 *
 * 只在空态出现：发出第一条消息后 ChatPane 不再渲染它（这轮用哪个口在发送那一刻就定了）。
 * 「新聊天」清空会话后会重新出现，届时再选。
 *
 * 动效：
 *  - 入场：整体从下方渐近浮上来，两个选项错开一点先后
 *  - 滑块：选中底板在两格之间平移，带一点回弹
 *  - 切换：被选中的那格轻轻晃一下（transform 动画，靠 key 重播）
 * 用户开了「减少动态效果」时全部关掉。
 */
export function ModeSwitch({ mode, onChange }: ModeSwitchProps) {
  const idx = OPTIONS.findIndex((o) => o.id === mode)
  return (
    <div className="mode-switch" role="radiogroup" aria-label={tr("选择助手")}>
      <span className="ms-thumb" style={{ transform: `translateX(${idx * 100}%)` }} aria-hidden="true" />
      {OPTIONS.map((o, i) => {
        const on = o.id === mode
        return (
          <button
            key={o.id}
            type="button"
            role="radio"
            aria-checked={on}
            className={`ms-opt${on ? ' is-on' : ''}`}
            style={{ animationDelay: `${0.08 + i * 0.07}s` }}
            onClick={() => {
              if (!on) onChange(o.id)
            }}
          >
            {/* key 随选中变化：每次选中重新挂载内层，晃动关键帧才会重播 */}
            <span key={on ? `${o.id}-on` : o.id} className={`ms-inner${on ? ' wiggle' : ''}`}>
              <span className="ms-title">{tr(o.title)}</span>
              <span className="ms-desc">{tr(o.desc)}</span>
            </span>
          </button>
        )
      })}
    </div>
  )
}
