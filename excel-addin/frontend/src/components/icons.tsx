export function AttachIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12.5V7a2 2 0 0 0-2-2h-5.5L11 3H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h6" />
      <path d="M16 21v-5m0 0-2.5 2.5M16 16l2.5 2.5" />
    </svg>
  )
}

/** 发送：向上箭头 */
export function SendArrowIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d="M8 13V3M4 7l4-4 4 4" />
    </svg>
  )
}

export function CloseIcon() {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth={1.6}>
      <path d="M3 3l10 10M13 3L3 13" />
    </svg>
  )
}

export function BackIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
      <path d="M10 3 5 8l5 5" />
    </svg>
  )
}

/** 全屏：四角展开 */
export function FullScreenIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.4}>
      <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4" />
    </svg>
  )
}

/** 半屏：右侧填充一半 */
export function HalfScreenIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.4}>
      <rect x="2" y="2" width="12" height="12" />
      <rect x="8" y="2" width="6" height="12" fill="currentColor" stroke="none" />
    </svg>
  )
}

/** 1/3 屏：右侧填充三分之一 */
export function ThirdScreenIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.4}>
      <rect x="2" y="2" width="12" height="12" />
      <rect x="10" y="2" width="4" height="12" fill="currentColor" stroke="none" />
    </svg>
  )
}

export function TrashIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 4.5h10M6.5 4.5V3a1 1 0 0 1 1-1h1a1 1 0 0 1 1 1v1.5M4.5 4.5 5 13a1 1 0 0 0 1 1h4a1 1 0 0 0 1-1l.5-8.5" />
    </svg>
  )
}

/** 处理中：环形转圈，配合 CSS spin 动画使用 */
export function SpinnerIcon() {
  return (
    <svg className="spin" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round">
      <path d="M14 8A6 6 0 1 1 8 2" opacity="0.9" />
    </svg>
  )
}

/** 汉堡：打开左侧抽屉导航 */
export function MenuIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round">
      <path d="M2.5 4h11M2.5 8h11M2.5 12h11" />
    </svg>
  )
}

/** 加号：上传文件（输入区左侧） */
export function PlusIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round">
      <path d="M8 3v10M3 8h10" />
    </svg>
  )
}

/** 麦克风：语音输入（占位，暂未开放） */
export function MicIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <rect x="6" y="1.8" width="4" height="7" rx="2" />
      <path d="M3.8 7.2a4.2 4.2 0 0 0 8.4 0M8 11.4V14M6 14h4" />
    </svg>
  )
}

/** 放大镜：抽屉顶部搜索框 */
export function SearchIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round">
      <circle cx="7" cy="7" r="4.2" />
      <path d="M10.2 10.2 14 14" />
    </svg>
  )
}

/** 新聊天：方框加笔 */
export function NewChatIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M13.5 8.2V12a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 12V4A1.5 1.5 0 0 1 4 2.5h3.8" />
      <path d="M11 2.2l2.8 2.8-4.3 4.3-2.9.6.6-2.9z" />
    </svg>
  )
}

/** 数据模型：立方体（已训练模型） */
export function ModelIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M8 1.8 14 5v6l-6 3.2L2 11V5z" />
      <path d="M2 5l6 3.2L14 5M8 8.2v6" />
    </svg>
  )
}

/** 历史记录：时钟回拨 */
export function HistoryIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M2.4 8a5.6 5.6 0 1 0 1.7-4M2.2 2.4v3.4h3.4" />
      <path d="M8 5.2V8l2.2 1.4" />
    </svg>
  )
}

/** 生成海报：相机，图基工坊卡片上的独立按钮 */
export function CameraIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M2.4 5.2h2l1-1.4h5.2l1 1.4H13.6A1.4 1.4 0 0 1 15 6.6v5.6A1.4 1.4 0 0 1 13.6 13.6H2.4A1.4 1.4 0 0 1 1 12.2V6.6A1.4 1.4 0 0 1 2.4 5.2z" />
      <circle cx="8" cy="9.2" r="2.2" />
    </svg>
  )
}

/** 图基工坊：网格图，区别于「查看技能」的闪电 */
export function VizStudioIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <rect x="2.2" y="2.2" width="11.6" height="11.6" rx="1.8" />
      <path d="M8 2.2v11.6M2.2 8h11.6" />
    </svg>
  )
}

/** 技能：闪电（智能体能力） */
export function SkillIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 1.6 4 9h3.2l-.8 5.4L11.8 7H8.4z" />
    </svg>
  )
}

/** 报告：文档带横线 */
export function ReportIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 1.8H4.5A1.5 1.5 0 0 0 3 3.3v9.4a1.5 1.5 0 0 0 1.5 1.5h7a1.5 1.5 0 0 0 1.5-1.5V5.8z" />
      <path d="M9 1.8v4h4M5.6 8.6h4.8M5.6 11.2h3.2" />
    </svg>
  )
}

/** 下拉指示：模型切换器右侧的小箭头 */
export function ChevronDownIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round">
      <path d="M4 6.2l4 4 4-4" />
    </svg>
  )
}

/** 当前打开的表格：带网格的表，与「上传文件」的回形针明确区分 */
export function SheetIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <rect x="2.2" y="2.6" width="11.6" height="10.8" rx="1.6" />
      <path d="M2.2 6.2h11.6M6.4 6.2v7.2" />
    </svg>
  )
}

/** 文件夹：通用助手的工作目录 */
export function FolderIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M2 4.6c0-.7.5-1.2 1.2-1.2h2.7l1.4 1.5h5.5c.7 0 1.2.5 1.2 1.2v5.8c0 .7-.5 1.2-1.2 1.2H3.2c-.7 0-1.2-.5-1.2-1.2z" />
    </svg>
  )
}

/** 已完成：打勾 */
export function CheckIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
    </svg>
  )
}

/** 配置中心：齿轮 */
export function SettingsIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <circle cx="8" cy="8" r="2.1" />
      <path d="M8 1.8v1.6M8 12.6v1.6M1.8 8h1.6M12.6 8h1.6M3.6 3.6l1.1 1.1M11.3 11.3l1.1 1.1M3.6 12.4l1.1-1.1M11.3 4.7l1.1-1.1" />
    </svg>
  )
}

/** MCP 工坊：插头（外部工具包接入） */
export function McpIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d="M5.6 1.8v3M10.4 1.8v3" />
      <path d="M3.6 4.8h8.8v2.4a4.4 4.4 0 0 1-8.8 0z" />
      <path d="M8 11.6v2.6" />
    </svg>
  )
}

/** 经验知识库：三个相连的节点 */
export function LessonGraphIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <circle cx="4" cy="4.5" r="2" />
      <circle cx="12" cy="4" r="1.7" />
      <circle cx="8.5" cy="12" r="2.2" />
      <path d="M5.9 4.4 10.3 4.1M5 6.3l2.4 3.8M11.3 5.6 9.5 9.9" />
    </svg>
  )
}
