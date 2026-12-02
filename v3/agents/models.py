"""共享数据结构 — InsightReport, LayoutPlan, ChartSpec, ComparisonResult"""
from typing import TypedDict


# ============================================================
# M1：数据洞察
# ============================================================

class InsightReport(TypedDict):
    """数据洞察节点输出的结构化报告"""
    # 数据基本特征
    data_type: str               # "时序数据" | "分类对比数据" | "多维关联数据" | "混合型"
    key_dimensions: list[str]    # 推荐的主要分析维度（真实列名）
    key_metrics: list[str]       # 推荐的核心指标列（真实列名）
    time_column: str | None      # 识别出的时间列，None 表示无

    # 数据质量
    has_null_issue: bool         # 是否有显著空值问题（null_rate > 0.05）
    has_outlier_hint: bool       # 是否有潜在异常值（基于样本值范围）
    has_anomaly: bool            # 是否发现明显异常模式

    # 分析建议
    recommended_analyses: list[str]  # 如 ["趋势分析", "分类对比", "相关性"]
    requires_custom_layout: bool     # 是否需要定制布局（触发 UI 设计子智能体）
    analysis_notes: str              # 补充说明（注入后续 Agent prompt 和报告）


# ============================================================
# M2：UI 设计
# ============================================================

class ChartSpec(TypedDict):
    """单个图表的规格说明"""
    chart_id: str             # 唯一标识，如 "chart_01"
    chart_type: str           # 合法集合来自 skills/_viz_bases.yaml，不是这份注释
    title: str                # 图表标题
    x_column: str             # X 轴列名（真实列名）
    y_column: str             # Y 轴列名（真实列名）
    color_column: str | None  # 颜色分组列（可选）
    position: str             # "top_left"|"top_right"|"full_width"|"tab_1" 等
    skill_hint: str           # 建议使用的 Skill 名称


class LayoutPlan(TypedDict):
    """UI 设计子智能体输出的完整布局方案"""
    page_title: str              # 仪表盘标题
    # "single_col"|"two_col"|"mixed"（★ 2026-09-14 去掉了 "tabs"：渲染层不再实现，
    # 见 infra/local_dashboard._assemble_sections；规划侧也一并删了，避免
    # "规划了但没人实现"）
    layout_type: str
    top_section: list[dict]      # 顶部区域，如 KPI 卡片配置
    main_sections: list[dict]    # 主内容区，按行排列
    sidebar_filters: list[dict]  # 侧边栏筛选器配置
    charts: list[ChartSpec]      # 图表明细列表
    design_rationale: str        # 布局设计说明（注入 multimodal_review prompt）
    # 资格结构条（9.23 第三节）。ui_design 写入，外评审只读。
    # 旧布局 / simple 路径可能没有这四项，读的时候用 .get。
    richer_eligible: list[str]
    richer_used: list[str]
    richer_skipped: list[dict]
    richer_required: int


# ============================================================
# 规划（规划子智能体兼任主管）
# ============================================================

class ExecutionPlan(TypedDict):
    """规划子智能体输出的执行编排方案（见 IMPLEMENTATION_PLAN.md §5）"""
    need_cleaning: bool          # 是否需要数据清洗阶段
    complexity: str              # "complex" | "simple"（兜底复用 complexity_router）
    stages: list[str]            # 子智能体/阶段调用序列（枚举锁死）
    planner_reasoning: str       # 规划理由说明


# 规划子智能体可编排的高层阶段（枚举锁死，防 LLM 漂移）。
# 注意：这是"主图节点级"的编排单位，不是细粒度 viz 技能——
# 细粒度 viz 执行列表由 ui_design → skill_select 产出（保持 planner "瘦"）。
PLAN_STAGES = {
    "data_cleaning",    # 数据清洗子智能体（可选）
    "ui_design",        # UI 设计子智能体（complex 路径）
    "analysis",         # 数据分析子图（ChartSpec 循环）
    "report",           # 报告生成
}


# 评审 → 主管分派的合法目标（枚举锁死，防漂移）
SUPERVISOR_TARGETS = {
    "skill",        # 默认/最简单：丢给 skill 子智能体汲取教训重做
    "ui_design",    # 重排版
    "analysis",     # 重做数据分析
    "planning",     # 重新编排
    "accept",       # 放弃修复，交付当前最优
}


# ============================================================
# M3：多模态审查
# ============================================================

# ============================================================
# 数据清洗
# ============================================================

class CleaningStep(TypedDict):
    """单个清洗步骤"""
    action: str             # "fill_null"|"drop_duplicates"|"type_convert"|"outlier_handle"|"drop_column"
    target_columns: list[str]
    strategy: str           # "median"|"mode"|"drop"|"coerce"|"clip"
    reason: str


class CleaningPlan(TypedDict):
    """结构化清洗计划"""
    steps: list[CleaningStep]
    rationale: str          # 策略选择的整体说明


# ============================================================
# 记忆沉淀
# ============================================================

class InputFeatures(TypedDict):
    """数据特征摘要（用于记忆检索匹配）"""
    data_type: str              # 来自 InsightReport
    column_count: int
    row_count: int
    has_datetime: bool
    has_null_issue: bool
    numeric_col_count: int
    categorical_col_count: int
    key_columns: list[str]


class Decision(TypedDict):
    """单个决策记录"""
    stage: str
    action: str
    reason: str


class Outcome(TypedDict):
    """单个执行结果"""
    stage: str
    success: bool
    error_summary: str
    retry_count: int


class MemoryEntry(TypedDict):
    """一次分析任务的完整经验 — 输入特征→决策→结果三元组"""
    thread_id: str
    timestamp: str              # ISO 格式
    data_fingerprint: str       # data_profile 的摘要哈希
    input_features: InputFeatures
    decisions: list[Decision]
    outcomes: list[Outcome]
    summary: str                # LLM 生成的经验总结
    lessons_learned: list[str]  # "当...时，应该...，因为..."


# ============================================================
# M3：多模态审查
# ============================================================

class ChartComparison(TypedDict):
    """单个图表的对比结果"""
    chart_id: str
    expected_type: str
    found: bool           # 截图中是否存在
    type_match: bool      # 图表类型是否与设计方案匹配
    position_match: bool  # 位置是否符合预期
    issues: list[str]     # 具体问题描述


class ComparisonResult(TypedDict):
    """多模态审查节点输出"""
    passed: bool                    # ★ 由三条硬标准**确定性推导**，不取 LLM 自报
    overall_score: int              # 1-10，**纯观测值**，不参与任何判定
    chart_comparisons: list[ChartComparison]
    missing_charts: list[str]       # 设计要求但截图中缺失的 chart_id（已过滤幻觉 id）
    extra_charts: list[str]         # 截图中有但设计方案没有的图
    fix_instructions: str           # 具体修复指令，引用 chart_id 和列名
    # --- 判定留痕（2026-09-01：passed 与 score 曾是两套判据，见下）---
    has_garbled_text: bool          # 中文乱码（第三条硬标准，结构化字段而非散文）
    llm_passed: bool                # LLM 自报的通过与否，只用来记录分歧
    verdict_reasons: list[str]      # 推导出不通过的具体理由
    evidence_incomplete: bool       # LLM 漏报了部分 design_charts → 无从判定
