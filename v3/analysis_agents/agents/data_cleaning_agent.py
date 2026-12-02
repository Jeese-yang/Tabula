"""数据清洗子智能体 — LangGraph 子图实现。

子图结构：plan_node → codegen_node → validate_node → fix_node（最多 2 次重试）
输入：data_profile + insight_report
输出：cleaning_code + cleaning_summary

完全替换原有 deepagent + data_cleaning.md 阶段。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

import ast
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, StateGraph
from loguru import logger
from pydantic import BaseModel, Field

from ...agents.models import CleaningPlan, CleaningStep, InsightReport


# ============================================================
# Pydantic 模型（with_structured_output）
# ============================================================

class CleaningStepModel(BaseModel):
    action: str = Field(
        description=t('analysis.data_cleaning.cleaning_action_fill_null_drop_duplicates_type')
    )
    target_columns: list[str] = Field(
        description=t('analysis.data_cleaning.target_column_names_must_come_from_the')
    )
    strategy: str = Field(
        description=t('analysis.data_cleaning.strategy_median_mode_drop_coerce_clip_ffill')
    )
    reason: str = Field(
        description=t('analysis.data_cleaning.why_this_strategy_was_chosen_in_one')
    )


class CleaningPlanModel(BaseModel):
    steps: list[CleaningStepModel] = Field(
        description=t('analysis.data_cleaning.cleaning_steps_in_execution_order')
    )
    rationale: str = Field(
        description=t('analysis.data_cleaning.rationale_for_the_overall_cleaning_strategy')
    )


# ============================================================
# 子图状态
# ============================================================

class DataCleaningState(TypedDict):
    """数据清洗子图内部状态"""
    # 输入
    data_profile: dict
    insight_report: InsightReport
    file_path: str
    sandbox_id: str
    # 内部
    cleaning_plan: CleaningPlan | None
    generated_code: str
    validation_errors: list[str]
    retry_count: int
    # 输出
    cleaning_code: str
    cleaning_summary: str


# ============================================================
# Prompt
# ============================================================

_PLAN_SYSTEM_PROMPT = load_prompt('cleaning_plan', 'system')

_PLAN_USER_TEMPLATE = load_prompt('cleaning_plan', 'user')

_CODEGEN_SYSTEM_PROMPT = load_prompt('cleaning_codegen', 'system')

_CODEGEN_USER_TEMPLATE = load_prompt('cleaning_codegen', 'user')

_FIX_SYSTEM_PROMPT = load_prompt('cleaning_fix', 'system')

_FIX_USER_TEMPLATE = load_prompt('cleaning_fix', 'user')


# ============================================================
# 辅助函数
# ============================================================

def _format_columns_detail(profile: dict) -> str:
    """格式化列详情"""
    lines = []
    for col in profile.get("columns", []):
        parts = [f"- {col['name']} ({col['dtype']})"]
        parts.append(t('analysis.data_cleaning.null_rate', v1=col['null_rate']))
        parts.append(t('analysis.data_cleaning.unique_values', v1=col['unique_count']))
        if "min" in col and col["min"] is not None:
            parts.append(t('analysis.data_cleaning.range', v1=col['min'], v2=col['max']))
        if "categories" in col:
            parts.append(t('analysis.data_cleaning.categories', v1=col['categories'][:6]))
        lines.append("  ".join(parts))
    return "\n".join(lines)


def _validate_code(code: str, data_profile: dict) -> list[str]:
    """验证生成的代码：AST 语法 + 列名合法性"""
    errors = []

    # 1. AST 语法检查
    try:
        ast.parse(code)
    except SyntaxError as e:
        errors.append(t('analysis.data_cleaning.syntax_error_line', v1=e.lineno, v2=e.msg))
        return errors  # 语法错误直接返回，无法做后续检查

    # 2. 列名引用检查（从代码中提取字符串字面量，对比真实列名）
    valid_cols = {c["name"] for c in data_profile.get("columns", [])}
    if not valid_cols:
        return errors

    # 提取 df["xxx"] 或 df['xxx'] 模式中的列名
    import re
    col_refs = set(re.findall(r'df\[\s*["\']([^"\']+)["\']\s*\]', code))
    # 也检查 .fillna() / .drop() 等方法中 subset 参数里的列名
    subset_refs = set(re.findall(r'subset\s*=\s*\[([^\]]+)\]', code))
    for subset_str in subset_refs:
        col_refs.update(re.findall(r'["\']([^"\']+)["\']', subset_str))

    invalid_cols = col_refs - valid_cols
    if invalid_cols:
        errors.append(
            t('analysis.data_cleaning.references_nonexistent_columns_available_columns', v1=sorted(invalid_cols), v2=sorted(valid_cols))
        )

    # 3. 基本完整性检查
    if "pd.read_excel" not in code and "read_excel" not in code:
        errors.append(t('analysis.data_cleaning.code_is_missing_a_data_loading_statement'))

    return errors


def _plan_to_summary(plan: CleaningPlan) -> str:
    """将 CleaningPlan 转为人类可读的摘要"""
    lines = [t('analysis.data_cleaning.cleaning_strategy', v1=plan['rationale'])]
    for i, step in enumerate(plan["steps"], 1):
        cols = ", ".join(step["target_columns"][:5])
        if len(step["target_columns"]) > 5:
            cols += t('analysis.data_cleaning.and_others_columns_total', v1=len(step['target_columns']))
        lines.append(f"  {i}. {step['action']}({step['strategy']}) → [{cols}]")
    return "\n".join(lines)


# ============================================================
# 子图工厂
# ============================================================

def create_data_cleaning_subgraph(
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1",
):
    """创建数据清洗子图，返回编译好的 LangGraph。"""

    plan_llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
    ).with_structured_output(CleaningPlanModel, method="function_calling", tool_choice="auto")

    gen_llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
    )

    # ---- 节点 ----

    def plan_node(state: DataCleaningState) -> dict:
        """LLM 分析数据特征，输出结构化清洗计划"""
        writer = get_stream_writer()
        profile = state.get("data_profile", {})
        insight = state.get("insight_report", {})

        writer({"type": "progress", "message": t('analysis.data_cleaning.planning_the_data_cleaning_strategy')})
        logger.info("data_cleaning_agent: 开始规划清洗策略")

        columns_detail = _format_columns_detail(profile)
        user_prompt = _PLAN_USER_TEMPLATE.format(
            file_name=profile.get("file_name", "unknown"),
            row_count=profile.get("row_count", 0),
            column_count=profile.get("column_count", 0),
            columns_detail=columns_detail,
            data_type=insight.get("data_type", t('analysis.data_cleaning.unknown')),
            has_null_issue=insight.get("has_null_issue", False),
            has_outlier_hint=insight.get("has_outlier_hint", False),
            time_column=insight.get("time_column") or t('analysis.data_cleaning.none'),
            analysis_notes=insight.get("analysis_notes", ""),
        )

        try:
            result: CleaningPlanModel = plan_llm.invoke([
                SystemMessage(content=_PLAN_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ])

            cleaning_plan = CleaningPlan(
                steps=[
                    CleaningStep(
                        action=s.action,
                        target_columns=s.target_columns,
                        strategy=s.strategy,
                        reason=s.reason,
                    )
                    for s in result.steps
                ],
                rationale=result.rationale,
            )

            logger.info(
                f"data_cleaning_agent: 清洗计划完成，{len(result.steps)} 步，"
                f"策略: {result.rationale[:60]}"
            )
            writer({
                "type": "progress",
                "message": t('analysis.data_cleaning.cleaning_strategy_ready_steps', v1=len(result.steps)),
            })

            return {"cleaning_plan": cleaning_plan}

        except Exception as e:
            logger.error(f"data_cleaning_agent: 清洗计划 LLM 调用失败: {e}")
            # 降级：生成最小可用计划
            fallback_plan = _fallback_plan(profile, insight)
            writer({"type": "progress", "message": t('analysis.data_cleaning.cleaning_planning_degraded_rule_mode')})
            return {"cleaning_plan": fallback_plan}

    def codegen_node(state: DataCleaningState) -> dict:
        """根据清洗计划生成 Python 代码"""
        writer = get_stream_writer()
        cleaning_plan = state.get("cleaning_plan")
        profile = state.get("data_profile", {})
        errors = state.get("validation_errors", [])

        writer({"type": "progress", "message": t('analysis.data_cleaning.generating_cleaning_code')})

        columns_list = [c["name"] for c in profile.get("columns", [])]

        # 首次生成 vs 修复重试
        if errors and state.get("generated_code"):
            # 修复模式
            messages = [
                SystemMessage(content=_FIX_SYSTEM_PROMPT),
                HumanMessage(content=_FIX_USER_TEMPLATE.format(
                    original_code=state["generated_code"],
                    errors="\n".join(f"- {e}" for e in errors),
                    columns_list=columns_list,
                )),
            ]
        else:
            # 首次生成
            import json
            plan_json = json.dumps(cleaning_plan, ensure_ascii=False, indent=2)
            messages = [
                SystemMessage(content=_CODEGEN_SYSTEM_PROMPT),
                HumanMessage(content=_CODEGEN_USER_TEMPLATE.format(
                    cleaning_plan_json=plan_json,
                    columns_list=columns_list,
                )),
            ]

        try:
            response = gen_llm.invoke(messages)
            code = response.content.strip()

            # 去除可能的 markdown 包裹
            if code.startswith("```python"):
                code = code[len("```python"):].strip()
            if code.startswith("```"):
                code = code[3:].strip()
            if code.endswith("```"):
                code = code[:-3].strip()

            logger.info(f"data_cleaning_agent: 代码生成完成 ({len(code)} 字符)")
            return {"generated_code": code, "validation_errors": []}

        except Exception as e:
            logger.error(f"data_cleaning_agent: 代码生成失败: {e}")
            return {"generated_code": "", "validation_errors": [t('analysis.data_cleaning.code_generation_failed', v1=str(e))]}

    def validate_node(state: DataCleaningState) -> dict:
        """验证生成的代码"""
        writer = get_stream_writer()
        code = state.get("generated_code", "")
        profile = state.get("data_profile", {})

        if not code:
            return {"validation_errors": [t('analysis.data_cleaning.code_is_empty')]}

        errors = _validate_code(code, profile)

        if errors:
            logger.warning(f"data_cleaning_agent: 验证失败: {errors}")
            writer({"type": "error", "message": t('analysis.data_cleaning.cleaning_code_validation_failed', v1=errors[0][:80])})
        else:
            logger.info("data_cleaning_agent: 代码验证通过")
            writer({"type": "progress", "message": t('analysis.data_cleaning.cleaning_code_passed_validation')})

            # 验证通过，设置输出
            cleaning_plan = state.get("cleaning_plan")
            summary = _plan_to_summary(cleaning_plan) if cleaning_plan else t('analysis.data_cleaning.data_cleaning_complete')

        return {
            "validation_errors": errors,
            "cleaning_code": code if not errors else "",
            "cleaning_summary": summary if not errors else "",
        }

    def fix_node(state: DataCleaningState) -> dict:
        """重试计数"""
        retry = state.get("retry_count", 0) + 1
        logger.info(f"data_cleaning_agent: 修复重试 {retry}/2")
        return {"retry_count": retry}

    # ---- 路由 ----

    def validate_router(state: DataCleaningState) -> str:
        errors = state.get("validation_errors", [])
        if not errors:
            return "valid"
        retry = state.get("retry_count", 0)
        if retry >= 2:
            logger.warning("data_cleaning_agent: 重试超限，接受当前代码")
            return "give_up"
        return "invalid"

    # ---- 构建子图 ----

    subgraph = StateGraph(DataCleaningState)
    subgraph.add_node("plan", plan_node)
    subgraph.add_node("codegen", codegen_node)
    subgraph.add_node("validate", validate_node)
    subgraph.add_node("fix", fix_node)

    subgraph.set_entry_point("plan")
    subgraph.add_edge("plan", "codegen")
    subgraph.add_edge("codegen", "validate")
    subgraph.add_conditional_edges(
        "validate",
        validate_router,
        {
            "valid": END,
            "give_up": END,
            "invalid": "fix",
        },
    )
    subgraph.add_edge("fix", "codegen")

    return subgraph.compile()


# ============================================================
# 降级计划（LLM 失败时的确定性规则）
# ============================================================

def _fallback_plan(profile: dict, insight: InsightReport) -> CleaningPlan:
    """确定性规则生成最小清洗计划"""
    columns = profile.get("columns", [])
    row_count = profile.get("row_count", 1) or 1
    steps: list[CleaningStep] = []

    # 时间列类型转换
    time_col = insight.get("time_column")
    if time_col:
        steps.append(CleaningStep(
            action="type_convert",
            target_columns=[time_col],
            strategy="coerce",
            reason=t('analysis.data_cleaning.ensure_the_time_column_has_datetime_type'),
        ))

    # 空值处理
    null_numeric = [
        c["name"] for c in columns
        if ("int" in c.get("dtype", "") or "float" in c.get("dtype", ""))
        and 0.05 < c.get("null_rate", 0) <= 0.3
    ]
    null_category = [
        c["name"] for c in columns
        if c.get("dtype") == "object"
        and 0.05 < c.get("null_rate", 0) <= 0.3
    ]
    high_null = [
        c["name"] for c in columns
        if c.get("null_rate", 0) > 0.3
        and c.get("unique_count", 0) < row_count * 0.8
    ]

    if high_null:
        steps.append(CleaningStep(
            action="drop_column",
            target_columns=high_null,
            strategy="drop",
            reason=t('analysis.data_cleaning.null_rate_too_high_insufficient_information'),
        ))
    if null_numeric:
        steps.append(CleaningStep(
            action="fill_null",
            target_columns=null_numeric,
            strategy="median",
            reason=t('analysis.data_cleaning.fill_numeric_columns_with_their_median'),
        ))
    if null_category:
        steps.append(CleaningStep(
            action="fill_null",
            target_columns=null_category,
            strategy="mode",
            reason=t('analysis.data_cleaning.fill_categorical_columns_with_their_mode'),
        ))

    # 去重
    steps.append(CleaningStep(
        action="drop_duplicates",
        target_columns=[],
        strategy="none",
        reason=t('analysis.data_cleaning.remove_fully_duplicate_rows'),
    ))

    return CleaningPlan(
        steps=steps,
        rationale=t('analysis.data_cleaning.fallback_mode_minimal_cleaning_plan_generated_using'),
    )
