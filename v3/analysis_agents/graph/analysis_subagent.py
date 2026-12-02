"""主图（主管）—— v3 端到端管线（IMPLEMENTATION_PLAN.md §1、阶段 1-2）。

取代旧 graph.py（6 节点线性、planning 硬编码）。

管线（阶段 1-2 已接线；阶段 3 的 review_expert 回边见 TODO）：
  data_profiling → insight → planning
    → [data_cleaning]?           （execution_plan.need_cleaning）
    → [ui_design | default_layout] （execution_plan.complexity）
    → skill_select
    → analysis（ChartSpec 循环子图）
    → deploy_dashboard → generate_report
    → [multimodal_review]?        （complex 且配了视觉模型）
    → memory → END

两层评审位置（勿混）
- 内层 visual_review：在 analysis 子图内部（已实现），判断"这张图代码画对没"。
- 外层 review_expert：在本主图末尾（阶段 3），判断"整体符合任务没"，回退到 planning。
"""
from __future__ import annotations

from v3.infra.i18n import t

import json
import os

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from loguru import logger

from ..state import SupervisorState, CodeGenState
from ...config import retry_config
from ...infra.sandbox import DaytonaSandboxManager, SANDBOX_DATA_DIR
from ...infra.data_profiler import profile_excel
from pathlib import Path

from ...infra.local_dashboard import (
    deploy_local_dashboard, wait_dashboard_ready, _update_dashboard_json,
)
from ...infra.streaming import stream_think
from ..prompts import REPORT_SYSTEM_PROMPT, REPORT_PROMPT_TEMPLATE

from ..agents.insight_agent import create_insight_node
from ..agents.skill_select import create_skill_select_node, default_layout_builder
from ..agents.ui_design_agent import create_ui_design_subgraph
from ..agents.data_cleaning_agent import create_data_cleaning_subgraph
from ..agents.chart_insights import create_chart_insights_node
from ..agents.multimodal_review import create_multimodal_review_node
from ...agents.memory_agent import create_memory_node
from ..agents.planning_agent import create_planning_node, create_supervisor_dispatch
from ..agents.review_expert import create_review_expert_node
from ..agents.review_choice import (create_refine_directive_node,
                                    create_review_choice_node)
from ...agents.skill_loader import get_available_skills
from ...agents.skill_gen_agent import create_skill_gen_subgraph
from .analysis_gen_code_subagent import create_analysis_subgraph


def _format_execution_history(executed_code: list[dict]) -> str:
    """格式化代码执行历史，用于报告生成"""
    parts = []
    for i, rec in enumerate(executed_code, 1):
        parts.append(t('analysis.analysis.code_section', v1=i, v2=rec.get('stage', 'unknown')))
        parts.append(f"```python\n{rec.get('code', '')}\n```")
        if rec.get("output"):
            parts.append(t('analysis.analysis.execution_output', v1=rec['output'][:500]))
        if rec.get("error"):
            parts.append(t('analysis.analysis.error_information', v1=rec['error'][:300]))
        parts.append("")
    return "\n".join(parts) if parts else t('analysis.analysis.no_execution_history')


