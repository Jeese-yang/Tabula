import { tr } from '../services/i18n'
import { CloseIcon, MenuIcon } from './icons'
import { PaneSizeControl } from './PaneSizeControl'

interface TopBarProps {
  /** 打开左侧抽屉导航 */
  onMenu: () => void
}

/**
 * 顶栏：左汉堡开抽屉，右侧登录 + 面板尺寸 + 关闭。
 * 「登录」本轮只是占位（无功能），账号体系后续再说。
 */
export function TopBar({ onMenu }: TopBarProps) {
  return (
    <div className="topbar">
      <button className="size-btn" title={tr("菜单")} onClick={onMenu}>
        <MenuIcon />
      </button>
      <span className="topbar-actions">
        {/* 登录：占位按钮，暂无功能 */}
        <button className="login-btn" title={tr("登录（暂未开放）")}>
          {tr("登录")}</button>
        <PaneSizeControl />
        <button className="size-btn" title={tr("关闭助手")} onClick={() => window.PaneControlBridge?.ClosePane()}>
          <CloseIcon />
        </button>
      </span>
    </div>
  )
}
