import json
import os
import uuid
import traceback

from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from langchain_core.messages import HumanMessage
import uvicorn

from loguru import logger

from .log_config import setup_logging
from .infra.i18n import get_lang as _get_lang, t as _t

# 进程级启动标识：供前端 /health 检测后端是否重启过，替代高频轮询 GET /settings
_BOOT_ID = uuid.uuid4().hex[:12]

# ★ 显式指定文件：设置页写的是 env_path() 那一份，加载也必须是同一份。
#   裸 load_dotenv() 在 `python -c` / 调试器下会改从 cwd 找，两边可能对不上。
from .infra.env_file import backend_port, env_path as _env_path

load_dotenv(_env_path())

# 全局日志初始化：全量日志按天轮转 + WARNING/ERROR 结构化 JSONL（供 memory_agent 消费）
setup_logging()

app = FastAPI(title="Agent API (v3)", version="0.2.0")

# viz 基座管理（插入图 SSE + 列表/删除）。不挂 /route，分析主图碰不到。
from .viz_studio.http import (
    init_viz_gen_agent,
    init_viz_insert_agent,
    init_viz_preview_agent,
    viz_skills_router,
)

app.include_router(viz_skills_router)

# MCP 工坊（新增 → 验证 SSE → 激活）。只写 v3/skills/mcp/ 注册表，不挂 /route。
from .mcp_studio.routes import mcp_router
app.include_router(mcp_router)

# 通用助手（前端按钮切换模式后单独请求）。不走 /route、不进主管图，自带 resume。
from .general_agents.routes import general_router
app.include_router(general_router)

# 历史聊天记录（给用户看的，与 memory/教训完全隔离），存 history/<threadId>.json
from .infra.history_store import history_router
app.include_router(history_router)

# 开发日志（更新公告）：只读 changelog/ 下按版本号命名的 .md
from .infra.changelog import changelog_router
app.include_router(changelog_router)

# 经验知识库（教训 wiki T11）：图谱 / 模式详情 / 重建 / 手工标状态。只读派生库，改状态先写 L1
from .lesson_wiki.http import lessons_router
app.include_router(lessons_router)


# ★ 教训向量检索（9.13 第三步）：启动时探测**一次**，把配置问题在启动日志里说清。
#   为什么放启动而不是等第一次检索：模型名配错的表现是"检索永远查不到东西"，
#   与"教训库是空的"一模一样 —— 那是本项目已吃过 7 次的静默失效形态。
#   一次探测把它变成启动时一条明确的 error，成本是一次 embedding 调用。
#   ⚠ 探测失败**不阻塞启动**：向量只是③级的增强，规则检索照旧可用。
@app.on_event("startup")
async def _probe_lesson_vectorstore():
    try:
        from .config import embedding_config
        from .tools.lesson_vectorstore import probe
        if not embedding_config.enabled:
            logger.info("教训向量检索未启用（EMBEDDING_ENABLED=false），走规则检索")
            return
        ok, why = probe()
        logger.info(f"教训向量检索探测：{'可用' if ok else '不可用'} —— {why}")
    except Exception as e:                          # noqa: BLE001
        logger.warning(f"教训向量检索探测跳过：{type(e).__name__}: {e}")


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ========== 各智能体构建（启动时一次；设置页改了模型/密钥后再调一次） ==========
from langchain_openai import ChatOpenAI

from .analysis_agents.graph.analysis_subagent import create_analysis_agent
from .infra.local_dashboard import get_dashboard_manager
from .graph.ann_subagent import create_ann_trainer_agent
from .graph.script_subagent import create_script_agent
from .agents.router_agent import create_router
from .graph.supervisor import create_supervisor_agent

chat_llm = None
analysis_agent = None
_analysis_build_error: str = ""
ann_trainer_agent = None
_mining_build_error: str = ""
script_agent = None
_script_build_error: str = ""
router = None
_router_build_error: str = ""
main_agent = None
_main_agent_build_error: str = ""


