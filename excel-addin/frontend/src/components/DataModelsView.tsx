import { tr, trCode } from '../services/i18n'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useSingleSheetSource, type SingleSheetSelection } from '../hooks/useSingleSheetSource'
import type { OrphanEntry, PredictFailed, PredictNeedPick, PredictOk, TrainedModel } from '../services/analysisApi'
import {
  deleteModel,
  deleteOrphans,
  fetchModels,
  fetchOrphans,
  runPredict,
} from '../services/analysisApi'
import { canInsertPredictionSheets, canInsertSheets, canPickPredictionWorkbook, insertResultSheets, pickPredictionWorkbook } from '../services/hostBridge'
import {
  AttachIcon,
  BackIcon,
  CheckIcon,
  CloseIcon,
  ModelIcon,
  SpinnerIcon,
  TrashIcon,
} from './icons'

interface DataModelsViewProps {
  onBack: () => void
}

/** GET /models 的 model_kind（10-22）；缺省按 ann（老模型、老后端都是神经网络） */
const MODEL_KIND_LABEL: Record<string, string> = {
  ann: '神经网络',
  linear: '线性模型',
  random_forest: '随机森林',
  catboost: 'CatBoost',
}

const TASK_LABEL: Record<string, string> = {
  regression: '回归',
  binary_cls: '二分类',
  multi_cls: '多分类',
}

/**
 * 挑一个能代表模型好坏的主指标。
 * 优先用测试集（test_*）而不是验证集——验证集参与了选轮次，偏乐观。
 *
 * ★ metrics 里混着 task_type 这种字符串字段（后端把它一起塞进来了），
 *   所以取值后必须判 typeof === 'number'，否则 toFixed 会炸。
 */
function primaryMetric(m: TrainedModel): { label: string; value: string } | null {
  const order =
    m.task_type === 'regression'
      ? [
          ['test_r2', tr("R²（测试）")],
          ['r2', 'R²'],
        ]
      : [
          ['test_f1_macro', tr("F1（测试）")],
          ['f1_macro', 'F1'],
          ['test_accuracy', tr("准确率（测试）")],
          ['accuracy', tr("准确率")],
        ]
  for (const [key, label] of order) {
    const v = m.metrics?.[key]
    if (typeof v === 'number' && Number.isFinite(v)) {
      return { label, value: v.toFixed(4) }
    }
  }
  return null
}

/** 列名像日期/时间就按日期渲染（实测后端把日期列当 epoch 毫秒数发过来） */
const DATE_COL_RE = /日期|时间|date|time/i
/** 合理的 epoch 毫秒范围：2001-09 ~ 2100（避开把金额之类的大数字误判成日期） */
const EPOCH_MIN = 1e12
const EPOCH_MAX = 4.1e12

/**
 * 预览表格单元格。
 *
 * ★ 日期列踩过的坑：pandas 的 datetime 列 to_dict 后是 epoch 毫秒整数，
 *   直接渲染会显示「1737072000000」这种天书。这里按「列名像日期 + 数值在
 *   合理 epoch 区间 + 是整数」三重判断转成 YYYY-MM-DD，三个条件都满足才转，
 *   避免把「年消费金额」这类普通数值误判掉。
 */
function cellText(v: unknown, col?: string): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) return ''
    if (
      col &&
      DATE_COL_RE.test(col) &&
      Number.isInteger(v) &&
      v >= EPOCH_MIN &&
      v <= EPOCH_MAX
    ) {
      const d = new Date(v)
      if (!Number.isNaN(d.getTime())) {
        // 用 UTC 取值：后端给的是 UTC 午夜，按本地时区会整体差一天
        const y = d.getUTCFullYear()
        const m = String(d.getUTCMonth() + 1).padStart(2, '0')
        const day = String(d.getUTCDate()).padStart(2, '0')
        return `${y}-${m}-${day}`
      }
    }
    return Number.isInteger(v) ? String(v) : v.toFixed(4)
  }
  return String(v)
}

