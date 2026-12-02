"""插入端 LangGraph。不挂分析 `/route`。

管线：
  validate（代码闸）→ classify（LLM，可桩）→ decide
    → 需对比：confirm（interrupt）→ finalize → emit
    → 无需：emit
  emit 调 apply_viz_command；reject 不调。
"""
from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from loguru import logger

from ..agents import (
    confirm_node,
    create_classify_node,
    decide_node,
    emit_node,
    finalize_node,
    validate_node,
)
from ..state import VizInsertState


def after_decide_router(state: dict) -> str:
    return "confirm" if state.get("needs_confirm") else "emit"


def create_viz_insert_graph(
    base_url: str = "",
    api_key: str = "",
    model: str = "gpt-4.1",
    *,
    checkpointer=None,
):
    """独立插入图。checkpointer 缺省 MemorySaver（本机 interrupt 需要）。"""
    classify = create_classify_node(base_url, api_key, model)

    g = StateGraph(VizInsertState)
    g.add_node("validate", validate_node)
    g.add_node("classify", classify)
    g.add_node("decide", decide_node)
    g.add_node("confirm", confirm_node)
    g.add_node("finalize", finalize_node)
    g.add_node("emit", emit_node)

    g.add_edge(START, "validate")
    g.add_edge("validate", "classify")
    g.add_edge("classify", "decide")
    g.add_conditional_edges("decide", after_decide_router,
                            {"confirm": "confirm", "emit": "emit"})
    g.add_edge("confirm", "finalize")
    g.add_edge("finalize", "emit")
    g.add_edge("emit", END)

    logger.info("viz_insert: 子图已编译（validate → classify → decide → [confirm] → emit）")
    return g.compile(checkpointer=checkpointer or MemorySaver())
