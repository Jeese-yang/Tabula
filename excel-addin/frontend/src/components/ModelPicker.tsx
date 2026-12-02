import { tr } from '../services/i18n'
import { useEffect, useRef, useState } from 'react'
import { ChevronDownIcon } from './icons'

export interface ModelTier {
  id: string
  label: string
  desc: string
}

/**
 * 能力档位（写死）。刻意不写具体模型名（DeepSeek-V3 之类）——换底层模型时
 * 不用动 UI 文案，档位语义是稳定的。
 */
export const MODEL_TIERS: ModelTier[] = [
  { id: 'standard', label: '标准', desc: '均衡速度与质量，日常分析够用' },
  { id: 'deep', label: '深度思考', desc: '多步推理，复杂建模更稳，较慢' },
  { id: 'fast', label: '快速', desc: '简单问答优先，响应最快' },
]

interface ModelPickerProps {
  value: string
  onChange: (id: string) => void
  disabled?: boolean
}

/**
 * 输入区里的能力档位切换器。
 *
 * ★ 本轮只是 UI：选中值仅存在前端 state，【不会】发给后端。
 *   /route 目前不接受档位参数（见 v2/docs_开发日志/对接文档.txt 第二节，
 *   表单只有 message / file / target_column）。后端加上该参数后，
 *   接线点在 Composer 的 onSend → useAnalysisSession.send → streamRoute。
 */
export function ModelPicker({ value, onChange, disabled }: ModelPickerProps) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const current = MODEL_TIERS.find((t) => t.id === value) ?? MODEL_TIERS[0]

  // 点外部 / Esc 关闭浮层
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div className="model-picker" ref={rootRef}>
      <button
        type="button"
        className={`mp-trigger${open ? ' is-open' : ''}`}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={tr("能力档位：{0}", tr(current.label))}
        onClick={() => setOpen((v) => !v)}
      >
        {/* 窄屏下由 CSS 隐藏文字只留箭头，避免挤掉输入区其他控件 */}
        <span className="mp-label">{tr(current.label)}</span>
        <span className="mp-chevron">
          <ChevronDownIcon />
        </span>
      </button>
      {open && (
        <div className="mp-menu" role="listbox">
          {MODEL_TIERS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="option"
              aria-selected={t.id === value}
              className={`mp-item${t.id === value ? ' is-active' : ''}`}
              onClick={() => {
                onChange(t.id)
                setOpen(false)
              }}
            >
              <span className="mp-item-label">{tr(t.label)}</span>
              <span className="mp-item-desc">{tr(t.desc)}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
