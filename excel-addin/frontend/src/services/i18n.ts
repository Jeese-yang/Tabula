import { useSyncExternalStore } from 'react'
import type { SettingsSnapshot } from './analysisApi'
import english from './en.json'

export type AppLanguage = 'zh' | 'en'
type LanguageState = {
  lang: AppLanguage
  connection: 'loading' | 'connected' | 'offline' | 'settings-unavailable'
  settings: SettingsSnapshot | null
  pendingSettings: SettingsSnapshot | null
}
let state: LanguageState = { lang: 'zh', connection: 'loading', settings: null, pendingSettings: null }
const listeners = new Set<() => void>()
function update(next: LanguageState) {
  if (next.lang === state.lang && next.connection === state.connection &&
      next.settings === state.settings && next.pendingSettings === state.pendingSettings) return
  state = next
  if (typeof document !== 'undefined') document.documentElement.lang = state.lang === 'en' ? 'en' : 'zh-CN'
  listeners.forEach((fn) => fn())
}
export function readLanguage(snapshot: SettingsSnapshot): AppLanguage {
  if (snapshot.app_lang === 'zh' || snapshot.app_lang === 'en') return snapshot.app_lang
  return snapshot.groups.flatMap((g) => g.items).find((i) => i.key === 'APP_LANG')?.value === 'en' ? 'en' : 'zh'
}
/** Keep the interface and settings copy on the same language until the user applies a local language save. */
export function acceptLanguage(snapshot: SettingsSnapshot, action?: 'defer' | 'apply') {
  if (action === 'defer' || (state.pendingSettings && action !== 'apply')) {
    update({ ...state, connection: 'connected', pendingSettings: snapshot })
    return
  }
  update({ lang: readLanguage(snapshot), connection: 'connected', settings: snapshot, pendingSettings: null })
}
export function updateBackendConnection(reachable: boolean) {
  const connection = reachable ? (state.settings ? 'connected' : 'settings-unavailable') : 'offline'
  update({ ...state, connection })
}
export function getLanguage() { return state.lang }
export function useLanguage() {
  return useSyncExternalStore((fn) => { listeners.add(fn); return () => { listeners.delete(fn) } }, () => state)
}
/** Only application-owned copy is looked up. Never pass model text, data, paths or server labels here. */
export function tr(key: string, ...values: unknown[]): string {
  const template = state.lang === 'en' ? (english as Record<string, string>)[key] ?? key : key
  return template.replace(/\{(\d+)\}/g, (_, index: string) => String(values[Number(index)] ?? ''))
}
/** Localize app-owned labels for known codes and preserve new codes as received. */
export function trCode(labels: Readonly<Record<string, string>>, code: string): string {
  return Object.prototype.hasOwnProperty.call(labels, code) ? tr(labels[code]) : code
}
export function lineCountLabel(count: number) {
  return state.lang === 'en' ? `${count} ${count === 1 ? 'line' : 'lines'}` : `${count} 行`
}