def _build_agents() -> None:
    """按当前环境变量构建全部智能体，写进模块全局。

    ★ 为什么收进函数（2026-09-29）：
      1) 交付时 .env 里 API_KEY 是空的。原先模块级 `ChatOpenAI(api_key=os.getenv("API_KEY"))`
         拿到 None 直接抛 OpenAIError —— **后端起不来，用户也就没法在设置页填 key**。
         现在空值统一传 ""（ChatOpenAI 接受），缺配置时 /route 返回明确的 412。
      2) 设置页改了模型地址/密钥后要生效：各智能体在构建时就把配置捕获进闭包了，
         只改 os.environ 不重建等于没改。实测整套构建约 0.2 秒，重建代价可以忽略。
    ⚠ 重建会换掉各图的 MemorySaver：正卡在 interrupt 等用户确认的任务，重建后无法 resume
      （前端收到 409，需重新发起）。设置接口返回 interrupted_threads 让前端提示。
    """
    global chat_llm, analysis_agent, _analysis_build_error, ann_trainer_agent, \
        _mining_build_error, script_agent, \
        _script_build_error, router, _router_build_error, main_agent, _main_agent_build_error

    base_url = os.getenv("BASE_URL", "")
    api_key = os.getenv("API_KEY", "")
    model = os.getenv("MODEL_NAME", "") or "gpt-4.1"
    daytona_api_key = os.getenv("DAYTONA_API_KEY", "")
    vision = dict(vision_base_url=os.getenv("VISION_BASE_URL", ""),
                  vision_api_key=os.getenv("VISION_API_KEY", ""),
                  vision_model_name=os.getenv("VISION_MODEL_NAME", ""))

    # viz 基座管理（插入 / 海报截图 / 生成）。海报截图图自建专属沙箱 manager
    # （不共用分析那个，否则会删掉正在跑的分析沙箱）。VISION_* 未配则只出图、不做质量评价。
    init_viz_insert_agent(base_url=base_url, api_key=api_key, model=model)
    init_viz_preview_agent(base_url=base_url, api_key=api_key, model=model,
                           daytona_api_key=daytona_api_key, **vision)
    init_viz_gen_agent(base_url=base_url, api_key=api_key, model=model, **vision)

    # 通用聊天 LLM：chat 意图不单独建图，交给主管图的 chat_node 在图内作答。
    chat_llm = ChatOpenAI(base_url=base_url or None, api_key=api_key, model=model,
                          streaming=True)

    # 数据分析。惰性容错：构建失败不阻塞 FastAPI 启动，接口在未就绪时返回 501。
    analysis_agent, _analysis_build_error = None, ""
    try:
        analysis_agent = create_analysis_agent(
            base_url=base_url, api_key=api_key, model=model,
            daytona_api_key=daytona_api_key, **vision)
    except NotImplementedError as e:
        _analysis_build_error = f"v3 主图尚未实现（脚手架阶段）：{e}"
    except Exception as e:  # noqa: BLE001 — 启动期不因分析图构建失败而崩溃
        _analysis_build_error = f"v3 主图构建失败：{e}"

    # ANN 训练（数据挖掘，与数据分析平级）：独立子系统 v3/ann_agents，State 完全隔离。
    ann_trainer_agent, _mining_build_error = None, ""
    try:
        ann_trainer_agent = create_ann_trainer_agent(
            base_url=base_url, api_key=api_key, model=model,
            daytona_api_key=daytona_api_key, **vision)
    except Exception as e:  # noqa: BLE001
        _mining_build_error = f"ANN 训练智能体构建失败：{e}"

    # 脚本生成（v3/script_agents）：产出一个结果 Excel + 可复用的 Python 脚本。
    script_agent, _script_build_error = None, ""
    try:
        script_agent = create_script_agent(
            base_url=base_url, api_key=api_key, model=model,
            daytona_api_key=daytona_api_key)
    except Exception as e:  # noqa: BLE001
        _script_build_error = f"脚本生成智能体构建失败：{e}"

    # 意图路由器：构建失败时 /route 降级为纯规则路由（router_agent 内置规则兜底）。
    router, _router_build_error = None, ""
    try:
        router = create_router(base_url=base_url, api_key=api_key, model=model)
    except Exception as e:  # noqa: BLE001
        _router_build_error = f"意图路由器构建失败：{e}"

    # 主管图（方案B）：路由 + 各子智能体包装节点，统一编排。
    # 数据预测已收口到「数据模型」列表功能区（POST /predict），/route 命中 predict 时只回复引导提示。
    main_agent, _main_agent_build_error = None, ""
    try:
        main_agent = create_supervisor_agent(
            router=router, analysis_agent=analysis_agent,
            ann_trainer_agent=ann_trainer_agent,
            chat_llm=chat_llm,
            script_agent=script_agent,
        )
    except Exception as e:  # noqa: BLE001
        _main_agent_build_error = f"主管图构建失败：{e}"


_build_agents()


def _drop_pending_interrupts() -> int:
    """重建前调用：旧图的 MemorySaver 随重建一起丢，登记表里等 resume 的 thread 全部作废。"""
    n = len(_THREAD_INTENT)
    _THREAD_INTENT.clear()
    # 通用助手等确认的任务用的也是旧模型配置，一并作废（前端照旧按 dropped_interrupts 提示）
    from .general_agents.routes import drop_all
    return n + drop_all("设置页改了配置")


# 设置页（.env 读写 + 测试模型连接）。重建钩子注入进去，settings_http 不反向 import main。
from .infra.settings_http import missing_model_keys, set_settings_hooks, settings_router

set_settings_hooks(rebuild=_build_agents, drop_interrupts=_drop_pending_interrupts)
app.include_router(settings_router)


# 仪表盘生命周期兜底（9.27 第三节）：先清上一轮后端留下的孤儿，再起闲置回收线程。
# 前端信号覆盖不了 Excel 崩溃 / 在系统浏览器里看这两种情况，所以这里不是可选项。
@app.on_event("startup")
async def _dashboard_lifecycle():
    mgr = get_dashboard_manager()
    try:
        mgr.cleanup_orphans()
    except Exception as e:                          # noqa: BLE001
        logger.warning(f"孤儿仪表盘清理跳过: {type(e).__name__}: {e}")
    mgr.start_reaper()

# 静态文件服务（图表、报告等）
os.makedirs("output", exist_ok=True)
app.mount("/output", StaticFiles(directory="output"), name="output")


# /analysis SSE：各节点通过 get_stream_writer 发出的自定义事件类型白名单。
# 命中则用同名 SSE event 推送（前端按 event 名区分）；未命中的一律归为 progress。
# 与 supervisor.py / analysis_gen_code_subagent.py / 各子智能体里 writer({"type": ...}) 保持同步。
_CUSTOM_SSE_EVENTS = {
    # 里程碑事件（各阶段完成/开始）
    "insight_done", "planning_done", "ui_design_start",
    "lessons_consulted", "skill_generated", "skill_upgraded",
    # 第 4 步读图得结论就绪（用户会看到仪表盘每张图下方多了说明文字）
    "chart_insights_done",
    # 自演化回路的出口（第 5 步）：本轮记账 / 变体合并回基座。
    # ⚠ 不登记在此会被 _chunk_to_sse **静默降级成 progress**，前端收不到原名。
    # skill_trial_recorded 前端目前可以不渲染（留给以后的"技能成长"面板），
    # 但事件必须先立起来 —— 反过来（先做 UI 再补事件）会逼着改后端。
    "skill_trial_recorded", "skill_merged",
    # 外评审二选一中断（kind=review_choice）之后：已按用户意见重组的重做方案。
    # 中断本身走通用 interrupt 事件（见 _ROUTE_SSE_EVENTS），这个是"意见被消化了"
    # 的回执 —— 用户写了意见却看不到任何回应，会以为被吞了。
    "review_refined",
    # 评审事件
    "design_review", "visual_review", "final_review",
    # 流式 token
    "code_token", "code_done", "report_token",
    # 产物 / 状态
    "screenshot", "dashboard_ready", "error",
}

