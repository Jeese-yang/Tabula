// 视频作为静态资源 import：Vite 返回打包后的 URL 字符串，需给 TS 补模块声明。
declare module '*.mp4' {
  const src: string
  export default src
}

// ExcelAddin 当前阶段不做数据读写 Bridge，前端仍通过 HTTP 直连分析后端
// （见 services/analysisApi.ts）。以下两个是仅用于「UI 控制」的最小桥接：

/** 仅用于设置任务窗格宽度（全屏/半屏/1/3 屏），不涉及工作簿数据读写。 */
interface PaneControlBridge {
  RestartBackend?(): string
  GetBackendStatus?(): string
  /** ratio: 1 = 全屏，0.5 = 半屏，0.33 = 1/3 屏（相对 Excel 主窗口宽度） */
  SetPaneSizeRatio(ratio: number): void
  /** 关闭（隐藏）任务窗格 */
  ClosePane(): void
  /**
   * 在资源管理器里定位下载的文件（下载提示条的「打开所在文件夹」）。
   * C# 侧校验路径必须在下载目录内。老版本 DLL 上可能不存在，调用前用 ?. 兜。
   */
  OpenContainingFolder?(path: string): void
  /**
   * 在资源管理器里打开图基目录（图基工坊的「浏览 skill」）。
   * 只开目录本身。老版本 DLL 上不存在，调用前用 ?. 兜。
   */
  OpenSkillsFolder?(path: string): void
  /** 显式在系统浏览器打开网址（仅 http/https）。插件内 target="_blank" 已被全局拦掉。 */
  OpenExternal?(url: string): void
  /**
   * 打开系统语音输入浮窗（Win+H）。已经开着则不动，幂等。
   * 网页 JS 不能模拟系统快捷键，只能由宿主发。老版本 DLL 上不存在，调用前用 ?. 兜。
   */
  ToggleVoiceInput?(): void
  /**
   * 关闭系统语音输入浮窗（发 Esc）。可无条件调用：浮窗没开时 Esc 也不会误开它。
   * 不用 Win+H 关 —— 那是切换键，浮窗已关时会把它打开。
   */
  CloseVoiceInput?(): void
  /**
   * 把当前打开的工作簿另存为一份临时 .xlsx，返回它的内容。
   *
   * 返回值是【带前缀的字符串】而不是抛异常（跨 COM 边界的异常在前端只剩一句
   * 语焉不详的报错，分不清"没开工作簿"还是"导出失败"）：
   *   "OK|<文件名>|<base64>"        成功
   *   "ERR|<可直接展示的原因>"       失败
   * 用 hostBridge.exportActiveWorkbook() 解析，别在组件里自己 split。
   *
   * ★ 这是本插件第一个【读工作簿数据】的桥接方法。老版本 DLL 上不存在，
   *   调用前必须判 typeof === 'function'，否则用户会以为按钮坏了。
   */
  ExportActiveWorkbook?(): string
  /** 列出可导出的工作表。返回 OK|{name,workbookId,sheets,activeSheet} 或 ERR|原因。 */
  GetActiveWorkbookWorksheets?(): string
  /** 从选定工作簿导出一张工作表。返回 OK|文件名|base64 或 ERR|原因。 */
  ExportActiveWorkbookWorksheet?(workbookId: string, sheetName: string): string
  /** 从系统文件选择框读取预测源文件，返回文件内容和仅在宿主内可解析的工作簿 ID。 */
  PickPredictionWorkbook?(): string
  /**
   * 下载后端产出的结果表（url 只放行 127.0.0.1:<port>/output/ 下的 Excel），
   * 把它的每个 sheet 追加到当前活动工作簿最后。不替用户保存。
   *   "OK|<sheet名1>\t<sheet名2>..."  成功（插入后的实际名字）
   *   "ERR|<可直接展示的原因>"          失败
   * 用 hostBridge.insertResultSheets() 解析。老版本 DLL 上不存在。
   */
  InsertWorkbookSheets?(url: string): string
  /** 将结果追加到预测输入所绑定的工作簿。 */
  InsertPredictionWorkbookSheets?(url: string, workbookId: string): string
  /** 当前活动工作簿名（如 "销售.xlsx"）；没有打开的工作簿时为空串。 */
  GetActiveWorkbookName?(): string
  /** 当前活动工作簿所在的本机文件夹；没有本机路径时为空串。 */
  GetActiveWorkbookDirectory?(): string
  /**
   * 弹系统选文件夹框（通用助手的工作目录）。initial = 上次选的目录。
   *   "OK|<绝对路径>"  选好了
   *   "CANCEL|"        用户取消
   *   "ERR|<原因>"     失败
   * 用 hostBridge.pickFolder() 解析。老版本 DLL 上不存在。
   */
  PickFolder?(initial: string): string
}

/**
 * WebView2 注入的宿主通道。C# 用 PostWebMessageAsJson 发消息，这里收。
 * 普通浏览器调试时不存在，故为可选。
 */
interface WebViewHost {
  addEventListener(type: 'message', listener: (evt: MessageEvent) => void): void
  removeEventListener(type: 'message', listener: (evt: MessageEvent) => void): void
  postMessage(message: unknown): void
}

declare global {
  interface Window {
    tabulaBackendPort?: number
    PaneControlBridge?: PaneControlBridge
    /** WebView2 宿主对象；普通浏览器里没有，用它判断是否跑在插件内 */
    chrome?: { webview?: WebViewHost }
    /**
     * 由 C# Ribbon 调用，跳转到指定视图。
     * 可用 id：'welcome' | 'chat' | 'report' | 'history' | 'models' | 'skills'。
     * 旧版 DLL 的 'miningSelectModel' / 'miningOptimize' / 'miningPredict'
     * 会被 App 重定向到 'models'；其余未知 id 静默忽略。
     */
    __triggerView?: (viewId: string) => void
  }
}

export {}
