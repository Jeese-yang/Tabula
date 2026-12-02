import { tr } from '../services/i18n'
import type { ReportData } from '../types'
import { Markdown } from './Markdown'
import { openDashboard } from '../services/dashboardViewer'
import { openImage } from '../services/imageViewer'
import { BackIcon } from './icons'

interface ReportPaneProps {
  report: ReportData | null
  onBack: () => void
}

export function ReportPane({ report, onBack }: ReportPaneProps) {
  return (
    <section className="pane">
      <div className="report-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          {tr("返回")}</button>
        {/* 仪表盘嵌在插件内的 dashboard 视图打开（带返回按钮），不再弹浏览器。
            ★ 按 threadId 打开、点击时才向后端要地址：那个请求会按需拉起 streamlit，
              拉报告时顺手要就等于「看一眼报告就起一个进程」。
              没有仪表盘文件的话，dashboard 视图里会如实提示。 */}
        {report?.threadId && (
          <button className="btn-outline" onClick={() => openDashboard({ threadId: report.threadId })}>
            {tr("打开仪表盘")}</button>
        )}
      </div>
      <div className="report-scroll">
        {!report && <div className="empty-hint">{tr("暂无报告")}</div>}
        {report && <ReportBody report={report} />}
      </div>
    </section>
  )
}

/** 报告正文 + 图表 + 截图。报告视图和历史详情共用。 */
export function ReportBody({ report }: { report: ReportData }) {
  return (
    <>
      <div className="report-md">
        <Markdown dashboardThreadId={report.threadId}>{report.markdown}</Markdown>
      </div>
      {report.charts.length > 0 && (
        <div className="charts-grid">
          {report.charts.map((src) => (
            <img key={src} src={src} alt={tr("图表")} onClick={() => openImage(src)} />
          ))}
        </div>
      )}
      {report.screenshots.length > 0 && (
        <>
          <div className="section-label">{tr("过程截图")}</div>
          <div className="charts-grid">
            {report.screenshots.map((src) => (
              <img key={src} src={src} alt={tr("截图")} onClick={() => openImage(src)} />
            ))}
          </div>
        </>
      )}
    </>
  )
}
