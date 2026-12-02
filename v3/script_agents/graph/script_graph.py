"""脚本生成主图 —— 组装脚本子系统的端到端管线（S2）。

管线（README §二）：
  data_profiling → pick_sheet（多 sheet 时 interrupt，2026-09-28）
    → script_intake → confirm_spec（interrupt）
    →（revise 回 script_intake）
    → script_plan → script_skill_gen → script_codegen
    → static_review →（不过：危险调用则硬终止 / 其余回 codegen）
    → sandbox_verify →（不过回 codegen）
    → script_review →（打回回 codegen / 通过或降级进 deliver）
    → deliver → script_memory → finalize → END

三处回边与升级（README §六）：
  code_retry   超限且未 skill_revised → script_skill_gen 出 _v2、计数归零
  review_retry 超限且未 skill_revised → 同上
  已重生成过仍不过 → 按失败性质分流：
      static_review 始终不过（危险调用）→ 硬终止，绝不交付
      仅评审质量不过（脚本能跑）        → 降级交付 + 留痕

★ deliver 节点在 S3 实现。本文件用一个占位节点保证图能编译、能端到端跑通，
  占位节点只写 deliver_result 的骨架，不做真正的 zip 组装。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from loguru import logger

from langgraph.types import interrupt

from ...infra.data_profiler import profile_excel
from ...infra.sandbox import DaytonaSandboxManager
from .._util import safe_stream_writer
from ..config import script_config
from ..sheet_pick import (
    build_pick_payload, recommend_sheet, resolve_sheet_answer, scan_sheets,
)
from ..state import ScriptState

from ..agents.script_intake import (
    create_confirm_spec_node, create_script_intake_node,
)
from ..agents.script_plan import create_script_plan_node
from ..agents.script_skill_gen import create_script_skill_gen_node
from ..agents.script_codegen import create_script_codegen_node
from ..agents.static_review import create_static_review_node
from ..agents.sandbox_verify import create_sandbox_verify_node
from ..agents.script_review import create_script_review_node
from ..agents.deliver import create_deliver_node
from ..agents.script_memory import create_script_memory_node


# ============================================================
# 条件路由（★ 模块级纯函数，不是闭包）
# ============================================================
# 放在模块级而不是 create_script_agent 内部，是为了 **verify_s2 能直接测**：
# 这几个函数是 S2 里风险最高的部分 —— 它们决定"重试 / 升级 skill / 硬终止 / 降级交付"，
# 判错的后果分两头都很重：
#   放行了危险脚本 = 安全事故；该降级时却终止 = 用户白等一场空手而归。
# 写成闭包就只能靠端到端跑真机才碰得到，而真机跑一次要 LLM + 沙箱、还不好造边界条件。
# 纯函数（state dict → 字符串）可以穷举全部组合，一次跑完。

def after_confirm_router(state: dict) -> str:
    """需求确认后：确认 → 规划；要修正 → 回 intake 重新结构化。"""
    return "proceed" if state.get("spec_confirmed") else "revise"


def should_upgrade_skill(state: dict) -> bool:
    """是否该重生成 skill（README §六）。

    条件：任一计数器超限 **且** 本次还没重生成过。
    一次性是刻意的 —— 避免"改 skill → 还是错 → 再改 skill"的无限升级。
    """
    if state.get("skill_revised"):
        return False
    return (state.get("code_retry", 0) >= script_config.max_code_retry
            or state.get("review_retry", 0) >= script_config.max_review_retry)


def global_exhausted(state: dict) -> bool:
    """全局迭代兜底：防节点间互踢。"""
    return state.get("global_iteration", 0) >= script_config.max_global_iteration


def after_codegen_router(state: dict) -> str:
    """代码生成后：服务故障 → 终止；正常 → 静态检查。

    ★ 为什么要有这一步（2026-08-06 真机）：上游 API 连续 502/503 时 codegen
      一行代码都没生成，而"空代码"进 static_review 会被判成 syntax 错误 ——
      流程于是去修一个不存在的代码问题（retry → 重生成 skill → 全局迭代耗尽），
      白烧四轮、最终无产出，且报给用户的原因（语法不通过）与真实原因无关。

      与 after_verify_router 的环境故障分支是同一个判断：
      **不是脚本的问题，就不要拿脚本去顶。**
    """
    if state.get("blocked"):
        return "block"
    return "static"


def after_static_router(state: dict) -> str:
    """静态检查后的四向分流。

    ★ 危险调用与"没写好"必须分开处理（README §六）：
      前者是安全闸，反复不过就硬终止；后者是可修问题，回 codegen。
    """
    if state.get("static_passed"):
        return "verify"

    result = state.get("static_result") or {}
    has_dangerous = result.get("has_dangerous", False)

    # 危险调用 + 已经重生成过 skill 仍拦不住 → 硬终止（绝不交付）
    if has_dangerous and (state.get("skill_revised") or global_exhausted(state)):
        return "block"
    if should_upgrade_skill(state):
        return "skill_gen"
    if global_exhausted(state):
        # 全局兜底：非危险问题也修不好 → 走验证/评审让它们判。
        # 不直接 block，因为"缺 argparse"这类问题交付出去是"不好用"而不是"不安全"，
        # 值不值得交由评审/用户决定。
        # ★ 但危险调用永远不会走到这一支（上面那个 if 已经拦了 has_dangerous +
        #   global_exhausted 的组合），所以这里放行的一定不含安全问题。
        logger.warning("static_review 反复不过且全局迭代耗尽，转沙箱验证兜底")
        return "verify"
    return "retry"


def has_result(state: dict) -> bool:
    """★ 交付闸（2026-09-28）：是否有一张【通过确定性核对】的结果表。

    本子系统的产品是结果 Excel。没有它，其余一切（评审通过、脚本能跑）都不构成交付。
    同时查 verify_passed 与 result_files 两样：只看其一，都有一条路能漏过去
    （verify_passed 真但产物没取回 / 上一轮残留的 result_files）。
    """
    return bool(state.get("verify_passed")) and len(state.get("result_files") or {}) == 1


def after_verify_router(state: dict) -> str:
    """沙箱验证后：过 → 评审；不过 → 重试 / 升级 skill / 终止。

    ★ 2026-09-28 删掉了"全局耗尽转评审兜底"：那条路让一个 real 都没跑通的脚本
      进了评审，评审 prompt 又写着"机器已验过能跑通"，一旦评审放行就交付了
      一个没有结果表的产物 —— 正是"流程成功了但没有 Excel"。现在修不好就如实失败。
    """
    if state.get("verify_passed"):
        return "review"
    # ★ 沙箱环境故障（非脚本问题）→ 直接终止，不重试也不升级 skill。
    #   2026-08-03 真机实测：Daytona WebSocket 掉线被当成代码问题，
    #   拿一个正确的脚本反复"修"一个不在脚本里的问题，还白升级了 skill。
    #   宁可如实告诉用户"环境挂了请重试"，也不要交付一个从未被验证过的脚本。
    if state.get("blocked"):
        logger.error("sandbox_verify: 环境故障，终止（不计重试、不升级 skill）")
        return "block"
    if should_upgrade_skill(state):
        return "skill_gen"
    if global_exhausted(state):
        logger.warning("sandbox_verify 反复不过且全局迭代耗尽，终止（没有合格结果表就不交付）")
        return "block"
    return "retry"


def after_review_router(state: dict) -> str:
    """评审后：通过 → 交付；打回 → 重试 / 升级 skill / 降级交付 / 终止。

    ★ 降级交付（README §六）：评审质量不过但脚本能跑（静态检查过 + 三遍过），
      仍然交付但产物里留痕。理由同预测侧 invalid_input 的 force 分支 ——
      允许用户在有问题时继续，但**产物里必须看得出有问题**。
    """
    # ★ 交付闸放在最前：没有合格结果表，评审说什么都不交付。
    #   (static_review 反复不过时 after_static_router 会转 verify，verify 过不了就走不到这里；
    #    这一条是为"任何将来新增的路径"兜底。)
    if not has_result(state):
        logger.warning("评审后发现没有合格结果表，终止")
        return "block"
    if state.get("review_passed"):
        return "deliver"
    if should_upgrade_skill(state):
        return "skill_gen"
    if global_exhausted(state) or state.get("skill_revised"):
        # ★ 只有"脚本确实能跑"才允许降级交付。
        #   静态检查没过（尤其危险调用）绝不能走到这里 —— 那是安全问题不是质量问题。
        if state.get("static_passed") and state.get("verify_passed"):
            logger.warning("评审反复不过，降级交付（产物留痕）")
            return "deliver"
        logger.warning("评审不过且脚本本身不可用，终止")
        return "block"
    return "retry"


def after_deliver_router(state: dict) -> str:
    """交付后：结果表落盘成功 → 沉淀；失败（deliver 置 blocked）→ 终止说明原因。"""
    return "block" if state.get("blocked") else "memory"


def _default_block_reason(state: dict) -> str:
    """没显式 block_reason 时，按状态说出真实原因（原先一律写"未通过安全检查"，
    验证耗尽终止时报给用户的原因是错的）。"""
    if (state.get("static_result") or {}).get("has_dangerous"):
        return _t('script.script_graph.the_script_did_not_pass_safety_checks')
    real = next((c for c in (state.get("verify_result") or {}).get("cases", [])
                 if c.get("case") == "real"), {})
    if real and not real.get("passed"):
        return _t('script.script_graph.a_valid_result_table_could_not_be_produced_after', v1=str(real.get('verdict_reason', ''))[:200])
    if not state.get("static_passed"):
        return _t('script.script_graph.the_script_still_did_not_pass_static_checks_after')
    return _t('script.script_graph.could_not_produce_a_valid_result_table')


def count_global(state: dict) -> dict:
    """全局迭代计数器 —— 独立节点，避免各条回边各自记漏。"""
    return {"global_iteration": state.get("global_iteration", 0) + 1}


def create_script_agent(
    base_url: str, api_key: str, daytona_api_key: str, model: str = "gpt-4.1",
):
    """编译脚本生成子图。

    与 analysis / mining / predict 平级，State 完全隔离，自带 MemorySaver
    （confirm_spec 的 interrupt 需要 checkpointer 才能 resume）。
    """
    sandbox_mgr = DaytonaSandboxManager(daytona_api_key)

    intake = create_script_intake_node(base_url, api_key, model)
    confirm_spec = create_confirm_spec_node()
    plan = create_script_plan_node(base_url, api_key, model)
    skill_gen = create_script_skill_gen_node(base_url, api_key, model)
    codegen = create_script_codegen_node(base_url, api_key, model)
    static_review = create_static_review_node()
    sandbox_verify = create_sandbox_verify_node(sandbox_mgr)
    script_review = create_script_review_node(base_url, api_key, model)
    deliver = create_deliver_node()
    script_memory = create_script_memory_node()
    # 教训 wiki T04：两个节点各包一层，累积修正意见 / 评审打回（节点本身不改）
    from ...lesson_wiki.harvest.script import wrap_confirm_spec, wrap_script_review
    # 教训 wiki T10：intake / review 决策点查阅（classic 下直通）+ 任务后反馈 / 编译。
    # ★ with_lessons 包在 T04 包装层**里面**：T04 包装层读的是节点原返回值，外层名字也保持 wrap_*。
    from ...config import lesson_config as _lc
    from ...lesson_wiki.consult import with_lessons
    from ...lesson_wiki.feedback import wrap_memory_node
    intake = with_lessons(intake, intent="script", decision_point="intake", node="script_intake")
    script_review = with_lessons(script_review, intent="script", decision_point="review",
                                 node="script_review", gate=lambda s: _lc.review_checklist)
    confirm_spec = wrap_confirm_spec(confirm_spec)
    script_review = wrap_script_review(script_review)
    script_memory = wrap_memory_node(script_memory, intent="script")

    # ==================== 首尾与占位节点 ====================

    def data_profiling_node(state: ScriptState) -> dict:
        """建沙箱 + 扫 sheet + 画像。脚本子系统不需要 ML 依赖（with_ml=False，建得更快）。

        画像的是【推荐的那张 sheet】；用户在 pick_sheet 改选别的，那边会重画像。
        """
        writer = safe_stream_writer()
        thread_id = state.get("thread_id", "default")
        logger.configure(extra={"thread_id": thread_id})

        writer({"type": "progress", "message": _t('mining.trainer_graph.creating_the_sandbox_environment')})
        sandbox_id = sandbox_mgr.create_sandbox(thread_id, with_ml=False)

        writer({"type": "progress", "message": _t('script.script_graph.reading_data_structure')})
        sheets = scan_sheets(state["file_path"])
        user_text = f"{state.get('user_raw') or ''} {state.get('user_intent') or ''}"
        sheet, reason, need_pick = recommend_sheet(sheets, user_text)
        profile = profile_excel(state["file_path"], sheet_name=sheet or None)
        logger.info(f"data_profiling: sheet={profile.get('active_sheet')!r} "
                    f"{profile['row_count']}行 x {profile['column_count']}列"
                    f"（候选 {len(sheets)} 个，需问用户={need_pick}）")
        return {"data_profile": profile, "sandbox_id": sandbox_id,
                "sheet_candidates": sheets,
                "source_sheet": profile.get("active_sheet") or sheet,
                "sheet_pick_needed": need_pick, "sheet_pick_reason": reason}

    def pick_sheet_node(state: ScriptState) -> dict:
        """多 sheet 时让用户选处理哪一张（interrupt kind=pick_sheet）。

        ★ 只有 interrupt + 本地重画像，没有 LLM / think：含 interrupt 的节点 resume 时
          从函数头重跑（同 confirm_spec 的拆法）。
        ★ 20 秒自动确认由前端做（同 review_choice），后端不计时。
        """
        if not state.get("sheet_pick_needed"):
            return {}
        sheets = state.get("sheet_candidates") or []
        recommended = state.get("source_sheet") or ""
        answer = interrupt(build_pick_payload(
            sheets, recommended, state.get("sheet_pick_reason") or ""))
        picked = resolve_sheet_answer(answer, sheets, recommended)
        writer = safe_stream_writer()
        writer({"type": "progress", "message": _t('script.script_graph.processing_sheet_v', v1=picked)})
        out = {"sheet_pick_needed": False, "source_sheet": picked}
        if picked != recommended:
            out["data_profile"] = profile_excel(state["file_path"], sheet_name=picked)
        logger.info(f"pick_sheet: 用户选定 {picked!r}（推荐 {recommended!r}）")
        return out

    def block_node(state: ScriptState) -> dict:
        """终止：没有合格结果表 / 危险调用 / 环境故障 → 绝不交付。

        为什么不降级交付：黑名单拦下的脚本要交到用户手上、在用户自己电脑上跑，
        "静态检查没过但先给你吧"等于把安全闸当不存在；没有合格结果表时交付
        就是"流程成功了但没有 Excel"。
        """
        writer = safe_stream_writer()
        reason = state.get("block_reason") or _default_block_reason(state)
        writer({"type": "error", "message": _t('script.script_codegen.task_stopped_v', v1=reason)})
        logger.warning(f"script_agent: 硬终止 — {reason}")
        return {"blocked": True}

    def finalize_node(state: ScriptState) -> dict:
        """清理沙箱。"""
        writer = safe_stream_writer()
        writer({"type": "progress", "message": _t('script.script_graph.cleaning_up_sandbox_environment')})
        try:
            sandbox_mgr.cleanup()
        except Exception as e:
            logger.warning(f"finalize: 沙箱清理失败: {e}")
        return {}

    # ==================== 组装 ====================

    g = StateGraph(ScriptState)

    g.add_node("data_profiling", data_profiling_node)
    g.add_node("pick_sheet", pick_sheet_node)
    g.add_node("script_intake", intake)
    g.add_node("confirm_spec", confirm_spec)
    g.add_node("script_plan", plan)
    g.add_node("script_skill_gen", skill_gen)
    g.add_node("tick", count_global)
    g.add_node("script_codegen", codegen)
    g.add_node("static_review", static_review)
    g.add_node("sandbox_verify", sandbox_verify)
    g.add_node("script_review", script_review)
    g.add_node("deliver", deliver)
    g.add_node("script_memory", script_memory)
    g.add_node("block", block_node)
    g.add_node("finalize", finalize_node)

    g.add_edge(START, "data_profiling")
    # ★ 选 sheet 必须在 intake 之前：intake 要按选定那张的列名理解需求
    g.add_edge("data_profiling", "pick_sheet")
    g.add_edge("pick_sheet", "script_intake")
    g.add_edge("script_intake", "confirm_spec")
    # 需求确认：确认 → 规划；修正 → 回 intake（带 feedback 重新结构化）
    g.add_conditional_edges("confirm_spec", after_confirm_router,
                            {"proceed": "script_plan", "revise": "script_intake"})
    g.add_edge("script_plan", "script_skill_gen")
    g.add_edge("script_skill_gen", "tick")
    g.add_edge("tick", "script_codegen")
    # ★ codegen 之后先看是不是"服务故障"（2026-08-06 真机）：上游 API 挂掉时
    #   一行代码都没生成，直接进 static_review 会被判成 syntax 错误，
    #   于是去"修"一个不存在的代码问题（重试 → 重生成 skill → 迭代耗尽 → 无产出），
    #   报给用户的原因还是错的。与 sandbox_verify 的环境故障同一处理：直接终止。
    g.add_conditional_edges("script_codegen", after_codegen_router,
                            {"static": "static_review", "block": "block"})
    g.add_conditional_edges("static_review", after_static_router,
                            {"verify": "sandbox_verify", "retry": "tick",
                             "skill_gen": "script_skill_gen", "block": "block"})
    g.add_conditional_edges("sandbox_verify", after_verify_router,
                            {"review": "script_review", "retry": "tick",
                             "skill_gen": "script_skill_gen", "block": "block"})
    g.add_conditional_edges("script_review", after_review_router,
                            {"deliver": "deliver", "retry": "tick",
                             "skill_gen": "script_skill_gen", "block": "block"})
    # ★ deliver 自己也是一道闸：宿主机上结果表落盘/打开失败会置 blocked，走终止分支
    #   （否则用户收不到任何失败说明，只看到流程结束）。
    g.add_conditional_edges("deliver", after_deliver_router,
                            {"memory": "script_memory", "block": "block"})
    # ★ block 也要走 memory：失败的教训比成功的更值得沉淀，
    #   而且这个子系统里 lessons 是唯一的跨任务通道（README §五）。
    g.add_edge("block", "script_memory")
    g.add_edge("script_memory", "finalize")
    g.add_edge("finalize", END)

    logger.info("script_agent: 子图已编译（pick_sheet → intake → confirm → plan → skill_gen → "
                "codegen → static → verify → review → deliver → memory）")
    return g.compile(checkpointer=MemorySaver())
