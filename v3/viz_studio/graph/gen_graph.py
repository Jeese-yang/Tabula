"""生成 skill LangGraph。只产 md，不写 yaml。

管线：see → pick → write
  see：有图且没有文字 → 视觉模型看图产出一句意图；有文字则跳过看图。
  pick / write 与刀 3 相同。HTTP 拿到 draft_md 再 invoke 插入图。
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from loguru import logger

from ..agents.gen_agents import create_write_node, pick_node
from ..agents.see_chart import create_see_node
from ..state import VizGenState


def after_see_router(state: dict) -> str:
    return "end" if state.get("error") else "pick"


def create_viz_gen_graph(
    base_url: str = "",
    api_key: str = "",
    model: str = "gpt-4.1",
    *,
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model_name: str = "",
    checkpointer=None,
):
    """独立生成图。vision_* 留空 → 纯文字仍可用；只传图会报「未配置视觉模型」。"""
    see = create_see_node(vision_base_url, vision_api_key, vision_model_name)
    write = create_write_node(base_url, api_key, model)

    g = StateGraph(VizGenState)
    g.add_node("see", see)
    g.add_node("pick", pick_node)
    g.add_node("write", write)
    g.add_edge(START, "see")
    g.add_conditional_edges("see", after_see_router, {"pick": "pick", "end": END})
    g.add_edge("pick", "write")
    g.add_edge("write", END)

    has_vision = bool(vision_base_url and vision_api_key and vision_model_name)
    logger.info(f"viz_gen: 子图已编译（see → pick → write；看图={'开' if has_vision else '关'}）")
    return g.compile(checkpointer=checkpointer)
