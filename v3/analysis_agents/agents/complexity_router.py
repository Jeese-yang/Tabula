"""复杂度路由器 — 确定性规则，不使用 LLM。

根据 data_profile + InsightReport 判断数据复杂度，
返回 "complex"（激活 UI 设计子智能体）或 "simple"（走默认布局）。
"""
from __future__ import annotations

from loguru import logger

from ...agents.models import InsightReport


def complexity_router(data_profile: dict, insight_report: InsightReport) -> str:
    """确定性复杂度判断，返回 'complex' 或 'simple'。

    复杂条件（满足任一即为 complex）：
    - 列数 > 12
    - 数值列 >= 3 且 分类列（基数 2-30）>= 2
    - 存在时间列 且 数值列 >= 3（时序多维需要定制布局）
    - insight_report.has_anomaly = True
    - insight_report.requires_custom_layout = True（LLM 判断）
    - recommended_analyses 种数 >= 3
    """
    columns = data_profile.get("columns", [])
    col_count = data_profile.get("column_count", len(columns))

    row_count = data_profile.get("row_count", 1) or 1

    # 排除高基数标识列（unique_count 超过行数 80% 的整数列视为 ID，不参与复杂度判断）
    num_numeric = sum(
        1 for c in columns
        if ("int" in c.get("dtype", "") or "float" in c.get("dtype", ""))
        and c.get("unique_count", 0) < row_count * 0.8
    )
    num_category = sum(
        1 for c in columns
        if c.get("dtype") == "object" and 2 <= c.get("unique_count", 0) <= 30
    )
    has_datetime = any("datetime" in c.get("dtype", "") for c in columns)

    reasons = []

    if col_count > 12:
        reasons.append(f"列数={col_count} > 12")
    if num_numeric >= 3 and num_category >= 2:
        reasons.append(f"数值列={num_numeric} 且 分类列={num_category}")
    if has_datetime and num_numeric >= 3:
        reasons.append(f"时序+多数值列(数值列={num_numeric})")
    if insight_report.get("has_anomaly"):
        reasons.append("LLM 发现异常模式")
    if insight_report.get("requires_custom_layout"):
        reasons.append("LLM 建议定制布局")
    if len(insight_report.get("recommended_analyses", [])) >= 3:
        reasons.append(f"推荐分析种数={len(insight_report['recommended_analyses'])}")

    if reasons:
        logger.info(f"complexity_router → complex，原因: {'; '.join(reasons)}")
        return "complex"

    logger.info("complexity_router → simple")
    return "simple"
