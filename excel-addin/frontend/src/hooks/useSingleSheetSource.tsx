import { useEffect, useId, useRef, useState } from 'react'
import {
  canExportActiveWorkbook,
  canExportActiveWorkbookWorksheet,
  exportActiveWorkbook,
  exportActiveWorkbookWorksheet,
  getActiveWorkbookWorksheets,
  type WorkbookTarget,
} from '../services/hostBridge'
import { tr } from '../services/i18n'

interface WorkbookSource {
  name: string
  sheets: string[]
  activeSheet?: string
  workbook?: WorkbookTarget
  exportSheet: (name: string) => File
}

export interface SingleSheetSelection {
  file: File
  workbook?: WorkbookTarget
}

async function readWorkbookFile(file: File): Promise<WorkbookSource> {
  try {
    const { read, utils, writeXLSX } = await import('xlsx')
    // 导出时使用缓存的公式结果，所选工作表可以脱离原工作簿读取。
    const workbook = read(await file.arrayBuffer(), { cellFormula: false, cellNF: true, cellText: false })
    const sheets = workbook.SheetNames.filter((name) => {
      const sheet = workbook.Sheets[name]
      return sheet && !sheet['!type']
    })
    return {
      name: file.name,
      sheets,
      exportSheet: (name) => {
        if (workbook.SheetNames.length === 1) return file
        try {
          const output = utils.book_new()
          if (workbook.Workbook?.WBProps?.date1904) output.Workbook = { WBProps: { date1904: true } }
          utils.book_append_sheet(output, workbook.Sheets[name], name)
          const data: ArrayBuffer = writeXLSX(output, { type: 'array', compression: true })
          const stem = file.name.replace(/\.[^.]+$/, '').slice(0, 120)
          const filename = `${stem}_${name}.xlsx`.replace(/[<>:"/\\|?*]/g, '_')
          return new File([data], filename, {
            type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          })
        } catch {
          throw new Error(tr('无法导出选中的工作表。'))
        }
      },
    }
  } catch {
    throw new Error(tr('无法读取此 Excel 文件。'))
  }
}

async function readActiveWorkbook(): Promise<WorkbookSource> {
  if (canExportActiveWorkbookWorksheet()) {
    const workbook = getActiveWorkbookWorksheets()
    return {
      ...workbook,
      workbook: { name: workbook.name, workbookId: workbook.workbookId },
      exportSheet: (name) => exportActiveWorkbookWorksheet(workbook.workbookId, name),
    }
  }
  // 旧版插件只能取整本副本，继续用同一套上传校验拆页。
  const result = exportActiveWorkbook()
  if ('error' in result) throw new Error(result.error)
  return readWorkbookFile(result.file)
}

export function useSingleSheetSource() {
  const [busy, setBusy] = useState(false)
  const [choice, setChoice] = useState<WorkbookSource | null>(null)
  const mounted = useRef(true)
  const picking = useRef(false)
  const resolveChoice = useRef<((sheet: string | null) => void) | null>(null)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      resolveChoice.current?.(null)
    }
  }, [])

  const finishChoice = (sheet: string | null) => {
    resolveChoice.current?.(sheet)
    resolveChoice.current = null
    setChoice(null)
  }

  const pick = async (readSource: () => Promise<WorkbookSource>): Promise<SingleSheetSelection | null> => {
    if (picking.current) return null
    picking.current = true
    setBusy(true)
    try {
      const source = await readSource()
      if (!mounted.current) return null
      if (!source.sheets.length) throw new Error(tr('这个工作簿中没有可用的工作表。'))
      if (source.sheets.length === 1) return { file: source.exportSheet(source.sheets[0]), workbook: source.workbook }

      const sheet = await new Promise<string | null>((resolve) => {
        resolveChoice.current = resolve
        setChoice(source)
      })
      return sheet === null || !mounted.current ? null : { file: source.exportSheet(sheet), workbook: source.workbook }
    } finally {
      picking.current = false
      resolveChoice.current = null
      if (mounted.current) setBusy(false)
    }
  }

  return {
    pickFile: async (file: File) => (await pick(() => readWorkbookFile(file)))?.file ?? null,
    pickWorkbook: async () => (await pick(readActiveWorkbook))?.file ?? null,
    pickWorkbookSelection: () => pick(readActiveWorkbook),
    canPickWorkbook: canExportActiveWorkbookWorksheet() || canExportActiveWorkbook(),
    busy,
    picker: choice && <SheetPicker source={choice} onFinish={finishChoice} />,
  }
}

function SheetPicker({ source, onFinish }: { source: WorkbookSource; onFinish: (sheet: string | null) => void }) {
  const id = useId()
  const ref = useRef<HTMLDialogElement>(null)
  const [sheet, setSheet] = useState(source.sheets.find((name) => name === source.activeSheet) ?? '')

  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog
      className="sheet-picker"
      ref={ref}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-workbook`}
      onCancel={(event) => { event.preventDefault(); onFinish(null) }}
    >
      <form onSubmit={(event) => {
        event.preventDefault()
        if (source.sheets.includes(sheet)) onFinish(sheet)
      }}>
        <h2 id={`${id}-title`}>{tr('选择一张工作表')}</h2>
        <div className="sheet-picker-body">
          <p id={`${id}-workbook`}>{source.name}</p>
          <select aria-label={tr('工作表')} autoFocus value={sheet} onChange={(event) => setSheet(event.currentTarget.value)}>
            <option value="" disabled>{tr('请选择工作表')}</option>
            {source.sheets.map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
          <div className="sheet-picker-actions">
            <button type="button" className="btn-soft" onClick={() => onFinish(null)}>{tr('取消')}</button>
            <button type="submit" className="btn-primary" disabled={!sheet}>{tr('使用这张工作表')}</button>
          </div>
        </div>
      </form>
    </dialog>
  )
}