# /mining SSE：ANN 训练子系统各节点通过 get_stream_writer 发出的自定义事件白名单。
# 与 v3/ann_agents 各节点里 writer({"type": ...}) 保持同步。
_MINING_SSE_EVENTS = {
    # 里程碑事件
    "insight_done", "planning_done", "train_done", "optimize", "memory_done",
    # 10-21：本次用哪种模型（ANN / 线性 / 随机森林）+ 理由。前端可以不接。
    # ★ 不能叫 model_selected：那是预测子系统"选中哪个已训练模型"的事件，字段完全不同
    "model_kind_selected",
    # 查阅历史教训（与 analysis 同名事件）。不登记会被静默降成 progress，
    # 前端按 event 名区分时收不到「对照历史经验」这一步。
    "lessons_consulted",
    # 评审事件
    "final_review",
    # 泄露防护 / 优化停滞告警（新增节点发出）
    "leakage_guard", "leakage_warning", "optimize_stalled",
    # 流式 token（训练/预处理代码生成）
    "code_token", "code_done",
    # 终态 / 状态
    "blocked", "error",
}

# /route 的 script 分支 SSE 事件白名单（v3/script_agents 各节点发出）。
# 与 script_agents/agents/*.py 里 writer({"type": ...}) 保持同步。
# ⚠️ 不在这里登记的事件会被 _chunk_to_sse 静默降级成 progress，前端收不到原名。
_SCRIPT_SSE_EVENTS = {
    "script_intake_done",   # 需求已结构化（脚本名 / 步骤 / 用到的列）
    "lessons_consulted",    # 查阅历史教训（0 条也发；与 analysis/mining 同名）
    "skill_generated",      # 任务专属 skill 就绪（含是否为重生成版本）
    "script_verified",      # 三遍验证结论（真实 / 缺列 / 空表 各自是否通过）
    "script_delivered",     # 交付完成（zip / 脚本 URL / 是否降级 + 降级原因）
    "code_token", "code_done",   # 脚本代码流式生成
    "error",
}

# ============================================================
# 统一入口：意图路由 /route（主管图编排）
# ============================================================

# /route 全事件白名单：主管图内路由 + 各子图事件的并集（未命中一律归 progress）。
_ROUTE_SSE_EVENTS = (
    {"route_decision", "clarify", "chat_token", "chat_done", "status", "error",
     "interrupt",   # 子图 interrupt() 冒泡（如 mining 标签列确认），前端弹交互框后 resume
     "think", "think_done"}  # 意图识别流式思考（route_node 把 reasoning 打字机式吐出）
    | _CUSTOM_SSE_EVENTS | _MINING_SSE_EVENTS
    | _SCRIPT_SSE_EVENTS
)

# thread_id → 意图 的登记表：子图 interrupt 后 parent 已结束，resume 必须直接驱动
# 对应子图（绕过 parent）。登记 intent 让 resume 分支知道该续跑哪个子图。
# 进程内 dict（与 MemorySaver 同生命周期）：服务重启后中断态一并丢失，用户需重发。
_THREAD_INTENT: dict[str, str] = {}
from .viz_studio.http import set_thread_intent_hook
set_thread_intent_hook(lambda tid, intent: _THREAD_INTENT.__setitem__(tid, intent))
# 可 resume 的图表（intent → 已编译图）。
# - "__route__"：父图路由歧义中断（route_interrupt 节点），resume 驱动 main_agent 本身，
#   续跑时按用户选定意图进对应子图。
# - "mining"：子图 confirm_target 缺列中断，resume 直接驱动 ANN 子图。
def _resumable_agent(intent: str):
    from .viz_studio.http import get_viz_insert_agent
    return {"__route__": main_agent,
            "mining": ann_trainer_agent, "analysis": analysis_agent,
            # script 的 confirm_requirement 中断（需求理解确认）同样在子图内发起
            "script": script_agent,
            # viz 基座插入：对比中断 resume 也走 /route，不另开续跑口
            "viz_insert": get_viz_insert_agent()}.get(intent)


