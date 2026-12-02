"""预览截图 LangGraph。与插入图平级、State 隔离，无 interrupt。

管线：prepare → shoot → review → save
  任一步填了 `error` 就短路到 save，走"不写 png"分支 —— 槽和 yaml 都不动。

★ 沙箱由本图**自己** new（见 agents/preview_agents 模块 docstring）：
  manager 是单槽位的，共用会把正在跑的分析沙箱删掉。
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from loguru import logger

from ..agents.preview_agents import create_shoot_node, prepare_node, save_node
from ..agents.shot_review import create_shot_review_node
from ..state import VizPreviewState


def after_prepare_router(state: dict) -> str:
    return "save" if state.get("error") else "shoot"


def after_shoot_router(state: dict) -> str:
    """拍不到就直接 save（save 里只发一条"没更新"，不碰磁盘）。"""
    return "save" if state.get("error") or not state.get("png_b64") else "review"


def create_viz_preview_graph(
    base_url: str = "",
    api_key: str = "",
    model: str = "gpt-4.1",
    *,
    daytona_api_key: str = "",
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model_name: str = "",
    sandbox_mgr=None,
    checkpointer=None,
):
    """独立预览图。

    sandbox_mgr 仅供测试注入假管理器；生产留空，由本函数自建专属 manager。
    vision_* 留空 → 评审降级为 unchecked，海报照样出。
    """
    if sandbox_mgr is None:
        from ...infra.sandbox import DaytonaSandboxManager
        sandbox_mgr = DaytonaSandboxManager(api_key=daytona_api_key)

    shoot = create_shoot_node(sandbox_mgr)
    review = create_shot_review_node(vision_base_url, vision_api_key, vision_model_name)

    g = StateGraph(VizPreviewState)
    g.add_node("prepare", prepare_node)
    g.add_node("shoot", shoot)
    g.add_node("review", review)
    g.add_node("save", save_node)

    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", after_prepare_router,
                            {"shoot": "shoot", "save": "save"})
    g.add_conditional_edges("shoot", after_shoot_router,
                            {"review": "review", "save": "save"})
    g.add_edge("review", "save")
    g.add_edge("save", END)

    logger.info("viz_preview: 子图已编译（prepare → shoot → review → save）")
    return g.compile(checkpointer=checkpointer)
