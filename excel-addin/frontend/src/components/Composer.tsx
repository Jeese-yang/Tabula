import { tr } from '../services/i18n'
import { useEffect, useRef, useState } from 'react'
import { canPickFolder, getActiveWorkbookName, pickFolder } from '../services/hostBridge'
import { AttachIcon, CloseIcon, FolderIcon, MicIcon, SendArrowIcon, SheetIcon, SpinnerIcon } from './icons'
import { GENERAL_MAX_UPLOAD } from '../services/analysisApi'
import type { ChatMode } from '../hooks/useAnalysisSession'
import { useSingleSheetSource } from '../hooks/useSingleSheetSource'
import { AttachMenu } from './AttachMenu'
import type { GateIssue } from '../services/settingsGate'
import { openSettings } from '../services/settingsNav'
import { MODEL_TIERS, ModelPicker } from './ModelPicker'

interface ComposerProps {
  busy: boolean
  /**
   * 发送门槛没过的原因（模型/Key 没配或没测过）。非空时锁住发送并在输入框上方提示，
   * 但输入框本身不锁：用户可以先把问题写好，去配置完回来直接发。
   */
  gateIssues: GateIssue[]
  /** 发送模式：route = 普通（/route 判意图），general = 通用助手（/general） */
  mode: ChatMode
  /** 通用助手的工作文件夹（空串 = 没选，后端用任务自己的临时目录）。只在 general 模式显示 */
  workDir: string
  usesWorkbookDirectory: boolean
  onWorkDirChange: (dir: string) => void
  /** 发送：route 模式打 /route，general 模式打 /general（由上层按 mode 分流） */
  onSend: (text: string, file?: File | null) => void
}

/** textarea 自增高上限：超过就内部滚动，避免输入区吃掉整个聊天区 */
const MAX_INPUT_HEIGHT = 120
const isExcelFile = (file: File) => /\.xlsx?$/i.test(file.name)

/**
 * 输入区（从 ChatPane 抽出）。双行布局：
 *   [ 文件 chip（有文件时） ]
 *   第一行：textarea 占满整宽
 *   第二行：[+] [档位 ▾]            [🎤] [↑]
 *
 * 为什么双行：面板最窄 300px，减去内边距只剩约 276px，四个 32px 控件加间距就吃掉
 * 一半多，单行会把输入框挤成一条缝。分两行让输入框独占整宽。
 */