def _chunk_to_sse(chunk: dict, default_intent: str = "__route__"):
    """把 astream 的一个 chunk 转成 (event, data) SSE 元组，未命中白名单归 progress。

    /route 首程（parent 图）与 resume 续程（子图）共用同一套转换，
    子图 interrupt() 冒泡的 {'__interrupt__': ...} 在此转成 interrupt 事件。

    ★★ default_intent（2026-09-14 真机 4603f38f）：interrupt 的 payload 里没有
      intent 字段时该填什么。**首程**由父图驱动，冒上来的裸 interrupt 只能是
      父图自己的路由歧义节点 → "__route__" 是对的；
      但 **resume 续程是直接驱动子图**，冒上来的是**子图**的 interrupt，
      硬写 "__route__" 会把 _THREAD_INTENT 从 "analysis" 改写成 "__route__"，
      于是下一次 resume 去驱动【已跑到 END 的父图】→ 零事件 → 流程静默停住、
      一行日志都不打。
      真机链路：第一轮评审 target=skill → 中断 → 用户选 skill → skill 升级成功
      → 重跑分析 → 第二轮评审又判 target=skill → 又要中断，
      而此时登记已被改成 "__route__" → 第二次选择后彻底卡死。
      ⇒ 调用方必须把"当前正在驱动哪个图"传进来，这个函数不许自己猜。
      ⚠ 同 343 行那条注释记的 mining bug 是**同一个失效**：那次只修了 resume 侧
        "要重新登记"，没修产 intent 的这一侧，于是"重新登记"登记了错的值。
    """
    mode, data = chunk["type"], chunk["data"]
    if mode == "custom":
        et = data.get("type", "progress")
        sse_event = et if et in _ROUTE_SSE_EVENTS else "progress"
        return sse_event, data
    if mode == "updates":
        # 子图直接驱动（resume 续程）时，interrupt 以 {'__interrupt__': (...)} 冒泡；
        # parent 图驱动时由 supervisor._drive_subgraph 转发为 custom interrupt 事件，不走这里。
        if isinstance(data, dict) and "__interrupt__" in data:
            intr = data["__interrupt__"]
            payload = intr[0].value if intr else {}
            # payload 里没带 intent 时用调用方给的 default_intent：
            # 首程（父图驱动）= "__route__"（路由歧义 route_interrupt 节点）；
            # resume 续程（子图驱动）= 那个子图的 intent。见本函数 docstring。
            body = {"type": "interrupt", "resumable": True, "intent": default_intent}
            if isinstance(payload, dict):
                body.update(payload)
            else:
                body["value"] = payload
            return "interrupt", body
        # 普通节点完成心跳
        node = next(iter(data)) if data else ""
        return "status", {"node": node, "status": _t("general.routes.completed")}
    return "progress", {"message": ""}


