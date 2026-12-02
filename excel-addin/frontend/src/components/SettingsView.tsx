import { readLanguage, tr, useLanguage } from '../services/i18n'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  BACKEND_DOWN,
  testModel,
  type ProbeResult,
  type SaveSettingsResult,
  type SettingGroup,
  type SettingItem,
  type SettingsSnapshot,
} from '../services/analysisApi'
import { openExternal } from '../services/hostBridge'
import {
  evaluateGate,
  GATED_GROUPS,
  maskSecret,
  probePassed,
  recordProbeFail,
  recordProbePass,
  useProbeVersion,
  type GateIssue,
} from '../services/settingsGate'
import { Hint } from './Hint'
import { useLessonRebuild } from '../services/lessonRebuild'
import { BackIcon, CheckIcon, ChevronDownIcon, SpinnerIcon } from './icons'

interface SettingsViewProps {
  onBack: () => void
  onReturnToWorkspace: () => void
  onLoadSettings: (applyPending?: boolean) => Promise<SettingsSnapshot | null>
  onSaveSettings: (values: Record<string, unknown>) => Promise<SaveSettingsResult>
  needsBackendRestart: boolean
  restartSupported: boolean
  restarting: boolean
  onRestartBackend: () => Promise<boolean>
}

/**
 * 配置中心：渲染 GET /settings 返回的分组清单（对接文档 9-29）。
 *
 * 草稿 drafts 只记【用户动过的项】，保存时原样作为 PUT 的 values：
 *   - 键不在 drafts 里 = 没动，不提交
 *   - 值为 null        = 恢复默认（后端删掉 .env 那一行）
 *   - 值为 ""          = 清空可选项
 * ★ 密钥输入框初始为空、打码值只放 placeholder：用户不动就不在 drafts 里，
 *   明文密钥只在用户自己敲的那一刻出现在内存里，不落任何本地存储。
 */
type Draft = Record<string, string | number | boolean | null>

/** 带「测试连接」按钮的分组 → 测哪个接口、字段前缀 */
const PROBE_GROUPS: Record<string, { kind: 'llm' | 'vision'; prefix: string }> = {
  model: { kind: 'llm', prefix: '' },
  vision: { kind: 'vision', prefix: 'VISION_' },
}

/** 配置项旁的「申请Key」外链：没有 Key 的用户直接去官网注册 */
const APPLY_URL: Record<string, string> = {
  DAYTONA_API_KEY: 'https://www.daytona.io/',
}

const BASIC_LABELS: Record<string, string> = {
  model: '推理模型',
  vision: '视觉模型',
  services: '云沙箱',
}

const DELIVERY_LABELS: Record<string, string> = {
  REVIEW_PASS_SCORE: '数据分析交付',
  MINING_PASS_THRESHOLD: '模型交付',
}

const DELIVERY_DESCRIPTIONS: Record<string, string> = {
  REVIEW_PASS_SCORE: '数据分析终审的最低通过分。',
  MINING_PASS_THRESHOLD: '分类默认使用宏平均 F1，对各类别同等计权，综合精确率和召回率。也可在高级选项中切换为宏平均召回率或准确率。回归使用 R²，1 表示预测完全吻合，0 相当于用均值预测。滑块 8.5 分对应指标阈值 0.85。',
}

const FEATURE_LABEL: Record<string, string> = {
  vision: '看图',
  // 10-20 起含义：通用助手联网搜索的 Tavily key 填了没有
  web_search: '联网搜索',
  sandbox: '云沙箱',
  embedding: '经验检索',
}

