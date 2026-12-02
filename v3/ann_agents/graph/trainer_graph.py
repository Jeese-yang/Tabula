"""ANN 训练主图 —— 组装数据挖掘子系统的端到端管线（里程碑 M5）。

管线（见 docs_开发日志/模型训练智能体.md §3）：
  data_profiling → mining_insight →（可建模？否则 END）→ confirm_target
    → model_select（10-21：选一种模型）→ mining_planning → skill_select
    → [preprocessing_codegen]?（needs_preprocessing）
    → train_codegen → inner_review →（不过回 train_codegen，超限强制放行）
    → sandbox_train →（报错回 train_codegen）
    → outer_review →（达标 memory 交付 / 不达标 optimize_dispatch）
    → optimize_dispatch →（should_retrain 回 train_codegen / 否则 memory）
    → memory → END

死循环兜底：code_retry（内评审/训练报错）、optimize_iteration + global_iteration
（优化回路），均在节点内计数并在超限时强制放行/交付。

暂不接入主智能体（v3/main.py）。独立入口：create_ann_trainer_agent(...).invoke({...})。
"""
from __future__ import annotations

from v3.infra.i18n import t

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from loguru import logger

from ..state import MiningState
from ..config import mining_config
from ...infra.sandbox import DaytonaSandboxManager, SANDBOX_DATA_DIR
from ...infra.data_profiler import profile_excel

from ..agents.mining_insight_agent import (
    create_mining_insight_node, create_confirm_target_node,
)
from ..agents.mining_planning_agent import create_mining_planning_node
from ..agents.skill_select import create_skill_select_node
# 10-21：一次任务选一种模型（确定性，不打断），见 docs_开发日志/10.21多模型训练设计.md 第六节
from ..agents.model_select import create_model_select_node
from ..agents.train_codegen import (
    create_preprocessing_codegen_node, create_train_codegen_node,
)
from ..agents.inner_review import create_inner_review_node
from ..agents.sandbox_train import create_sandbox_train_node
from ..agents.outer_review import create_outer_review_node
from ..agents.optimize_dispatch import create_optimize_dispatch_node
# 决策B：skill_fix 节点 —— 代码反复执行失败（疑似 skill 模板 bug）时，traceback 驱动修复。
from ..agents.skill_rewrite import create_skill_fix_node
from ..agents.mining_memory import create_mining_memory_node