export function Composer({ busy, gateIssues, mode, workDir, usesWorkbookDirectory, onWorkDirChange, onSend }: ComposerProps) {
  const general = mode === 'general'
  const [input, setInput] = useState('')
  const [file, setFile] = useState<File | null>(null)
  // 当前这个 file 是"从打开的表格取的副本"还是"用户自己选的文件"——只影响 chip 上的措辞
  const [fromWorkbook, setFromWorkbook] = useState(false)
  // 取当前工作簿失败的原因（没开表格 / DLL 太老 / 导出失败），就近显示在输入区
  const [pickErr, setPickErr] = useState<string | null>(null)
  const [tier, setTier] = useState(MODEL_TIERS[0].id)
  // 系统语音输入（Win+H）浮窗是否开着。Win+H 是开关式的，我们只跟踪自己开过没有。
  const [voiceOn, setVoiceOn] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const { pickFile, pickWorkbook, canPickWorkbook, busy: pickingSheet, picker } = useSingleSheetSource()

  /** 宿主是否支持语音（老版本 DLL 没有这个方法，此时按钮保持禁用） */
  const voiceSupported = typeof window.PaneControlBridge?.ToggleVoiceInput === 'function'

  /*
   * 宿主是否支持"用当前打开的表格"。
   * 纯浏览器调试 / 老版本 DLL 下为 false，此时【整个按钮不渲染】——
   * 而不是渲染成禁用态：在浏览器里调试时压根没有 Excel，摆一个永远点不动的
   * 按钮只会让人以为坏了。
   */
  // 工作簿名只用于按钮 title 提示。刻意【每次渲染都读】而不是 useState 缓存：
  // 用户会在 Excel 里切换工作簿，缓存下来的名字会指向另一张表，比不显示更糟。
  const workbookName = canPickWorkbook ? getActiveWorkbookName() : ''

  /**
   * 开启系统语音输入。
   *
   * ★ 顺序要紧：必须先把焦点放回 textarea，再发 Win+H。
   *   系统听写把文字写到【当前焦点】处，焦点若还在按钮上，文字就不知道去哪了。
   *   （按钮的 mousedown 会夺焦，所以下面在 onMouseDown 里 preventDefault。）
   */
  const startVoice = () => {
    if (!voiceSupported) return
    textareaRef.current?.focus()
    window.PaneControlBridge?.ToggleVoiceInput?.()
    setVoiceOn(true)
  }

  /** 关闭语音浮窗。C# 侧会先探测真实窗口状态，没开就什么都不做。 */
  const closeVoice = () => {
    window.PaneControlBridge?.CloseVoiceInput?.()
    setVoiceOn(false)
  }

  const toggleVoice = () => {
    if (voiceOn) closeVoice()
    else startVoice()
  }

  /*
   * ★ 这里没有"浮窗真实状态"的轮询纠偏。
   *
   * 试过，做不到：语音浮窗没有独立的 HWND（经 DWM 合成层画在 TextInputHost 那个
   * 全屏 CoreWindow 里），开与关时窗口列表完全一样，无法从宿主侧探测。
   * 详见 PaneControlBridge.cs 里 SendWinH 上方那段。
   *
   * 后果（已知且接受）：用户自己按 Esc 关掉浮窗时，这里的 voiceOn 会和现实脱节，
   * 按钮仍亮着红。再点一次按钮即可复位（那一下发 Esc，浮窗本来就关着，无副作用）。
   * 比"点一次没反应"轻得多 —— 后者是功能坏了，这个只是指示灯不准。
   */

  // 切回普通模式时，非 Excel 的附件发不出去（/route 只认表格），直接清掉。
  // 模式切换器在聊天区中间（ModeSwitch），不在这里，所以靠监听 mode 收口。
  useEffect(() => {
    if (!general && file && !isExcelFile(file)) clearFile()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [general])

  // 自增高：每次内容变化重算，先归零再取 scrollHeight，否则删字时高度不会回缩
  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_INPUT_HEIGHT)}px`
  }, [input])

  /** 选工作文件夹：系统对话框由 C# 弹（网页拿不到目录的真实路径）。能不能用由后端判 */
  const chooseFolder = () => {
    setPickErr(null)
    const r = pickFolder(workDir)
    if ('error' in r) setPickErr(r.error)
    else if ('path' in r) onWorkDirChange(r.path)
  }

  const withinUploadLimit = (f: File) => {
    if (general && f.size > GENERAL_MAX_UPLOAD) {
      setPickErr(tr("文件超过 50MB，通用助手收不了"))
      return false
    }
    return true
  }

  const attachSheet = async (pick: () => Promise<File | null>, currentWorkbook: boolean) => {
    setPickErr(null)
    try {
      const selected = await pick()
      if (!selected || !withinUploadLimit(selected)) return
      setFile(selected)
      setFromWorkbook(currentWorkbook)
    } catch (error) {
      setPickErr(error instanceof Error ? error.message : tr("读取当前表格失败"))
    }
  }

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.currentTarget.files?.[0]
    // 清空选择器，取消工作表选择后仍能重新选同一个文件。
    e.currentTarget.value = ''
    if (!f || busy || pickingSheet) return
    setPickErr(null)
    if (!withinUploadLimit(f)) return
    if (isExcelFile(f)) {
      void attachSheet(() => pickFile(f), false)
    } else if (general) {
      setFile(f)
      setFromWorkbook(false)
    } else {
      setPickErr(tr("仅支持 .xlsx/.xls"))
    }
  }

  const useCurrentWorkbook = () => {
    if (busy || pickingSheet) return
    void attachSheet(pickWorkbook, true)
  }

  const clearFile = () => {
    setFile(null)
    setFromWorkbook(false)
    setPickErr(null)
  }

  // 文字和文件至少要有一个；只传文件也能发（保持原有行为，后端按文字+文件判意图）
  const gated = gateIssues.length > 0
  const canSend = !gated && !pickingSheet && (input.trim() !== '' || file !== null)

  const handleSend = () => {
    if (busy || !canSend) return
    // 发送即结束本次语音输入：把系统浮窗收起来，不然它会一直浮在界面上。
    // 无条件调用 —— C# 侧自己探测浮窗真实状态，没开就是空操作。
    // 不能靠前端的 voiceOn 判断：用户可能是手动按 Win+H 开的浮窗，
    // 那种情况下 voiceOn 一直是 false，我们就永远不会去关它（这正是漏关的原因）。
    closeVoice()
    const text = input.trim()
    const f = file
    setInput('')
    clearFile()
    onSend(text, f)
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== 'Enter') return
    // Shift+Enter 换行，不发送
    if (e.shiftKey) return
    // ★ 中文输入法关键判断：拼音候选窗开着时按 Enter 是「上屏」，
    //   此时 keydown 的 isComposing 为 true。不拦住的话中文用户会把
    //   半截拼音发出去（本界面中文优先，这个必须处理）。
    if (e.nativeEvent.isComposing) return
    // 阻止默认，否则 Enter 会既触发发送又往 textarea 插一个换行
    e.preventDefault()
    handleSend()
  }

  return (
    <div className="composer">
      <input
        ref={fileInputRef}
        type="file"
        accept={general ? undefined : '.xlsx,.xls'}
        style={{ display: 'none' }}
        onChange={handleFileChange}
      />
      {picker}
      {/* 通用助手的工作文件夹：它只能在这里读写、执行命令。纯浏览器调试没有宿主，不渲染 */}
      {general && canPickFolder() && (
        <div className="file-chip work-dir-chip" title={usesWorkbookDirectory ? tr("当前工作簿所在文件夹：{0}", workDir) : workDir || tr("没选时，它在一个临时目录里工作")}>
          <span className="chip-ico">
            <FolderIcon />
          </span>
          <button className="wd-pick" disabled={busy} onClick={chooseFolder}>
            {workDir ? <span className="name">{workDir}</span> : tr("选择工作文件夹")}
          </button>
          {workDir && !usesWorkbookDirectory && (
            <button className="rm" title={tr("清除手动选择的文件夹")} disabled={busy} onClick={() => onWorkDirChange('')}>
              <CloseIcon />
            </button>
          )}
        </div>
      )}
      {file && (
        <div className="file-chip">
          <span className="chip-ico">{fromWorkbook ? <SheetIcon /> : <AttachIcon />}</span>
          <span className="name">{file.name}</span>
          {/* 标一下来源：用户得能看出传的是"打开的表格的副本"而不是某个磁盘文件 */}
          {fromWorkbook && <span className="chip-src">{tr("当前表格副本")}</span>}
          <button className="rm" title={tr("移除文件")} onClick={clearFile}>
            <CloseIcon />
          </button>
        </div>
      )}
      {/* 取当前工作簿失败的原因就近显示（没开表格 / 插件版本旧 / 导出失败） */}
      {pickErr && (
        <div className="pick-err" role="alert">
          {pickErr}
          <button className="rm" title={tr("关闭")} onClick={() => setPickErr(null)}>
            <CloseIcon />
          </button>
        </div>
      )}
      {gated && (
        <div className="gate-bar" role="status">
          <span className="gate-txt">{tr("发送前要先完成配置：")}{gateIssues.map((g) => g.text).join('；')}</span>
          <button className="gate-go" onClick={openSettings}>
            {tr("去设置")}</button>
        </div>
      )}
      <div className="composer-box">
        <textarea
          ref={textareaRef}
          className="composer-input"
          rows={1}
          placeholder={general ? tr("交给通用 AI 的任务…") : tr("输入消息，或上传 Excel 文件...")}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
        />
        {/* can-send 只管视觉（发送按钮淡入回弹）；真正的可用性由 disabled 决定 */}
        <div className={`composer-actions${canSend || busy ? ' can-send' : ''}`}>
          {/* 「+」= 附件菜单：悬停/点击给两个选项（当前表格 / 其他文件）。
              宿主取不到工作簿时它自动退化成直接开文件选择框。 */}
          <AttachMenu
            disabled={busy || pickingSheet}
            workbookSupported={canPickWorkbook}
            workbookName={workbookName}
            onPickWorkbook={useCurrentWorkbook}
            onPickFile={() => fileInputRef.current?.click()}
          />
          <ModelPicker value={tier} onChange={setTier} disabled={busy} />
          <span className="composer-spacer" />
          {/* 语音输入 = 系统听写（Win+H）。识别出的文字直接进上面的输入框。
              onMouseDown 阻止默认：否则按钮会把焦点从 textarea 抢走，
              而系统听写是往「当前焦点」写字的。 */}
          <button
            className={`icon-btn${voiceOn ? ' is-recording' : ''}`}
            title={
              voiceSupported
                ? voiceOn
                  ? tr("关闭语音输入")
                  : tr("语音输入（系统听写，也可直接按 Win+H）")
                : tr("语音输入需要更新插件版本")
            }
            disabled={busy || !voiceSupported}
            onMouseDown={(e) => e.preventDefault()}
            onClick={toggleVoice}
          >
            <MicIcon />
          </button>
          {busy ? (
            <span className="send-btn busy" title={tr("处理中")}>
              <SpinnerIcon />
            </span>
          ) : (
            <button className="send-btn" title={gated ? tr("先到配置中心完成配置") : tr("发送")} disabled={!canSend} onClick={handleSend}>
              <SendArrowIcon />
            </button>
          )}
        </div>
      </div>
    </div>
  )
}
