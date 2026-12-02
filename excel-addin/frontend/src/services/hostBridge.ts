import { tr } from './i18n'
/**
 * 宿主（Excel 插件 WebView2）消息通道。
 *
 * C# 侧接管了下载和新窗口请求（见 WebViewTaskPane 的 DownloadStarting /
 * NewWindowRequested），把进度和结果用 PostWebMessageAsJson 发过来。这里统一收，
 * 转成前端可订阅的事件。
 *
 * 纯网页调试（npm run dev）时没有 window.chrome.webview，isHosted() 返回 false，
 * 一切退回浏览器原生行为，不报错。
 */

export interface DownloadEvent {
  type: 'download'
  phase: 'start' | 'done' | 'failed'
  name: string
  path: string
  reason?: string
}

export interface BlockedPopupEvent {
  type: 'blocked_popup'
  url: string
}

/**
 * C# 拦下了一次指向后端的整页导航（json / 图片 / 文本这类浏览器能直接显示的文件），
 * 交给前端改用 blob 下载。见 WebViewTaskPane 的 NavigationStarting 和 services/download.ts。
 */
export interface DownloadRequestEvent {
  type: 'download_request'
  url: string
}

export type HostEvent = DownloadEvent | BlockedPopupEvent | DownloadRequestEvent

/** 是否跑在 Excel 插件的 WebView2 里（而非普通浏览器调试） */
export function isHosted(): boolean {
  return typeof window !== 'undefined' && !!window.chrome?.webview
}

type Listener = (e: HostEvent) => void
const listeners = new Set<Listener>()
let wired = false

/** 惰性挂载：只在第一次订阅时接 message 事件，纯网页环境直接跳过 */
function ensureWired() {
  if (wired || !isHosted()) return
  wired = true
  window.chrome!.webview!.addEventListener('message', (evt: MessageEvent) => {
    // C# 用 PostWebMessageAsJson 发，WebView2 会把 JSON 解析后放在 evt.data
    const data = typeof evt.data === 'string' ? safeParse(evt.data) : evt.data
    if (!data || typeof data !== 'object' || !('type' in data)) return
    for (const fn of listeners) {
      try {
        fn(data as HostEvent)
      } catch {
        // 单个订阅者出错不影响其它订阅者
      }
    }
  })
}

function safeParse(s: string): unknown {
  try {
    return JSON.parse(s)
  } catch {
    return null
  }
}

/** 订阅宿主消息，返回取消订阅函数 */
export function onHostEvent(fn: Listener): () => void {
  ensureWired()
  listeners.add(fn)
  return () => listeners.delete(fn)
}

/**
 * 前端自己派发一条宿主同形状的事件（如 blob 下载失败），让 DownloadToast 等订阅者统一显示。
 * 纯网页环境也能用。
 */
export function emitHostEvent(e: HostEvent) {
  for (const fn of listeners) {
    try {
      fn(e)
    } catch {
      // 同 ensureWired：单个订阅者出错不影响其它
    }
  }
}

/**
 * 在资源管理器里定位下载的文件。
 * C# 侧会校验路径必须在下载目录内，越界则只打开下载根目录。
 */
export function openContainingFolder(path: string) {
  window.PaneControlBridge?.OpenContainingFolder?.(path)
}

/**
 * 在资源管理器里打开图基目录（图基工坊的「浏览 skill」）。
 * 与 openContainingFolder 不同：那条只放行下载目录，图基目录不在里面。
 * 老版本 DLL 没有这个方法，返回 false 让调用方给提示，而不是点了没反应。
 */
export function openSkillsFolder(path: string): boolean {
  if (!isHosted() || typeof window.PaneControlBridge?.OpenSkillsFolder !== 'function') return false
  window.PaneControlBridge.OpenSkillsFolder(path)
  return true
}

/**
 * 宿主是否支持"导出当前工作簿"。
 * 两个条件：跑在插件里 + DLL 版本带这个方法（老版本没有）。
 * 纯浏览器调试时恒为 false —— 那里压根没有 Excel。
 */
function hasWorkbookMethod(method: keyof NonNullable<Window['PaneControlBridge']>): boolean {
  if (!isHosted()) return false
  try {
    return typeof window.PaneControlBridge?.[method] === 'function'
  } catch {
    // WebView2 的同步代理在旧 DLL 缺少方法时可能直接抛错。
    return false
  }
}

export function canExportActiveWorkbook(): boolean {
  return hasWorkbookMethod('ExportActiveWorkbook')
}

/** 当前活动工作簿名（如 "销售.xlsx"）；拿不到返回空串。 */
export function getActiveWorkbookName(): string {
  try {
    return window.PaneControlBridge?.GetActiveWorkbookName?.() ?? ''
  } catch {
    return ''
  }
}

/** 当前活动工作簿所在的本机文件夹；无法取得时返回空串。 */
export function getActiveWorkbookDirectory(): string {
  try {
    return window.PaneControlBridge?.GetActiveWorkbookDirectory?.() ?? ''
  } catch {
    return ''
  }
}