@app.post("/route")
async def route_request(
    message: str = Form(""),
    file: UploadFile = File(None),
    target_column: str = Form(""),
    thread_id: str = Form(""),      # 非空 + resume_value 非空 → resume 续程（不新建 thread）
    resume_value: str = Form(""),   # 用户对 interrupt 的答复（JSON 字符串，如 {"action":"edit","column":"销售额"}）
):
    """统一入口：主管图内部完成意图路由 + 分发到子智能体，返回 SSE 流。

    两种模式：
    - 首程（默认）：存文件 -> 画像 -> 新建 thread -> 主管图 astream。
    - resume 续程（带 thread_id + resume_value）：子图之前 interrupt 暂停，
      此处用 Command(resume=...) 直接驱动【对应子图】续跑（parent 已结束，绕过它）。
    """
    from fastapi.responses import JSONResponse

    # ---------- resume 续程分支 ----------
    # 通用助手的确认卡片也从这里续跑（不另开续跑口，同图基工坊）；会话在 general_agents.routes 里
    if thread_id and resume_value:
        from .general_agents import routes as _general
        if _general.has_session(thread_id):
            try:
                _ans = json.loads(resume_value)
            except (json.JSONDecodeError, TypeError):
                _ans = resume_value
            return _general.resume_response(thread_id, _ans)

    # 通用助手续跑不依赖主管图，所以 501 检查放在它后面
    if main_agent is None:
        return JSONResponse(status_code=501,
                            content={"error": _main_agent_build_error or "主管图未就绪"})

    if thread_id and resume_value:
        from langgraph.types import Command
        intent = _THREAD_INTENT.get(thread_id, "")
        agent = _resumable_agent(intent)
        if agent is None:
            return JSONResponse(status_code=409, content={
                "error": f"thread {thread_id} 无可 resume 的中断（可能已完成/超时/服务重启），请重新发起"})
        # resume_value 允许是 JSON（结构化答复）或裸字符串；容错解析
        try:
            answer = json.loads(resume_value)
        except (json.JSONDecodeError, TypeError):
            answer = resume_value
        config = {"configurable": {"thread_id": thread_id}}

        async def resume_generator():
            yield {"event": "metadata", "data": json.dumps({"thread_id": thread_id, "resumed": True}, ensure_ascii=False)}
            still_interrupted = False
            # ★★ 零事件哨兵（2026-09-14 真机 4603f38f）：驱动一个**已跑到 END**的图，
            #   astream 会正常返回、一个 chunk 都不产、不抛异常 —— 表现就是
            #   "前端选完之后什么都没发生"，后端日志一行都没有，无从排查。
            #   这个失效形态的全部危害就在于它是静默的 ⇒ 把静默本身变成显式错误。
            _n_chunks = 0
            try:
                async for chunk in agent.astream(
                    Command(resume=answer), config=config,
                    stream_mode=["updates", "custom"], version="v2",
                ):
                    # ★ 传 intent：续程驱动的是子图，冒上来的裸 interrupt 属于**它**，
                    #   不是父图的路由歧义。默认值会把登记改写成 "__route__"，
                    #   下一次 resume 就去驱动已结束的父图 → 零事件、静默卡死。
                    event, data = _chunk_to_sse(chunk, default_intent=intent)
                    _n_chunks += 1
                    if event == "interrupt":
                        still_interrupted = True   # 续程可能再次中断（如改的列仍无效）
                        # 关键：续程中【新冒出】的中断可能属于不同的图，必须按其 intent 重新登记，
                        # 否则下一次 resume 仍按旧 intent 驱动错误的图。典型链路：
                        # resume1 驱动父图("__route__")选 mining → 父图续跑进子图并转发出子图的
                        # missing_target(intent="mining") → 若不更新登记，resume2 仍读 "__route__"
                        # 去驱动【已跑完到 END 的父图】→ 零事件、训练从没开始 → 产物 404。
                        _THREAD_INTENT[thread_id] = data.get("intent") or intent
                    yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
            except Exception as e:  # noqa: BLE001
                logger.error("route resume failed: thread={} intent={}\n{}", thread_id, intent, traceback.format_exc())
                yield {"event": "error", "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
            if _n_chunks == 0:
                # 唯一已知成因：登记的 intent 指向一个已经跑完的图（见上面的哨兵注释）。
                _err = (f"续程未产生任何事件（intent={intent!r}）——"
                        f"该图可能已运行结束，无法 resume。请重新发起本次分析。")
                logger.error(f"resume: {_err} thread={thread_id}")
                yield {"event": "error", "data": json.dumps({"error": _err}, ensure_ascii=False)}
            # 本次续程未再中断 → 该 thread 的中断生命周期结束，清登记
            if not still_interrupted:
                _THREAD_INTENT.pop(thread_id, None)
            yield {"event": "done", "data": json.dumps({"thread_id": thread_id})}

        return EventSourceResponse(resume_generator())

    # ---------- 首程 ----------
    # 交付后首次使用时模型三项是空的：直接说清楚，而不是让 LLM 调用在流里报一串英文连接错误
    _miss = missing_model_keys()
    if _miss:
        return JSONResponse(status_code=412, content={
            "error": _t("general.routes.no_chat_model_configured_enter_the_endpoint_url_api_key"),
            "code": "settings_required", "missing": _miss})
    thread_id = str(uuid.uuid4())
    local_path, profile, has_file = "", None, False
    if file is not None and file.filename:
        if not file.filename.endswith((".xlsx", ".xls")):
            return JSONResponse(status_code=400, content={"error": "仅支持 .xlsx / .xls 文件"})
        save_dir = os.path.join("output", thread_id)
        os.makedirs(save_dir, exist_ok=True)
        local_path = os.path.join(save_dir, file.filename)
        with open(local_path, "wb") as f:
            f.write(await file.read())
        has_file = True
        try:
            from .infra.data_profiler import profile_excel
            profile = profile_excel(local_path)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"路由前画像失败: {e}")
            profile = None

    init_state = {
        "messages": [HumanMessage(content=message or "")],
        "thread_id": thread_id, "user_message": message,
        "file_path": local_path, "file_name": file.filename if has_file else "",
        "data_profile": profile or {}, "has_file": has_file,
        "target_column": target_column,
    }
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator():
        yield {"event": "metadata", "data": json.dumps({"thread_id": thread_id}, ensure_ascii=False)}
        try:
            async for chunk in main_agent.astream(
                init_state, config=config, stream_mode=["updates", "custom"], version="v2",
            ):
                event, data = _chunk_to_sse(chunk)
                if event == "interrupt":
                    # 登记 thread→intent，resume 分支据此驱动正确的图：
                    # mining 子图中断带 intent="mining"；父图路由歧义中断带 intent="__route__"。
                    _THREAD_INTENT[thread_id] = data.get("intent") or "mining"
                yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
        except Exception as e:  # noqa: BLE001
            logger.error("route stream failed: thread={}\n{}", thread_id, traceback.format_exc())
            yield {"event": "error", "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
        yield {"event": "done", "data": json.dumps({"thread_id": thread_id})}

    return EventSourceResponse(event_generator())


@app.get("/mining/model/{thread_id}")
async def get_model_result(thread_id: str):
    """获取训练结果：指标、报告、诊断图、模型资产文件列表。"""
    from fastapi.responses import JSONResponse

    model_dir = os.path.join("output", thread_id, "model")
    if not os.path.isdir(model_dir):
        return JSONResponse(status_code=404, content={"error": "训练结果不存在"})

    # 指标
    metrics = {}
    metrics_path = os.path.join(model_dir, "metrics.json")
    if os.path.exists(metrics_path):
        with open(metrics_path, "r", encoding="utf-8") as f:
            metrics = json.load(f)
        test_path = os.path.join(model_dir, "test_metrics.json")
        if os.path.isfile(test_path):
            with open(test_path, encoding="utf-8") as f:
                metrics.update(json.load(f))

    # 报告
    report = ""
    report_path = os.path.join(model_dir, "report.md")
    if os.path.exists(report_path):
        with open(report_path, "r", encoding="utf-8") as f:
            report = f.read()

    # 诊断图 + 资产文件（对外暴露为 /output 静态路径）
    charts, artifacts = [], []
    for fname in os.listdir(model_dir):
        url = f"/output/{thread_id}/model/{fname}"
        if fname.endswith(".png"):
            charts.append(url)
        elif fname.endswith((".pth", ".pkl", ".json", ".cbm")):
            artifacts.append(url)

    return {
        "thread_id": thread_id,
        "metrics": metrics,
        "report": report,
        "charts": charts,
        "artifacts": artifacts,
    }


@app.get("/script/artifact/{thread_id}")
async def get_script_artifact(thread_id: str):
    """获取脚本生成的交付产物（对齐 GET /mining/model/{tid} 的形态）。

    主交付物是 zip（result/ 结果 + 脚本 .py + 说明.txt）。
    zip 打包失败时 zip 为空、script/results 仍可用（deliver 的降级路径）。
    degraded=true 表示脚本未通过完整评审但仍交付了，前端应显著提示用户先试跑核对。

    ★ 前端展示顺序建议：**results 在前、zip/script 在后**。
      results 里是用户上传那份数据跑出来的真实结果，不装任何东西就能打开；
      脚本是"以后自己重复跑"用的，需要 Python。把脚本摆在最前面会让用户
      以为整个交付物都要先配环境才能用。
    """
    from fastapi.responses import JSONResponse

    script_dir = os.path.join("output", thread_id, "script")
    if not os.path.isdir(script_dir):
        return JSONResponse(status_code=404, content={"error": "脚本产物不存在"})

    base_url = f"/output/{thread_id}/script"
    zip_url, script_url, readme_url = "", "", ""
    readme_text = ""

    for fname in sorted(os.listdir(script_dir)):
        full = os.path.join(script_dir, fname)
        if not os.path.isfile(full):
            continue
        if fname.endswith(".zip"):
            zip_url = f"{base_url}/{fname}"
        elif fname.endswith(".py"):
            script_url = f"{base_url}/{fname}"
        elif fname == "说明.txt":
            readme_url = f"{base_url}/{fname}"
            try:
                # ★ utf-8-sig：deliver 带 BOM 写（Windows 记事本不带 BOM 会显示乱码）。
                #   这里必须同样用 utf-8-sig 读，否则 readme_text 开头会多一个 ﻿，
                #   前端渲染出一个不可见字符、"未通过完整评审" 的判定也可能被它错开。
                with open(full, "r", encoding="utf-8-sig") as f:
                    readme_text = f.read()
            except OSError:
                pass

    # 结果文件（可能有子目录，如 result/输出结果/销售.xlsx）
    results = []
    result_dir = os.path.join(script_dir, "result")
    if os.path.isdir(result_dir):
        for root, _dirs, files in os.walk(result_dir):
            for fname in sorted(files):
                rel = os.path.relpath(os.path.join(root, fname), script_dir)
                results.append(f"{base_url}/" + rel.replace("\\", "/"))

    # 降级留痕：使用说明里带警告块 = 未通过完整评审（deliver 写的）
    degraded = any(marker in readme_text for marker in ("未通过完整评审", "has not passed full review"))

    # ★ 主交付物（2026-09-28）：结果表 + 它的 sheet 清单，前端据此插 sheet。
    #   按文件现读 sheet，不另存元数据 —— 历史记录里打开旧任务时也能拿到。
    #   旧任务可能有多个 xlsx（改契约前的多文件拆分），那种情况 result_xlsx 留空，前端退回 results 列表。
    xlsx = [u for u in results if u.lower().endswith(".xlsx")]
    result_xlsx, result_sheets = "", []
    if len(xlsx) == 1:
        result_xlsx = xlsx[0]
        try:
            import pandas as pd
            local = os.path.join(script_dir, *xlsx[0][len(base_url) + 1:].split("/"))
            result_sheets = [{"name": str(n), "rows": int(len(df)), "cols": int(len(df.columns))}
                             for n, df in pd.read_excel(local, sheet_name=None).items()]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"/script/artifact: 读结果表 sheet 失败 {thread_id}: {e}")

    return {
        "thread_id": thread_id,
        "result_xlsx": result_xlsx,
        "result_sheets": result_sheets,
        "zip": zip_url,
        "script": script_url,
        "results": results,
        "readme": readme_url,
        "readme_text": readme_text,
        "degraded": degraded,
        "zip_failed": not zip_url,
    }


