"""规划子智能体（兼任主管）—— IMPLEMENTATION_PLAN.md §5、阶段 1 & 3。

═══════════════════════════════════════════════════════════════════════
职责
═══════════════════════════════════════════════════════════════════════
1. 初始编排（阶段1）：基于 insight_report + data_profile + user_intent，
   输出结构化 ExecutionPlan（要不要清洗、走 complex/simple、高层 stages），
   替换旧 graph.py 里硬编码的 8 阶段 planning_node。
2. 主管分派（阶段3）：收到外层评审 review_expert 的 directive 时，根据建议
   决定重做目标（skill / ui_design / analysis / planning / accept）。

设计约束（D3 / D7）
- 瘦 + 结构化 + 确定性兜底：LLM 失败/输出离谱 → 退回 complexity_router + 默认 stages。
- 不做运行时动态构图：stages 是"主图节点级"编排单位，枚举锁死（models.PLAN_STAGES）；
  细粒度 viz 执行列表仍由 ui_design → skill_select 产出，planner 不插手。
- 主管角色由本子智能体兼任，不单设主管节点。

死循环兜底（§4.2，三件套）
- 每条回路独立计数（config.retry_config.max_review_retry）。
- 全局迭代上限 global_iteration，防 A→B→A 互踢。
- 明确终态：放弃并交付当前最优（directive.target = "accept"）。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field

from .complexity_router import complexity_router
from ...agents.models import ExecutionPlan, InsightReport, PLAN_STAGES, SUPERVISOR_TARGETS


# ============================================================
# Pydantic 模型（with_structured_output 需要 BaseModel）
# ============================================================

class ExecutionPlanModel(BaseModel):
    """with_structured_output 使用的规划模型（瘦，只输出决策标志 + 高层 stages）"""
    need_cleaning: bool = Field(
        description=t('analysis.planning.whether_a_data_cleaning_stage_is_needed')
    )
    complexity: str = Field(
        description=t('analysis.planning.data_complexity_complex_custom_layout_by_the')
    )
    stages: list[str] = Field(
        description=(
            t('analysis.planning.high_level_execution_stages_in_order_without')
        )
    )
    planner_reasoning: str = Field(
        description=t('analysis.planning.one_sentence_rationale_for_cleaning_and_the')
    )


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('planning', 'system')

_USER_TEMPLATE = load_prompt('planning', 'user')


# ============================================================
# 确定性兜底（LLM 失败时使用，复用 complexity_router）
# ============================================================

def build_execution_plan(
    data_profile: dict,
    insight_report: InsightReport,
    complexity: str | None = None,
    need_cleaning: bool | None = None,
) -> ExecutionPlan:
    """确定性地组装 ExecutionPlan。

    complexity / need_cleaning 为 None 时基于规则推断：
    - complexity 复用 complexity_router
    - need_cleaning 依据 insight_report.has_null_issue / has_outlier_hint

    stages 组装规则（保序）：
      [data_cleaning?] → [ui_design if complex] → analysis → report
    """
    if complexity is None:
        complexity = complexity_router(data_profile, insight_report)
    if need_cleaning is None:
        need_cleaning = bool(
            insight_report.get("has_null_issue")
            or insight_report.get("has_outlier_hint")
        )

    stages: list[str] = []
    if need_cleaning:
        stages.append("data_cleaning")
    if complexity == "complex":
        stages.append("ui_design")
    stages.append("analysis")
    stages.append("report")

    return ExecutionPlan(
        need_cleaning=need_cleaning,
        complexity=complexity,
        stages=stages,
        planner_reasoning=(
            t('analysis.planning.deterministic_orchestration_complexity_complexity_router_need_cleaning', v1=complexity, v2=need_cleaning)
        ),
    )


def _sanitize_stages(stages: list[str], complexity: str, need_cleaning: bool) -> list[str]:
    """校验并修正 LLM 给出的 stages：过滤非法枚举、去重保序、补齐必需阶段。"""
    # 过滤非法值 + 去重保序
    seen: set[str] = set()
    clean: list[str] = []
    for s in stages:
        if s in PLAN_STAGES and s not in seen:
            clean.append(s)
            seen.add(s)

    # 补齐必需阶段
    if need_cleaning and "data_cleaning" not in seen:
        clean.insert(0, "data_cleaning")
    if complexity == "complex" and "ui_design" not in seen:
        # ui_design 应在 analysis 之前
        insert_at = clean.index("analysis") if "analysis" in clean else len(clean)
        clean.insert(insert_at, "ui_design")
    if "analysis" not in clean:
        clean.append("analysis")
    if "report" not in clean:
        clean.append("report")

    return clean


# ============================================================
# 节点工厂（初始编排）
# ============================================================

def create_planning_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回可挂到主图的规划节点函数。

    节点签名：(state: dict) -> dict
    读取：state["insight_report"]、state["data_profile"]、state["user_intent"]
    写入：state["execution_plan"]（ExecutionPlan）
    """
    llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
    ).with_structured_output(ExecutionPlanModel, method="function_calling", tool_choice="auto")

    def planning_node(state: dict) -> dict:
        writer = get_stream_writer()
        profile: dict = state.get("data_profile", {})
        insight: InsightReport = state.get("insight_report", {})
        user_intent: str = state.get("user_intent") or t('analysis.chart_insights.general_data_analysis')

        writer({"type": "progress", "message": t('analysis.planning.planning_execution_orchestration')})
        logger.info("planning_node 开始运行")

        try:
            user_prompt = _USER_TEMPLATE.format(
                file_name=profile.get("file_name", "unknown"),
                row_count=profile.get("row_count", 0),
                column_count=profile.get("column_count", 0),
                data_type=insight.get("data_type", t('analysis.data_cleaning.unknown')),
                key_dimensions=insight.get("key_dimensions", []),
                key_metrics=insight.get("key_metrics", []),
                time_column=insight.get("time_column") or t('analysis.data_cleaning.none'),
                has_null_issue=insight.get("has_null_issue", False),
                has_outlier_hint=insight.get("has_outlier_hint", False),
                has_anomaly=insight.get("has_anomaly", False),
                recommended_analyses=insight.get("recommended_analyses", []),
                requires_custom_layout=insight.get("requires_custom_layout", False),
                user_intent=user_intent,
            )
            # 教训 wiki T10：wiki 模式下 with_lessons 包装层塞进来的经验块（classic 下没有这个键，prompt 不变）
            from ...lesson_wiki.consult import append_block
            user_prompt = append_block(user_prompt, state)

            result: ExecutionPlanModel = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ])

            complexity = result.complexity if result.complexity in ("complex", "simple") else \
                complexity_router(profile, insight)
            stages = _sanitize_stages(result.stages, complexity, result.need_cleaning)

            plan = ExecutionPlan(
                need_cleaning=result.need_cleaning,
                complexity=complexity,
                stages=stages,
                planner_reasoning=result.planner_reasoning,
            )

            logger.info(
                f"planning_node 完成: complexity={complexity}, "
                f"need_cleaning={result.need_cleaning}, stages={stages}"
            )
            writer({
                "type": "planning_done",
                "complexity": complexity,
                "need_cleaning": result.need_cleaning,
                "stages": stages,
            })

        except Exception as e:
            logger.warning(f"planning_node LLM 调用失败，降级: {e}")
            writer({"type": "progress", "message": t('analysis.planning.execution_planning_degraded_rule_mode')})
            plan = build_execution_plan(profile, insight)

        return {"execution_plan": plan}

    return planning_node


