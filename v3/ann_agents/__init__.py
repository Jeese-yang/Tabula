"""ANN 训练智能体子系统 — 与"数据分析"平级的第二主体（"数据挖掘"）。

定位（见 v3/docs_开发日志/模型训练智能体.md）：
    一份带标签列的 Excel → 判断可建模性 → 生成 ANN 训练代码 → 沙箱训练
    → 双层评审（内评代码 / 外评指标+曲线）→ 诊断驱动优化 → 交付「模型资产包」。

本期边界：
    - 只做模型构建 + 训练，不做对新数据的推理/预测（下游另一个平级子系统的事）。
    - 支持分类（二/多分类）与回归两类，指标按 task_type 分流。
    - 暂不接入主智能体，先做到独立子系统可跑可测。

目录结构：
    models.py   共享数据结构（MiningInsight / TrainingPlan / TrainMetrics / MiningReviewVerdict + 枚举）
    state.py    MiningState（LangGraph 状态）
    config.py   MiningConfig（从 .env 读取阈值/超时/迭代上限）
    agents/     子智能体节点（mining_insight / mining_planning / train_codegen / ... 后续里程碑填充）
    graph/      主图编排（后续里程碑填充）

复用 v3 现有能力：stage_agent(deepagent) / infra.sandbox / tools.syntax_checker /
review_expert 模板 / memory.lessons / config 的 .env 读取模式 / multimodal_review 读图模式。
ML Skill 模板统一放在 v3/skills/（ml_preprocessing / ann_classification / ann_regression / ml_optimization）。
"""
