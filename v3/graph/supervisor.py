"""主管图（父图）—— 意图路由 + 子智能体编排（方案B：子图嵌套/隔离）。

设计（见 docs_开发日志/规划.txt）：
在数据分析 / ANN 训练 / web 搜索之上加一层主管图。路由节点判意图后，分发到对应
子智能体的【包装节点】。每个子智能体是一个已独立编译的图（各自带 checkpointer、
各自独立的 State schema），包装节点在内部用子图自己的输入 dict 驱动其 astream，
把子图事件通过父图 writer 转发出去，最后只回写一个精简摘要到父图 State。

为什么用"包装节点"而非直接把编译图当 subgraph 节点：
- 两个子图各自已带 MemorySaver，直接嵌套会 checkpointer 冲突；
- 两个子图 State 是完全不同的 TypedDict（SupervisorState vs MiningState），
  字段无重叠——包装节点让父图只持有瘦 State（路由 + 共享的 file/thread），
  子图内部字段（optimize_history / dashboard_url 等）对父图完全不可见 = 真隔离。

10-20 删掉了 web_search 子智能体：联网搜索只在通用助手（/general）里有，这里的 chat 会引导用户切过去。

未来跨智能体串联（先 ANN 训练 → 再 analysis 出报告）
只需在此图加节点/边，编排逻辑集中在图里，可统一 checkpoint、可视化。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.graph.prompts import load_prompt

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langgraph.graph import StateGraph, START, END, add_messages
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.types import interrupt
from loguru import logger

from ..infra.streaming import stream_think as _stream_think


class MainState(TypedDict, total=False):
    """主管图瘦 State —— 只含路由决策 + 跨子智能体共享的最小输入。

    子智能体内部的 State（分析的 layout_plan/dashboard、训练的 training_plan/
    optimize_history 等）不在这里，由各子图独立持有，实现隔离。
    """
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str
    # 入口输入（由 /route 端点填充）
    user_message: str
    file_path: str
    file_name: str
    data_profile: dict
    has_file: bool
    target_column: str
    # 路由决策（route_node 写）
    route_intent: str            # analysis | mining | predict | script | chat
    route_decision: dict         # 完整决策（含 cleaned_query/confidence/reasoning）
    needs_clarify: bool
    clarify_question: str
    # 子智能体执行摘要（包装节点回写，父图可见的唯一"结果"）
    sub_result: dict


# chat 意图的系统提示 —— 给通用聊天一个"平台边界感"。
# 背景：此前用的是一句泛泛的"你是友好专业的 AI 助手"，被问"你能干什么"时会天马行空
# 承诺本系统做不到的能力，也不引导用户使用真实功能。这里把它约束成"数据分析/建模平台的助手"。
_CHAT_SYSTEM_PROMPT = load_prompt('supervisor', 'chat')


def create_supervisor_agent(router, analysis_agent, ann_trainer_agent,
                            chat_llm=None, predict_agent=None, script_agent=None):
    """构建并编译主管图。

    参数都是已构建好的组件（在 main.py 惰性构建后传入）：
    - router：create_router 返回的 route(message, has_file, profile) 函数
    - analysis_agent：已编译的数据分析图（可为 None，未就绪时该分支报错事件）
    - ann_trainer_agent：已编译的 ANN 训练图（可为 None）
    - chat_llm：流式 ChatOpenAI，chat 意图时在图内直接作答（可为 None，则降级为提示）
    - predict_agent：已编译的预测图（可为 None）。用已训练模型对新数据出预测，
      与 ann_trainer_agent 是两件事（训练 vs 推理）。
    - script_agent：已编译的脚本生成图（可为 None）。产出一个交给用户自己反复跑的
      Python 脚本压缩包，与 analysis 是两件事（我们跑出结论 vs 用户拿到工具）。
    """

    # ---------- 路由节点 ----------
    # async：为了让 reasoning 流式"打字机"时用 asyncio.sleep 让出事件循环（不阻塞并发）。
    async def route_node(state: MainState) -> dict:
        writer = get_stream_writer()
        msg = state.get("user_message", "")
        has_file = state.get("has_file", False)
        profile = state.get("data_profile") or None

        if router is not None:
            import asyncio
            decision = await asyncio.to_thread(router, msg, has_file=has_file, profile=profile)
        else:
            from ..agents.router_agent import _rule_based_route
            d = _rule_based_route(msg, has_file)
            decision = {"intent": d.intent, "cleaned_query": d.cleaned_query,
                        "target_column": d.target_column, "confidence": d.confidence,
                        "needs_clarify": d.needs_clarify, "clarify_question": d.clarify_question,
                        "reasoning": d.reasoning}

        # 先把"判定理由"作为思考流式吐出来（结构化 invoke 已拿到可靠 reasoning，这里只做观感），
        # 再发 route_decision —— 让用户先看到"模型在想为什么是这个意图"，再看到最终决策。
        await _stream_think(writer, decision.get("reasoning", ""), stage="route")

        writer({"type": "route_decision", **decision,
                "thread_id": state.get("thread_id", ""),
                "file_name": state.get("file_name", "")})
        logger.info(f"main_agent.route: intent={decision['intent']}, "
                    f"clarify={decision['needs_clarify']}")
        return {
            "route_intent": decision["intent"],
            "route_decision": decision,
            "needs_clarify": decision["needs_clarify"],
            "clarify_question": decision["clarify_question"],
            # mining 分支若用户未显式传 target_column，用路由器提取的
            "target_column": state.get("target_column") or decision.get("target_column", ""),
        }

    def route_dispatch(state: MainState) -> str:
        """路由后分派（用户定的规则）：

        - predict 意图不再走对话子图，直接进 predict_node 引导用户前往「数据模型」列表功能区。
        - 唯一走 clarify（无状态重发）的情况：模型明确判为 analysis/mining/script，但用户没传文件。
        - 其余需要问用户的情况走 interrupt（有状态，保留已传文件）。
        - 既不需澄清、也非上述两种 → 按意图直接进子图（chat 不依赖文件，低置信也直接走）。
        """
        intent = state.get("route_intent", "chat")
        needs_clarify = state.get("needs_clarify", False)
        has_file = state.get("has_file", False)

        if intent == "predict":
            return "predict"
        if needs_clarify and intent in ("analysis", "mining", "script"):
            # 数据任务：缺文件 → clarify；有文件（=意图模糊）→ interrupt
            return "clarify" if not has_file else "route_interrupt"
        # 非数据任务的 needs_clarify（chat 低置信）不 interrupt，按意图直接走
        if intent in ("analysis", "mining", "script"):
            return intent
        return "chat"

    # ---------- 澄清节点（缺文件反问，无状态；用户补文件后重发 /route）----------
    def clarify_node(state: MainState) -> dict:
        writer = get_stream_writer()
        decision = state.get("route_decision", {})
        writer({"type": "clarify",
                "question": state.get("clarify_question", ""),
                "reasoning": decision.get("reasoning", "")})
        return {"sub_result": {"intent": "clarify", "handled": True}}

    # ---------- 路由歧义中断节点（有文件但意图模糊，interrupt 让用户选，保留文件）----------
    # 与 clarify 的区别：这里文件已上传，走无状态 clarify 会逼用户重传，体验差；
    # 用 interrupt 原地暂停问"分析还是训练"，用户选完 resume 续跑进对应子图，不重传。
    def route_interrupt_node(state: MainState) -> dict:
        decision = state.get("route_decision", {})
        options = [
            {"value": "analysis", "label": _t('route.supervisor.analyze_data')},
            {"value": "mining", "label": _t('route.supervisor.train_a_model')},
        ]
        # script 选项无条件给出 —— 生成脚本不依赖任何已有资产，
        # 而它与 analysis 恰恰是最常混的一对（"帮我处理下这个表"两义）。
        # 数据预测已统一收口到「数据模型」列表功能区，不再作为对话歧义选项。
        if script_agent is not None:
            options.append({"value": "script", "label": _t('route.supervisor.generate_a_script_for_me_to_reuse')})

        # 话术按选项拼，避免"还是…还是…"和 rstrip 字符集误伤
        _PHRASE = {
            "analysis": _t('route.supervisor.analyze_this_data'),
            "mining": _t('route.supervisor.train_a_predictive_model'),
            "script": _t('route.supervisor.generate_a_script_for_you_to_run_again_later'),
        }
        picks = [_t('route.supervisor.v', v1=_PHRASE[o['value']]) for o in options if o["value"] in _PHRASE]
        if len(picks) > 1:
            # 前项用顿号、末项用"还是"（三项以上时"还是…还是…"读起来很累赘）
            head = _t('analysis.text.list_separator').join(picks[:-1])
            question = _t('route.supervisor.i_am_not_sure_whether_you_want_to_v_or', v1=head, v2=picks[-1])
        else:
            question = _t('route.supervisor.please_choose_what_you_want_to_do')
        answer = interrupt({
            "kind": "ambiguous_intent",
            "question": question,
            "options": options,
            "reasoning": decision.get("reasoning", ""),
        })
        # answer 归一：{"action":"pick","intent":"analysis"|"mining"|"predict"} / 裸字符串
        picked = ""
        if isinstance(answer, dict):
            picked = (answer.get("intent") or answer.get("value") or "").strip()
        elif isinstance(answer, str):
            picked = answer.strip()
        valid = {o["value"] for o in options}
        if picked not in valid:
            picked = "analysis"  # 兜底：答复无法识别时默认分析（更轻、更安全）
        logger.info(f"main_agent.route_interrupt: 用户选定意图 = {picked}")
        return {"route_intent": picked, "needs_clarify": False}

    # ---------- 子图事件转发工具 ----------
    async def _drive_subgraph(agent, init_state: dict, whitelist: set,
                              thread_id: str, intent: str = "") -> dict:
        """驱动一个已编译子图的 astream，把事件通过父图 writer 转发。

        返回精简摘要（父图 sub_result）。子图内部完整 State 不回流父图 = 隔离。
        intent：本子图对应意图（mining/analysis），随 interrupt 事件带出，
        供端点登记 thread→intent，resume 时据此驱动正确子图。
        """
        writer = get_stream_writer()
        config = {"configurable": {"thread_id": thread_id}}
        node_count = 0
        interrupted = False
        try:
            async for chunk in agent.astream(
                init_state, config=config, stream_mode=["updates", "custom"], version="v2",
            ):
                mode = chunk["type"] if isinstance(chunk, dict) and "type" in chunk else chunk[0]
                data = chunk["data"] if isinstance(chunk, dict) and "data" in chunk else chunk[1]
                if mode == "custom":
                    # 原样转发子图自定义事件（前端按 type 区分，白名单在端点侧过滤）
                    writer(data)
                elif mode == "updates":
                    # 子图 interrupt() 会以 {'__interrupt__': (Interrupt(...),)} 冒泡：
                    # 转成 interrupt SSE 事件让前端弹交互框；子图停在暂停点，
                    # 前端带同一 thread_id 走 /route resume 分支 → 直接对子图 Command(resume=...) 续跑。
                    if isinstance(data, dict) and "__interrupt__" in data:
                        interrupted = True
                        intr = data["__interrupt__"]
                        payload = intr[0].value if intr else {}
                        writer({"type": "interrupt", "resumable": True, "intent": intent,
                                "thread_id": thread_id, **(payload if isinstance(payload, dict) else {"value": payload})})
                    else:
                        node_count += len(data)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"main_agent: 子图执行失败: {e}")
            writer({"type": "error", "message": str(e)})
            return {"handled": False, "error": str(e)}
        return {"handled": True, "nodes_run": node_count, "interrupted": interrupted}

    # ---------- analysis 包装节点 ----------
    async def analysis_node(state: MainState) -> dict:
        writer = get_stream_writer()
        if analysis_agent is None:
            writer({"type": "error", "message": _t('route.supervisor.data_analysis_agent_is_not_ready')})
            return {"sub_result": {"intent": "analysis", "handled": False}}
        cleaned = state.get("route_decision", {}).get("cleaned_query") or state.get("user_message", "")
        fname = state.get("file_name", "")
        init = {
            "messages": [HumanMessage(content=cleaned or _t('route.supervisor.please_analyze_the_file_v', v1=fname))],
            "file_path": state.get("file_path", ""), "file_name": fname,
            "data_profile": state.get("data_profile") or {}, "sandbox_id": "", "report": "",
            "thread_id": state.get("thread_id", ""), "streamlit_code": {},
            "dashboard_url": "", "screenshots": {},
            # ★ 2026-08-31 真机 eff14e19 暴露：analysis 是四个分支里**唯一漏设
            #   user_intent** 的（mining/predict/script 三处都设了），
            #   而 cleaned 就在上面算好了、只是没往下传。
            #   后果不止我的 trials 账本 user_intent 恒为空 ——
            #   `review_expert`（两处）与 `ui_design`（两处）的 prompt 都读它，
            #   全部一直落到 `or "通用数据分析"` 兜底，**用户原话从来没进过
            #   analysis 链路的任何 prompt**。所以"按用户意图评审/排版"
            #   这件事在 analysis 分支上从未真正发生过。
            #   ⚠ 兜底字符串让这个漏洞完全无声：读到空值也不报错、
            #     日志里只会看到"通用数据分析"，像是用户真这么说的。
            "user_intent": cleaned or _t('analysis.chart_insights.general_data_analysis'),
            # ★★ 2026-09-15：用户原话另存一份，**不要用 cleaned 顶替**。
            #   真机两轮实测：route 重写会把行列数与列名清单塞进句子，把所有任务
            #   洗成同一个模板句 —— 同一诉求的相似度 原话 0.657 → 重写 0.420
            #   （阈值 0.45），而两份完全不同的表的重写句彼此反倒有 0.616。
            #   于是教训检索第③级（similar_intent）在真机上一次都没触发过。
            #   ⚠ 两个字段并存不是冗余：prompt 侧要重写句（干净），
            #     教训侧要原话（lesson_meta:62 的字段定义就是"用户原话"）。
            #   ⚠ 兜底刻意留空串而不是"通用数据分析"：原话拿不到时，
            #     宁可让第③级判不出（落 other），也不要拿一句**用户没说过的话**
            #     去算语义相似度 —— 那会让所有任务互相"相似"，比查不到更糟。
            "user_raw": state.get("user_message", "") or "",
        }
        res = await _drive_subgraph(analysis_agent, init, set(), state.get("thread_id", ""), intent="analysis")
        return {"sub_result": {"intent": "analysis", **res}}

    # ---------- mining 包装节点 ----------
    async def mining_node(state: MainState) -> dict:
        writer = get_stream_writer()
        if ann_trainer_agent is None:
            writer({"type": "error", "message": _t('route.supervisor.ann_training_agent_is_not_ready')})
            return {"sub_result": {"intent": "mining", "handled": False}}
        cleaned = state.get("route_decision", {}).get("cleaned_query") or state.get("user_message", "")
        fname = state.get("file_name", "")
        # target_user_specified：用户在入口是否显式给了标签列（Form 的 target_column）。
        # True → confirm_target 节点跳过确认中断；否则模型猜完必须 interrupt 让用户确认。
        user_target = (state.get("target_column") or "").strip()
        init = {
            "messages": [HumanMessage(content=cleaned or _t('route.supervisor.please_train_a_model_using_the_file_v', v1=fname))],
            "file_path": state.get("file_path", ""), "file_name": fname,
            "user_intent": cleaned or _t('mining.mining_insight.train_a_prediction_model'),
            # 用户原话（教训侧用）—— 理由见 analysis 分支那段长注释。
            "user_raw": state.get("user_message", "") or "",
            "target_column": user_target or None,
            "target_user_specified": bool(user_target),
            "thread_id": state.get("thread_id", ""), "data_profile": state.get("data_profile") or {},
            "sandbox_id": "",
        }
        res = await _drive_subgraph(ann_trainer_agent, init, set(), state.get("thread_id", ""), intent="mining")
        return {"sub_result": {"intent": "mining", **res}}

    # ---------- predict 引导节点（数据预测统一走「数据模型」列表功能区 POST /predict）----------
    async def predict_node(state: MainState) -> dict:
        writer = get_stream_writer()
        writer({
            "type": "chat_token",
            "content": _t("route.supervisor.use_data_models_panel_for_prediction"),
        })
        writer({"type": "chat_done"})
        return {"sub_result": {"intent": "predict", "handled": True}}

    # ---------- script 包装节点 ----------
    async def script_node(state: MainState) -> dict:
        writer = get_stream_writer()
        if script_agent is None:
            writer({"type": "error", "message": _t('route.supervisor.script_generation_agent_is_not_ready')})
            return {"sub_result": {"intent": "script", "handled": False}}
        cleaned = (state.get("route_decision", {}).get("cleaned_query")
                   or state.get("user_message", ""))
        fname = state.get("file_name", "")
        # 脚本子系统必须有文件（脚本要处理它，且要拿真实数据做三遍验证）。
        # 缺文件本应在 route_dispatch 走 clarify 拦掉，这里是兜底。
        if not state.get("file_path"):
            writer({"type": "error", "message": _t('route.supervisor.upload_an_excel_file_before_generating_a_script')})
            return {"sub_result": {"intent": "script", "handled": False}}
        init = {
            "messages": [HumanMessage(content=cleaned or _t('route.supervisor.write_a_script_to_process_v', v1=fname))],
            "file_path": state.get("file_path", ""), "file_name": fname,
            "user_intent": cleaned or _t('route.supervisor.generate_a_script_to_process_this_excel_file'),
            # 用户原话（教训侧用）—— 理由见 analysis 分支那段长注释。
            "user_raw": state.get("user_message", "") or "",
            "thread_id": state.get("thread_id", ""),
            "data_profile": state.get("data_profile") or {},
        }
        res = await _drive_subgraph(script_agent, init, set(),
                                   state.get("thread_id", ""), intent="script")
        return {"sub_result": {"intent": "script", **res}}

    # ---------- chat 节点（图内直接作答，流式）----------
    async def chat_node(state: MainState) -> dict:
        writer = get_stream_writer()
        cleaned = state.get("route_decision", {}).get("cleaned_query") or state.get("user_message", "")
        if chat_llm is None:
            writer({"type": "error", "message": _t('route.supervisor.chat_model_is_not_ready')})
            return {"sub_result": {"intent": "chat", "handled": False}}
        system = SystemMessage(content=load_prompt('supervisor', 'chat'))
        try:
            reply = ""
            async for chunk in chat_llm.astream([system, HumanMessage(content=cleaned)]):
                token = chunk.content or ""
                if token:
                    reply += token
                    writer({"type": "chat_token", "content": token})
            writer({"type": "chat_done"})
        except Exception as e:  # noqa: BLE001
            logger.warning(f"main_agent: chat 作答失败: {e}")
            writer({"type": "error", "message": str(e)})
            return {"sub_result": {"intent": "chat", "handled": False}}
        return {"sub_result": {"intent": "chat", "handled": True}}

    # ==================== 构建图 ====================
    g = StateGraph(MainState)
    g.add_node("route", route_node)
    g.add_node("clarify", clarify_node)
    g.add_node("route_interrupt", route_interrupt_node)
    g.add_node("analysis", analysis_node)
    g.add_node("mining", mining_node)
    g.add_node("predict", predict_node)
    g.add_node("script", script_node)
    g.add_node("chat", chat_node)

    g.add_edge(START, "route")
    g.add_conditional_edges("route", route_dispatch, {
        "clarify": "clarify", "route_interrupt": "route_interrupt",
        "analysis": "analysis", "mining": "mining", "predict": "predict",
        "script": "script", "chat": "chat",
    })
    # 路由歧义中断解决后：按用户选定的 route_intent 进对应子图
    g.add_conditional_edges("route_interrupt", lambda s: s.get("route_intent", "analysis"),
                            {"analysis": "analysis", "mining": "mining",
                             "script": "script"})
    for leaf in ("clarify", "analysis", "mining", "predict", "script", "chat"):
        g.add_edge(leaf, END)

    return g.compile(checkpointer=MemorySaver())
