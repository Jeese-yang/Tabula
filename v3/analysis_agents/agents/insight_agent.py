"""数据洞察节点 — 理解数据特征，输出结构化 InsightReport。

纯分析节点，不决定图表类型和布局，只做数据理解。
使用 with_structured_output 保证输出格式，失败时降级返回保守默认值。
"""
from __future__ import annotations

from v3.infra.i18n import get_lang, t
from v3.analysis_agents.prompts import load_prompt

import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field

from ...infra.streaming import stream_think
from ...agents.models import InsightReport


# ============================================================
# Pydantic 模型（with_structured_output 需要 BaseModel）
# ============================================================

class InsightReportModel(BaseModel):
    """with_structured_output 使用的 Pydantic 模型"""
    data_type: str = Field(
        description=t('analysis.insight.overall_data_type_time_series_category_comparison')
    )
    key_dimensions: list[str] = Field(
        description=t('analysis.insight.recommended_primary_analysis_dimensions_use_actual_column')
    )
    key_metrics: list[str] = Field(
        description=t('analysis.insight.recommended_core_metric_columns_numeric_use_actual')
    )
    time_column: str | None = Field(
        description=t('analysis.insight.identified_time_column_name_or_null_when')
    )
    has_null_issue: bool = Field(
        description=t('analysis.insight.whether_there_is_a_significant_null_value')
    )
    has_outlier_hint: bool = Field(
        description=t('analysis.insight.whether_potential_outliers_exist_based_on_min')
    )
    has_anomaly: bool = Field(
        description=t('analysis.insight.whether_obvious_anomalous_patterns_exist_such_as')
    )
    recommended_analyses: list[str] = Field(
        description=(
            t('analysis.insight.recommended_analysis_types_selected_from_trend_analysis')
        )
    )
    requires_custom_layout: bool = Field(
        description=(
            t('analysis.insight.whether_a_custom_layout_is_needed_true')
        )
    )
    analysis_notes: str = Field(
        description=t('analysis.insight.additional_notes_on_data_context_distinctive_features')
    )


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('insight', 'system')

_USER_PROMPT_TEMPLATE = load_prompt('insight', 'user')


def _format_columns_detail(profile: dict) -> str:
    """将 data_profile 的 columns 列表格式化为 LLM 易读的文本"""
    lines = []
    for col in profile.get("columns", []):
        parts = [f"- {col['name']} ({col['dtype']})"]
        parts.append(t('analysis.data_cleaning.null_rate', v1=col['null_rate']))
        parts.append(t('analysis.data_cleaning.unique_values', v1=col['unique_count']))

        if "min" in col and col["min"] is not None:
            parts.append(t('analysis.data_cleaning.range', v1=col['min'], v2=col['max']))
        if "categories" in col:
            cats = col["categories"][:8]
            parts.append(t('analysis.data_cleaning.categories', v1=cats))
        if col.get("sample_values"):
            parts.append(t('analysis.insight.samples', v1=col['sample_values'][:3]))

        lines.append("  ".join(parts))
    return "\n".join(lines)


# ============================================================
# 降级默认值
# ============================================================

def _default_insight(profile: dict) -> InsightReport:
    """LLM 调用失败时的保守降级，基于确定性规则生成最小可用 InsightReport"""
    columns = profile.get("columns", [])
    numeric_cols = [c["name"] for c in columns if "int" in c["dtype"] or "float" in c["dtype"]]
    cat_cols = [c["name"] for c in columns if c["dtype"] == "object" and c["unique_count"] <= 30]
    time_cols = [c["name"] for c in columns if "datetime" in c["dtype"]]

    has_null = any(c["null_rate"] > 0.05 for c in columns)
    analyses = []
    if time_cols:
        analyses.append(t('analysis.insight.trend_analysis'))
    if cat_cols:
        analyses.append(t('analysis.insight.category_comparison'))
    if len(numeric_cols) >= 2:
        analyses.append(t('analysis.insight.correlation_analysis'))
    analyses.append(t('analysis.insight.distribution_analysis'))

    return InsightReport(
        data_type=t('analysis.insight.mixed'),
        key_dimensions=cat_cols[:2],
        key_metrics=numeric_cols[:3],
        time_column=time_cols[0] if time_cols else None,
        has_null_issue=has_null,
        has_outlier_hint=False,
        has_anomaly=False,
        recommended_analyses=analyses,
        requires_custom_layout=len(numeric_cols) >= 4 or len(analyses) >= 3,
        analysis_notes=t('analysis.insight.insight_node_degraded_basic_insights_generated_using'),
    )


