import { BackIcon } from './icons'

interface SkillsViewProps {
  onBack: () => void
}

/**
 * 「查看技能」：只读介绍主管图能自动分流的几种能力。
 * 这里不是配置页——用户不需要（也不能）手动选意图，直接在对话里说需求即可，
 * 后端会自己判。列出来只是让用户知道"能问什么"。
 */
const SKILLS = [
  {
    name: '数据分析',
    hint: '上传 Excel + 说要分析什么',
    desc: '数据清洗、统计分析、可视化与仪表盘，产出一份完整报告。分钟级。',
  },
  {
    name: '模型训练',
    hint: '上传带标签的表 + 说要预测哪一列',
    desc: '自动判断能否建模，训练神经网络并分级优化，交付指标、诊断图与模型文件。',
  },
  {
    name: '数据预测',
    hint: '用之前训好的模型预测这批数据',
    desc: '拿已训练好的模型算新数据，秒级返回，不重新训练。',
  },
  {
    name: '联网检索',
    hint: '问需要查资料的问题',
    desc: '联网搜索并汇总，附来源链接。',
  },
  {
    name: '日常问答',
    hint: '直接聊',
    desc: '概念解释、方法建议这类不需要跑数据的问题，直接作答。',
  },
]

export function SkillsView({ onBack }: SkillsViewProps) {
  return (
    <section className="pane">
      <div className="view-toolbar">
        <button className="link-btn" onClick={onBack}>
          <BackIcon />
          返回
        </button>
        <span className="view-title">技能</span>
      </div>
      <div className="view-scroll">
        <p className="view-lede">
          不用手动选，在对话里直接说需求即可，助手会自动判断走哪种能力。
        </p>
        <div className="skill-list">
          {SKILLS.map((s) => (
            <div className="skill-card" key={s.name}>
              <div className="sk-head">
                <span className="sk-name">{s.name}</span>
                <span className="sk-hint">{s.hint}</span>
              </div>
              <p className="sk-desc">{s.desc}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