def create_ann_trainer_agent(
    base_url: str, api_key: str, daytona_api_key: str, model: str = "gpt-4.1",
    vision_base_url: str = "", vision_api_key: str = "", vision_model_name: str = "",
):
    """构建并编译 ANN 训练主图。

    独立可跑：invoke({"thread_id","file_path","user_intent","target_column"?}).
    """
    sandbox_mgr = DaytonaSandboxManager(api_key=daytona_api_key)

    # ---- 节点实例 ----
    mining_insight = create_mining_insight_node(base_url, api_key, model)
    mining_planning = create_mining_planning_node(base_url, api_key, model)
    skill_select = create_skill_select_node()
    model_select = create_model_select_node()
    preprocessing_codegen = create_preprocessing_codegen_node(base_url, api_key, model)
    train_codegen = create_train_codegen_node(base_url, api_key, model)
    inner_review = create_inner_review_node()
    sandbox_train = create_sandbox_train_node(sandbox_mgr)
    outer_review = create_outer_review_node(
        base_url, api_key, model,
        vision_base_url=vision_base_url, vision_api_key=vision_api_key,
        vision_model=vision_model_name,
    )
    optimize_dispatch = create_optimize_dispatch_node()
    skill_fix = create_skill_fix_node(base_url, api_key, model)
    confirm_target = create_confirm_target_node()
    mining_memory = create_mining_memory_node()
    # 教训 wiki T07：memory 之后写 hit/relapse 反馈 + 编译本任务事件（失败只告警）
    from ...lesson_wiki.feedback import wrap_memory_node
    mining_memory = wrap_memory_node(mining_memory, intent="mining")
    # 教训 wiki T12：train_codegen 决策点的供给 —— 内评审 / 沙箱打回的错误类别累积进 state
    from ...lesson_wiki.harvest.mining import wrap_inner_review, wrap_sandbox_train
    inner_review = wrap_inner_review(inner_review)
    sandbox_train = wrap_sandbox_train(sandbox_train)

    # ---- 入口节点：建沙箱 + 数据画像 ----
    def data_profiling_node(state: MiningState) -> dict:
        writer = get_stream_writer()
        thread_id = state.get("thread_id", "default")
        logger.configure(extra={"thread_id": thread_id})
        writer({"type": "progress", "message": t('mining.trainer_graph.creating_the_sandbox_environment')})
        sandbox_id = sandbox_mgr.create_sandbox(thread_id, with_ml=True)
        writer({"type": "progress", "message": t('mining.trainer_graph.uploading_data_and_profiling')})
        sandbox_mgr.upload_file(state["file_path"], f"{SANDBOX_DATA_DIR}/input.xlsx")
        profile = profile_excel(state["file_path"])
        logger.info(f"data_profiling: {profile['row_count']}行 x {profile['column_count']}列")
        return {"data_profile": profile, "sandbox_id": sandbox_id}

    # ---- 终止节点：不可建模（逃生口）----
    # 现阶段不发特殊 blocked 信号，按普通进度收尾、让流正常走到 done；
    # 后续改用 LangGraph interrupt 做成真正的中断交互再单独区分事件类型。
    def block_node(state: MiningState) -> dict:
        writer = get_stream_writer()
        reason = state.get("block_reason", t('mining.trainer_graph.the_data_does_not_support_modeling'))
        writer({"type": "progress", "message": t('mining.trainer_graph.training_stopped', v1=reason)})
        logger.warning(f"ann_trainer: 终止 — {reason}")
        try:
            sandbox_mgr.cleanup()
        except Exception:
            pass
        return {}

    # ---- 交付后清理沙箱 ----
    def finalize_node(state: MiningState) -> dict:
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('mining.trainer_graph.delivering_the_model_asset_package_and_cleaning')})
        try:
            sandbox_mgr.cleanup()
        except Exception as e:
            logger.warning(f"finalize: 沙箱清理失败: {e}")
        return {}

    # ==================== 条件路由 ====================

    def gate_router(state: MiningState) -> str:
        """可建模性门控：可建模 → 去确认标签列；不可建模 → 终止。"""
        return "proceed" if state.get("can_model") else "block"

    def after_confirm_router(state: MiningState) -> str:
        """标签确认后：用户改列若导致不可建模（规则重算判定）→ 终止；否则进规划。"""
        return "proceed" if state.get("can_model") else "block"

    def preprocessing_router(state: MiningState) -> str:
        """按 needs_preprocessing 决定是否先生成预处理代码。"""
        needs_prep = state.get("mining_insight", {}).get("needs_preprocessing")
        return "preprocess" if needs_prep and state.get("model_kind") != "catboost" else "skip"

    def after_inner_review_router(state: MiningState) -> str:
        """内评审：通过→训练；不过→按错误来源回对应 codegen 重生成；超限→强制放行。

        关键修复(2026-07-29)：过去 retry 一律回 train_codegen 只重生成训练代码，若错误
        在【预处理代码】(如首行 unexpected indent)则永远修不掉→死循环直到超限。故按
        inner_review_issues 的 [预处理代码]/[训练代码] 前缀分流：预处理错回 preprocessing_codegen，
        否则回 train_codegen。预处理与训练都错时优先修预处理(训练依赖其输出)。
        """
        if state.get("inner_review_passed"):
            return "pass"
        if state.get("code_retry", 0) >= mining_config.max_code_retry:
            logger.warning("inner_review: 代码重试超限，强制进入训练（带已知问题）")
            return "force"
        issues = state.get("inner_review_issues", []) or []
        if any(t('mining.trainer_graph.preprocessing_code') in str(i) for i in issues):
            logger.warning("inner_review: 预处理代码有误，回 preprocessing_codegen 重生成")
            return "retry_prep"
        return "retry"

    def after_train_router(state: MiningState) -> str:
        """训练执行：报错→回 codegen 重生成；超 code_retry 且未修过 skill→先修 skill 模板
        （决策B，反复同错疑似模板级 bug）；已修过仍崩→转外评审兜底；成功→外评审。"""
        if state.get("sandbox_dead"):
            # 10-22：沙箱卡死 / 模型取不回 —— 不是代码问题，重试和修 skill 只会白耗、修出坏变体
            logger.warning("sandbox_train: 沙箱不可用，跳过重试与 skill 修复，交付已有最优")
            return "deliver"
        if state.get("train_error"):
            if state.get("code_retry", 0) >= mining_config.max_code_retry:
                if not state.get("skill_fixed"):
                    logger.warning("sandbox_train: 代码反复失败，疑似 skill 模板 bug，尝试修复 skill")
                    return "skill_fix"
                logger.warning("sandbox_train: 训练反复报错超限（含 skill 修复后），转交付评审兜底")
                return "review"
            return "retry"
        return "review"

    def after_outer_review_router(state: MiningState) -> str:
        """外评审：达标→交付；不达标→优化分派。"""
        return "accept" if state.get("passed") else "optimize"

    def after_optimize_router(state: MiningState) -> str:
        """优化分派：should_retrain 时按 retrain_target 分派到对应重训入口；否则→交付。

        融合优化循环（决策A，见 分级优化设计.txt §10）：
          常规 plan 优化（超参/结构，原 skill 重训）→ train_codegen；
          停滞后升级特征工程 → preprocessing_codegen（重跑预处理 + 全量重训）。
        （skill_rewrite 已退出常规循环，其能力留给决策B 的"内评审后 skill 修复"。）
        """
        if not state.get("should_retrain"):
            return "accept"
        if state.get("retrain_target") == "preprocessing_codegen":
            return "preprocess"      # 特征工程：重跑预处理
        return "codegen"             # 常规 plan 优化

    # ==================== 组装 ====================

    g = StateGraph(MiningState)
    g.add_node("data_profiling", data_profiling_node)
    g.add_node("mining_insight", mining_insight)
    g.add_node("confirm_target", confirm_target)
    g.add_node("block", block_node)
    g.add_node("model_select", model_select)
    g.add_node("mining_planning", mining_planning)
    g.add_node("skill_select", skill_select)
    g.add_node("preprocessing_codegen", preprocessing_codegen)
    g.add_node("train_codegen", train_codegen)
    g.add_node("inner_review", inner_review)
    g.add_node("sandbox_train", sandbox_train)
    g.add_node("outer_review", outer_review)
    g.add_node("optimize_dispatch", optimize_dispatch)
    g.add_node("skill_fix", skill_fix)
    g.add_node("memory", mining_memory)
    g.add_node("finalize", finalize_node)

    g.add_edge(START, "data_profiling")
    g.add_edge("data_profiling", "mining_insight")
    # 可建模 → 确认标签列（interrupt 交互）；不可建模 → 终止
    g.add_conditional_edges("mining_insight", gate_router,
                            {"proceed": "confirm_target", "block": "block"})
    # 确认后：正常 → 规划；用户改列导致不可建模 → 终止
    g.add_conditional_edges("confirm_target", after_confirm_router,
                            {"proceed": "model_select", "block": "block"})
    g.add_edge("model_select", "mining_planning")
    g.add_edge("block", END)
    g.add_edge("mining_planning", "skill_select")
    g.add_conditional_edges("skill_select", preprocessing_router,
                            {"preprocess": "preprocessing_codegen", "skip": "train_codegen"})
    g.add_edge("preprocessing_codegen", "train_codegen")
    g.add_edge("train_codegen", "inner_review")
    g.add_conditional_edges("inner_review", after_inner_review_router,
                            {"pass": "sandbox_train", "force": "sandbox_train",
                             "retry": "train_codegen", "retry_prep": "preprocessing_codegen"})
    g.add_conditional_edges("sandbox_train", after_train_router,
                            {"review": "outer_review", "retry": "train_codegen",
                             "skill_fix": "skill_fix", "deliver": "memory"})
    # 决策B：skill 修复后回 train_codegen，用修复变体重新生成训练代码
    g.add_edge("skill_fix", "train_codegen")
    g.add_conditional_edges("outer_review", after_outer_review_router,
                            {"accept": "memory", "optimize": "optimize_dispatch"})
    g.add_conditional_edges("optimize_dispatch", after_optimize_router,
                            {"codegen": "train_codegen",
                             "preprocess": "preprocessing_codegen",
                             "accept": "memory"})
    g.add_edge("memory", "finalize")
    g.add_edge("finalize", END)

    return g.compile(checkpointer=MemorySaver())
