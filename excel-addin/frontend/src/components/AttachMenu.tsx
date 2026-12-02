import { tr } from '../services/i18n'
import { useEffect, useRef, useState } from 'react'
import { AttachIcon, PlusIcon, SheetIcon } from './icons'

interface AttachMenuProps {
  disabled?: boolean
  /** 宿主是否支持"取当前打开的表格"（老 DLL / 纯浏览器调试为 false） */
  workbookSupported: boolean
  /** 当前工作簿名，用作菜单项的副标题；空串表示拿不到 */
  workbookName: string
  onPickWorkbook: () => void
  onPickFile: () => void
}

/**
 * 「+」按钮的附件菜单：悬停或点击展开，两个选项——用当前表格 / 选其他文件。
 *
 * 为什么收进一个菜单而不是并排两个图标按钮：输入区第二行最窄只有约 276px，
 * 已经有 [+] [档位▾] [🎤] [↑] 四个控件，再加一个图标会把档位挤掉。
 *
 * ★ 悬停打开必须配一个关闭延时（CLOSE_DELAY_MS）：按钮和浮层之间有 6px 间隙，
 *   鼠标从按钮移向菜单的途中会同时离开两者，没有延时的话菜单在半路就关了，
 *   表现为"根本点不到菜单项"。延时期间再次进入会取消关闭。
 *
 * ★ 不支持取工作簿时（纯浏览器调试 / 老版本 DLL）不摆这个菜单，
 *   「+」退化成直接开文件选择框 —— 只有一个可选项时菜单是纯负担。
 */

/** 鼠标离开后延迟多久关闭，用于跨过按钮与浮层之间的间隙 */
const CLOSE_DELAY_MS = 220

export function AttachMenu({
  disabled,
  workbookSupported,
  workbookName,
  onPickWorkbook,
  onPickFile,
}: AttachMenuProps) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const closeTimer = useRef<number | null>(null)

  const cancelClose = () => {
    if (closeTimer.current !== null) {
      clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }
  const scheduleClose = () => {
    cancelClose()
    closeTimer.current = window.setTimeout(() => setOpen(false), CLOSE_DELAY_MS)
  }

  // 卸载时清掉计时器，避免在已卸载组件上 setState
  useEffect(() => cancelClose, [])

  // 点外部 / Esc 关闭（与 ModelPicker 同一套做法）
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

  // 宿主取不到工作簿：菜单没有意义，「+」直接开文件选择框
  if (!workbookSupported) {
    return (
      <button className="icon-btn" title={tr("上传 Excel 文件")} disabled={disabled} onClick={onPickFile}>
        <PlusIcon />
      </button>
    )
  }

  const choose = (fn: () => void) => {
    cancelClose()
    setOpen(false)
    fn()
  }

  return (
    <div
      className="attach-menu"
      ref={rootRef}
      onMouseEnter={() => {
        if (disabled) return
        cancelClose()
        setOpen(true)
      }}
      onMouseLeave={scheduleClose}
    >
      <button
        type="button"
        className={`icon-btn${open ? ' is-open' : ''}`}
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        title={tr("添加数据")}
        onClick={() => setOpen((v) => !v)}
      >
        <PlusIcon />
      </button>

      {open && (
        <div className="am-menu" role="menu">
          <button
            type="button"
            role="menuitem"
            className="am-item"
            disabled={disabled}
            onClick={() => choose(onPickWorkbook)}
          >
            <span className="am-ico">
              <SheetIcon />
            </span>
            <span className="am-text">
              <span className="am-label">{tr("用当前打开的表格")}</span>
              {/* 有名字就显示，让用户确认要传的是哪张表；拿不到就说明取的是副本 */}
              <span className="am-desc">{workbookName || tr("取一份副本，不改原文件")}</span>
            </span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="am-item"
            disabled={disabled}
            onClick={() => choose(onPickFile)}
          >
            <span className="am-ico">
              <AttachIcon />
            </span>
            <span className="am-text">
              <span className="am-label">{tr("上传其他文件")}</span>
              <span className="am-desc">{tr("从电脑里选 .xlsx / .xls")}</span>
            </span>
          </button>
        </div>
      )}
    </div>
  )
}