_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")


def _guard_english_insight(insight: InsightReport, profile: dict) -> None:
    """Keep Chinese prose out of English output, allowing exact workbook references."""
    if get_lang() != "en":
        return

    if _HAN.search(insight["data_type"]):
        insight["data_type"] = t('analysis.insight.mixed')

    analyses = insight["recommended_analyses"]
    localized = [analysis for analysis in analyses if not _HAN.search(analysis)]
    if len(localized) != len(analyses):
        insight["recommended_analyses"] = localized or _default_insight(profile)["recommended_analyses"]

    notes = insight["analysis_notes"]
    if not _HAN.search(notes):
        return

    literals = {profile.get("file_name", "")}
    for column in profile.get("columns", []):
        literals.add(column["name"])
        literals.update(column.get("categories", []))
        literals.update(column.get("sample_values", []))
    for row in profile.get("sample_rows", []):
        literals.update(value for value in row.values() if isinstance(value, str))

    prose = notes
    for literal in sorted((value for value in literals if _HAN.search(value)), key=len, reverse=True):
        prose = prose.replace(literal, " ")
    if _HAN.search(prose) or not re.search(r"[A-Za-z]", prose):
        logger.warning("insight_node: analysis_notes contained non-English prose; using profile summary")
        insight["analysis_notes"] = t('analysis.insight.notes_language_fallback',
                                      rows=profile.get("row_count", 0),
                                      columns=profile.get("column_count", 0))


# ============================================================
# 节点工厂
# ============================================================

def create_insight_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回一个可直接挂到 LangGraph 图上的节点函数。

    节点签名：(state: dict) -> dict
    读取 state["data_profile"]，写入 state["insight_report"]。
    """
    llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
        timeout=120,
    ).with_structured_output(InsightReportModel, method="function_calling", tool_choice="auto")

    # async：为了用 stream_think 流式吐 analysis_notes（asyncio.sleep 让出事件循环，不阻塞并发）。
    async def insight_node(state: dict) -> dict:
        writer = get_stream_writer()
        profile: dict = state.get("data_profile", {})

        writer({"type": "progress", "message": t('analysis.insight.analyzing_data_characteristics')})
        logger.info("insight_node 开始运行")

        columns_detail = _format_columns_detail(profile)
        user_prompt = _USER_PROMPT_TEMPLATE.format(
            file_name=profile.get("file_name", "unknown"),
            row_count=profile.get("row_count", 0),
            column_count=profile.get("column_count", 0),
            columns_detail=columns_detail,
            sample_rows=str(profile.get("sample_rows", []))[:800],
        )

        try:
            import asyncio
            result: InsightReportModel = await asyncio.to_thread(
                llm.invoke,
                [
                    SystemMessage(content=_SYSTEM_PROMPT),
                    HumanMessage(content=user_prompt),
                ],
            )

            insight: InsightReport = InsightReport(
                data_type=result.data_type,
                key_dimensions=result.key_dimensions,
                key_metrics=result.key_metrics,
                time_column=result.time_column,
                has_null_issue=result.has_null_issue,
                has_outlier_hint=result.has_outlier_hint,
                has_anomaly=result.has_anomaly,
                recommended_analyses=result.recommended_analyses,
                requires_custom_layout=result.requires_custom_layout,
                analysis_notes=result.analysis_notes,
            )
            _guard_english_insight(insight, profile)

            logger.info(
                f"insight_node 完成: type={insight['data_type']}, "
                f"custom_layout={insight['requires_custom_layout']}, "
                f"analyses={insight['recommended_analyses']}"
            )
            # 流式吐"对这份数据的理解"（analysis_notes 是模型对数据背景/侧重点的自然语言说明），
            # 内容来自结构化输出，这里只做打字机观感，让用户看到"模型怎么看这份数据"。
            await stream_think(writer, insight.get("analysis_notes", ""), stage="insight")
            writer({
                "type": "insight_done",
                "data_type": insight["data_type"],
                "recommended_analyses": insight["recommended_analyses"],
            })

        except Exception as e:
            logger.warning(f"insight_node LLM 调用失败，降级: {e}")
            writer({"type": "progress", "message": t('analysis.insight.data_insights_degraded_rule_mode')})
            insight = _default_insight(profile)

        return {"insight_report": insight}

    return insight_node
