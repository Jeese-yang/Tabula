import { tr } from '../services/i18n'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { ResumeValue } from '../services/analysisApi'
import type {
  ChatMessage,
  CodeMessage,
  InterruptMessage,
  MiningResultMessage,
  ReviewRefinedMessage,
  ScriptResultMessage,
  ScriptVerifiedMessage,
  ScriptVerifyCase,
  ThinkMessage,
} from '../types'
import { stageName } from '../types'
import { lineCountLabel } from '../services/i18n'
import { openDashboard } from '../services/dashboardViewer'
import { openImage } from '../services/imageViewer'
import { CheckIcon } from './icons'
import { Markdown } from './Markdown'
import { StepLine } from './ProgressGroup'
import { ActivityGroup } from './ActivityGroup'
import { openSettings } from '../services/settingsNav'

/** 训练结果：指标表 + 报告 markdown + 诊断图 + 模型资产下载链接。 */
function MiningResult({ msg }: { msg: MiningResultMessage }) {
  const metricEntries = Object.entries(msg.metrics ?? {}).filter(
    ([, v]) => typeof v === 'number' || typeof v === 'string',
  )
  return (
    <div className="msg mining-result">
      <div className="mr-header">{tr("模型训练结果")}</div>
      {metricEntries.length > 0 && (
        <div className="mr-metrics">
          {metricEntries.map(([k, v]) => (
            <div key={k} className="mr-metric">
              <span className="mr-metric-k">{k}</span>
              <span className="mr-metric-v">{typeof v === 'number' ? (v as number).toFixed(4) : String(v)}</span>
            </div>
          ))}
        </div>
      )}
      {msg.report && (
        <div className="report-md mr-report">
          <Markdown>{msg.report}</Markdown>
        </div>
      )}
      {msg.charts.length > 0 && (
        <div className="charts-grid">
          {msg.charts.map((src) => (
            // ANN 是 loss/metric 曲线；线性/随机森林是 feature_importance（10-22），照列表原样出
            <img key={src} src={src} alt={/feature_importance/.test(src) ? tr("特征重要性") : tr("诊断图")} onClick={() => openImage(src)} />
          ))}
        </div>
      )}
      {msg.artifacts.length > 0 && (
        <div className="mr-artifacts">
          <div className="section-label">{tr("模型文件")}</div>
          {/* download 属性 + 不开新窗：让 WebView2 走 DownloadStarting，
              由插件存到本地并弹提示条，而不是甩给系统浏览器 */}
          {msg.artifacts.map((url) => (
            <a key={url} className="mr-artifact" href={url} download>
              {decodeURIComponent(url.split('/').pop() ?? url)}
            </a>
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * 中断卡片（对接文档 6）：后端跑到一半停下问一句，答复后 resume 续跑。
 * 按 interruptKind 分派两种交互——
 *  - ambiguous_intent：分不清分析/训练，渲染 options 成按钮，答 {action:'pick',intent}
 *  - missing_target ：建模缺预测列，确认推测列 / 下拉改列，答 {action:'confirm'|'edit'}
 * 答复过（answered）后锁定，避免重复 resume。
 */
function InterruptCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  if (msg.interruptKind === 'ambiguous_intent') {
    return <AmbiguousIntentCard msg={msg} onResume={onResume} />
  }
  if (msg.interruptKind === 'confirm_requirement') {
    return <ConfirmRequirementCard msg={msg} onResume={onResume} />
  }
  if (msg.interruptKind === 'review_choice') {
    return <ReviewChoiceCard msg={msg} onResume={onResume} />
  }
  if (msg.interruptKind === 'viz_skill_compare') {
    return <VizSkillCompareCard msg={msg} onResume={onResume} />
  }
  if (msg.interruptKind === 'pick_sheet') {
    return <PickSheetCard msg={msg} onResume={onResume} />
  }
  if (msg.interruptKind === 'general_tool_approve') {
    return <GeneralApproveCard msg={msg} onResume={onResume} />
  }
  return <MissingTargetCard msg={msg} onResume={onResume} />
}

/**
 * 中断卡片的公共外壳（11-11 去"AI 味"重做）。
 *
 * 七张卡只写内容区，外观全在这里：一圈细边框、问题本身当标题，
 * 不再有彩色左竖条和"需要确认"一类的胶囊标签——那些不传达信息。
 * 答复后整张卡变淡、按钮置灰；选了什么由紧跟其后的用户回显气泡说明，卡内不再重复。
 * risk：只给通用助手的执行命令确认用（能删能改），边框带一点暖色，其余一律中性。
 */
function InterruptShell({
  msg,
  className = '',
  risk = false,
  children,
}: {
  msg: InterruptMessage
  className?: string
  risk?: boolean
  children: ReactNode
}) {
  return (
    <div className={`msg interrupt ${className}${risk ? ' is-risk' : ''}${msg.answered ? ' is-answered' : ''}`}>
      {children}
    </div>
  )
}

/** 倒计时脚注：「20 秒后自动按建议继续 · 暂停」。暂停后整行消失，不再追加解释。 */
function AutoConfirmFoot({ left, text, onPause }: { left: number; text: string; onPause: () => void }) {
  return (
    <div className="it-foot">
      <span>
        {tr('{0} 秒后{1}', left, text)}
      </span>
      <span aria-hidden>·</span>
      <button className="it-link" onClick={onPause}>
        {tr("暂停")}</button>
    </div>
  )
}

/** pick_sheet 倒计时缺省秒数（后端 auto_confirm_seconds 缺失时用，对接文档 6.2f 建议 20） */
const PICK_SHEET_AUTO_CONFIRM_SEC = 20

/**
 * 脚本·选处理哪个 sheet（对接文档 6.2f，2026-09-28）。
 *
 * 为什么会有：上传的是当前工作簿的副本，而脚本结果又会被插回这个工作簿——
 * 处理过几次后，同一个文件里就有"原始数据 + 之前几次的结果"好几张表。
 *
 * 形态：单选（推荐项默认选中）+ 继续按钮 + 倒计时。
 *  - 倒计时到点发 {action:'confirm'}（= 推荐项）。沙箱已经建好，久不答复会被回收。
 *  - 用户点了任何选项就停表（他在认真选，不能替他提交）。
 *  - 选的是推荐项 → confirm；别的 → {action:'pick', sheet}。
 * 防重复 resume 的做法同 ReviewChoiceCard：先停表再发 + fired 闭锁。
 */
function PickSheetCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  // options[0] 一定是推荐项（后端保证）
  const recommended = msg.options[0]?.value ?? ''
  const [picked, setPicked] = useState(recommended)
  const [engaged, setEngaged] = useState(false)
  const [left, setLeft] = useState(
    msg.autoConfirmSeconds && msg.autoConfirmSeconds > 0 ? msg.autoConfirmSeconds : PICK_SHEET_AUTO_CONFIRM_SEC,
  )
  const firedRef = useRef(false)

  const submit = () => {
    setEngaged(true)
    firedRef.current = true
    if (!picked || picked === recommended) onResume(msg.id, msg.threadId, { action: 'confirm' })
    else onResume(msg.id, msg.threadId, { action: 'pick', sheet: picked })
  }

  useEffect(() => {
    if (msg.answered || engaged || left <= 0) return
    const t = setTimeout(() => setLeft((v) => v - 1), 1000)
    return () => clearTimeout(t)
  }, [msg.answered, engaged, left])

  useEffect(() => {
    if (msg.answered || engaged || left > 0) return
    if (firedRef.current) return
    firedRef.current = true
    onResume(msg.id, msg.threadId, { action: 'confirm' })
    // 同 ReviewChoiceCard：onResume 每次渲染都是新函数，刻意不放进依赖
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [msg.answered, engaged, left])

  const counting = !msg.answered && !engaged && left > 0
  // 后端异常没给 options：不能卡死，只留一个「按推荐继续」
  const hasOptions = msg.options.length > 0

  return (
    <InterruptShell msg={msg} className="ps-card">
      <div className="it-q">{msg.question}</div>

      {hasOptions && (
        <div className="ps-list" role="radiogroup" aria-label={tr("要处理的 sheet")}>
          {msg.options.map((o, i) => (
            <label key={o.value} className={`ps-opt${picked === o.value ? ' is-picked' : ''}`}>
              <input
                type="radio"
                name={`ps-${msg.id}`}
                value={o.value}
                checked={picked === o.value}
                disabled={msg.answered}
                onChange={() => {
                  setPicked(o.value)
                  setEngaged(true)
                }}
              />
              <span className="ps-main">
                <span className="ps-name">
                  {o.label || o.value}
                  {i === 0 && <span className="it-sub"> {tr("· 建议")}</span>}
                </span>
                {/* 只有推荐项有理由（后端刻意不给没评估过的编理由） */}
                {o.reason && <span className="it-sub">{o.reason}</span>}
                {o.columns && o.columns.length > 0 && (
                  <span className="ps-cols it-sub" title={o.columns.join('、')}>
                    {o.columns.join('、')}
                  </span>
                )}
              </span>
            </label>
          ))}
        </div>
      )}

      <div className="it-actions">
        <button className="btn-primary" disabled={msg.answered} onClick={submit}>
          {tr("继续")}</button>
        {counting && (
          <AutoConfirmFoot left={left} text={tr("用建议的 sheet 继续")} onPause={() => setEngaged(true)} />
        )}
      </div>
    </InterruptShell>
  )
}

/**
 * review_choice 的自动确认倒计时（秒）。
 * 对接文档 6.2d 建议 20 秒，这里取 30 秒：这张卡要先读评分/问题/AI 建议再决定，
 * 20 秒不够看完。上限仍受沙箱空闲回收（30 分钟）约束，30 秒离那个还很远。
 */
const REVIEW_CHOICE_AUTO_CONFIRM_SEC = 30

/**
 * 分析·终审判不合格，选重做方向（对接文档 6.2d）。
 *
 * 与前几种中断的两处不同，决定了这张卡片的形态：
 *  ① 它发生在【重活之后】（图已出完、仪表盘已部署、报告已生成、终审已打分），
 *     所以要显示 score/passScore/issues —— 用户得先知道"为什么判不合格"才能选方向。
 *  ② 用户久不答复，云沙箱可能被按空闲回收（30 分钟），后端又完全不感知超时
 *     （LangGraph 的 interrupt() 没有内建超时）。所以 20 秒倒计时到点由【前端】
 *     自己发 confirm，后端看到的与用户手动点确认没有区别。
 *
 * ★ 倒计时一旦用户表现出"我在想/我在写"就必须停掉：否则他正打字到一半，
 *   计时器把 confirm 发出去，他写的意见全废——比不做自动确认更糟。
 */
function ReviewChoiceCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  const [feedback, setFeedback] = useState('')
  // 用户是否已介入（在写意见 / 点过按钮 / 明确说了再想想）。介入即停掉自动确认。
  const [engaged, setEngaged] = useState(false)
  const [left, setLeft] = useState(REVIEW_CHOICE_AUTO_CONFIRM_SEC)
  // 自动确认是否已经发出去过。见下方 effect 里的说明：不能靠 msg.answered 防重。
  const firedRef = useRef(false)

  // 按 options 顺序渲染，第一项是后端保证的推荐项。
  // 后端异常没给 options 时兜底成两个方向，不能让卡片变成一个没有按钮的死胡同。
  const options =
    msg.options.length > 0
      ? msg.options
      : [
          { value: 'skill', label: tr("重做这张图的图表技能"), recommended: true, reason: '' },
          { value: 'ui_design', label: tr("重新设计整个仪表盘排版"), recommended: false, reason: '' },
        ]
  const recommended = options.find((o) => o.recommended) ?? options[0]

  // 提交：点推荐项 → confirm；点另一项 → pick + target。两者都可带 feedback。
  const submit = (value: string) => {
    // ★ 先停表再发请求：卡片的 answered 要等 resume 里的 setState 生效才为 true，
    //   这中间有近一秒的窗口，倒计时到点会再发一次 confirm —— 同一个中断被 resume 两次。
    //   （第二次必定打到已消费的断点，后端返回 409，用户看到莫名的"中断已失效"。）
    setEngaged(true)
    const fb = feedback.trim()
    if (value === recommended.value) {
      onResume(msg.id, msg.threadId, fb ? { action: 'confirm', feedback: fb } : { action: 'confirm' })
    } else {
      onResume(
        msg.id,
        msg.threadId,
        fb ? { action: 'pick', target: value, feedback: fb } : { action: 'pick', target: value },
      )
    }
  }

  /*
   * 倒计时。停止条件三个，缺一不可：
   *   answered  已经答过了（含自动确认自己发出去那次）——否则会重复 resume
   *   engaged   用户已介入（在写意见/展开了输入框）——否则会打断他打字
   *   left<=0   到点，发 confirm
   *
   * setLeft 用函数式更新：直接依赖 left 会让 effect 每秒重建，
   * 而重建时若 answered/engaged 刚变化，容易漏掉一次清理。
   */
  useEffect(() => {
    if (msg.answered || engaged) return
    if (left <= 0) return
    const t = setTimeout(() => setLeft((v) => v - 1), 1000)
    return () => clearTimeout(t)
  }, [msg.answered, engaged, left])

  // 到点自动确认。单独一个 effect：与计时分开，避免"减到 0"和"发请求"挤在同一个 tick。
  //
  // ★ fired 这个 ref 不能省：msg.answered 要等 resume 内部的 setState 落地才变 true，
  //   在那之前本 effect 若因任何原因重跑（父组件重渲染 → 依赖数组同值也会重新求值一次
  //   的边界、React 18 StrictMode 的双调用），会把 confirm 发第二次，
  //   第二次打到已消费的断点 → 409。发过就永久闭锁，比依赖异步 state 稳。
  useEffect(() => {
    if (msg.answered || engaged || left > 0) return
    if (firedRef.current) return
    firedRef.current = true
    onResume(msg.id, msg.threadId, { action: 'confirm' })
    // onResume 每次渲染都是新函数（App 里的内联箭头），放进依赖会让本 effect 反复重跑。
    // 触发条件已由 answered/engaged/left 三者锁死，故刻意只依赖它们。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [msg.answered, engaged, left])

  const counting = !msg.answered && !engaged && left > 0

  return (
    <InterruptShell msg={msg} className="rc-card">
      <div className="it-q">{msg.question}</div>

      {/* 判定依据：分数 + 门槛 + 问题清单。不给这些，用户没法判断该选哪个方向。
          平铺成一行副标题 + 一个普通列表，不再套灰框 */}
      {typeof msg.score === 'number' && typeof msg.passScore === 'number' && (
        <div className="it-sub">
          {tr("评分")}{msg.score}{tr("，合格线")}{msg.passScore}
        </div>
      )}
      {(msg.issues?.length ?? 0) > 0 && (
        <ul className="it-list">
          {msg.issues!.map((it, i) => (
            <li key={i}>{it}</li>
          ))}
        </ul>
      )}

      {/* 推荐理由：只有推荐项有（后端刻意留空另一项，见 types.ts）。
          推荐项就是下面的黑色主按钮，这里不重复它的名字 */}
      {recommended.reason && <div className="it-note">{recommended.reason}</div>}

      {/* 意见框挪到按钮【上方】：先写再选，按钮就是提交——不用再补一行"写好了点上面"来解释 */}
      {!msg.answered && (
        <textarea
          className="it-input"
          rows={2}
          placeholder={tr("补充意见（可选）")}
          value={feedback}
          onChange={(e) => setFeedback(e.target.value)}
          onFocus={() => setEngaged(true)}
        />
      )}

      <div className="it-actions it-stack">
        {options.map((opt) => (
          <button
            key={opt.value}
            className={opt.value === recommended.value ? 'btn-primary' : 'btn-outline'}
            disabled={msg.answered}
            onClick={() => submit(opt.value)}
          >
            {opt.label}
          </button>
        ))}
      </div>

      {counting && (
        <AutoConfirmFoot left={left} text={tr("按建议继续")} onPause={() => setEngaged(true)} />
      )}
    </InterruptShell>
  )
}

/**
 * "你的意见已被消化"的回执（对接文档 6.2d 的 review_refined）。
 * 只在用户给 review_choice 附了 feedback 时才有——写了意见却看不到任何回应，
 * 用户会以为被吞了，所以这条必须渲染出来。
 */
function ReviewRefined({ msg }: { msg: ReviewRefinedMessage }) {
  return (
    <div className="msg rr-card">
      <div className="rr-head">
        {tr("已按你的意见调整重做方案")}{msg.switched && <span className="rr-switched">{tr("已改用你选的方向")}</span>}
      </div>
      {msg.suggestion && <div className="rr-body">{msg.suggestion}</div>}
    </div>
  )
}

/**
 * 脚本·确认需求理解（对接文档 6.2c）。
 *
 * ★ 这是 intent=script 的【必经流程】，不是异常兜底——不实现这张卡片，
 *   script 意图必然卡死（后端在等 resume，用户没有任何可点的东西）。
 *
 * 把 summary 摊成清单让用户逐条核对，比直接显示 question 那段长文字好核。
 * 「要改」展开输入框收自然语言修正意见，可反复（后端会带着意见重新理解再问一次）。
 */
function ConfirmRequirementCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  const [revising, setRevising] = useState(false)
  const [feedback, setFeedback] = useState('')
  const s = msg.summary
  const canSubmit = feedback.trim() !== ''

  return (
    <InterruptShell msg={msg} className="cr-card">
      {/* 有结构化 summary 就渲染清单；没有则退回显示 question 全文（后端已拼成可读文字）。
          小节改成「标签 + 内容」的定义列表，去掉依赖库的胶囊 */}
      {s ? (
        <>
          <div className="it-q">{s.task_summary}</div>
          {s.steps.length > 0 && (
            <ol className="it-list">
              {s.steps.map((st, i) => (
                <li key={i}>{st}</li>
              ))}
            </ol>
          )}
          <dl className="it-dl">
            <dt>{tr("用到的列")}</dt>
            <dd>{s.input_columns.length > 0 ? s.input_columns.join('、') : tr("运行时自动识别")}</dd>
            {s.output_desc && (
              <>
                <dt>{tr("产出")}</dt>
                <dd>{s.output_desc}</dd>
              </>
            )}
            {s.deps.length > 0 && (
              <>
                <dt>{tr("依赖")}</dt>
                <dd className="it-mono">{s.deps.join(', ')}</dd>
              </>
            )}
          </dl>
        </>
      ) : (
        <div className="it-q">{msg.question}</div>
      )}

      {revising && !msg.answered ? (
        <>
          <textarea
            className="it-input"
            rows={2}
            autoFocus
            placeholder={tr("哪里不对？")}
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
          />
          <div className="it-actions">
            <button className="btn-outline" onClick={() => setRevising(false)}>
              {tr("取消")}</button>
            {/* 空 feedback 时禁止提交：后端收到空 feedback 会当 confirm 直接开写，
                用户会以为自己提了修改意见却发现脚本按原理解生成了 */}
            <button
              className="btn-primary"
              disabled={!canSubmit}
              onClick={() =>
                onResume(msg.id, msg.threadId, { action: 'revise', feedback: feedback.trim() })
              }
            >
              {tr("提交修改")}</button>
          </div>
        </>
      ) : (
        <div className="it-actions">
          <button
            className="btn-primary"
            disabled={msg.answered}
            onClick={() => onResume(msg.id, msg.threadId, { action: 'confirm' })}
          >
            {tr("没问题，开始写")}</button>
          <button className="btn-outline" disabled={msg.answered} onClick={() => setRevising(true)}>
            {tr("要改")}</button>
        </div>
      )}
    </InterruptShell>
  )
}

/** 三遍验证的 case 人话标签（对接文档 3.9） */
const VERIFY_CASE_LABEL: Record<string, { name: string; why: string }> = {
  real: { name: '你的真实文件', why: '要跑通并产出结果' },
  missing_col: { name: '故意删掉一列', why: '要优雅报错，不能崩' },
  empty: { name: '只有表头的空表', why: '要优雅报错，不能崩' },
}

/**
 * 三遍验证结论（对接文档 3.9）。
 * 文档说这是用户判断"脚本靠不靠谱"的主要依据，比任何"生成成功"的提示都有说服力，
 * 所以单独渲染成卡片而不是并进进度行。
 *
 * 后两遍的意义值得写给用户看：用户以后会喂没见过的文件，"当前这份能跑"证明不了下个月能跑。
 */
function ScriptVerified({ msg }: { msg: ScriptVerifiedMessage }) {
  // 2026-09-28 起只有 real 阻断交付：结果表合格、只是缺列/空表没过 = 本次能用，复用时不够稳。
  // 老后端没有 result_ok / blocking，退回按"real 那遍过没过"判断。
  const isBlocking = (c: ScriptVerifyCase) => c.blocking ?? c.case === 'real'
  const resultOk = msg.resultOk ?? !msg.cases.some((c) => !c.passed && isBlocking(c))
  const title = msg.allPassed
    ? tr("三遍验证全部通过")
    : resultOk
      ? tr("结果表已通过，脚本复用时有提示")
      : tr("用你的文件没跑通")
  const [open, setOpen] = useState(!msg.allPassed)
  return (
    <div className={`msg sv-card${msg.allPassed ? ' ok' : ' warn'}`}>
      <button className="sv-head" onClick={() => setOpen((v) => !v)}>
        <span className="sv-icon">{msg.allPassed ? <CheckIcon /> : '!'}</span>
        <span className="sv-title">{title}</span>
        <span className={`code-chevron${open ? ' open' : ''}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>

      {open && (
        <div className="sv-body">
          {msg.cases.map((c, i) => {
            const meta = VERIFY_CASE_LABEL[c.case]
            // 非阻断的没过只是提示，别和"跑不通"一样打红叉
            const soft = !c.passed && !isBlocking(c)
            return (
              <div className={`sv-case${c.passed ? ' pass' : soft ? ' soft' : ' fail'}`} key={i}>
                <div className="sv-case-h">
                  <span className="sv-case-mark">{c.passed ? '✓' : soft ? '!' : '✗'}</span>
                  <span className="sv-case-name">{meta ? tr(meta.name) : c.case}</span>
                  {meta && <span className="sv-case-why">{tr(meta.why)}</span>}
                  {soft && <span className="sv-case-soft">{tr("不影响本次结果")}</span>}
                </div>
                {c.reason && <div className="sv-case-r">{c.reason}</div>}
              </div>
            )
          })}
          {msg.resultSheets && msg.resultSheets.length > 0 && (
            <div className="sv-out">
              {tr("结果表：")}{msg.resultSheets.map((s) => `${s.name}（${s.rows}×${s.cols}）`).join('、')}
            </div>
          )}
          {msg.outputFiles.length > 0 && (
            <div className="sv-out">
              {tr("产出文件：")}{msg.outputFiles.join('、')}
            </div>
          )}
          {msg.message && <div className="sv-msg">{msg.message}</div>}
        </div>
      )}
    </div>
  )
}

/** 下载链接显示用的文件名（忽略查询串） */
const fileNameOf = (u: string) => decodeURIComponent(u.split('?')[0].split('/').pop() ?? u)

/**
 * 脚本交付（对接文档 3.9 script_delivered + 8.1/8.3）。
 *
 * 结果表在交付时已自动插进当前工作簿（见 useAnalysisSession 的 script_delivered），
 * 卡片只报告插入结果 + 给产物下载，不再让用户选"插入还是下载"。
 *  - degraded=true 必须显著提示，不能静默当成功（文档 8.3②）
 *  - 结果在前、脚本在后（文档 8.3①）；刻意不强调"需要装 Python"
 *  - zip_failed=true 时没有压缩包，改给脚本单文件（文档 8.4④）
 */
function ScriptResult({ msg }: { msg: ScriptResultMessage }) {
  const [showReadme, setShowReadme] = useState(false)
  const ins = msg.autoInsert
  // 结果表下载：09-28 后是一个 result_xlsx；老任务退回 results 列表
  const resultFiles = msg.resultXlsx ? [msg.resultXlsx] : msg.results
  return (
    <div className="msg script-result">
      <div className="sr-head">
        {tr("结果已生成")}{msg.sourceSheet && <span className="sr-src">{tr("处理的 sheet：")}{msg.sourceSheet}</span>}
      </div>

      {msg.degraded && (
        <div className="sr-degraded">
          <div className="sr-deg-t">{tr("这个脚本已经能跑，但自动评审发现以下问题")}</div>
          {msg.degradedNote && <div className="sr-deg-n">{msg.degradedNote}</div>}
          <div className="sr-deg-s">{tr("建议先核对插入的结果，无误后再正式使用。")}</div>
        </div>
      )}

      {/* 自动插入的结果。失败不影响下载，下面的按钮照样能用 */}
      {ins?.status === 'pending' && <div className="sr-ins-state">{tr("正在插入当前工作簿…")}</div>}
      {ins?.status === 'ok' && (
        <div className="sr-ins-ok" role="status">
          {tr("已插入当前工作簿")}{ins.sheets.length} {tr("个 sheet：")}{ins.sheets.join('、')}
          <span className="sr-ins-tip">{tr("（未自动保存；不要的话删掉对应 sheet 即可）")}</span>
        </div>
      )}
      {ins?.status === 'error' && (
        <div className="sr-ins-err" role="alert">
          {tr("没能插入当前工作簿：")}{ins.error}{tr("。可以下载结果表手动打开。")}</div>
      )}

      <div className="sr-dl">
        {resultFiles.map((u) => (
          <a key={u} className="btn-primary" href={u} download title={fileNameOf(u)}>
            {resultFiles.length > 1 ? tr("下载 {0}", fileNameOf(u)) : tr("下载结果表")}
          </a>
        ))}
        {msg.zipFailed
          ? msg.script && (
              <a className="btn-outline" href={msg.script} download>
                {tr("下载脚本 .py")}</a>
            )
          : msg.zip && (
              <a className="btn-outline" href={msg.zip} download title={tr("结果 + 脚本 + 说明，以后想自己重复跑用")}>
                {tr("下载压缩包")}</a>
            )}
      </div>

      {msg.readmeText && (
        <div className="sr-readme">
          <button className="sr-readme-h" onClick={() => setShowReadme((v) => !v)}>
            <span className={`code-chevron${showReadme ? ' open' : ''}`}>
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
                <path d="M4 6l4 4 4-4" />
              </svg>
            </span>
            {tr("使用说明")}</button>
          {/* readme_text 是纯文本（文档 8.4⑤），不能丢给 markdown 渲染 */}
          {showReadme && <pre className="sr-readme-b sr-readme-pre">{msg.readmeText}</pre>}
        </div>
      )}
    </div>
  )
}

/**
 * 图基工坊·插入 skill 同类对比（对接文档 6.2e）。
 *
 * 必须单独分支：漏到 MissingTargetCard 会拿 guessedColumn 渲染一张「确认预测列」卡，
 * 字段对不上、点下去还会按 mining 续跑。
 *
 * 空 resume = 保留原版（不改 yaml），与 review_choice 相反。没有沙箱，不必倒计时。
 * 管理页自己画一张更完整的对比卡；这里是聊天兜底（这条中断本不该进对话）。
 */
function VizSkillCompareCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  const options =
    msg.options.length > 0
      ? msg.options
      : [
          { value: 'original', label: tr("保留原版"), recommended: true, reason: tr("默认不覆盖生产基座") },
          { value: 'new', label: tr("用新版覆盖"), recommended: false, reason: '' },
        ]
  const submit = (value: string) => {
    if (value === 'new') onResume(msg.id, msg.threadId, { action: 'new' })
    else onResume(msg.id, msg.threadId, { action: 'original' })
  }
  return (
    <InterruptShell msg={msg} className="vz-compare">
      <div className="it-q">{msg.question}</div>
      {msg.slot && (
        <div className="it-sub it-mono">
          {msg.slot}
          {msg.chartTypes && msg.chartTypes.length > 0 && (
            <span> · {msg.chartTypes.join(' / ')}</span>
          )}
        </div>
      )}
      {msg.lineageWarning && <div className="it-note">{msg.lineageWarning}</div>}
      <div className="it-actions">
        {options.map((opt) => (
          <button
            key={opt.value}
            className={opt.recommended ? 'btn-primary' : 'btn-outline'}
            disabled={msg.answered}
            title={opt.reason || undefined}
            onClick={() => submit(opt.value)}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </InterruptShell>
  )
}

/** 路由歧义（对接文档 6.1）：有文件但分不清分析/训练，让用户点一个意图。 */
function AmbiguousIntentCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  // 后端没带 options 时兜底给分析/训练两项
  const options =
    msg.options.length > 0
      ? msg.options
      : [
          { value: 'analysis', label: tr("分析数据") },
          { value: 'mining', label: tr("训练模型") },
        ]
  return (
    <InterruptShell msg={msg}>
      <div className="it-q">{msg.question}</div>
      <div className="it-actions">
        {options.map((opt) => (
          <button
            key={opt.value}
            className="btn-outline"
            disabled={msg.answered}
            onClick={() => onResume(msg.id, msg.threadId, { action: 'pick', intent: opt.value })}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </InterruptShell>
  )
}

/**
 * 通用助手·写操作前确认（对接文档 10-14 四）。
 *
 * 形态同 AmbiguousIntentCard：question（多行，可能编号列出多个操作）+ options 按数组顺序成按钮。
 * 一个按钮对全部操作一起批准或拒绝。
 * 10-17 起（对接文档 7.1）只有执行命令和 MCP 写类工具会弹它，question 形如「执行命令：Remove-Item 旧.txt」；
 * 读/搜/新建/改文件不再确认。拒绝后同一工具后端直接拦、不再弹，防死循环全在后端，前端无感。
 * ★ 不加自动确认倒计时（不同于 review_choice / pick_sheet）：执行命令能删能改，必须用户亲手点。
 * 答复一律发 {action:'pick', value}：批准 'approve'、拒绝 'reject'。后端认不出的按拒绝。
 */
function GeneralApproveCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  // 后端没给 options 时兜底，不能让卡片没有按钮卡死任务
  const options =
    msg.options.length > 0
      ? msg.options
      : [
          { value: 'approve', label: tr("批准执行") },
          { value: 'reject', label: tr("拒绝") },
        ]
  return (
    <InterruptShell msg={msg} className="ga-card" risk>
      <div className="it-q ga-q">{msg.question}</div>
      <div className="it-actions">
        {options.map((opt) => (
          <button
            key={opt.value}
            className={opt.value === 'approve' ? 'btn-primary' : 'btn-outline'}
            disabled={msg.answered}
            onClick={() => onResume(msg.id, msg.threadId, { action: 'pick', value: opt.value })}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </InterruptShell>
  )
}

/** 建模缺预测列（对接文档 6.2）：确认推测列，或从下拉改选别的列。 */
function MissingTargetCard({
  msg,
  onResume,
}: {
  msg: InterruptMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  // 下拉默认选推测列；推测列不在可选列里时留空让用户显式选
  const initial = msg.availableColumns.includes(msg.guessedColumn) ? msg.guessedColumn : ''
  const [picked, setPicked] = useState(initial)
  const edited = picked !== '' && picked !== msg.guessedColumn

  return (
    <InterruptShell msg={msg}>
      <div className="it-q">{msg.question}</div>
      {msg.availableColumns.length > 0 && (
        <label className="it-picker">
          <span>{tr("预测列")}</span>
          <select
            value={picked}
            disabled={msg.answered}
            onChange={(e) => setPicked(e.target.value)}
          >
            {/* 推测列不在可选列里时才需要这个空项 */}
            {initial === '' && <option value="">{msg.guessedColumn ? tr("{0}（推测）", msg.guessedColumn) : tr("请选择")}</option>}
            {msg.availableColumns.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </label>
      )}
      {/* 一个按钮：下拉没动 = confirm 推测列，动过 = edit。原来两个按钮让人分不清该点哪个 */}
      <div className="it-actions">
        <button
          className="btn-primary"
          disabled={msg.answered || (picked === '' && !msg.guessedColumn)}
          onClick={() =>
            edited
              ? onResume(msg.id, msg.threadId, { action: 'edit', column: picked })
              : onResume(msg.id, msg.threadId, { action: 'confirm' })
          }
        >
          {tr("开始训练")}</button>
      </div>
    </InterruptShell>
  )
}

/**
 * 思考气泡（对接文档 3.1a）：意图识别时模型逐字说明判定理由。
 * 流式中自动展开（打字机 + 脉冲点）；think_done 收束后自动折叠成一行「已思考」，
 * 点击可再展开回看。折叠态默认跟随 streaming：还在想=展开，想完=折叠。
 */
function ThinkBubble({ msg }: { msg: ThinkMessage }) {
  // 用户手动切换过就以手动为准；没动过则跟随流式状态（流式展开、收束折叠）
  const [manual, setManual] = useState<boolean | null>(null)
  const collapsed = manual ?? !msg.streaming
  const isEmpty = msg.text.length === 0

  return (
    <div className={`msg think${collapsed ? ' collapsed' : ''}${msg.streaming ? ' streaming' : ''}`}>
      <button className="think-header" onClick={() => setManual(!collapsed)}>
        <span className={`think-chevron${collapsed ? '' : ' open'}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
        <span className="think-dot" />
        <span className="think-title">{msg.streaming ? tr("思考中") : tr("已思考")}</span>
      </button>
      {!collapsed && !isEmpty && (
        <div className="think-body">
          {msg.text}
          {msg.streaming && <span className="think-cursor" />}
        </div>
      )}
    </div>
  )
}

function stageLabel(stage: string) {
  return stageName(stage)
}

/** 代码块：可折叠，默认折叠。展开的长代码 pre 会吃掉滚轮事件导致页面滚不动，
 *  且生成中代码持续增长更碍事——默认折叠成一行标题，用户想看再点开。 */
function CodeBlock({ msg }: { msg: CodeMessage }) {
  const [collapsed, setCollapsed] = useState(true)
  const isEmpty = msg.text.length === 0
  const lineCount = isEmpty ? 0 : msg.text.split('\n').length

  return (
    <div className={`msg code-block${collapsed ? ' collapsed' : ''}`}>
      <button className="code-header" onClick={() => setCollapsed((v) => !v)}>
        <span className={`code-chevron${collapsed ? '' : ' open'}`}>
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
        <span className="code-title">{stageLabel(msg.stage)} {tr("· 生成代码")}</span>
        {!isEmpty && <span className="code-lines">{lineCountLabel(lineCount)}</span>}
        {msg.streaming && <span className="code-streaming">{tr("生成中")}</span>}
      </button>
      {!collapsed && (
        <pre>
          {isEmpty ? (
            <span className="code-placeholder">{tr("正在生成代码…")}</span>
          ) : (
            <>
              {msg.text}
              {msg.streaming && <span className="code-cursor" />}
            </>
          )}
        </pre>
      )}
    </div>
  )
}

/**
 * 截图。实时流里是 base64；历史快照里是 url（后端在分析结束时才落盘，
 * 所以没跑完的任务 url 会 404——这时给一行说明，不留一个破图标）。
 */
function ShotItem({ msg }: { msg: Extract<ChatMessage, { kind: 'shot' }> }) {
  const [broken, setBroken] = useState(false)
  const src = msg.base64 ? `data:image/png;base64,${msg.base64}` : msg.url ?? ''
  return (
    <div className="msg shot">
      <div className="shot-header">{stageLabel(msg.stage)} {tr("· 截图")}</div>
      {src && !broken ? (
        <img src={src} alt={msg.stage} onClick={() => openImage(src)} onError={() => setBroken(true)} />
      ) : (
        <div className="shot-missing">{tr("截图没有保存下来（任务未跑完时后端不落盘）")}</div>
      )}
    </div>
  )
}

export function MessageItem({
  msg,
  onResume,
}: {
  msg: ChatMessage
  onResume: (id: string, threadId: string, value: ResumeValue) => void
}) {
  switch (msg.kind) {
    case 'user':
      return <div className="msg user">{msg.text}</div>

    case 'ai':
      return (
        <div className="msg ai">
          <div className="report-md">
            <Markdown>{msg.text}</Markdown>
          </div>
          {msg.streaming && <span className="cursor" />}
          {/* 回答里让用户去配置中心填东西（如通用助手没配 Tavily key，10-14 对接文档第十节）：给个直达按钮 */}
          {!msg.streaming && msg.text.includes('配置中心') && (
            <button className="ai-settings-btn" onClick={openSettings}>
              {tr("去配置")}</button>
          )}
        </div>
      )

    case 'think':
      return <ThinkBubble msg={msg} />

    case 'step':
      return <StepLine msg={msg} />

    case 'activity':
      // 正常由 ChatPane 合组渲染；单独落到这里时也按一组显示
      return <ActivityGroup items={[msg]} />

    case 'report':
      return (
        <div className="msg report">
          <div className="report-md">
            <Markdown>{msg.text}</Markdown>
          </div>
          {msg.streaming && <span className="cursor" />}
        </div>
      )

    case 'code':
      return <CodeBlock msg={msg} />

    case 'shot':
      return <ShotItem msg={msg} />

    case 'review':
      return <VisualReview msg={msg} />

    case 'dashboard':
      return (
        <div className="msg dashboard">
          {tr("仪表盘已部署：")}{/* 在插件内的 dashboard 视图打开（带返回按钮）。
              不用 target="_blank"（已被 WebView2 全局拦掉），也不做同页导航
              ——那会把整个 SPA 顶掉，用户回不来。 */}
          <a
            href={msg.url}
            title={tr("在插件内打开仪表盘")}
            onClick={(e) => {
              e.preventDefault()
              openDashboard({ threadId: msg.threadId, url: msg.url })
            }}
          >
            {msg.url}
          </a>
        </div>
      )

    case 'clarify':
      return (
        <div className="msg clarify">
          <div className="clarify-q">{msg.question}</div>
          {msg.reasoning && <div className="clarify-why">{msg.reasoning}</div>}
        </div>
      )

    case 'mining_result':
      return <MiningResult msg={msg} />

    case 'interrupt':
      return <InterruptCard msg={msg} onResume={onResume} />

    case 'review_refined':
      return <ReviewRefined msg={msg} />

    case 'script_verified':
      return <ScriptVerified msg={msg} />

    case 'script_result':
      return <ScriptResult msg={msg} />

    default:
      return null
  }
}

export function VisualReview({ msg }: { msg: Extract<ChatMessage, { kind: 'review' }> }) {
  // Old records with positive scores retain their existing result. Zero without a status is unknown.
  const completed = msg.reviewStatus === 'completed' || (!msg.reviewStatus && msg.score > 0)
  return (
    <div className={`msg review${completed ? (msg.passed ? ' pass' : '') : ' neutral'}`}>
      <b>{tr('仪表盘视觉评审')}</b>
      <div>{msg.reviewStatus === 'unavailable' ? tr('未完成评审，流程继续')
        : completed ? `${tr(msg.passed ? '通过' : '未通过')} · ${tr('评分 {0}/10', msg.score)}`
        : tr('评审状态未知')}</div>
      {msg.issues.length > 0 && <ul className="it-list">{msg.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
    </div>
  )
}
