import { tr } from '../services/i18n'
import { useCallback, useState } from 'react'
import EvilEye from './EvilEye'
import { ChangelogPanel, useChangelogLatest } from './WelcomePanels'

interface WelcomeScreenProps {
  /** 点击「开始对话」后由 App 切换到聊天视图 */
  onStart: () => void
}

/** 拉不到更新日志（后端没起 / 老后端）时按钮上显示的版本号 */
const FALLBACK_VERSION = '0.1.0'

export function WelcomeScreen({ onStart }: WelcomeScreenProps) {
  const { latest, isNew, markSeen } = useChangelogLatest()
  const [showChangelog, setShowChangelog] = useState(false)
  const closeChangelog = useCallback(() => setShowChangelog(false), [])

  return (
    <div className="welcome">
      <div className="welcome-bg">
        <EvilEye
          eyeColor="#FF6F37"
          intensity={1.5}
          pupilSize={0.6}
          irisWidth={0.25}
          glowIntensity={0.35}
          scale={0.8}
          noiseScale={1}
          pupilFollow={1}
          flameSpeed={1}
          backgroundColor="#120F17"
        />
      </div>

      <div className="welcome-content">
        {/* 顶部居中：版本提示，点开更新日志。「新」只在没看过最新版时亮 */}
        <div className="slot-release welcome-in" style={{ animationDelay: '0.15s' }}>
          <button
            className="welcome-release"
            type="button"
            onClick={() => {
              markSeen()
              setShowChangelog(true)
            }}
          >
            {isNew && <span className="release-tag">{tr("新")}</span>}
            <span className="release-text">{tr("刚更新了 v")}{latest ?? FALLBACK_VERSION}</span>
          </button>
        </div>

        {/* 中间标题 */}
        <div className="slot-hero welcome-in" style={{ animationDelay: '0.3s' }}>
          <h1 className="welcome-title">Tabula</h1>
        </div>

        <div className="slot-start welcome-in" style={{ animationDelay: '0.5s' }}>
          <button className="welcome-btn" type="button" onClick={onStart}>{tr("开始对话")}</button>
        </div>
      </div>

      {showChangelog && <ChangelogPanel onClose={closeChangelog} />}
    </div>
  )
}