/**
 * 把当前打开的工作簿导出成一个 File，可直接塞进上传流程。
 *
 * C# 侧走 Workbook.SaveCopyAs 另存【内存里的当前状态】——所以用户改了没保存
 * 也能分析到他眼前看到的数据，且不动原文件、不改它的保存状态。
 *
 * ★ 为什么返回 {file} | {error} 而不是抛异常：三种失败（没开工作簿 / 导出失败 /
 *   DLL 太老）都要给用户不同的提示，抛异常会把它们糊成一个 catch。
 */
export function exportActiveWorkbook(): { file: File } | { error: string } {
  if (!canExportActiveWorkbook()) {
    return { error: tr("当前插件版本不支持读取打开的表格，请更新插件") }
  }
  let raw: string
  try {
    raw = window.PaneControlBridge!.ExportActiveWorkbook!() ?? ''
  } catch (e) {
    console.warn('[hostBridge] ExportActiveWorkbook 调用失败:', e)
    return { error: tr("读取当前表格失败，请改用上传文件") }
  }
  return parseWorkbookExport(raw)
}

export function canExportActiveWorkbookWorksheet(): boolean {
  return hasWorkbookMethod('GetActiveWorkbookWorksheets') && hasWorkbookMethod('ExportActiveWorkbookWorksheet')
}

export interface WorkbookTarget {
  name: string
  workbookId: string
}

interface WorkbookWorksheets extends WorkbookTarget {
  sheets: string[]
  activeSheet?: string
}

export function getActiveWorkbookWorksheets(): WorkbookWorksheets {
  let raw: string
  try {
    raw = window.PaneControlBridge?.GetActiveWorkbookWorksheets?.() ?? ''
  } catch {
    throw new Error(tr('读取当前表格失败，请改用上传文件'))
  }
  if (raw.startsWith('ERR|')) throw new Error(raw.slice(4) || tr('读取当前表格失败'))
  const data = raw.startsWith('OK|') ? safeParse(raw.slice(3)) as Partial<WorkbookWorksheets> | null : null
  if (!data || typeof data.name !== 'string' || typeof data.workbookId !== 'string' ||
      !Array.isArray(data.sheets) || !data.sheets.every((sheet) => typeof sheet === 'string')) {
    throw new Error(tr('读取当前表格返回了无法解析的内容'))
  }
  return { name: data.name, workbookId: data.workbookId, sheets: data.sheets, activeSheet: data.activeSheet }
}

export function exportActiveWorkbookWorksheet(workbookId: string, sheetName: string): File {
  let raw: string
  try {
    raw = window.PaneControlBridge?.ExportActiveWorkbookWorksheet?.(workbookId, sheetName) ?? ''
  } catch {
    throw new Error(tr('无法导出选中的工作表。'))
  }
  const parsed = parseWorkbookExport(raw)
  if ('error' in parsed) throw new Error(parsed.error)
  return parsed.file
}

export function canInsertPredictionSheets(): boolean {
  return hasWorkbookMethod('InsertPredictionWorkbookSheets')
}

export function canPickPredictionWorkbook(): boolean {
  return canInsertPredictionSheets() && hasWorkbookMethod('PickPredictionWorkbook')
}

export function pickPredictionWorkbook(): { file: File; workbook: WorkbookTarget } | null {
  let raw: string
  try {
    raw = window.PaneControlBridge?.PickPredictionWorkbook?.() ?? ''
  } catch {
    throw new Error(tr('无法读取所选工作簿。'))
  }
  if (raw.startsWith('CANCEL|')) return null
  if (raw.startsWith('ERR|')) throw new Error(raw.slice(4) || tr('无法读取所选工作簿。'))
  const data = raw.startsWith('OK|')
    ? safeParse(raw.slice(3)) as Partial<WorkbookTarget & { base64: string }> | null
    : null
  if (!data || typeof data.name !== 'string' || !data.name ||
      typeof data.workbookId !== 'string' || !data.workbookId || typeof data.base64 !== 'string') {
    throw new Error(tr('无法读取所选工作簿。'))
  }
  const parsed = parseWorkbookExport(`OK|${data.name}|${data.base64}`)
  if ('error' in parsed) throw new Error(parsed.error)
  return { file: parsed.file, workbook: { name: data.name, workbookId: data.workbookId } }
}

