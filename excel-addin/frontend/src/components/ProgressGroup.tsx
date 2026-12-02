import { tr } from '../services/i18n'
import { useState } from 'react'
import type { StepMessage } from '../types'
import { openSettings } from '../services/settingsNav'

interface ProgressGroupProps {
  items: StepMessage[]
}

/**
 * 连续的 progress（type: 'step'）消息聚合展示：
 * 折叠时只显示分组内最新一条；展开后显示全部历史。
 * 分组只在渲染时按数组中相邻的 step 消息临时合并，不改动底层消息状态。
 */
export function ProgressGroup({ items }: ProgressGroupProps) {
  const [expanded, setExpanded] = useState(false)
  const latest = items[items.length - 1]
  const hasError = items.some((i) => i.error)

  if (items.length === 1) {
    return <StepLine msg={latest} />
  }

  return (
    <div className="progress-group">
      <button className="progress-group-head" onClick={() => setExpanded((v) => !v)}>
        <span className={`progress-dot${hasError ? ' err' : ''}`} />
        <span className="progress-latest">{latest.text}</span>
        <span className="progress-count">{items.length}</span>
        <span className={`progress-chevron${expanded ? ' open' : ''}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>
      {expanded && (
        <div className="progress-group-body">
          {items.map((m) => (
            <StepLine key={m.id} msg={m} />
          ))}
        </div>
      )}
    </div>
  )
}

/** 单条进度行。带 action 的（如模型没配）在行尾给一个操作按钮 */
export function StepLine({ msg }: { msg: StepMessage }) {
  return (
    <div className={`msg step${msg.error ? ' err' : ''}`}>
      {msg.text}
      {msg.detail && <details className="error-detail"><summary>{tr('错误详情')}</summary><code>{msg.detail}</code></details>}
      {msg.action === 'settings' && (
        <button className="step-action" onClick={openSettings}>
          {tr("去设置")}</button>
      )}
    </div>
  )
}
