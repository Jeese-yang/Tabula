"""预测子图的 LangGraph 状态 —— 对齐 ann_agents/state.py 的 MiningState 风格。

total=False：所有字段可选，节点按需返回增量。
设计依据：README.md §八/§九。
"""
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages


class PredictState(TypedDict, total=False):
    """预测子图状态。

    与 MiningState 完全独立（字段无重叠），由父图包装节点驱动，实现隔离。
    """
    # ---- 输入 ----
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str
    file_path: str                    # 待预测的新数据（本地 Excel）
    file_name: str
    user_intent: str                  # 用户目标描述（供选模型时提取目标列线索）
    mentioned_target: str             # 用户话里提到的目标列（"预测客户等级"→"客户等级"）
    model_id: str                     # 用户显式指定的模型（可选；空则自动选）

    # ---- 选模型 ----
    candidates: list[dict]            # ModelCandidate 列表（打分后，降序）
    selected_model: dict              # 选中的 ModelRecord
    select_reason: str                # 选定理由（可读，进事件与结果说明）
    no_model: bool                    # 无可用模型 → 终止并建议先训练
    block_reason: str                 # 终止原因（透传前端）

    # ---- 输入校验 ----
    validation: dict                  # ValidationResult
    force_predict: bool               # 用户在 invalid_input 中断里选了"强行继续"

    # ---- 列映射（语义层，需 LLM + 用户确认）----
    column_mapping: dict              # {新数据列名: 模型期望列名}
    mapping_confirmed: bool           # 是否已确认（防重复中断）

    # ---- 预测结果 ----
    predict_result: dict              # inference.predict 的返回（含 align 报告）
    result_path: str                  # output/{tid}/predict/result.xlsx
    result_summary: dict              # 摘要（行数 / 预测分布 / 告警数）
    predict_error: str                # 失败原因（透传前端）
