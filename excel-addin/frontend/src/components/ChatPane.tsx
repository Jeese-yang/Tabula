import { tr } from '../services/i18n'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ResumeValue } from '../services/analysisApi'
import type { ActivityMessage, ChatMessage, StepMessage } from '../types'
import { ActivityGroup } from './ActivityGroup'
import type { GateIssue } from '../services/settingsGate'
import type { ChatMode } from '../hooks/useAnalysisSession'
import { Composer } from './Composer'
import { MessageItem } from './MessageItem'
import { ModeSwitch } from './ModeSwitch'
import { ProgressGroup } from './ProgressGroup'

interface ChatPaneProps {
  messages: ChatMessage[]
  busy: boolean
  /** 发送门槛没过的原因；非空时锁住发送 */
  gateIssues: GateIssue[]
  mode: ChatMode
  onModeChange: (mode: ChatMode) => void
  /** 通用助手的工作文件夹（空串 = 没选） */
  workDir: string
  usesWorkbookDirectory: boolean
  onWorkDirChange: (dir: string) => void
  /** 统一发送：文字 + 可选文件 → /route，后端判意图。 */
  onSend: (text: string, file?: File | null) => void
  /** 建模中断的答复：带 thread_id + resume_value 续跑（对接文档 6）。 */
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}

export type RenderItem =
  | { kind: 'single'; msg: ChatMessage }
  | { kind: 'group'; key: string; items: StepMessage[] }
  | { kind: 'activity'; key: string; items: ActivityMessage[] }

/**
 * 把数组中相邻的 step 消息合并为一组，供 ProgressGroup 折叠展示；
 * 相邻的 activity（通用助手分板块进度）合成一条时间线，供 ActivityGroup 展示；
 * 其他类型消息原样保留。
 */
export function groupConsecutiveSteps(messages: ChatMessage[]): RenderItem[] {
  const result: RenderItem[] = []
  for (const m of messages) {
    if (m.kind === 'activity') {
      const last = result[result.length - 1]
      if (last?.kind === 'activity') {
        last.items.push(m)
        continue
      }
      result.push({ kind: 'activity', key: m.id, items: [m] })
      continue
    }
    if (m.kind === 'step') {
      const last = result[result.length - 1]
      if (last?.kind === 'group') {
        last.items.push(m)
        continue
      }
      result.push({ kind: 'group', key: m.id, items: [m] })
      continue
    }
    result.push({ kind: 'single', msg: m })
  }
  return result
}

/**
 * 空态引导：标题 + 助手二选一 + 一句随所选助手变化的说明。
 * ★ 二选一只在空态出现：发出第一条消息后整块不再渲染（本轮发往哪个口在发送那刻已定）。
 */
function ChatEmptyHero({ mode, onModeChange }: { mode: ChatMode; onModeChange: (m: ChatMode) => void }) {
  return (
    <div className="chat-empty-hero">
      <h1 className="ceh-title">{tr("有什么可以帮您？")}</h1>
      <ModeSwitch mode={mode} onChange={onModeChange} />
      {/* key 随模式变：换模式时说明文字淡入一次 */}
      <p key={mode} className="ceh-sub">
        {mode === 'general'
          ? tr("在工作文件夹里整理文件、汇总内容、生成报告。改已有文件、删除、执行命令前会先请你确认。")
          : tr("上传 Excel 让我分析数据、训练模型，或者直接聊聊。")}
      </p>
    </div>
  )
}

/** 下沉动画时长，与 CSS 里 composerSettle 的 0.28s 对齐（留一点余量） */
const SETTLE_MS = 320

export function ChatPane({
  messages, busy, gateIssues, mode, onModeChange, workDir, usesWorkbookDirectory, onWorkDirChange, onSend, onResume,
}: ChatPaneProps) {
  const scrollRef = useRef<HTMLDivElement>(null)
  // 首次发送后输入框从居中下沉到底部的一次性动画
  const [settling, setSettling] = useState(false)
  const wasEmpty = useRef(messages.length === 0)

  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages])

  // 只在「真的从空态发出第一条」时播下沉动画。
  // 切到报告视图会卸载本组件，带着消息重新挂载时 wasEmpty 已是 false，不会重播。
  useEffect(() => {
    if (wasEmpty.current && messages.length > 0) {
      setSettling(true)
      wasEmpty.current = false
      const t = setTimeout(() => setSettling(false), SETTLE_MS)
      return () => clearTimeout(t)
    }
    wasEmpty.current = messages.length === 0
  }, [messages.length])

  const renderItems = useMemo(() => groupConsecutiveSteps(messages), [messages])
  const empty = messages.length === 0

  return (
    <section
      className={`chat-view ${empty ? 'is-empty' : 'is-chatting'}${settling ? ' is-settling' : ''}`}
    >
      <div className="chat-scroll" ref={scrollRef}>
        {empty ? (
          <ChatEmptyHero mode={mode} onModeChange={onModeChange} />
        ) : (
          renderItems.map((item, i) =>
            item.kind === 'activity' ? (
              <ActivityGroup key={item.key} items={item.items} live={busy && i === renderItems.length - 1} />
            ) : item.kind === 'group' ? (
              <ProgressGroup key={item.key} items={item.items} />
            ) : (
              <MessageItem key={item.msg.id} msg={item.msg} onResume={onResume} />
            ),
          )
        )}
      </div>
      <div className="composer-dock">
        <Composer
          busy={busy}
          gateIssues={gateIssues}
          mode={mode}
          workDir={workDir}
          usesWorkbookDirectory={usesWorkbookDirectory}
          onWorkDirChange={onWorkDirChange}
          onSend={onSend}
        />
      </div>
    </section>
  )
}