@app.get("/analysis/report/{thread_id}")
async def get_report(thread_id: str):
    """获取分析报告和图表列表"""
    report_path = os.path.join("output", thread_id, "report.md")
    charts_dir = os.path.join("output", thread_id, "charts")

    if not os.path.exists(report_path):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=404, content={"error": "报告不存在"})

    with open(report_path, "r", encoding="utf-8") as f:
        report_content = f.read()

    chart_files = []
    if os.path.isdir(charts_dir):
        chart_files = [
            f"/output/{thread_id}/charts/{fname}"
            for fname in os.listdir(charts_dir)
            if fname.endswith((".png", ".jpg", ".svg"))
        ]

    return {"thread_id": thread_id, "report": report_content, "charts": chart_files}


@app.get("/analysis/dashboard/{thread_id}")
def get_dashboard(thread_id: str):
    """获取仪表盘访问链接：在跑直接给 URL，不在跑就按磁盘上的 app.py 拉起来再给。

    ★ 同步 def（FastAPI 放线程池跑）：冷启动要阻塞等端口就绪几秒，不能卡住事件循环。
    返回的 URL 保证当场能打开 —— 原先直接回 dashboard.json 里写死的 ready:true，
    进程一死链接就失效，前端还以为是好的。
    """
    from fastapi.responses import JSONResponse
    from .infra.local_dashboard import is_valid_thread_id
    if not is_valid_thread_id(thread_id):
        return JSONResponse(status_code=400, content={"error": "thread_id 格式不对"})
    try:
        url = get_dashboard_manager().relaunch(thread_id)
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": f"仪表盘不存在: {e}"})
    except RuntimeError as e:
        logger.error(f"仪表盘拉起失败 thread={thread_id}: {e}")
        return JSONResponse(status_code=500, content={"error": f"仪表盘启动失败: {str(e)[:300]}"})
    return {"thread_id": thread_id, "dashboard_url": url, "ready": True}


@app.post("/analysis/dashboard/{thread_id}/stop")
async def stop_dashboard(thread_id: str):
    """停止本地仪表盘进程"""
    get_dashboard_manager().stop(thread_id)
    return {"thread_id": thread_id, "stopped": True}


@app.get("/analysis/dashboard")
async def list_dashboards():
    """列出所有运行中的本地仪表盘"""
    return {"dashboards": get_dashboard_manager().list_active()}


@app.post("/analysis/dashboard/cleanup-all")
async def cleanup_all_dashboards():
    """停掉所有 thread 的仪表盘进程（atexit 已移除，需要手动收尾）"""
    mgr = get_dashboard_manager()
    active_before = mgr.list_active()
    mgr.cleanup_all()
    return {"stopped": active_before}