function parseWorkbookExport(raw: string): { file: File } | { error: string } {
  if (!raw) return { error: tr("读取当前表格没有返回内容") }
  if (raw.startsWith('ERR|')) return { error: raw.slice(4) || tr("读取当前表格失败") }
  if (!raw.startsWith('OK|')) return { error: tr("读取当前表格返回了无法解析的内容") }

  // 约定格式 "OK|<文件名>|<base64>"。
  //
  // ★ 第二个分隔符用 lastIndexOf 而不是 indexOf：base64 字母表里没有 '|'，
  //   所以【最后一个 | 之后】必定是完整的 base64，文件名里有多少个 | 都不影响。
  //   （用 indexOf 的话，名字里带 | 会把 base64 的头截进文件名、剩下的解码失败。
  //   C# 侧已经把 | 这类非法文件名字符替换掉了，正常走不到；
  //   但解析器本身按"base64 不含 |"来切是无条件成立的，比依赖上游净化更稳。）
  const p1 = raw.indexOf('|')
  const p2 = raw.lastIndexOf('|')
  // p2 <= p1 覆盖两种坏形状：压根没有第二个 | （"OK|abc"），以及只有一个 |
  if (p1 < 0 || p2 <= p1) return { error: tr("读取当前表格返回了无法解析的内容") }
  const name = raw.slice(p1 + 1, p2) || tr("当前工作簿.xlsx")
  const b64 = raw.slice(p2 + 1)
  if (!b64) return { error: tr("读取当前表格返回了空内容") }

  try {
    // base64 → Uint8Array。atob 得到的是"每字符一字节"的字符串，逐字节取 charCode。
    const bin = atob(b64)
    const buf = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i)
    const file = new File([buf], name, {
      type: /\.xls$/i.test(name)
        ? 'application/vnd.ms-excel'
        : 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    })
    return { file }
  } catch (e) {
    console.warn('[hostBridge] base64 解码失败:', e)
    return { error: tr("当前表格内容解码失败，请改用上传文件") }
  }
}

/** 宿主是否支持"把结果表插进当前工作簿"（跑在插件里 + DLL 带这个方法） */
export function canInsertSheets(): boolean {
  return hasWorkbookMethod('InsertWorkbookSheets')
}

/**
 * 把后端的结果 Excel 追加到指定工作簿；未提供目标时使用当前工作簿。
 * 同 exportActiveWorkbook：返回 {sheets} | {error}，几种失败给用户不同提示。
 *
 * ★ 同步调用会卡住页面几百毫秒到几秒（下载 + Excel 打开/复制）。调用方先把
 *   按钮置成「插入中」，再用 setTimeout 让出一帧后调用，否则状态来不及画出来。
 */
export function insertResultSheets(url: string, workbookId?: string): { sheets: string[] } | { error: string } {
  if (workbookId ? !canInsertPredictionSheets() : !canInsertSheets()) {
    return { error: tr("当前插件版本不支持插入 sheet，请更新插件") }
  }
  let raw: string
  try {
    const bridge = window.PaneControlBridge!
    raw = (workbookId ? bridge.InsertPredictionWorkbookSheets!(url, workbookId) : bridge.InsertWorkbookSheets!(url)) ?? ''
  } catch (e) {
    console.warn('[hostBridge] InsertWorkbookSheets 调用失败:', e)
    return { error: tr("插入失败，请下载后手动打开") }
  }
  if (raw.startsWith('ERR|')) return { error: raw.slice(4) || tr("插入失败") }
  if (!raw.startsWith('OK|')) return { error: tr("插入返回了无法解析的内容") }
  return { sheets: raw.slice(3).split('\t').filter(Boolean) }
}

/** 宿主是否支持"选工作文件夹"（跑在插件里 + DLL 带这个方法） */
export function canPickFolder(): boolean {
  return isHosted() && typeof window.PaneControlBridge?.PickFolder === 'function'
}

/**
 * 弹系统选文件夹框。网页拿不到目录的真实路径，只能由宿主弹（后端要绝对路径）。
 * 能不能用由后端校验（/general 回 400 bad_work_dir），这里不重复判断。
 * 返回 {path} | {cancel} | {error}。
 */
export function pickFolder(initial = ''): { path: string } | { cancel: true } | { error: string } {
  if (!canPickFolder()) return { error: tr("当前插件版本不支持选择文件夹，请更新插件") }
  let raw: string
  try {
    raw = window.PaneControlBridge!.PickFolder!(initial) ?? ''
  } catch (e) {
    console.warn('[hostBridge] PickFolder 调用失败:', e)
    return { error: tr("打开选择文件夹窗口失败") }
  }
  if (raw.startsWith('OK|') && raw.length > 3) return { path: raw.slice(3) }
  if (raw.startsWith('CANCEL|')) return { cancel: true }
  if (raw.startsWith('ERR|')) return { error: raw.slice(4) || tr("选择文件夹失败") }
  return { error: tr("选择文件夹返回了无法解析的内容") }
}

/**
 * 显式在系统浏览器打开网址。
 * 插件里 target="_blank" 已被全局拦掉（否则下载会莫名弹浏览器），
 * 少数确实要外开的场合（仪表盘）走这里，属于用户主动选择。
 * 纯网页环境退回 window.open。
 */
export function openExternal(url: string) {
  if (isHosted()) {
    window.PaneControlBridge?.OpenExternal?.(url)
    return
  }
  window.open(url, '_blank', 'noopener,noreferrer')
}