# ============================================================
# 主管分派（接收外层评审 directive）—— 阶段 3
# ============================================================

def create_supervisor_dispatch(base_url: str = "", api_key: str = "", model: str = "gpt-4.1"):
    """返回主管分派路由函数（确定性，不调用 LLM）。

    读取：state["supervisor_directive"]（review_expert 产出的 {target, reason, suggestion}）、
          state["global_iteration"]
    返回：路由字符串 ∈ SUPERVISOR_TARGETS。

    全局迭代上限由 config.retry_config.max_global_iteration 控制，超限强制 "accept"。
    """
    from ...config import retry_config

    def supervisor_dispatch(state: dict) -> str:
        directive: dict = state.get("supervisor_directive") or {}
        global_iter: int = state.get("global_iteration", 0)

        # 全局迭代兜底：防 A→B→A 互踢
        if global_iter >= retry_config.max_global_iteration:
            logger.warning(
                f"supervisor: 全局迭代 {global_iter} 达上限 "
                f"{retry_config.max_global_iteration}，强制 accept"
            )
            return "accept"

        target = directive.get("target", "skill")
        if target not in SUPERVISOR_TARGETS:
            logger.warning(f"supervisor: 非法 target '{target}'，降级为 skill")
            target = "skill"

        logger.info(f"supervisor: 分派 → {target}（reason={directive.get('reason', '')[:60]}）")
        return target

    return supervisor_dispatch