@app.get("/analysis/screenshots/{thread_id}")
async def get_screenshots(thread_id: str):
    """获取各阶段截图列表"""
    from fastapi.responses import JSONResponse
    screenshot_dir = os.path.join("output", thread_id, "screenshots")
    if not os.path.isdir(screenshot_dir):
        return JSONResponse(status_code=404, content={"error": "截图不存在"})
    files = [
        f"/output/{thread_id}/screenshots/{fname}"
        for fname in os.listdir(screenshot_dir)
        if fname.endswith(".png")
    ]
    return {"thread_id": thread_id, "screenshots": files}


@app.get("/analysis/screenshots/{thread_id}/{stage}")
async def get_screenshot_by_stage(thread_id: str, stage: str):
    """获取指定阶段的截图"""
    from fastapi.responses import FileResponse, JSONResponse
    png_path = os.path.join("output", thread_id, "screenshots", f"{stage}.png")
    if not os.path.exists(png_path):
        return JSONResponse(status_code=404, content={"error": f"截图 {stage} 不存在"})
    return FileResponse(png_path, media_type="image/png")


def _count_available_models() -> int:
    """可用于预测的已训练模型数（读失败按 0，不让 /health 因此报错）。"""
    try:
        from .ann_predict.registry import list_models
        return len(list_models())
    except Exception:  # noqa: BLE001
        return 0


@app.get("/models")
async def list_available_models():
    """可用于预测的已训练模型清单 —— 供前端展示"用哪个模型"的下拉选项。

    只返回冒烟测试通过、产物齐备（非 stale）的模型，即 POST /predict 真的能用的那些。
    """
    try:
        from .ann_predict.registry import list_models
        models = list_models()
    except Exception as e:  # noqa: BLE001
        return {"models": [], "error": str(e)}
    return {"models": [{
        "model_id": m.get("model_id", ""),
        "target_column": m.get("target_column", ""),
        "task_type": m.get("task_type", ""),
        "model_kind": m.get("model_kind", "ann"),   # 10-21：ann / linear / random_forest
        "required_columns": m.get("raw_input_columns", []),
        "metrics": m.get("metrics", {}),
        "usability": m.get("usability", ""),
        "created_at": m.get("created_at", ""),
    } for m in models]}


@app.get("/models/orphans")
async def list_orphan_models():
    """列出【磁盘上有产物、但不在可预测清单里】的模型目录（孤儿）。

    孤儿的来源：训练失败/未达标（当初就没登记）、用户删了清单条目但留了文件、
    历史遗留。它们占着磁盘却不可用，且目录名是 uuid，人工认不出哪个是哪个。

    只报告不删。按占用降序，让用户挑着删。
    """
    try:
        from .ann_predict.registry import find_orphans
        orphans = find_orphans()
    except Exception as e:  # noqa: BLE001
        return {"orphans": [], "count": 0, "total_mb": 0.0, "error": str(e)}
    return {"orphans": orphans, "count": len(orphans),
            "total_mb": round(sum(o["size_mb"] for o in orphans), 2)}


@app.delete("/models/orphans")
async def purge_orphan_models(confirm: bool = False, thread_ids: str = ""):
    """批量删除孤儿目录。★ 不可逆，必须 confirm=true。

    Query 参数：
      confirm     必须显式传 true，否则拒绝（防误触发批量删除）
      thread_ids  可选，逗号分隔。只删指定的几个；不传则删全部孤儿

    先调 GET /models/orphans 看清单，再决定删哪些。
    """
    if not confirm:
        return {"error": "这会永久删除文件，请显式传 confirm=true 确认",
                "hint": "先调 GET /models/orphans 查看将被删除的内容"}
    try:
        from .ann_predict.registry import purge_orphans
        ids = [s.strip() for s in thread_ids.split(",") if s.strip()] or None
        return purge_orphans(thread_ids=ids)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"/models/orphans DELETE 失败: {e}")
        return {"error": str(e)}


@app.delete("/models/{model_id}")
async def delete_model_endpoint(model_id: str):
    """删除一个模型：移出可预测清单 + 删掉磁盘产物目录。★ 不可逆。

    删的是 output/{tid}/model/ 这一层，【不动】同目录下的 predict/（预测结果）——
    那是另一回事，用户可能还要用。

    幂等：删不存在的 model_id 返回 ok=false 而非报错。
    """
    try:
        from .ann_predict.registry import delete_model
        result = delete_model(model_id, purge_files=True)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"/models/{model_id} DELETE 失败: {e}")
        return {"ok": False, "model_id": model_id, "error": str(e)}
    return result


