import { fetchSettings, fetchSettingsHealth, type SettingsHealth } from './analysisApi'
import { isHosted } from './hostBridge'
import { readLanguage, tr, type AppLanguage } from './i18n'

const FAILURE_COPY: Record<string, string> = {
  backend_stopping: 'Excel 正在关闭，无法重启后端。',
  backend_not_found: '找不到安装包中的后端程序。',
  backend_external: '后端端口正由插件未托管的服务使用。请重启该服务后再试。',
  backend_stop_failed: '无法停止旧的后端进程。',
  backend_start_failed: '后端启动失败。请查看安装目录下的后端日志。',
  backend_start_timeout: '后端启动超时。请查看安装目录下的后端日志。',
}

function failure(code: string) {
  return new Error(tr(FAILURE_COPY[code] ?? '无法重启后端。请稍后重试。'))
}

export function canRestartBackend(): boolean {
  if (!isHosted()) return false
  try {
    const bridge = window.PaneControlBridge
    return typeof bridge?.RestartBackend === 'function' && typeof bridge.GetBackendStatus === 'function'
  } catch {
    return false
  }
}

function readHostStatus(): { status?: string; error_code?: string } {
  try {
    return JSON.parse(window.PaneControlBridge?.GetBackendStatus?.() ?? '{}') ?? {}
  } catch {
    throw failure('')
  }
}

export function isBackendStarting(): boolean {
  try {
    return readHostStatus().status === 'starting'
  } catch {
    return false
  }
}

export interface SavedLanguageRestart {
  lang: AppLanguage
  bootId?: string
  droppedInterrupts: number
}

function matchesHealth(health: SettingsHealth, bootId?: string, lang?: AppLanguage) {
  return (!bootId || Boolean(health.boot_id && health.boot_id !== bootId)) &&
    (!lang || !health.app_lang || health.app_lang === lang)
}

export async function readAfterManualRestart(request: SavedLanguageRestart) {
  const health = await fetchSettingsHealth()
  if (!health || !matchesHealth(health, request.bootId, request.lang)) {
    throw new Error(tr('请重启后端服务，待服务就绪后再刷新。'))
  }
  const snapshot = await fetchSettings().catch(() => null)
  if (!snapshot) throw new Error(tr('暂时无法读取后端配置，当前语言尚未确认。'))
  if (readLanguage(snapshot) !== request.lang) throw new Error(tr('重启后的语言尚未生效。请稍后重试。'))
  return { health, snapshot }
}

export async function restartBackend(previousBoot?: string, lang?: AppLanguage) {
  let reply: string
  try {
    reply = window.PaneControlBridge?.RestartBackend?.() ?? ''
  } catch {
    throw failure('')
  }
  if (reply.startsWith('ERR|')) throw failure(reply.slice(4))
  if (reply !== 'OK|' && reply !== 'BUSY|') throw failure('')

  const deadline = Date.now() + 110_000
  while (Date.now() < deadline) {
    const status = readHostStatus()
    if (status.status === 'failed') throw failure(status.error_code ?? '')
    if (reply === 'BUSY|' && status.status === 'starting') {
      throw new Error(tr('后端正在启动，请就绪后重试。'))
    }
    if (status.status === 'running') {
      const health = await fetchSettingsHealth()
      if (health && matchesHealth(health, previousBoot, lang)) {
        const snapshot = await fetchSettings().catch(() => null)
        if (snapshot && (!lang || readLanguage(snapshot) === lang)) return { health, snapshot }
      }
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1_000))
  }
  throw failure('backend_start_timeout')
}