/** 预测结果预览表。列顺序取自第一行的 key（后端已把预测列追加在末尾）。 */
function PreviewTable({ rows }: { rows: Record<string, unknown>[] }) {
  if (rows.length === 0) return null
  const cols = Object.keys(rows[0]).map((name) => ({
    name,
    className: /^(预测|Prediction_)|^(数据校验备注|Prediction confidence|Data validation notes)$/.test(name)
      ? 'is-pred'
      : undefined,
  }))
  return (
    <div className="pv-wrap">
      <table className="pv-table">
        <thead>
          <tr>
            {cols.map(({ name, className }) => (
              <th key={name} className={className}>{name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {cols.map(({ name, className }) => (
                <td key={name} className={className}>{cellText(r[name], name)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/**
 * 残留清理区（对接文档 7.5）。默认折叠——文档明确说「这个入口不必显眼」。
 * 流程：展开时 GET /models/orphans 看能释放多少 → 用户确认 → DELETE 带 confirm=true。
 */
function OrphanCleanup() {
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<{ orphans: OrphanEntry[]; count: number; total_mb: number } | null>(
    null,
  )
  const [err, setErr] = useState<string | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [cleaning, setCleaning] = useState(false)
  const [done, setDone] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    setDone(null)
    setConfirming(false)
    try {
      setData(await fetchOrphans())
    } catch (e) {
      setErr((e as Error).message || tr("查询失败"))
      setData(null)
    } finally {
      setLoading(false)
    }
  }, [])

  const toggle = () => {
    const next = !open
    setOpen(next)
    if (next && !data) void load()
  }

  const doClean = async () => {
    setCleaning(true)
    setErr(null)
    try {
      // 不传 thread_ids = 清全部残留。deleteOrphans 内部固定带 confirm=true
      const r = await deleteOrphans()
      if (r.error) {
        setErr(r.hint ? `${r.error}（${r.hint}）` : r.error)
      } else {
        setDone(r.count === 1
          ? tr("已清理 1 项，释放 {0} MB", r.freed_mb.toFixed(1))
          : tr("已清理 {0} 项，释放 {1} MB", r.count, r.freed_mb.toFixed(1)))
        if (r.failed.length > 0) {
          setErr(tr("删除失败（{0}）：{1}", r.failed.length, r.failed.join(', ')))
        }
      }
      setConfirming(false)
      await load()
    } catch (e) {
      setErr((e as Error).message || tr("清理失败"))
    } finally {
      setCleaning(false)
    }
  }

  return (
    <div className="dm-orphans">
      <button className="dm-orph-head" onClick={toggle}>
        <span className={`code-chevron${open ? ' open' : ''}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
        {tr("清理残留文件")}
        {data && data.count > 0 && <span className="dm-orph-badge">{tr("可释放 {0} MB", data.total_mb.toFixed(1))}</span>}
      </button>

      {open && (
        <div className="dm-orph-body">
          <p className="dm-hint">
            {tr("这些目录包含尚未登记到预测清单的模型文件。")}
          </p>

          {loading && <div className="empty-hint">{tr("正在扫描…")}</div>}
          {err && <div className="dm-alert err">{err}</div>}
          {done && <div className="dm-alert dm-orph-done">{done}</div>}

          {!loading && data && data.count === 0 && (
            <div className="empty-hint">{tr("没有残留文件，磁盘是干净的。")}</div>
          )}

          {!loading && data && data.count > 0 && (
            <>
              <div className="dm-orph-list">
                {data.orphans.map((o) => (
                  <div className="dm-orph-item" key={o.thread_id}>
                    <div className="doi-top">
                      <span className="doi-size">{o.size_mb.toFixed(1)} MB</span>
                      <span className="doi-time">{o.created_at}</span>
                    </div>
                    <div className="doi-reason">{o.reason}</div>
                    <div className="doi-dir">{o.artifacts_dir}</div>
                  </div>
                ))}
              </div>

              {confirming ? (
                <div className="dm-confirm">
                  <div className="dm-confirm-q">
                    {tr("确认清理全部 {0} 项、释放 {1} MB？", data.count, data.total_mb.toFixed(1))}
                    <b>{tr("文件会被永久删除，无法恢复。")}</b>
                    <br />
                    <span className="dm-alert-sub">{tr("正在用的模型不会被碰。")}</span>
                  </div>
                  <div className="dm-actions">
                    <button className="btn-outline" disabled={cleaning} onClick={() => setConfirming(false)}>
                      {tr("取消")}
                    </button>
                    <button className="btn-danger-solid" disabled={cleaning} onClick={() => void doClean()}>
                      {cleaning ? (
                        <>
                          <SpinnerIcon />
                          {tr("清理中…")}
                        </>
                      ) : (
                        tr("确认清理")
                      )}
                    </button>
                  </div>
                </div>
              ) : (
                <div className="dm-actions">
                  <button className="btn-outline" disabled={loading} onClick={() => void load()}>
                    {tr("重新扫描")}
                  </button>
                  <button className="btn-danger-outline" onClick={() => setConfirming(true)}>
                    <TrashIcon />
                    {tr("清理全部（{0} MB）", data.total_mb.toFixed(1))}
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * 「数据模型」页：选模型 → 传表 → 预测，以及模型管理（删除/清理残留）。
 *
 * 接口（对接文档第七节）：
 *   GET    /models          列出可预测模型（7.1）
 *   POST   /predict         同步预测，秒级返回（7.2/7.4）
 *   DELETE /models/{id}     删一个模型，不可逆（7.5）
 *   GET    /models/orphans  列残留（7.5）
 *   DELETE /models/orphans  清残留，不可逆（7.5）
 *
 * ★ /predict 的三种"没成功"都是 HTTP 200，靠返回体字段区分，已在 analysisApi.runPredict
 *   里归一成 need_pick / failed(validation|error)。这里只管把它们各自呈现出来。
 * ★ 仅后端允许跳过校验时，用户可用原表和模型重试，并在结果中保留警告。
 * ★ 两个 DELETE 都不可逆，都做了二次确认。
 */
export function DataModelsView({ onBack }: DataModelsViewProps) {
  const [models, setModels] = useState<TrainedModel[]>([])
  const [loading, setLoading] = useState(true)
  // 分两种失败：err = 请求本身挂了；notice = HTTP 200 但后端在返回体里报了 error（7.1）
  const [err, setErr] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)

  // ===== 预测态 =====
  const [source, setSource] = useState<SingleSheetSelection | null>(null)
  const { pickFile, pickWorkbookSelection, canPickWorkbook, busy: pickingSheet, picker } = useSingleSheetSource()
  const [fileError, setFileError] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<PredictOk | null>(null)
  const [insertStatus, setInsertStatus] = useState<ReturnType<typeof insertResultSheets> | 'pending' | null>(null)
  const [failed, setFailed] = useState<PredictFailed | null>(null)
  // 后端要求选模型时的候选列表（need_pick）
  const [candidates, setCandidates] = useState<PredictNeedPick | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const workbenchRef = useRef<HTMLElement>(null)

  // ===== 删除态 =====
  // 等待二次确认的 model_id（点了删除按钮但还没确认）
  const [pendingDelete, setPendingDelete] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [deleteMsg, setDeleteMsg] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    setNotice(null)
    try {
      const { models: list, error } = await fetchModels()
      setModels(list)
      if (error) setNotice(error)
      // 选中的模型如果已经不在新清单里（被重训覆盖等），清掉选中态
      setPicked((p) => (p && list.some((m) => m.model_id === p) ? p : null))
    } catch (e) {
      setErr((e as Error).message || tr("拉取失败"))
      setModels([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const selected = models.find((m) => m.model_id === picked) ?? null
  const busy = running || pickingSheet
  const file = source?.file
  const target = source?.workbook
  const nativeFilePicker = canPickPredictionWorkbook()
  const defaultDestination = canInsertSheets()
    ? tr("预测结果会插入预测完成时 Excel 中当前打开的工作簿。")
    : tr("预测完成后可下载结果表。")

  const clearPrediction = useCallback(() => {
    setResult(null)
    setInsertStatus(null)
    setFailed(null)
    setCandidates(null)
  }, [])

  /**
   * 删一个模型（已经过二次确认）。
   * ok=false 不是异常——重复删已删过的就是这个结果（幂等），照样把 reason 显示出来。
   */
  const removeModel = useCallback(
    async (modelId: string) => {
      setDeleting(modelId)
      setDeleteMsg(null)
      try {
        const r = await deleteModel(modelId)
        const success = typeof r.freed_mb === 'number'
          ? tr("已删除 {0}，释放 {1} MB", r.model_id, r.freed_mb.toFixed(1))
          : tr("已删除 {0}", r.model_id)
        setDeleteMsg(r.ok ? success : tr("{0}：{1}", r.model_id, r.reason))
        // 删掉的可能正是选中的那个：清掉选中态和它的预测结果，别留下悬空引用
        setPicked((p) => (p === modelId ? null : p))
        if (picked === modelId) clearPrediction()
        await load()
      } catch (e) {
        setDeleteMsg(tr("删除失败：{0}", (e as Error).message))
      } finally {
        setDeleting(null)
        setPendingDelete(null)
      }
    },
    [clearPrediction, load, picked],
  )

  const chooseSource = async (pick: () => Promise<SingleSheetSelection | null>) => {
    setFileError(null)
    try {
      const next = await pick()
      if (!next) return
      setSource(next)
      clearPrediction()
    } catch (e) {
      setFileError((e as Error).message || tr("读取当前表格失败"))
    }
  }

  const chooseCurrentWorkbook = () => chooseSource(async () => {
    const next = await pickWorkbookSelection()
    return next && { file: next.file, workbook: canInsertPredictionSheets() ? next.workbook : undefined }
  })

  const chooseLocalWorkbook = () => {
    if (!nativeFilePicker) {
      fileInputRef.current?.click()
      return
    }
    void chooseSource(async () => {
      const picked = pickPredictionWorkbook()
      if (!picked) return null
      const sheetFile = await pickFile(picked.file)
      return sheetFile && { file: sheetFile, workbook: picked.workbook }
    })
  }

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const input = e.currentTarget
    const rawFile = input.files?.[0]
    input.value = ''
    if (rawFile) void chooseSource(async () => {
      const sheetFile = await pickFile(rawFile)
      return sheetFile && { file: sheetFile }
    })
  }

  const clearFile = () => {
    setSource(null)
    setFileError(null)
    clearPrediction()
  }

  /** 跑一次预测。modelId 显式传入（need_pick 重试时用用户选的那个）。 */
  const predict = useCallback(
    async ({ file, workbook }: SingleSheetSelection, modelId?: string, force?: boolean) => {
      setRunning(true)
      clearPrediction()
      try {
        const r = await runPredict(file, modelId, undefined, force)
        if (r.status === 'need_pick') {
          setCandidates(r)
        } else if (r.status === 'failed') {
          setFailed({ ...r, model_id: r.model_id || modelId })
        } else {
          setResult(r)
          if (r.result_url && (workbook || canInsertSheets())) {
            setInsertStatus('pending')
            // 同步宿主调用之前让状态先绘制，Excel 下载和复制期间会占住页面线程。
            await new Promise<void>((resolve) => { window.setTimeout(resolve, 30) })
            setInsertStatus(insertResultSheets(r.result_url, workbook?.workbookId))
          }
        }
      } catch (e) {
        setFailed({ status: 'failed', kind: 'error', message: (e as Error).message || tr("预测请求失败") })
      } finally {
        setRunning(false)
      }
    },
    [clearPrediction],
  )

  return (
    <section className="pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}
        </button>
        <span className="view-title">{tr("数据模型")}</span>
        <button className="btn-ghost dm-refresh" disabled={loading} onClick={() => void load()}>
          {loading ? <SpinnerIcon /> : tr("刷新")}
        </button>
      </div>

      <div className="view-scroll dm-scroll">
        {loading && <div className="empty-hint">{tr("正在拉取模型清单…")}</div>}

        {!loading && err && (
          <div className="dm-alert err">
            {tr("拉取模型清单失败：{0}", err)}
            <br />
            <span className="dm-alert-sub">{tr("确认后端已启动后点右上角刷新。")}</span>
          </div>
        )}

        {!loading && notice && <div className="dm-alert">{notice}</div>}

        {!loading && !err && models.length === 0 && (
          <div className="placeholder-card">
            <span className="badge">{tr("暂无模型")}</span>
            <h2>{tr("还没有可用于预测的模型")}</h2>
            <p>
              {tr("先在对话里上传一份带标签的表训练模型。训练完成且通过交付前推理复核的模型会自动登记到这里，之后就能直接拿来预测新数据，不必重新训练。")}
            </p>
          </div>
        )}

        {!loading && models.length > 0 && (
          <div className="dm-workspace">
            <section className="dm-models" aria-label={tr("可用模型（{0}）", models.length)}>
              <p className="view-lede">
                {tr("可用模型（{0}）。选择一个模型来预测新数据，确保新表包含该模型的必需列。", models.length)}
              </p>
              <div className="dm-list">
                {models.map((m) => {
                  const metric = primaryMetric(m)
                  const isPicked = m.model_id === picked
                  const weak = m.usability === 'unusable'
                  const marginal = m.usability === 'marginal'
                  const isDeleting = deleting === m.model_id
                  const isPendingDelete = pendingDelete === m.model_id
                  return (
                    // 外层是 div：删除按钮不能嵌在可点选的 button 里（HTML 不允许按钮套按钮）。
                    // 选中改由内部的 dm-card-main 按钮承担。
                    <div
                      key={m.model_id}
                      className={`dm-card${isPicked ? ' is-picked' : ''}${isDeleting ? ' is-deleting' : ''}`}
                    >
                      <button
                        className="dm-card-main"
                        aria-pressed={isPicked}
                        aria-controls="dm-workbench"
                        disabled={busy || isDeleting}
                        onClick={() => {
                          setPicked(isPicked ? null : m.model_id)
                          clearPrediction()
                          if (!isPicked) workbenchRef.current?.scrollIntoView({ block: 'nearest' })
                        }}
                      >
                        <div className="dm-card-head">
                          <span className="dm-ico">
                            <ModelIcon />
                          </span>
                          <span className="dm-target" title={m.target_column}>{tr("预测「{0}」", m.target_column)}</span>
                          {isPicked && (
                            <span className="dm-check">
                              <CheckIcon />
                            </span>
                          )}
                        </div>

                        <div className="dm-tags">
                          <span className="dm-tag">{trCode(MODEL_KIND_LABEL, m.model_kind ?? 'ann')}</span>
                          <span className="dm-tag">{trCode(TASK_LABEL, m.task_type)}</span>
                          <span className={`dm-tag${weak || marginal ? ' warn' : ' ok'}`}>
                            {weak ? tr("验证表现较弱") : marginal ? tr("未达标") : tr("可用")}
                          </span>
                          {metric && (
                            <span className="dm-tag metric">
                              {metric.label} {metric.value}
                            </span>
                          )}
                        </div>

                        <div className="dm-meta">
                          <span className="dm-id" title={m.model_id}>{m.model_id}</span>
                          <span className="dm-time" title={m.created_at}>{m.created_at}</span>
                        </div>

                        <div className="dm-cols">
                          <span className="dm-cols-label">{tr("必需列（{0}）", m.required_columns.length)}</span>
                          <span className="dm-cols-list" title={m.required_columns.join(tr("、"))}>{m.required_columns.join(tr("、"))}</span>
                        </div>
                      </button>

                      {/* 删除：不可逆，必须二次确认（文档 7.5 明确要求） */}
                      {isPendingDelete ? (
                        <div className="dm-del-confirm">
                          <div className="dm-del-q">
                            {tr("确认删除？")}<b>{tr("会同时删掉磁盘上的模型文件，不可恢复。")}</b>
                            <br />
                            <span className="dm-alert-sub">{tr("历史预测结果不受影响。")}</span>
                          </div>
                          <div className="dm-actions">
                            <button
                              className="btn-outline"
                              disabled={isDeleting}
                              onClick={() => setPendingDelete(null)}
                            >
                              {tr("取消")}
                            </button>
                            <button
                              className="btn-danger-solid"
                              disabled={busy || isDeleting}
                              onClick={() => void removeModel(m.model_id)}
                            >
                              {isDeleting ? (
                                <>
                                  <SpinnerIcon />
                                  {tr("删除中…")}
                                </>
                              ) : (
                                tr("确认删除")
                              )}
                            </button>
                          </div>
                        </div>
                      ) : (
                        <button
                          className="dm-del-btn"
                          title={tr("删除这个模型")}
                          disabled={busy || isDeleting || deleting !== null}
                          onClick={() => setPendingDelete(m.model_id)}
                        >
                          <TrashIcon />
                          {tr("删除")}
                        </button>
                      )}
                    </div>
                  )
                })}
              </div>

              {deleteMsg && <div className="dm-alert dm-del-msg">{deleteMsg}</div>}
            </section>

            <aside id="dm-workbench" className="dm-workbench" ref={workbenchRef} aria-labelledby="dm-workbench-title">
              <h2 id="dm-workbench-title">{tr("预测")}</h2>
              {!selected && <p className="dm-hint">{tr("选择一个模型后开始预测。")}</p>}

              {/* ===== 选中后：上传待预测表并跑预测 ===== */}
              {selected && (
                <div className="dm-predict">
                  <div className="dm-picked-info">
                    {tr("已选：{0} · 预测「{1}」", selected.model_id, selected.target_column)}
                    {(selected.usability === 'marginal' || selected.usability === 'unusable') && (
                      <div className="dm-picked-warn">{tr("该模型指标未达标，预测结果仅供参考。")}</div>
                    )}
                  </div>

                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".xlsx,.xls"
                    disabled={busy}
                    style={{ display: 'none' }}
                    onChange={handleFileChange}
                  />

                  {file ? (
                    <div className="file-chip">
                      <span className="chip-ico">
                        <AttachIcon />
                      </span>
                      <span className="name">{file.name}</span>
                      <button className="rm" title={tr("移除文件")} disabled={busy} onClick={clearFile}>
                        <CloseIcon />
                      </button>
                    </div>
                  ) : (
                    <p className="dm-hint">
                      {tr("上传待预测的表（不需要含「{0}」列，但必需列要齐）。", selected.target_column)}
                    </p>
                  )}

                  <p className="dm-hint dm-destination">
                    {target
                      ? tr("结果将作为新工作表追加到「{0}」。请在 Excel 中保存工作簿。", target.name)
                      : !file && nativeFilePicker
                        ? tr("预测结果将作为新工作表追加到所选工作簿。")
                        : defaultDestination}
                  </p>
                  {fileError && <div className="dm-alert err" role="alert">{fileError}</div>}
                  <div className="dm-actions">
                    {canPickWorkbook && (
                      <button
                        className="btn-outline"
                        disabled={busy}
                        onClick={() => void chooseCurrentWorkbook()}
                      >
                        {tr("用当前打开的表格")}
                      </button>
                    )}
                    <button
                      className="btn-outline"
                      disabled={busy}
                      onClick={chooseLocalWorkbook}
                    >
                      {file ? tr("换一份表") : tr("选择表格")}
                    </button>
                    <button
                      className="btn-primary"
                      disabled={!file || busy}
                      onClick={() => source && void predict(source, selected.model_id)}
                    >
                      {running ? (
                        <>
                          <SpinnerIcon />
                          {tr("预测中…")}
                        </>
                      ) : (
                        tr("开始预测")
                      )}
                    </button>
                  </div>
                </div>
              )}

              {/* need_pick：后端分不清用哪个模型，列候选让用户选（选了带 model_id 重来） */}
              {candidates && (
                <div className="dm-pick-panel">
                  <div className="dm-pick-q">{candidates.message}</div>
                  {candidates.candidates.map((c) => (
                    <button
                      key={c.model_id}
                      className="dm-pick-item"
                      disabled={busy}
                      onClick={() => source && void predict(source, c.model_id)}
                    >
                      <span className="dpi-head">
                        <b>{c.model_id}</b>
                        <span className="dpi-target">{tr("预测「{0}」", c.target_column)}</span>
                      </span>
                      {c.reason && <span className="dpi-reason">{c.reason}</span>}
                      {c.missing_columns && c.missing_columns.length > 0 && (
                        <span className="dpi-missing">{tr("缺列：{0}", c.missing_columns.join(tr("、")))}</span>
                      )}
                    </button>
                  ))}
                </div>
              )}

              {failed && (
                <div className="dm-alert err dm-failed">
                  <div className="dm-failed-title">
                    {failed.kind === 'validation' ? tr("数据校验未通过") : tr("预测失败")}
                  </div>
                  <div className="dm-failed-msg">{failed.message}</div>
                  {source && failed.kind === 'validation' && failed.can_force === true && (
                    <button
                      className="btn-outline"
                      disabled={busy}
                      onClick={() => void predict(source, failed.model_id, true)}
                    >
                      {tr("忽略警告，强行预测")}
                    </button>
                  )}
                </div>
              )}

              {/* 成功：警告 + 概要 + 预览表 + 下载 */}
              {result && (
                <div className="dm-result">
                  <div className="dm-result-head">
                    {result.forced
                      ? tr("强行预测完成 · 行数 {0}", result.n_rows)
                      : tr("预测完成 · 行数 {0}", result.n_rows)}
                    <span className="dm-result-sub">
                      {tr("{0} → 「{1}」", result.model_id, result.target_column)}
                    </span>
                  </div>

                  {/* warnings 非空务必显示：未见类别/分布漂移直接影响可信度（文档 7.3 特别强调） */}
                  {(result.warnings.length > 0 || result.note) && (
                    <div className="dm-alert dm-warns">
                      <div className="dm-warns-title">{tr("注意（影响结果可信度）")}</div>
                      <ul>
                        {result.warnings.map((w, i) => (
                          <li key={i}>{w}</li>
                        ))}
                        {result.note && !result.warnings.includes(result.note) && <li>{result.note}</li>}
                      </ul>
                    </div>
                  )}

                  {result.preview.length > 0 && (
                    <>
                      <div className="section-label">{tr("结果预览（前 {0} 行）", result.preview.length)}</div>
                      <PreviewTable rows={result.preview} />
                    </>
                  )}

                  {insertStatus && (
                    <div className="dm-insert-status" role="status">
                      {insertStatus === 'pending' ? (
                        <div className="sr-ins-state">
                          {target ? tr("正在插入「{0}」…", target.name) : tr("正在插入当前工作簿…")}
                        </div>
                      ) : 'sheets' in insertStatus ? (
                        <div className="sr-ins-ok">
                          {target
                            ? tr("已将工作表 {1} 追加到「{0}」。", target.name, insertStatus.sheets.join(tr("、")))
                            : tr("结果已插入当前工作簿：{0}", insertStatus.sheets.join(tr("、")))}
                        </div>
                      ) : (
                        <div className="sr-ins-err">
                          {target
                            ? tr("未能将结果追加到「{0}」。{1}", target.name, insertStatus.error)
                            : tr("没能插入当前工作簿：") + insertStatus.error}
                          <div>{tr("可以下载结果表手动打开。")}</div>
                        </div>
                      )}
                    </div>
                  )}
                  {result.result_url && (
                    <a className="btn-primary dm-download" href={result.result_url} download>
                      {tr("下载完整结果表")}
                    </a>
                  )}
                </div>
              )}
            </aside>
          </div>
        )}

        {/* 残留清理：默认折叠，文档说这个入口不必显眼。
            即使清单为空也要显示——训练全失败时清单空但残留可能一堆。 */}
        {!loading && !err && <OrphanCleanup />}
      </div>
      {picker}
    </section>
  )
}
