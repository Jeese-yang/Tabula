import { useEffect, useRef, useState } from 'react'
import './WelcomeHero.css'

// 本地素材：与本组件同目录的三段视频，用相对路径引用（勿改回提示词里的 CloudFront URL）。
// 通过打包器资源管线得到最终 URL；若宿主未走打包器，可把这三行替换成静态路径字符串。
import videoInsight from './hf_20260629_030107_874273ea-684a-4e90-bb96-8fdfde48d53d.mp4'
import videoModeling from './hf_20260629_032424_3c9c2a9d-807b-4482-80e6-dd6d9dfd4545.mp4'
import videoViz from './hf_20260627_094019_4214ea73-b963-46a4-8327-61489192de99.mp4'

interface WelcomeHeroProps {
  /** 点击「开始对话」后由宿主切换到聊天视图 */
  onStart: () => void
}

interface Scene {
  src: string
  /** 场景切换按钮的名称 */
  label: string
  /** 该场景下的强调色（标题句点、状态点） */
  accent: string
  glow: string
}

const SCENES: Scene[] = [
  { src: videoInsight, label: '数据洞察', accent: '#F598F2', glow: 'rgba(245,152,242,0.55)' },
  { src: videoModeling, label: '智能建模', accent: '#7CC7FF', glow: 'rgba(124,199,255,0.55)' },
  { src: videoViz, label: '可视化', accent: '#FFFFFF', glow: 'rgba(255,255,255,0.5)' },
]

/**
 * 数据分析助手欢迎页（自包含组件）。
 * 结构参照创意作品集 Hero，改写为"数据分析助手"语义：三段循环视频背景交叉淡入，
 * 顶部场景切换 + 在线状态，底部大标题 + 引导语 + 「开始对话」主按钮。
 *
 * 尺寸目标：塞进最窄 300px 的 Excel 侧栏。字号/间距整体缩小，并对 <=360 / <=300 两档
 * 追加超窄响应式。入场动画用 IntersectionObserver 触发一次，尊重 prefers-reduced-motion。
 *
 * 依赖：仅 react（18.x）。视频为同目录相对路径素材，无第三方 UI 库、无外部字体请求。
 */
export function WelcomeHero({ onStart }: WelcomeHeroProps) {
  const [active, setActive] = useState(0)
  const [revealed, setRevealed] = useState(false)
  const rootRef = useRef<HTMLElement>(null)

  // 入场：进入视口时触发一次揭示动画（侧栏内可能不滚动，故 threshold 取低值）
  useEffect(() => {
    const el = rootRef.current
    if (!el) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setRevealed(true)
          io.disconnect()
        }
      },
      { threshold: 0.2 },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [])

  const scene = SCENES[active]

  return (
    <section
      ref={rootRef}
      className={`wh${revealed ? ' is-revealed' : ''}`}
      style={{ ['--wh-accent' as string]: scene.accent, ['--wh-glow' as string]: scene.glow }}
      aria-label="数据分析助手欢迎页"
    >
      {/* 视频背景：三段同时渲染，仅当前段 opacity 1，其余淡出交叉切换 */}
      <div className="wh-bg" aria-hidden="true">
        {SCENES.map((s, i) => (
          <video
            key={s.src}
            className={`wh-video${i === active ? ' is-active' : ''}`}
            src={s.src}
            autoPlay
            muted
            loop
            playsInline
            preload="auto"
          />
        ))}
        <div className="wh-scrim" />
      </div>

      <div className="wh-content">
        {/* 上区：场景切换 + 在线状态 */}
        <div className="wh-top">
          <div className="wh-switch" role="tablist" aria-label="背景场景切换">
            {SCENES.map((s, i) => (
              <button
                key={s.label}
                type="button"
                role="tab"
                aria-selected={i === active}
                className={`wh-switch-item${i === active ? ' is-active' : ''}`}
                onClick={() => setActive(i)}
              >
                <span className="wh-switch-idx">{String(i + 1).padStart(2, '0')}</span>
                <span className="wh-switch-label">{s.label}</span>
              </button>
            ))}
          </div>

          <div className="wh-status" role="status">
            <span className="wh-dot" aria-hidden="true" />
            <span className="wh-status-text">助手在线</span>
          </div>
        </div>

        {/* 下区：大标题 + 引导语 + 主按钮 */}
        <div className="wh-bottom">
          <h1 className="wh-title wh-reveal-up">
            数据分析<span className="wh-title-accent">.</span>
          </h1>

          <div className="wh-cta">
            <p className="wh-lede wh-reveal-right">
              上传表格，用对话完成数据清洗、统计分析、建模与可视化。让洞察来得更快。
            </p>
            <button
              type="button"
              className="wh-btn wh-reveal-right wh-reveal-delay"
              onClick={onStart}
            >
              开始对话
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}

export default WelcomeHero