export function SettingsView({
  onBack, onReturnToWorkspace, onLoadSettings, onSaveSettings,
  needsBackendRestart, restartSupported, restarting, onRestartBackend,
}: SettingsViewProps) {
  const language = useLanguage()
  const [loaded, setLoaded] = useState(false)
  const snap = loaded ? language.settings : null
  const pendingSettings = language.pendingSettings
  const [loadErr, setLoadErr] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<Draft>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)
  const [openGroups, setOpenGroups] = useState<Set<string> | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  // 测试连接的 key 输入框要能被聚焦（key_required / auth 时）
  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({})

  const load = useCallback(async (applyPendingLanguage = false) => {
    setLoadErr(null)
    try {
      const s = await onLoadSettings(applyPendingLanguage)
      if (!s) return false
      const firstIssue = evaluateGate(s)[0]
      setOpenGroups((prev) => prev ?? new Set(firstIssue ? [firstIssue.group] : []))
      return true
    } catch (e) {
      const m = (e as Error).message
      const text = m === BACKEND_DOWN ? tr("连不上分析后端，请确认后端已启动") : tr("配置加载失败：{0}", m)
      if (applyPendingLanguage) setNotice({ ok: false, text })
      else setLoadErr(text)
      return false
    } finally {
      setLoaded(true)
    }
  }, [onLoadSettings])

  useEffect(() => {
    let active = true
    queueMicrotask(() => { if (active) void load() })
    return () => { active = false }
  }, [load])

  const dirtyKeys = Object.keys(drafts)
  const dirty = dirtyKeys.length > 0
  const showLanguageRefresh = Boolean(pendingSettings) && !dirty

  const refreshLanguage = async () => {
    setSaving(true)
    setNotice(null)
    try {
      const applied = await (needsBackendRestart ? onRestartBackend() : load(true))
      if (applied) onReturnToWorkspace()
    } finally {
      setSaving(false)
    }
  }

  const toggleGroup = (key: string) => {
    setOpenGroups((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const groups = snap?.groups ?? []
  const items = groups.flatMap((group) => group.items)
  const languageItem = items.find((item) => item.key === 'APP_LANG')
  const deliveryItems = Object.keys(DELIVERY_LABELS)
    .map((key) => items.find((item) => item.key === key))
    .filter((item): item is SettingItem => !!item && (item.type === 'int' || item.type === 'float') && item.min !== null && item.max !== null)
  const deliveryKeys = new Set(deliveryItems.map((item) => item.key))
  const basicGroups = groups.filter((group) => group.id in BASIC_LABELS).map((group) => ({
    ...group,
    label: tr(BASIC_LABELS[group.id]),
    desc: group.id === 'vision'
      ? tr('如果同一个模型支持推理和图像输入，可以在两组填写相同的接口地址、API Key 和模型名称，并分别测试连接。')
      : '',
    items: group.items.filter((item) => item.key !== 'APP_LANG' && !deliveryKeys.has(item.key) && (group.id !== 'services' || item.key === 'DAYTONA_API_KEY')),
  })).filter((group) => group.items.length > 0)
  const basicKeys = new Set(basicGroups.flatMap((group) => group.items.map((item) => item.key)))
  const advancedGroups = groups.map((group) => ({
    ...group,
    label: group.id === 'services' && basicKeys.has('DAYTONA_API_KEY') ? tr('联网搜索') : group.label,
    desc: group.id === 'services' && basicKeys.has('DAYTONA_API_KEY') ? '' : group.desc,
    items: group.items.filter((item) => item.key !== 'APP_LANG' && !basicKeys.has(item.key) && !deliveryKeys.has(item.key)),
  })).filter((group) => group.items.length > 0 || group.id === 'lesson')

  const setDraft = (key: string, v: string | number | boolean | null) => {
    setDrafts((d) => ({ ...d, [key]: v }))
    setErrors((e) => {
      if (!(key in e)) return e
      const { [key]: _, ...rest } = e
      return rest
    })
    setNotice(null)
  }
  const undoDraft = (key: string) => {
    setDrafts((d) => {
      const { [key]: _, ...rest } = d
      return rest
    })
  }

  const save = async () => {
    if (!dirty) return
    setSaving(true)
    setNotice(null)
    try {
      // 数字框里的草稿是字符串（输入过程中可能是 "1." 这种中间态），能转就转，转不了原样交给后端报错
      const values: Record<string, unknown> = {}
      const byKey = new Map(snap?.groups.flatMap((g) => g.items).map((i) => [i.key, i]))
      for (const [k, v] of Object.entries(drafts)) {
        const it = byKey.get(k)
        if (it && (it.type === 'int' || it.type === 'float') && typeof v === 'string' && v.trim() !== '') {
          const n = Number(v)
          values[k] = Number.isFinite(n) ? n : v
        } else {
          values[k] = v
        }
      }
      const r = await onSaveSettings(values)
      if (!r.ok) {
        setErrors(r.errors)
        setNotice({ ok: false, text: r.error })
        const basicErrors = basicGroups.filter((group) => group.items.some((item) => item.key in r.errors))
        const advancedErrors = advancedGroups.filter((group) => group.items.some((item) => item.key in r.errors))
        if (advancedErrors.length > 0) setAdvancedOpen(true)
        setOpenGroups((prev) => new Set([
          ...(prev ?? []),
          ...basicErrors.map((group) => group.id),
          ...advancedErrors.map((group) => `advanced-${group.id}`),
        ]))
        return
      }
      setDrafts({})
      setErrors({})
      if (r.restart_required === true || r.changed.includes('APP_LANG')) {
        let text = tr('语言设置已保存。')
        if (r.restart_required === true && !restartSupported) {
          text += ' ' + tr('请重启后端服务，待服务就绪后再刷新。')
        }
        if (r.dropped_interrupts > 0) {
          text += ' ' + tr('有 {0} 个等待确认的任务需要重新发起。', r.dropped_interrupts)
        }
        setNotice({ ok: true, text })
        if (r.restart_required === true && restartSupported && await onRestartBackend()) {
          onReturnToWorkspace()
        }
      } else {
        onReturnToWorkspace()
      }
    } catch (e) {
      const m = (e as Error).message
      setNotice({ ok: false, text: m === BACKEND_DOWN ? tr("连不上分析后端，没有保存") : tr("保存失败：{0}", m) })
    } finally {
      setSaving(false)
    }
  }

  const probeVersion = useProbeVersion()
  // 发送门槛（三个带 * 的组）：没配全 / 没测通的原因
  const gate = useMemo(
    () => (snap ? evaluateGate(snap) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [snap, probeVersion, language.lang],
  )

  const groupCard = (group: SettingGroup, basic: boolean) => {
    const panelKey = basic ? group.id : `advanced-${group.id}`
    const probe = basic ? PROBE_GROUPS[group.id] : undefined
    return (
      <SettingGroupCard
        key={panelKey}
        group={group}
        panelKey={panelKey}
        open={openGroups?.has(panelKey) ?? false}
        onToggle={() => toggleGroup(panelKey)}
        gated={basic && GATED_GROUPS.has(group.id)}
        issues={basic ? gate.filter((issue) => issue.group === group.id) : []}
        tested={!!(snap && probe && probePassed(snap, probe.kind))}
        probe={probe}
        drafts={drafts}
        errors={errors}
        setDraft={setDraft}
        undoDraft={undoDraft}
        inputRefs={inputRefs}
      />
    )
  }

  return (
    <section className="pane settings-pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}</button>
        <span className="view-title">{tr("配置中心")}</span>
        {!pendingSettings && <span className="st-reload">
          <Hint alignRight text={tr("重新读取后端配置（未保存的改动会保留）")}>
            <button className="btn-soft" onClick={() => void load()} disabled={saving}>
              {tr("刷新")}</button>
          </Hint>
        </span>}
      </div>
      <div className="view-scroll st-scroll">
        {loadErr && <div className="hs-err">{loadErr}</div>}
        {!loadErr && !snap && <div className="ds-empty">{tr("正在加载配置…")}</div>}
        {snap && (
          <div className="st-content">
            <div className="st-intro">
              <h2>{tr('基础配置')}</h2>
              {gate.length === 0 && <span className="st-ready"><CheckIcon />{tr('必填配置已就绪')}</span>}
            </div>
            {gate.length > 0 && <p className="st-note">{tr('填写必填项，并通过推理模型和视觉模型的连接测试后即可发送消息。')}</p>}
            {!snap.env_file_exists && <p className="st-note">{tr('后端目录下还没有 .env 文件，第一次保存时会自动创建。')}</p>}

            <div className="st-basic">
              {languageItem && (
                <div className="st-language">
                  <SettingRow item={{
                    ...languageItem,
                    value: readLanguage(pendingSettings ?? snap),
                    label: tr('语言 / Language'),
                    desc: tr(restartSupported
                      ? '保存后会按后端要求重启服务。等待确认的任务可能需要重新发起。'
                      : '保存后刷新，应用新的界面语言。'),
                  }}
                    draft={drafts.APP_LANG} hasDraft={'APP_LANG' in drafts}
                    error={errors.APP_LANG} setDraft={(v) => setDraft('APP_LANG', v)}
                    undo={() => undoDraft('APP_LANG')} />
                </div>
              )}
              {basicGroups.filter((group) => group.id !== 'services').map((group) => groupCard(group, true))}
              {deliveryItems.length > 0 && (
                <section className="st-delivery" aria-labelledby="st-delivery-heading">
                  <h3 id="st-delivery-heading">{tr('交付评审')}</h3>
                  <div className="st-delivery-fields">
                    {deliveryItems.map((item) => (
                      <SettingRow
                        key={item.key}
                        item={{
                          ...item,
                          label: tr(DELIVERY_LABELS[item.key]),
                          desc: tr(DELIVERY_DESCRIPTIONS[item.key]) + (item.key === 'REVIEW_PASS_SCORE' && item.type === 'int'
                            ? ` ${tr('当前后端仅支持整数分。')}`
                            : ''),
                        }}
                        slider={{ step: item.type === 'int' ? 1 : 0.5, decimalPlaces: item.key === 'MINING_PASS_THRESHOLD' ? 1 : 0 }}
                        draft={drafts[item.key]}
                        hasDraft={item.key in drafts}
                        error={errors[item.key]}
                        setDraft={(value) => setDraft(item.key, value)}
                        undo={() => undoDraft(item.key)}
                      />
                    ))}
                  </div>
                </section>
              )}
              {basicGroups.filter((group) => group.id === 'services').map((group) => groupCard(group, true))}
            </div>

            {advancedGroups.length > 0 && (
              <div className="st-advanced">
                <button type="button" className="st-group-h" aria-expanded={advancedOpen} aria-controls="st-advanced-content" onClick={() => setAdvancedOpen((open) => !open)}>
                  <span className="st-group-title">{tr('高级选项')}</span>
                  <span className={`code-chevron${advancedOpen ? ' open' : ''}`} aria-hidden="true"><ChevronDownIcon /></span>
                </button>
                <div id="st-advanced-content" hidden={!advancedOpen}>
                  {advancedOpen && (
                    <div className="st-advanced-content">
                      {advancedGroups.map((group) => groupCard(group, false))}
                      <div className="st-features" aria-label={tr('功能开关状态')}>
                        {Object.entries(snap.features).map(([key, enabled]) => (
                          <span key={key} className={`st-feat${enabled ? ' on' : ''}`}>
                            <span aria-hidden="true">{enabled ? '●' : '○'}</span> {tr(FEATURE_LABEL[key] ?? key)}
                            <span className="sr-only">{enabled ? tr('已开启') : tr('未开启')}</span>
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </div>
      {snap && (
        <div className="st-foot">
          {notice && <div className={`st-notice${notice.ok ? ' ok' : ' err'}`} role={notice.ok ? 'status' : 'alert'}>{notice.text}</div>}
          <div className="st-foot-row">
            {!showLanguageRefresh && <span className="st-dirty">{dirty ? tr("{0} 项未保存", dirtyKeys.length) : tr("没有未保存的改动")}</span>}
            {showLanguageRefresh ? (
              <button type="button" className="btn-primary st-apply-language" disabled={saving || restarting} onClick={refreshLanguage}>
                {(saving || restarting) && <SpinnerIcon />}
                {tr(needsBackendRestart && restartSupported ? '重启后端并应用语言' : '刷新并返回工作区')}
              </button>
            ) : (
              <>
                <button className="btn-soft" disabled={!dirty || saving} onClick={() => { setDrafts({}); setErrors({}); setNotice(null) }}>
                  {tr("放弃改动")}</button>
                <button className="btn-primary" disabled={!dirty || saving} onClick={save}>
                  {saving && <SpinnerIcon />}
                  {tr("保存")}</button>
              </>
            )}
          </div>
        </div>
      )}
    </section>
  )
}

function SettingGroupCard({
  group,
  panelKey,
  open,
  onToggle,
  gated,
  issues,
  tested,
  probe,
  drafts,
  errors,
  setDraft,
  undoDraft,
  inputRefs,
}: {
  group: SettingGroup
  panelKey: string
  open: boolean
  onToggle: () => void
  /** 发消息前必须配好的组：标题带 * */
  gated: boolean
  issues: GateIssue[]
  /** 已保存的这组配置测试通过过 */
  tested: boolean
  probe?: (typeof PROBE_GROUPS)[string]
  drafts: Draft
  errors: Record<string, string>
  setDraft: (key: string, v: string | number | boolean | null) => void
  undoDraft: (key: string) => void
  inputRefs: React.MutableRefObject<Record<string, HTMLInputElement | null>>
}) {
  const [showAdvanced, setShowAdvanced] = useState(false)
  const basic = group.items.filter((i) => !i.advanced)
  const advanced = group.items.filter((i) => i.advanced)
  const changed = group.items.filter((i) => i.key in drafts).length
  const missing = issues.length > 0 || group.items.some((i) => i.required && !i.is_set)
  // 保存时的字段错误需要直接显示在对应的高级项下。
  const advOpen = showAdvanced || advanced.some((i) => i.key in errors)
  const panelId = `st-panel-${panelKey}`

  const row = (it: SettingItem) => (
    <SettingRow
      key={it.key}
      item={it}
      draft={drafts[it.key]}
      hasDraft={it.key in drafts}
      error={errors[it.key]}
      setDraft={(v) => setDraft(it.key, v)}
      undo={() => undoDraft(it.key)}
      inputRef={(el) => (inputRefs.current[it.key] = el)}
    />
  )

  return (
    <div className="st-group">
      <button type="button" className="st-group-h" aria-expanded={open} aria-controls={panelId} onClick={onToggle}>
        <span className="st-group-title">
          {gated && (
            <span className="st-req" aria-label={tr("必填")}>
              *
            </span>
          )}
          {group.label}
        </span>
        {missing && <span className="st-tag req">{issues.some((i) => i.reason === 'test') ? tr("待测试") : tr("待填")}</span>}
        {!missing && tested && <span className="st-tag">{tr("已测通")}</span>}
        {!missing && gated && !probe && <span className="st-tag">{tr('已配置')}</span>}
        {changed > 0 && <span className="st-tag chg">{tr('{0} 项未保存', changed)}</span>}
        <span className={`code-chevron${open ? ' open' : ''}`} aria-hidden="true"><ChevronDownIcon /></span>
      </button>
      <div id={panelId} hidden={!open}>
        {open && <div className="st-group-b">
          {group.desc && <div className="st-group-desc">{group.desc}</div>}
          {basic.map(row)}
          {advanced.length > 0 && (
            <>
              <button type="button" className="st-adv-toggle" aria-expanded={advOpen} onClick={() => setShowAdvanced((v) => !v)}>
                {advOpen ? tr("收起高级设置") : tr("高级设置（{0}）", advanced.length)}
              </button>
              {advOpen && advanced.map(row)}
            </>
          )}
          {group.id === 'lesson' && <LessonRebuildRow />}
          {probe && (
            <ProbePanel
              savedItems={group.items}
              kind={probe.kind}
              prefix={probe.prefix}
              group={group}
              drafts={drafts}
              clearKey={() => {
                const k = `${probe.prefix}API_KEY`
                undoDraft(k)
                inputRefs.current[k]?.focus()
              }}
              focus={(k) => inputRefs.current[`${probe.prefix}${k}`]?.focus()}
            />
          )}
        </div>}
      </div>
    </div>
  )
}

function fmtDefault(it: SettingItem) {
  if (it.default === undefined || it.default === '') return ''
  if (typeof it.default === 'boolean') return it.default ? tr("开") : tr("关")
  return `${it.default}${it.unit ? ` ${it.unit}` : ''}`
}

// 十进制移位，避免旧配置的精确阈值在 0–1 和 0–10 之间转换时出现浮点尾差。
function shiftDecimal(value: string | number, places: number) {
  const [digits, exponent = '0'] = String(value).split(/e/i)
  return Number(`${digits}e${Number(exponent) + places}`)
}

function SettingRow({
  item: it,
  slider,
  draft,
  hasDraft,
  error,
  setDraft,
  undo,
  inputRef,
}: {
  item: SettingItem
  slider?: { step: number; decimalPlaces: number }
  draft: string | number | boolean | null | undefined
  hasDraft: boolean
  error?: string
  setDraft: (v: string | number | boolean | null) => void
  undo: () => void
  inputRef?: (el: HTMLInputElement | null) => void
}) {
  const id = `st-${it.key}`
  // 显示值：动过用草稿；草稿是 null（恢复默认）就显示默认值
  const shown = hasDraft ? (draft === null ? it.default ?? '' : draft) : it.value
  const canReset = it.type !== 'secret' && it.default !== undefined && it.default !== '' && !it.required
  const modified = hasDraft ? draft !== null : it.is_default === false

  let control: React.ReactNode
  switch (it.type) {
    case 'bool':
      control = (
        <label className="st-switch">
          <input id={id} type="checkbox" checked={!!shown} onChange={(e) => setDraft(e.target.checked)} />
          <span className="st-switch-ui" aria-hidden="true" />
          <span>{shown ? tr("开") : tr("关")}</span>
        </label>
      )
      break
    case 'enum':
      control = it.key === 'APP_LANG' ? (
        <div className="st-language-options" role="group" aria-label={it.label}>
          {(it.options ?? ['zh', 'en']).map((o) => (
            <button key={o} type="button" className="btn-outline" aria-pressed={shown === o} onClick={() => setDraft(o)}>
              {it.option_labels?.[o] ?? (o === 'zh' ? '中文' : o === 'en' ? 'English' : o)}
            </button>
          ))}
        </div>
      ) : (
        <select id={id} className="st-input" value={String(shown)} onChange={(e) => setDraft(e.target.value)}>
          {(it.options ?? []).map((o) => (
            <option key={o} value={o}>
              {it.option_labels?.[o] ?? o}
            </option>
          ))}
        </select>
      )
      break
    case 'int':
    case 'float':
      if (slider && it.min !== null && it.max !== null) {
        const { step, decimalPlaces } = slider
        const min = shiftDecimal(it.min, decimalPlaces)
        const max = shiftDecimal(it.max, decimalPlaces)
        const value = shown === '' || shown === undefined ? '' : shiftDecimal(String(shown), decimalPlaces)
        const descId = `${id}-desc${error ? ` ${id}-error` : ''}`
        const updateValue = (value: string) => setDraft(value === '' ? '' : shiftDecimal(value, -decimalPlaces))
        control = (
          <div className="st-slider">
            <div className="st-slider-track">
              <input
                id={id}
                type="range"
                min={min}
                max={max}
                step={step}
                value={value}
                aria-describedby={descId}
                aria-invalid={!!error}
                onChange={(e) => updateValue(e.target.value)}
              />
              <div className="st-slider-bounds" aria-hidden="true">
                <span>{min} · {tr('宽松')}</span><span>{max} · {tr('严格')}</span>
              </div>
            </div>
            {it.type === 'float' ? (
              <input
                className="st-input st-slider-value"
                type="number"
                inputMode="decimal"
                aria-label={tr('{0}精确值', it.label)}
                aria-describedby={descId}
                aria-invalid={!!error}
                min={min}
                max={max}
                step={step}
                value={value}
                onChange={(e) => updateValue(e.target.value)}
              />
            ) : <span className="st-slider-value" aria-hidden="true">{value}</span>}
          </div>
        )
        break
      }
      control = (
        <span className="st-num">
          <input
            id={id}
            ref={inputRef}
            className="st-input"
            type="number"
            inputMode={it.type === 'int' ? 'numeric' : 'decimal'}
            step={it.type === 'int' ? 1 : 'any'}
            min={it.min ?? undefined}
            max={it.max ?? undefined}
            value={String(shown ?? '')}
            onChange={(e) => setDraft(e.target.value)}
          />
          {it.unit && <span className="st-unit">{it.unit}</span>}
        </span>
      )
      break
    case 'secret':
      control = (
        <input
          id={id}
          ref={inputRef}
          className="st-input"
          type="password"
          autoComplete="off"
          spellCheck={false}
          // 打码值只放 placeholder：没动就不提交
          placeholder={hasDraft && draft === '' ? tr("保存后清除") : it.is_set ? tr("已设置（{0}），不改就留空", it.value) : tr("未设置")}
          value={typeof draft === 'string' ? draft : ''}
          onChange={(e) => (e.target.value === '' ? undo() : setDraft(e.target.value))}
        />
      )
      break
    default:
      control = (
        <input
          id={id}
          ref={inputRef}
          className="st-input"
          type="text"
          spellCheck={false}
          value={String(shown ?? '')}
          onChange={(e) => setDraft(e.target.value)}
        />
      )
  }

  return (
    <div className={`st-row${error ? ' has-err' : ''}${it.invalid && !hasDraft ? ' is-invalid' : ''}`}>
      <div className="st-row-h">
        <label htmlFor={it.key === 'APP_LANG' ? undefined : id} className="st-label">
          {it.required && (
            <span className="st-req" aria-label={tr("必填")}>
              *
            </span>
          )}
          {it.label}
          {modified && <span className="st-mod-dot" aria-label={tr("已修改")} />}
        </label>
        {APPLY_URL[it.key] && (
          <Hint text={tr("在浏览器打开 {0} 注册并获取 Key", APPLY_URL[it.key])}>
            <button className="st-apply" onClick={() => openExternal(APPLY_URL[it.key])}>
              {tr("申请Key")}</button>
          </Hint>
        )}
        <span className="st-row-acts">
          {hasDraft && (
            <button className="st-link" onClick={undo}>
              {tr("撤回")}</button>
          )}
          {canReset && !(hasDraft && draft === null) && it.is_default === false && (
            <button className="st-link" onClick={() => setDraft(null)}>
              {tr("恢复默认")}</button>
          )}
          {it.type === 'secret' && !it.required && it.is_set && !hasDraft && (
            <button className="st-link" onClick={() => setDraft('')}>
              {tr("清除")}</button>
          )}
        </span>
      </div>
      {control}
      {error && <div id={`${id}-error`} className="st-err">{error}</div>}
      {it.invalid && !hasDraft && (
        <div className="st-warn">{tr("配置文件里写的「")}{it.raw}{tr("」不合法，当前实际用的是默认值。")}</div>
      )}
      <div id={`${id}-desc`} className="st-desc">
        {it.desc}
        {fmtDefault(it) && <span className="st-def">{tr("默认")}{fmtDefault(it)}</span>}
      </div>
    </div>
  )
}

/** 「经验知识库」组下的重建按钮（对接文档第七节，复用第四节接口；状态与图谱页共享） */
function LessonRebuildRow() {
  const { state, err, running, start } = useLessonRebuild()
  let msg = ''
  if (err) msg = err === BACKEND_DOWN ? tr("连不上分析后端，没能启动重建") : tr("没能启动重建：{0}", err)
  else if (state?.state === 'done' && state.result)
    msg = tr("上次重建完成（{0}）：{1} 条经验，来自 {2} 条记录", state.finished_at ?? '', state.result.patterns ?? '?', state.result.compiled ?? '?')
  else if (state?.state === 'failed') msg = tr("上次重建失败：{0}，可以再试一次", state.error || '未知原因')
  return (
    <div className="st-probe">
      <div className="st-probe-h">
        <button className="btn-outline" onClick={start} disabled={running}>
          {running && <SpinnerIcon />}
          {running ? tr("重建中…") : tr("重建知识库")}
        </button>
        <span className="st-probe-tip">{tr("按原始记录全量重算，不会删除任何记录，手工标的状态也会保留")}</span>
      </div>
      {msg && <div className={err || state?.state === 'failed' ? 'st-err' : 'st-desc'}>{msg}</div>}
    </div>
  )
}

/** 测试连接：测输入框里当前的值（没动的字段传空串 = 用已保存的），不保存 */
function ProbePanel({
  kind,
  prefix,
  group,
  savedItems,
  drafts,
  clearKey,
  focus,
}: {
  savedItems: SettingItem[]
  kind: 'llm' | 'vision'
  prefix: string
  group: SettingGroup
  drafts: Draft
  clearKey: () => void
  focus: (suffix: 'BASE_URL' | 'API_KEY' | 'MODEL_NAME') => void
}) {
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<ProbeResult | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const cur = useMemo(() => {
    const v = (suffix: string) => {
      const k = `${prefix}${suffix}`
      if (k in drafts) return drafts[k] === null ? '' : String(drafts[k] ?? '')
      const it = group.items.find((i) => i.key === k)
      // 密钥没动：传空串让后端用已保存的（打码值原样传也行，空串更干净）
      return it && it.type !== 'secret' ? String(it.value ?? '') : ''
    }
    return { base_url: v('BASE_URL'), api_key: v('API_KEY'), model: v('MODEL_NAME') }
  }, [drafts, group, prefix])

  const run = async () => {
    setTesting(true)
    setErr(null)
    setResult(null)
    try {
      const r = await testModel(kind, cur)
      setResult(r)
      // 记下这次测的是哪套配置（地址+模型+Key 打码值），发送门槛据此判断「测过没有」
      const k = `${prefix}API_KEY`
      const savedKey = String(savedItems.find((i) => i.key === k)?.value ?? '')
      const draftKey = k in drafts ? String(drafts[k] ?? '') : ''
      const fp = { base_url: cur.base_url, model: cur.model, key: draftKey ? maskSecret(draftKey) : savedKey }
      if (r.ok) recordProbePass(kind, fp)
      else if (!r.code) recordProbeFail(kind, fp)
      if (r.code === 'key_required') clearKey()
      else {
        const bad = r.steps.find((s) => s.ok === false)?.code
        if (bad === 'auth') focus('API_KEY')
        else if (bad === 'model_not_found') focus('MODEL_NAME')
        else if (bad === 'bad_url') focus('BASE_URL')
      }
    } catch (e) {
      const m = (e as Error).message
      setErr(m === BACKEND_DOWN ? tr("连不上分析后端，没法测试") : tr("测试失败：{0}", m))
    } finally {
      setTesting(false)
    }
  }

  return (
    <div className="st-probe">
      <div className="st-probe-h">
        <button className="btn-outline" onClick={run} disabled={testing}>
          {testing && <SpinnerIcon />}
          {testing ? tr("测试中…") : tr("测试连接")}
        </button>
        <span className="st-probe-tip">{tr("测的是上面填的值，不会保存")}</span>
      </div>
      {err && <div className="st-err">{err}</div>}
      {result && (
        <div className={`st-probe-r${result.ok ? ' ok' : ' bad'}`} role="status">
          <div className="st-probe-sum">{result.message}</div>
          {result.steps.length > 0 && (
            <ul className="st-steps">
              {result.steps.map((s) => (
                <li key={s.name} className={`st-step ${s.ok === true ? 'ok' : s.ok === false ? 'bad' : 'skip'}`}>
                  <span className="st-step-ico" aria-hidden="true">
                    {s.ok === true ? <CheckIcon /> : s.ok === false ? '✗' : '–'}
                  </span>
                  <span className="st-step-b">
                    <span className="st-step-l">
                      {s.label}
                      <span className="sr-only">{s.ok === true ? tr("通过") : s.ok === false ? tr("未通过") : tr("未测")}</span>
                      {s.ok === null && <span className="st-step-skip">{tr("未测")}</span>}
                      {typeof s.elapsed_ms === 'number' && s.ok !== null && (
                        <span className="st-step-ms">{(s.elapsed_ms / 1000).toFixed(1)}s</span>
                      )}
                    </span>
                    {s.ok === false && s.message && <span className="st-step-m">{s.message}</span>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