def create_analysis_agent(
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1",
    daytona_api_key: str = "",
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model_name: str = "",
):
    """创建 v3 数据分析智能体（主管 + 多子智能体架构），返回编译好的 LangGraph。"""

    llm = ChatOpenAI(base_url=base_url, api_key=api_key, model=model, temperature=0.3)

    sandbox_mgr = DaytonaSandboxManager(api_key=daytona_api_key)

    eff_vision_base = vision_base_url or base_url
    eff_vision_key = vision_api_key or api_key
    eff_vision_model = vision_model_name or model

    # 子图 / 子智能体
    analysis_subgraph = create_analysis_subgraph(
        base_url=base_url, api_key=api_key, model=model, sandbox_mgr=sandbox_mgr,
        vision_base_url=eff_vision_base, vision_api_key=eff_vision_key,
        vision_model_name=eff_vision_model,
    )
    insight_node = create_insight_node(base_url, api_key, model)
    planning_node = create_planning_node(base_url, api_key, model)
    skill_select_node = create_skill_select_node(base_url, api_key, model)
    skill_gen_subgraph = create_skill_gen_subgraph(base_url, api_key, model)
    ui_design_subgraph = create_ui_design_subgraph(base_url, api_key, model)
    data_cleaning_subgraph = create_data_cleaning_subgraph(base_url, api_key, model)
    multimodal_review_node = create_multimodal_review_node(
        vision_base_url, vision_api_key, vision_model_name  # 未配则 noop
    )
    chart_insights_node = create_chart_insights_node(
        vision_base_url, vision_api_key, vision_model_name  # 未配则 noop（交空，不伪造）
    )
    memory_node = create_memory_node(base_url, api_key, model)
    review_expert_node = create_review_expert_node(
        base_url, api_key, model,
        vision_base_url=vision_base_url, vision_api_key=vision_api_key, vision_model=vision_model_name,
    )
    supervisor_dispatch = create_supervisor_dispatch(base_url, api_key, model)
    # 外评审二选一中断（2026-09-10）：评审判不合格且 target ∈ {skill, ui_design} 时，
    # 让用户拍板方向 + 写意见，再把意见想成具体改法。其余三个 target 行为不变。
    review_choice_node = create_review_choice_node()
    # 教训 wiki T03：两个评审节点各包一层，沉淀分派/清单/用户选择事件（节点本身不改）
    from ...lesson_wiki.harvest.analysis import wrap_review_choice, wrap_review_expert
    review_expert_node = wrap_review_expert(review_expert_node)
    review_choice_node = wrap_review_choice(review_choice_node)
    refine_directive_node = create_refine_directive_node(base_url, api_key, model)
    # 教训 wiki T10：决策点查阅（classic 下包装层直通，prompt 逐字节不变）+ 任务后反馈 / 编译
    from ...config import lesson_config as _lc
    from ...config import retry_config as _rc
    from ...lesson_wiki.consult import with_lessons
    from ...lesson_wiki.feedback import wrap_memory_node
    planning_node = with_lessons(planning_node, intent="analysis", decision_point="planning",
                                 node="analysis_planning")
    # 评审清单：单独开关（默认关）；评审超限早退那一支不拼 prompt，也不查（否则会白记一次 hit）
    review_expert_node = with_lessons(
        review_expert_node, intent="analysis", decision_point="review", node="review_expert",
        gate=lambda s: _lc.review_checklist
        and s.get("review_retry", 0) < _rc.max_review_retry)
    memory_node = wrap_memory_node(memory_node, intent="analysis")

    # ==================== 主管节点 ====================

    def data_profiling_node(state: SupervisorState) -> dict:
        writer = get_stream_writer()
        thread_id = state.get("thread_id", "default")

        # 全局绑定 thread_id 到 loguru extra，后续所有 logger 调用自动携带
        # （LangGraph 同进程单线程执行，一次绑定全图生效）
        logger.configure(extra={"thread_id": thread_id})

        writer({"type": "progress", "message": t('analysis.analysis.creating_the_sandbox_environment')})
        logger.info("开始数据感知...")

        sandbox_id = sandbox_mgr.create_sandbox(thread_id)
        logger.info(f"沙箱已创建: {sandbox_id}")

        writer({"type": "progress", "message": t('analysis.analysis.uploading_the_file_to_the_sandbox')})
        sandbox_mgr.upload_file(state["file_path"], f"{SANDBOX_DATA_DIR}/input.xlsx")

        writer({"type": "progress", "message": t('analysis.analysis.analyzing_the_data_structure')})
        profile = profile_excel(state["file_path"])
        logger.info(f"数据画像完成: {profile['row_count']}行 x {profile['column_count']}列")
        writer({"type": "progress",
                "message": t('analysis.analysis.data_profiling_complete_rows_x_columns', v1=profile['row_count'], v2=profile['column_count'])})

        return {"data_profile": profile, "sandbox_id": sandbox_id,
                "executed_code": [], "chart_files": []}

    def data_cleaning_node(state: SupervisorState) -> dict:
        """调用数据清洗子图（可选，由 execution_plan.need_cleaning 决定是否进入）。"""
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.analysis.entering_the_data_cleaning_subagent')})
        result = data_cleaning_subgraph.invoke({
            "data_profile": state.get("data_profile", {}),
            "insight_report": state.get("insight_report", {}),
            "file_path": state.get("file_path", ""),
            "sandbox_id": state.get("sandbox_id", ""),
            "retry_count": 0,
        })
        return {
            "cleaning_code": result.get("cleaning_code", ""),
            "cleaning_summary": result.get("cleaning_summary", ""),
        }

    def ui_design_node(state: SupervisorState) -> dict:
        """调用 UI 设计子图（complex 路径）。输出 layout_plan。

        ★ 评审驱动重排版时必须把"评审意见 + 上一轮读数 + 上一版布局"带进去
          （2026-08-19 真机）：外层评审判 target=ui_design 后，本节点原先只传
          insight/列清单/skill 列表/意图 —— 评审那句"图表选型与报告核心结论不匹配"
          被整句丢弃，子图于是从同一份输入盲重生成一版，等于再抽一次随机结果。
          实测第 2 轮重排版后 销售额复用 4→5 张、产品类别 2→4 张、覆盖率 47% 未动。
          codegen 是按 ChartSpec 施工（_chart_directive 明写"不要自由挑列"），
          所以只要这里把意见传到、子图改了 x/y_column，出图必然跟着变。
        """
        writer = get_stream_writer()
        directive = state.get("supervisor_directive") or {}
        # 只在"评审判不合格 → 分派回 ui_design"时才算评审驱动；
        # 首次进入（无 directive）保持原行为不变。
        _is_review_driven = directive.get("target") == "ui_design"
        _suggestion = ""
        if _is_review_driven:
            _suggestion = (directive.get("suggestion") or "").strip()
            _reason = (directive.get("reason") or "").strip()
            # suggestion 可能为空（评审只写了 reason），两者都带上更稳
            _suggestion = "\n".join(x for x in (_suggestion, _reason) if x) or ""

        writer({"type": "progress",
                "message": (t('analysis.analysis.redesigning_the_layout_based_on_final_review') if _suggestion
                            else t('analysis.analysis.entering_the_ui_design_subagent'))})
        # 教训 wiki T10：ui_design 决策点。子图 state 隔离，经验块作为输入字段透传（classic 下为空串）
        from ...lesson_wiki.consult import consult as _consult, merged_injected as _merged
        _lw_text, _lw_injected = _consult("analysis", "ui_design", state, node="ui_design",
                                          writer=writer)
        result = ui_design_subgraph.invoke({
            "lesson_block": _lw_text,
            "insight_report": state.get("insight_report", {}),
            # ★ 每次调用时现查，不用模块加载时的快照（2026-08-28）：
            #   原先传 AVAILABLE_SKILLS —— 那是 import 时算的 12 个**内置**名。
            #   skill_upgrade 在同一进程内新注册的 `viz_trend_v2` 不在里面，
            #   于是重排版时 ui_design 既看不到这个变体（prompt 里没有），
            #   校验也判它不合法 → 刚升级的变体被静默退回基座。
            #   get_available_skills() 每次重读 _registry.json，能看到本轮新注册的。
            "available_skills": get_available_skills(),
            "data_profile": state.get("data_profile", {}),
            "user_intent": state.get("user_intent", ""),
            "retry_count": 0,
            "review_suggestion": _suggestion,
            "chart_metrics": state.get("chart_metrics", {}) if _is_review_driven else {},
            "previous_plan": state.get("layout_plan") if _is_review_driven else None,
        })
        layout_plan = result.get("layout_plan")
        if not layout_plan:
            logger.warning("ui_design 未产出 layout_plan，降级到 default_layout_builder")
            layout_plan = default_layout_builder(
                state.get("insight_report", {}), state.get("data_profile", {})
            )
            # 降级布局没用到 LLM → 经验块没进任何 prompt，不记注入（计 hit 会虚高）
            _lw_injected = []
        return {"layout_plan": layout_plan, **_merged(state, _lw_injected)}

    def default_layout_node(state: SupervisorState) -> dict:
        """simple 路径：确定性生成默认 LayoutPlan，不调用 LLM。"""
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.analysis.generating_the_default_dashboard_layout')})
        layout_plan = default_layout_builder(
            state.get("insight_report", {}), state.get("data_profile", {})
        )
        return {"layout_plan": layout_plan}

    def analysis_node(state: SupervisorState) -> dict:
        """调用数据分析子图（ChartSpec 循环），转发 custom 事件到主图 writer。"""
        writer = get_stream_writer()
        logger.info("进入数据分析子图（ChartSpec 循环）...")

        subgraph_input = CodeGenState(
            data_profile=state.get("data_profile", {}),
            analysis_plan=state.get("analysis_plan", []),
            layout_plan=state.get("layout_plan", {}),
            file_path=state.get("file_path", ""),
            thread_id=state.get("thread_id", "default"),
            current_stage="",
            current_chart_index=0,
            sandbox_id=state.get("sandbox_id", ""),
            executed_code=state.get("executed_code", []),
            pending_code="", pending_purpose="",
            check_errors=[], retry_count=0,
            chart_files=state.get("chart_files", []),
            chart_results=[],
            streamlit_code=state.get("streamlit_code", {}),
            screenshots=state.get("screenshots", {}),
            visual_review_result="", visual_review_passed=True, visual_retry_count=0,
            skill_lessons=state.get("skill_lessons", {}),  # 透传 skill_select 查阅的历史教训
            # ★ 透传用户原话：子图写 unrealizable 教训时要按"相同意图"存这一维。
            #   注意这里**不加 `or "通用数据分析"` 之类兜底** —— 那会把"上游没传"
            #   伪装成"用户就这么说的"（铁律 3 的形态），拿不到就该是空串。
            # ★★ 2026-09-15：源头改成 `user_raw`（真原话），不再是 `user_intent`
            #   （route 重写句）。CodeGenState.user_intent 的唯一消费方是教训元数据，
            #   而那个字段的定义就是"用户原话"（lesson_meta:62）。
            #   实测重写句把不同任务洗成同一模板句 → 第③级在真机上从未触发。
            user_intent=state.get("user_raw", "") or "",
        )

        executed_code, chart_files, streamlit_code, screenshots, chart_results = [], [], {}, {}, []
        for chunk in analysis_subgraph.stream(
            subgraph_input, stream_mode=["updates", "values", "custom"], version="v2",
        ):
            mode, data = chunk["type"], chunk["data"]
            if mode == "custom":
                writer(data)
            elif mode == "values":
                executed_code = data.get("executed_code", executed_code)
                chart_files = data.get("chart_files", chart_files)
                streamlit_code = data.get("streamlit_code", streamlit_code)
                screenshots = data.get("screenshots", screenshots)
                chart_results = data.get("chart_results", chart_results)
            elif mode == "updates":
                for node_name in data:
                    logger.info(f"分析子图节点完成: {node_name}")

        ok = len([c for c in chart_results if c.get("success")])
        logger.info(f"分析子图完成，成功图表 {ok}/{len(chart_results)}")
        writer({"type": "progress", "message": t('analysis.analysis.data_analysis_complete_charts_generated_successfully', v1=ok, v2=len(chart_results))})

        return {"executed_code": executed_code, "chart_files": chart_files,
                "streamlit_code": streamlit_code, "screenshots": screenshots,
                "chart_results": chart_results}

    def deploy_dashboard_node(state: SupervisorState) -> dict:
        writer = get_stream_writer()
        streamlit_code = state.get("streamlit_code", {})
        if not streamlit_code:
            logger.warning("无 Streamlit 代码片段，跳过仪表盘部署")
            writer({"type": "progress", "message": t('analysis.analysis.no_visualization_code_skipping_dashboard_deployment')})
            return {"dashboard_url": ""}

        thread_id = state.get("thread_id", "default")
        writer({"type": "progress", "message": t('analysis.analysis.starting_the_local_streamlit_dashboard')})
        try:
            dashboard_url = deploy_local_dashboard(
                thread_id=thread_id, streamlit_code=streamlit_code,
                data_path=state.get("file_path", ""),
                analysis_plan=state.get("analysis_plan", []), wait_ready=False,
                # 读图结论在组装时注入到每张图下方（chart_insights 节点产出）。
                # 空 dict 时行为与改动前完全一致。
                chart_insights=state.get("chart_insights", {}),
                # ★ 2026-09-09 真机三轮修：这里手上一直握着 state["layout_plan"]
                #   却没把 layout_type 传下去，规划与渲染脱钩。
                #   ⚠ 2026-09-14 起 Tabs 已整体移除，渲染层对所有取值都出两列网格，
                #     所以这个参数当前**不改变产物**；留着传是因为 single_col/mixed
                #     将来若真的分化，接线得是通的（而"忘了接线"正是 9-09 那个 bug）。
                #     详见 local_dashboard._assemble_sections 的 docstring。
                layout_type=(state.get("layout_plan") or {}).get("layout_type", "two_col"),
            )
        except Exception as e:
            logger.error(f"本地仪表盘部署失败: {e}")
            writer({"type": "error", "message": t('analysis.analysis.dashboard_deployment_failed', v1=str(e)[:200])})
            return {"dashboard_url": ""}

        logger.info(f"仪表盘已启动（本地，等待就绪中）: {dashboard_url}")
        writer({"type": "progress", "message": t('analysis.analysis.dashboard_starting', v1=dashboard_url)})
        writer({"type": "dashboard_ready", "url": dashboard_url})
        return {"dashboard_url": dashboard_url}

    def generate_report_node(state: SupervisorState) -> dict:
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.analysis.generating_the_analysis_report')})
        logger.info("生成分析报告...")

        profile = state.get("data_profile", {})
        executed_code = state.get("executed_code", [])
        dashboard_url = state.get("dashboard_url", "")

        profile_summary = (
            t('analysis.analysis.file_name_data_size_rows_x_columns', v1=profile.get('file_name', 'unknown'), v2=profile.get('row_count', 0), v3=profile.get('column_count', 0), v4=[col['name'] for col in profile.get('columns', [])])
        )
        cleaning_summary = state.get("cleaning_summary", "")
        if cleaning_summary:
            profile_summary += t('analysis.analysis.data_cleaning', v1=cleaning_summary[:300])

        # 读图结论（chart_insights 节点产出）。★ 拿不到时渲染成"未能读图"而非"（无）"：
        #   报告此前完全不看图、只能从代码逻辑反推趋势，"（无）"会让它退回那个状态。
        try:
            from ...tools.chart_evidence import format_insights_for_prompt
            _ids = [c.get("chart_id", "") for c in state.get("chart_results", [])
                    if c.get("chart_id")]
            insights_text = format_insights_for_prompt(
                state.get("chart_insights", {}), _ids)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"渲染图表结论失败（按未能读图处理）: {e}")
            insights_text = t('analysis.analysis.unable_to_read_charts_chart_conclusions_could')

        report_prompt = REPORT_PROMPT_TEMPLATE.format(
            data_profile=profile_summary,
            execution_history=_format_execution_history(executed_code),
            chart_insights=insights_text,
            dashboard_url=dashboard_url or t('analysis.analysis.not_generated'),
        )

        report_text = ""
        for chunk in llm.stream([
            SystemMessage(content=REPORT_SYSTEM_PROMPT),
            HumanMessage(content=report_prompt),
        ]):
            token = chunk.content
            if token:
                report_text += token
                writer({"type": "report_token", "content": token})

        logger.info("报告生成完成")
        writer({"type": "progress", "message": t('analysis.analysis.analysis_report_generated')})
        return {"report": report_text}

    def retrieve_assets_node(state: SupervisorState) -> dict:
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.analysis.saving_analysis_results')})
        thread_id = state.get("thread_id", "default")

        local_chart_dir = os.path.join("output", thread_id, "charts")
        chart_paths = sandbox_mgr.download_all_charts(local_chart_dir)

        report_path = os.path.join("output", thread_id, "report.md")
        os.makedirs(os.path.dirname(report_path), exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(state.get("report", ""))

        # 读图结论单独留档：目前它只存在于 app.py 的 st.caption 里，
        # 想回答"同一份数据这轮的结论比上轮好没有"就得去 grep 生成代码。
        # 存成 json 后，第 5 步（自演化合并门槛）可以把它当**可比较读数**用 ——
        # 那一步明确要求"用确定性读数而非评审分数判断改进"（分数是饱和的）。
        _insights = state.get("chart_insights", {})
        if _insights:
            try:
                _ins_path = os.path.join("output", thread_id, "chart_insights.json")
                with open(_ins_path, "w", encoding="utf-8") as f:
                    json.dump({"thread_id": thread_id,
                               "count": len(_insights),
                               "insights": _insights}, f, ensure_ascii=False, indent=2)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"保存图表结论失败（不影响交付）: {e}")

        screenshots = state.get("screenshots", {})
        if screenshots:
            import base64 as b64
            screenshot_dir = os.path.join("output", thread_id, "screenshots")
            os.makedirs(screenshot_dir, exist_ok=True)
            for stage_name, b64_data in screenshots.items():
                try:
                    with open(os.path.join(screenshot_dir, f"{stage_name}.png"), "wb") as f:
                        f.write(b64.b64decode(b64_data))
                except Exception as e:
                    logger.warning(f"保存截图失败 {stage_name}: {e}")

        dashboard_url = state.get("dashboard_url", "")
        if dashboard_url:
            ready = False
            try:
                ready = wait_dashboard_ready(thread_id, timeout=15)
            except Exception as e:
                logger.warning(f"等待仪表盘就绪异常: {e}")
            writer({"type": "progress",
                    "message": t('analysis.analysis.dashboard_ready', v1=dashboard_url) if ready else t('analysis.analysis.dashboard_is_starting_in_the_background_and')})
            # 合并写：deploy 已经把 pid/port 写进去了（后端重启后清孤儿靠它），整文件覆盖会抹掉
            _update_dashboard_json(Path("output"), thread_id,
                                   dashboard_url=dashboard_url, ready=ready)

        logger.info(f"报告已保存: {report_path}, 图表: {len(chart_paths)} 个, "
                    f"截图: {len(screenshots)} 张, 图表结论: {len(_insights)} 条")
        sandbox_mgr.cleanup()
        return {}

    # async：为了用 stream_think 把"这轮让技能学到了什么"讲给用户听
    # （sleep 让出事件循环，见 infra/streaming.stream_think）。
    async def skill_evolve_node(state: SupervisorState) -> dict:
        """交付前把够格的 Skill 变体合并回基座，并把这件事**说给用户听**（第 5 步的出口）。

        ★ 为什么插在 memory 之后、retrieve_assets 之前：
          · 在**评审回路之外** —— 插在回路里的话"这轮合并了"会影响同一轮的读数，
            变成自己证明自己
          · 在交付之前 —— 用户看到的最后几条消息里应该有"系统变好了"这件事
          · memory 之后 —— 本轮经验先沉淀完，合并才是基于完整账本

        ★ 无论成败都返回 {}：合并是旁路，不写任何 state，不影响交付。

        ⚠ 2026-09-04：`SKILL_AUTO_MERGE` 默认已改 **False**（产品决定不改基座，
          当前"合并"是拿变体整文件覆写基座）。所以本节点**常态只做①记账播报**，
          ②③那两段是"开关打开时"的路径，保留待用。
          ⇒ 这不是死代码：三道闸与快照回滚都是真机踩出来的判据，
            改成增量合并时闸②③照样要用。
        """
        writer = get_stream_writer()

        # ---- ① 本轮记账的可见化（记账动作本身在 review_expert 里，这里只播报结果）----
        # 取真实账本里"本轮 thread_id"的记录，而不是复述 review_expert 的意图 ——
        # 记账可能被写入口的防线拒掉（空 thread_id / 无 fingerprint），
        # 那种情况下说"已记录"就是撒谎。
        thread_id = state.get("thread_id", "")
        try:
            from ...tools.skill_trials import trials_of_thread
            _recorded = trials_of_thread(thread_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"skill_evolve: 读账本失败（不影响交付）: {e}")
            _recorded = []
        if _recorded:
            writer({"type": "skill_trial_recorded",
                    "skills": _recorded,
                    "message": t('analysis.analysis.this_run_added_one_experience_record_for', v1=len(_recorded))})
            logger.info(f"skill_evolve: 本轮记账 {len(_recorded)} 条 → {_recorded}")

        # ---- ② 自动合并（三道闸在 skill_merge 里，每轮最多 1 个）----
        from ...tools.skill_evolve import auto_merge_once
        r = auto_merge_once()

        # ---- ③ 播报：里程碑走独立事件，过程叙述走 think 气泡 ----
        # 分界线是"用户能不能据此做点什么"（9.1 文档 B0）：
        # 合并成功他会有"系统在为我变好"的感知；闸门细节/读数变化他只会困惑。
        if r["merged"]:
            writer({"type": "skill_merged",
                    "base": r["base"], "from": r["variant"],
                    "fingerprints": r["fingerprints"],
                    "message": t('analysis.analysis.skill_upgraded_validated_on_distinct_datasets', v1=r['base'], v2=r['fingerprints'])})
            await stream_think(
                writer,
                (t('analysis.analysis.after_this_run_i_merged_what_learned', v1=r['variant'], v2=r['base'], v3=r['fingerprints'])),
                stage="skill_evolve")
        elif r["attempted"]:
            # 够格却没合上（结构漂移/渲染失败）——**不告诉用户**：他做不了任何事，
            # 还会误以为分析出了问题。日志里 auto_merge_once 已经 WARNING 过了。
            logger.info("skill_evolve: 本轮有候选但未合并，按内部事件处理，不打扰用户")
        return {}

    def skill_upgrade_node(state: SupervisorState) -> dict:
        """外评审 target=skill 时：基于评审建议 + 记忆教训升级失败图表用的 Skill。

        （见 §4 / 阶段6）主管依据外层评审 suggestion 触发 Skill 进化，生成新版本号
        Skill，回写 layout_plan.charts 的 skill_hint，随后回 analysis 用新 Skill 重跑。
        """
        writer = get_stream_writer()
        directive = state.get("supervisor_directive") or {}
        suggestion = directive.get("suggestion", "") or directive.get("reason", "")
        layout_plan = state.get("layout_plan", {})
        chart_results = state.get("chart_results", [])
        thread_id = state.get("thread_id", "unknown")

        # 找出用得最多 / 失败的 Skill 作为升级目标
        # 优先升级失败图表用的 Skill，无失败则升级第一个 viz Skill
        #
        # ★★ 2026-09-10：必须排掉 `unrealizable=True` 的图。
        #   `success=False` 涵盖两种**语义完全不同**的失败（见 give_up_node 的长注释）：
        #     · unrealizable=True  = **合理地决定不画**（逃生口按判据拦下的）
        #     · unrealizable=False = **想画但没画成**（代码反复出错/外部故障）
        #   只有后者才说明"这个 skill 模板有问题"。前者的错在上游选错了列
        #   —— 9-04 真机 chart_06 正是这样：`y_column='信用评分' dtype=object`
        #   被逃生口拦下，于是 viz_correlation 被选去升级，可 viz_correlation.md
        #   本身没有任何毛病，改它改不到病根（该改的是 ui_design 的列选择）。
        #   后果不只是白烧一轮：拿到的变体是"为了一个不存在的问题改出来的"，
        #   没有验收价值，还会进账本参与合并判定。
        failed_skills = [
            c.get("skill_hint") for c in chart_results
            if not c.get("success") and not c.get("unrealizable")
            and c.get("skill_hint")
        ]
        target_skills = list(dict.fromkeys(failed_skills))  # 去重保序
        _unrealizable_only = [c.get("skill_hint") for c in chart_results
                              if c.get("unrealizable") and c.get("skill_hint")]
        if not target_skills and _unrealizable_only:
            logger.info(f"skill_upgrade: 本轮只有'合理不画'的图（{_unrealizable_only}），"
                        f"不按它们选升级目标 —— 那是选列的问题不是模板的问题")
        if not target_skills:
            # 无明确失败 → 取 layout_plan 里第一个 viz Skill
            for chart in layout_plan.get("charts", []):
                hint = chart.get("skill_hint", "")
                if hint.startswith("viz_"):
                    target_skills = [hint]
                    break

        if not target_skills:
            logger.warning("skill_upgrade: 未找到可升级的 Skill，跳过")
            writer({"type": "progress", "message": t('analysis.analysis.no_skill_available_to_upgrade_rerunning_the')})
            return {}

        # 固定步骤：升级前先查阅目标 Skill 的历史教训（skill_gen 内部也会用，这里显式体现）
        from ...agents.memory_agent import get_lessons_for_stage
        upgrade_lessons: dict[str, list[str]] = {}
        _total = 0
        for base_skill in target_skills:
            # profile → "同一份表优先"（2026-09-13 治串味）
            _ls = get_lessons_for_stage(base_skill, limit=3,
                                        profile=state.get("data_profile") or None,
                                        intent="analysis",
                                        # 第③级"相似意图"的输入（2026-09-14）。
                                        # ★ 2026-09-15 改喂 user_raw（原话）：
                                        #   检索侧比的是教训里存的原话，这边也必须是原话，
                                        #   拿 route 重写句去比等于跨语域比较。
                                        user_intent=state.get("user_raw", "") or "",
                                        # T10：wiki 下按 codegen 决策点、只取本 skill 的模式。
                                        #   这里只展示（不进 prompt，prompt 在 skill_gen 里），不记 hit。
                                        decision_point="codegen", state=state,
                                        scope_skill=True)
            if _ls:
                upgrade_lessons[base_skill] = _ls
                _total += len(_ls)
        writer({
            "type": "lessons_consulted",
            "skills": list(upgrade_lessons.keys()),
            "total": _total,
            "message": (t('analysis.analysis.before_upgrading_consulted_past_lessons_across_skills', v1=len(upgrade_lessons), v2=_total)
                        if _total else t('analysis.skill_select.no_past_experience_available_for_reference_yet')),
        })
        logger.info(f"skill_upgrade: 升级前查阅历史教训 {_total} 条")

        writer({"type": "progress", "message": t('analysis.analysis.upgrading_skills_based_on_review_suggestions', v1=target_skills)})
        upgraded_map: dict[str, str] = {}  # 原名 → 新版本名

        for base_skill in target_skills:
            try:
                result = skill_gen_subgraph.invoke({
                    "trigger_source": "upgrade",
                    "base_skill": base_skill,
                    "upgrade_suggestion": suggestion,
                    "chart_spec": None,
                    "data_profile": state.get("data_profile", {}),
                    # 用户原话 → memory_query_node 的第③级"相似意图"（2026-09-14）。
                    # ⚠ 与下面 memory_context 那条注记不同：这个**不会**被覆盖，
                    #   memory_query_node 是它的读方而不是写方。
                    # ★ 2026-09-15 改喂 user_raw（原话），理由同上。
                    "user_intent": state.get("user_raw", "") or "",
                    # ★ 这两个传空是【无关紧要】的，不是"忘了传教训"的 bug（2026-08-18 实测）：
                    #   skill_gen 子图的入口节点就是 memory_query，它无条件
                    #   `return {"memory_context": ...}`，会**覆盖**父图在这里传的任何值
                    #   —— 实测父图传非空也照样被丢弃。所以教训是否进得去，
                    #   取决于 memory_query_node 自己查得到什么（它已按 base_skill 查），
                    #   与这里传什么无关。
                    #   曾据 :372 那句"查了教训却传空"判断是浪费，实测证伪，留此注记防再误判。
                    "existing_skills": [],
                    "memory_context": [],
                    "thread_id": thread_id,
                    "retry_count": 0,
                })
                if result.get("registered"):
                    upgraded_map[base_skill] = result["skill_name"]
                    logger.info(f"skill_upgrade: {base_skill} → {result['skill_name']}")
            except Exception as e:
                logger.warning(f"skill_upgrade: 升级 {base_skill} 失败: {e}")

        if not upgraded_map:
            writer({"type": "progress", "message": t('analysis.analysis.skill_upgrade_unsuccessful_rerunning_with_the_original')})
            return {}

        # 回写 layout_plan 的 skill_hint（原 Skill → 新版本）
        new_charts = []
        for chart in layout_plan.get("charts", []):
            hint = chart.get("skill_hint", "")
            if hint in upgraded_map:
                chart = {**chart, "skill_hint": upgraded_map[hint]}
            new_charts.append(chart)
        new_layout = {**layout_plan, "charts": new_charts}

        writer({"type": "skill_upgraded", "upgraded": upgraded_map})
        writer({"type": "progress", "message": t('analysis.analysis.skill_upgrade_complete_rerunning_the_analysis_with', v1=upgraded_map)})
        # 重置 chart_results，让 analysis 重新生成
        return {"layout_plan": new_layout, "chart_results": []}

    # ==================== 条件路由 ====================

    def after_planning_router(state: SupervisorState) -> str:
        """读 execution_plan.need_cleaning，决定是否进清洗。"""
        plan = state.get("execution_plan", {})
        return "clean" if plan.get("need_cleaning") else "skip_clean"

    def layout_router(state: SupervisorState) -> str:
        """读 execution_plan.complexity，决定 ui_design 还是默认布局。"""
        plan = state.get("execution_plan", {})
        return "complex" if plan.get("complexity") == "complex" else "simple"

    def after_report_router(state: SupervisorState) -> str:
        """complex 且配了视觉模型 → 多模态审查；否则直接进外层评审。"""
        plan = state.get("execution_plan", {})
        if plan.get("complexity") == "complex" and vision_base_url and vision_api_key and vision_model_name:
            return "review"
        return "expert"

    def dispatch_router(state: SupervisorState) -> str:
        """外层评审后的分派：通过→memory 交付；不合格→按 directive 回退重做。

        supervisor_dispatch 内含 global_iteration 兜底，超限强制 accept。
        """
        if state.get("visual_review_passed", True):
            return "accept"
        target = supervisor_dispatch(state)  # ∈ SUPERVISOR_TARGETS
        # 映射到真实节点
        if target == "accept":
            return "accept"
        if target == "planning":
            return "planning"
        if target == "ui_design":
            return "ui_design"
        if target == "skill":
            return "skill_upgrade"
        # analysis → 重跑 ChartSpec 循环（不升级 Skill）
        return "analysis"

    # ==================== 构建主图 ====================

    g = StateGraph(SupervisorState)
    g.add_node("data_profiling", data_profiling_node)
    g.add_node("insight", insight_node)
    g.add_node("planning", planning_node)
    g.add_node("data_cleaning", data_cleaning_node)
    g.add_node("ui_design", ui_design_node)
    g.add_node("default_layout", default_layout_node)
    g.add_node("skill_select", skill_select_node)
    g.add_node("analysis", analysis_node)
    g.add_node("chart_insights", chart_insights_node)
    g.add_node("deploy_dashboard", deploy_dashboard_node)
    g.add_node("generate_report", generate_report_node)
    g.add_node("multimodal_review", multimodal_review_node)
    g.add_node("review_expert", review_expert_node)
    # ★ 中断与"再思考"是两个节点，不能合并、也不能塞进 review_expert：
    #   含 interrupt() 的节点 resume 时从函数头重跑，而 review_expert 在算出
    #   target 之前会调评审 LLM（可能给出**不同的** target）、往生产账本
    #   _trials.json 记账、发 think 气泡 —— 三件都会重复。
    #   详见 agents/review_choice.py 模块头。
    g.add_node("review_choice", review_choice_node)
    g.add_node("refine_directive", refine_directive_node)
    g.add_node("skill_upgrade", skill_upgrade_node)
    g.add_node("memory", memory_node)
    g.add_node("skill_evolve", skill_evolve_node)
    g.add_node("retrieve_assets", retrieve_assets_node)

    # 轻量分派节点：承接 planning 的 skip_clean 分支（条件边目标必须是真实节点）。
    def _layout_dispatch_node(state: SupervisorState) -> dict:
        return {}
    g.add_node("_layout_dispatch", _layout_dispatch_node)

    g.add_edge(START, "data_profiling")
    g.add_edge("data_profiling", "insight")
    g.add_edge("insight", "planning")

    # planning → 需清洗则 data_cleaning，否则经 _layout_dispatch 进布局分流
    g.add_conditional_edges("planning", after_planning_router,
                            {"clean": "data_cleaning", "skip_clean": "_layout_dispatch"})

    # data_cleaning 与 _layout_dispatch 都按 complexity 分流到 ui_design / default_layout
    g.add_conditional_edges("data_cleaning", layout_router,
                            {"complex": "ui_design", "simple": "default_layout"})
    g.add_conditional_edges("_layout_dispatch", layout_router,
                            {"complex": "ui_design", "simple": "default_layout"})

    g.add_edge("ui_design", "skill_select")
    g.add_edge("default_layout", "skill_select")
    g.add_edge("skill_select", "analysis")
    # ★ chart_insights 必须夹在 analysis 与 deploy_dashboard **之间**：
    #   结论要随组装写进 app.py（每张图下方的 st.caption），部署之后再产出就赶不上这一版页面。
    #   截图不需要等 deploy_dashboard —— 它来自**沙箱内**的 Streamlit（screenshot_node），
    #   与 deploy_local_dashboard 起的本地实例是两回事，analysis 一结束 screenshots 就齐了。
    g.add_edge("analysis", "chart_insights")
    g.add_edge("chart_insights", "deploy_dashboard")
    g.add_edge("deploy_dashboard", "generate_report")

    g.add_conditional_edges("generate_report", after_report_router,
                            {"review": "multimodal_review", "expert": "review_expert"})
    g.add_edge("multimodal_review", "review_expert")

    # 外层评审 → [二选一中断] → [结合意见重想] → 分派回边。
    # ★ 通过时也要经过这两个节点（它们各自开头就判 visual_review_passed / target
    #   直接返回 {}），换来的是**图结构只有一条主干**：不必在 review_expert 上挂
    #   一个"通过就绕过中断"的条件边 —— 那条边一旦判错，用户就会在评审通过的
    #   情况下被弹框问"要不要重做"，比多走两个空节点糟得多。
    g.add_edge("review_expert", "review_choice")
    g.add_edge("review_choice", "refine_directive")
    g.add_conditional_edges("refine_directive", dispatch_router,
                            {"accept": "memory", "planning": "planning",
                             "ui_design": "ui_design", "analysis": "analysis",
                             "skill_upgrade": "skill_upgrade"})
    # skill_upgrade 升级 Skill 后回 analysis 用新版重跑
    g.add_edge("skill_upgrade", "analysis")

    # memory → skill_evolve → retrieve_assets：
    # ★ skill_evolve 必须在**评审回路之外**（review_expert 的回边只到 memory 为止），
    #   否则"这轮合并了基座"会影响同一轮的读数 —— 变成自己证明自己。
    #   放在 retrieve_assets 之前是为了让"技能已升级"出现在交付消息里而不是之后。
    g.add_edge("memory", "skill_evolve")
    g.add_edge("skill_evolve", "retrieve_assets")
    g.add_edge("retrieve_assets", END)

    return g.compile(checkpointer=MemorySaver())