@app.post("/predict")
async def predict_endpoint(
    file: UploadFile = File(...),
    model_id: str = Form(""),
    message: str = Form(""),
    force: bool = Form(False),
):
    """用已训练模型对新数据出预测 —— 同步返回，供前端"预测"按钮直调。

    输入契约：由前端统一保证单任务单 sheet（与 Tabula 各业务线一致）。
    输出契约：结果表 output/{tid}/predict/result.xlsx 写入规范工作表名，并随响应返回
    result_url / sheet_name / result_sheets，便于插件通过 InsertWorkbookSheets
    直接追加为当前工作簿的新 sheet。

    校验不通过时默认返回 validation_message 与 can_force：
    - 缺必需列 / 空表：can_force=False，不可强行预测；
    - 未见类别过多等可忽略问题：can_force=True，前端可带 force=true 重调，
      结果表会自动写入留痕备注，无需跳转 /route 对话流。

    ★ 刻意【不】检查 predict_agent 是否就绪：本端点全程只调确定性内核
    （load_bundle / validate_input / predict），根本不经过那张图。原先抄
    ann_trainer 的模板加了 `if predict_agent is None: return error`，
    结果是"图编译失败 → 明明能用的预测也被拒服务"，属虚假耦合，已删。
    """
    thread_id = str(uuid.uuid4())
    tmp_dir = os.path.join("output", thread_id)
    os.makedirs(tmp_dir, exist_ok=True)
    safe_name = os.path.basename(file.filename or "input.xlsx") or "input.xlsx"
    file_path = os.path.join(tmp_dir, safe_name)
    with open(file_path, "wb") as f:
        f.write(await file.read())

    from .ann_predict.export import read_predict_dataframe, write_predict_result
    from .ann_predict.registry import get_model, match_models, pick_best
    from .ann_predict.inference import load_bundle, predict as run_predict
    from .ann_predict.validate import summarize, validate_input

    try:
        df = read_predict_dataframe(file_path)
    except Exception as e:  # noqa: BLE001
        return {"error": _t("predict.run_predict.failed_to_read_the_data_file", v1=e)}

    # ---- 选模型：显式指定优先，否则按列匹配自动选 ----
    record = None
    if model_id.strip():
        record = get_model(model_id.strip())
        if record is None:
            return {"error": _t("predict.select_model.cannot_find_specified_model_it_may_have", v1=model_id)}
    else:
        cands = match_models(list(df.columns), mentioned_target=message.strip())
        best, why = pick_best(cands)
        if best is None:
            # 同步端点不 interrupt：把候选连同原因一并返回，让前端弹窗让用户选，
            # 用户选完带 model_id 再调一次（一个来回，仍是秒级）。
            return {"error": why, "need_pick": True, "candidates": [{
                "model_id": c["record"]["model_id"],
                "target_column": c["record"].get("target_column", ""),
                "score": c["score"], "reason": c["reason"],
                "missing_columns": c["missing_columns"],
            } for c in cands[:5]]}
        record = best["record"]

    # ---- 校验 ----
    if record.get("model_kind") == "catboost":
        try:
            df = read_predict_dataframe(file_path, model_kind="catboost")
        except Exception as e:  # noqa: BLE001
            return {"error": _t("predict.run_predict.failed_to_read_the_data_file", v1=e)}
    scaler = None
    try:
        import pickle
        sp = os.path.join(record.get("artifacts_dir", ""), "scaler.pkl")
        if os.path.isfile(sp):
            with open(sp, "rb") as f:
                scaler = pickle.load(f)
    except Exception:  # noqa: BLE001
        pass
    validation = validate_input(df, record, scaler=scaler)
    forced = False
    if not validation["ok"]:
        # 缺必需列 / 空表在物理上无法构造特征矩阵，即使 force=True 也不放行
        can_force = not any(
            i["code"] in ("empty_data", "missing_columns")
            for i in validation.get("issues", [])
        )
        if not (force and can_force):
            return {
                "error": _t("predict.validate.the_following_issues_prevent_normal_prediction"),
                "validation_message": summarize(validation),
                "validation": validation,
                "can_force": can_force,
                "model_id": record.get("model_id", ""),
            }
        forced = True

    # ---- 推理 ----
    try:
        bundle = load_bundle(record.get("artifacts_dir", ""),
                             task_type=record.get("task_type", ""))
        result = run_predict(df, bundle, record)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"/predict 推理失败: {e}")
        return {"error": _t("predict.run_predict.prediction_failed", v1=e)}

    target = record.get("target_column", _t("predict.run_predict.predicted_value"))
    try:
        _, summary, out = write_predict_result(
            df, result, record, thread_id,
            validation=validation, force_predict=forced,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"/predict 写结果文件失败: {e}")
        return {"error": _t("predict.run_predict.prediction_completed_but_writing_the_result_file", v1=e)}

    return {
        "thread_id": thread_id,
        "model_id": record.get("model_id", ""),
        "target_column": target,
        "task": result["task"],
        "n_rows": summary["n_rows"],
        "result_url": summary["result_url"],
        "sheet_name": summary["sheet_name"],
        "result_sheets": summary["result_sheets"],
        "distribution": summary.get("distribution"),
        "note": summary.get("note", ""),
        "forced": forced,
        "warnings": summary["warnings"],
        # 预览前 20 行，前端可直接渲染表格而不必先下载文件
        "preview": json.loads(out.head(20).to_json(orient="records", force_ascii=False)),
    }


@app.get("/health")
async def health():
    from .infra.settings_http import get_settings_revision, missing_required
    _miss = missing_required()
    return {
        "status": "ok",
        "app_lang": _get_lang(),
        "boot_id": _BOOT_ID,
        "settings_revision": get_settings_revision(),
        # 必填配置是否齐全（false → 前端引导去设置页；详情见 GET /settings）
        "settings_ready": not _miss,
        "missing_required": [m["key"] for m in _miss],
        "analysis_agent_ready": analysis_agent is not None,
        "analysis_agent_note": _analysis_build_error,
        "mining_agent_ready": ann_trainer_agent is not None,
        "mining_agent_note": _mining_build_error,
        # 有几个已训练好、可用于「数据模型」页 POST /predict 的模型
        "available_models": _count_available_models(),
        "script_agent_ready": script_agent is not None,
        "script_agent_note": _script_build_error,
        "router_ready": router is not None,
        "router_note": _router_build_error,
        "main_agent_ready": main_agent is not None,
        "main_agent_note": _main_agent_build_error,
    }

if __name__ == "__main__":
    # reload_dirs: 只监视 v3 代码目录，避免 output/ 下生成的 app.py 触发整进程重启
    uvicorn.run(
        "v3.main:app",
        host="127.0.0.1",
        port=backend_port(),
        reload=False,
        reload_dirs=["v3"],
    )
