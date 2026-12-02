"""预测主图 —— 薄外壳，把确定性推理内核串成可交互的流程。

管线：
  select_model →（无可用模型？END）
    → validate →（用户选 retry / 读文件失败？END）
    → run_predict → END

三个 interrupt 都在节点内部发起（复用已跑通的 missing_target 机制）：
  select_model  → pick_model（多候选分不清）
  validate      → invalid_input（校验硬错误）
  （confirm_mapping 留到二期：语义列映射需要 LLM，当前先靠精确列名匹配 + 校验告警）

为什么图这么薄：推理本身是确定性纯函数（inference.py），图只负责"需要问用户的地方
停下来问"。把确定性逻辑放进节点会让它没法单测，所以节点只做编排与 IO。
"""
from __future__ import annotations

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from loguru import logger

from ..state import PredictState
from ..agents.select_model import create_select_model_node
from ..agents.validate_input import create_validate_node
from ..agents.run_predict import create_run_predict_node


def create_predict_agent():
    """编译预测子图。

    无需 LLM 参数 —— 当前全流程确定性。二期加 confirm_mapping（语义列映射）时
    再按需传入 base_url/api_key/model，与其他子图签名保持一致。
    """
    g = StateGraph(PredictState)
    g.add_node("select_model", create_select_model_node())
    g.add_node("validate", create_validate_node())
    g.add_node("run_predict", create_run_predict_node())

    g.add_edge(START, "select_model")
    g.add_conditional_edges("select_model", _after_select,
                            {"validate": "validate", "end": END})
    g.add_conditional_edges("validate", _after_validate,
                            {"run_predict": "run_predict", "end": END})
    g.add_edge("run_predict", END)

    logger.info("predict_agent: 子图已编译（select_model → validate → run_predict）")
    return g.compile(checkpointer=MemorySaver())


def _after_select(state: dict) -> str:
    """无可用模型 → 终止（报告原因，建议先训练）。"""
    if state.get("no_model") or not state.get("selected_model"):
        return "end"
    return "validate"


def _after_validate(state: dict) -> str:
    """校验失败且用户没选强行继续 → 终止。

    注意判据是 predict_error（validate_node 在用户选 retry 或读文件失败时写它），
    不是 validation.ok —— 因为 ok=False 但用户选了 force 时应当继续。
    """
    if state.get("predict_error"):
        return "end"
    return "run_predict"
