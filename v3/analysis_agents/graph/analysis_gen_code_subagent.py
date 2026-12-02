"""数据分析子图 —— ChartSpec 循环（IMPLEMENTATION_PLAN.md 阶段 2、§3）。

取代旧 subgraph.py 的"技能循环"。核心改造：viz 生成的循环单位从"技能阶段"
改为"UI 设计排好的每一张图（ChartSpec）"，按图施工。

工作序列（current_chart_index 线性推进）：
    data_loading → statistical_analysis   （沙箱执行，产出统计供报告）
    → dashboard_layout                     （Streamlit 片段，收集）
    → 逐个 ChartSpec                        （Streamlit 片段，按图施工，key=viz_<chart_id>）
    → 截图 + 内层 visual_review            （整盘一次）

设计要点
- viz 片段以 viz_<chart_id> 为 key 存入 streamlit_code，实现"同种图出多张"，
  且与 infra 的 _ordered_stages（startswith "viz_" 过滤）零改动兼容。
- 逃生口（§3.3）：ChartSpec 的列在真实数据中不存在 → 标记 unrealizable 写入
  chart_results，不硬画失败。
- 内层 visual_review（§3.4）：静态预检 + dry_run + 多模态打分，原样保留，
  失败只回退到本子图（清空 viz 片段、重置到首个 ChartSpec）。
- 重试上限全部走 config.retry_config。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

import base64
import re

from langchain_core.messages import HumanMessage, AIMessageChunk
from langgraph.graph import StateGraph, END
from langgraph.config import get_stream_writer
from loguru import logger

from ..state import CodeGenState
from ...config import retry_config
from ...agents.stage_agent import create_stage_agent
from ...agents.skill_loader import get_skill_content
from ...tools.syntax_checker import check_code
from ...infra.sandbox import DaytonaSandboxManager
from ...infra.visual_reviewer import (
    create_visual_reviewer, review_screenshot, static_chart_precheck,
)


# 沙箱执行的前置技能（非 ChartSpec 驱动，产出统计/加载供报告）
_EXEC_PREP_KEYS = ["data_loading", "statistical_analysis"]
# 收集型前置片段（Streamlit 框架：标题/KPI/筛选）
_FRAME_KEY = "dashboard_layout"
# 首个 ChartSpec 在工作序列中的索引（data_loading, statistical_analysis, dashboard_layout 之后）
_FIRST_CHART_INDEX = len(_EXEC_PREP_KEYS) + 1


def _work_list(state: CodeGenState) -> list[dict]:
    """从 layout_plan 派生线性工作序列（确定性，每次由 state 重建）。

    每项：{kind, key, skill, chart?}
      kind ∈ {"exec_skill"（沙箱执行）, "collect_skill"（收集片段）, "chart"（按图施工）}
    """
    items: list[dict] = []
    for s in _EXEC_PREP_KEYS:
        items.append({"kind": "exec_skill", "key": s, "skill": s, "chart": None})
    items.append({"kind": "collect_skill", "key": _FRAME_KEY, "skill": _FRAME_KEY, "chart": None})
    layout_plan = state.get("layout_plan") or {}
    for chart in layout_plan.get("charts", []):
        items.append({
            "kind": "chart",
            "key": f"viz_{chart['chart_id']}",
            "skill": chart.get("skill_hint", "viz_category"),
            "chart": chart,
        })
    return items


def _unrealizable_event_kwargs(chart_type: str, data_profile: dict | None,
                               user_intent: str, thread_id: str) -> dict:
    """（教训 wiki T10）unrealizable 教训补的 L1 事件字段：codegen / anti_pattern + 场景 + 动作。

    动作 `chart:<type>` 与 adapters/analysis.py 给旧记录派生的口径一致，新旧落到同一签名。
    失败返回 {}（教训照写，只是没有事件字段，读侧走 derive_event_fields 派生）。
    """
    try:
        from ...lesson_wiki.scenes.analysis import scene_of
        return {"decision_point": "codegen", "kind": "anti_pattern",
                "scene": scene_of({"data_profile": data_profile or {}, "user_raw": user_intent or ""}),
                "action": {"category": f"chart:{chart_type or '_'}", "detail": {}},
                "evidence": {"source": "chart_unrealizable", "thread_id": thread_id}}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"unrealizable 事件字段计算失败（教训照写）: {type(e).__name__}: {e}")
        return {}


def _record_unrealizable_lesson(chart: dict, reason: str,
                                data_profile: dict | None = None,
                                user_intent: str = "", *, thread_id: str = "") -> None:
    """把 unrealizable 教训即时写入 memory/lessons/，供后续分析注入 codegen prompt。

    这是"吸取教训"的核心落点：逃生口拦截到不合理图表时，立刻沉淀一条细粒度教训，
    下次生成同类 skill 代码时 get_lessons_for_stage 会读回并注入，避免重蹈覆辙。
    失败不抛异常（不能因为记教训失败而中断分析主流程）。

    data_profile：★ 用来补齐 file_fingerprint / table_shape 这两个元数据
      （见 8.5开发流程.txt §A3）—— 这条教训是"这类表的这个列不能这么画"，
      不带表结构的话，将来按"相同文件"检索时这条记录对不上任何号。

    user_intent：用户原话，由主图经 CodeGenState 透传（2026-09-02 补，此前恒空）。
      ★ 拿不到就传空串，**不要拿 chart_type 之类顶替** —— 那样按"相同意图"检索时
        比的是图表类型不是用户的话。
    """
    from datetime import datetime

    from ...agents.memory_agent import LESSONS_DIR
    from ...tools.lesson_meta import build_lesson_meta, write_lesson

    try:
        # ★ 用共享常量而不是各写一次 Path("memory/lessons")：
        #   写入侧曾是相对 cwd 的字面量、读取侧（memory_agent / skill_scope）是模块常量，
        #   **当前恰好一致**，但改工作目录或打包路径后会"写到一处、读另一处，两边都不报错"。
        lesson_dir = LESSONS_DIR
        lesson_dir.mkdir(parents=True, exist_ok=True)

        chart_type = chart.get("chart_type", "")
        x_col = chart.get("x_column", "")
        lesson = {
            "timestamp": datetime.now().isoformat(),
            "skill": chart.get("skill_hint", ""),
            "chart_type": chart_type,
            "x_column": x_col,
            "y_column": chart.get("y_column", ""),
            "reason": reason,
            "lesson": (t('analysis.analysis_gen_code.when_generating_a_chart_do_not_choose', v1=chart_type, v2=x_col, v3=chart.get('y_column', ''), v4=reason)),
            # user_intent 由主图透传进 CodeGenState（2026-09-02 修，此前这里恒空
            # —— 那不是漏写，是子图状态里根本没这个字段）。
            **build_lesson_meta(
                intent="analysis",
                profile=data_profile or {},
                user_intent=user_intent,
                stage="chart_unrealizable",
                error_digest=str(reason)[:200],
                **_unrealizable_event_kwargs(chart_type, data_profile, user_intent, thread_id),
            ),
            # thread_id：任务后反馈（T10）按它找本任务的事件；判重命中时不更新（只 count+1）
            "thread_id": thread_id,
        }
        cid = chart.get("chart_id", "unknown")
        # ★★ 文件名必须**保证不重名**（2026-09-02 修，9-04 抽成公共函数）。
        #   原来是 `{chart_id}_%Y%m%d_%H%M%S.json` 秒级时间戳，同一个 chart_id
        #   在同一秒内写两条就**静默互相覆盖**。逃生口在任何 LLM 调用之前返回，
        #   所以"同一秒写两条"是常态不是极端情况。
        #   后果正好打在 scope 判定上：它数的是"不同 fingerprint 的个数"，
        #   丢一条就少一份跨数据证据 → 形态性规则更进不了基座（9.1 文档 B1）。
        #   —— 三处写侧（analysis/script/mining）共用同一份，
        #   否则修好一处、另两处照样静默丢数据（B9 排查出的就是那两处）。
        #   ⚠ 2026-09-13 起落盘是 lessons/<intent>/<schema_fp>.jsonl **追加**写，
        #     "不覆盖"由 append 结构性保证，不再靠文件名唯一（原 unique_lesson_path
        #     已删）。判据现在在 lesson_meta.write_lesson 的 docstring 里。
        path = write_lesson(lesson_dir, cid, lesson)
        # ★ 打 <intent>/<fp>.jsonl 两级（不是 path.name）：分桶对不对要靠日志能看出来，
        #   只打文件名的话"落进了兜底桶 _unknown/_noschema"从日志上完全看不见。
        logger.info(f"analysis: 已沉淀 unrealizable 教训 → "
                    f"memory/lessons/{path.parent.name}/{path.name}")
    except Exception as e:
        logger.warning(f"analysis: 沉淀 unrealizable 教训失败（不影响主流程）: {e}")


def _chart_unrealizable_reason(chart: dict, data_profile: dict) -> str:
    """检查 ChartSpec 是否可实现。返回空串表示可实现，否则返回原因（逃生口依据）。"""
    valid_cols = {c["name"] for c in data_profile.get("columns", [])}
    col_dtypes = {c["name"]: c.get("dtype", "") for c in data_profile.get("columns", [])}

    for field in ("x_column", "y_column"):
        col = chart.get(field)
        if col and col not in valid_cols:
            return t('analysis.analysis_gen_code.is_not_among_the_actual_data_columns', v1=field, v2=col, v3=sorted(valid_cols))
    color = chart.get("color_column")
    if color and color not in valid_cols:
        return t('analysis.analysis_gen_code.color_column_is_not_among_the_actual', v1=color)

    # 需要数值轴的图表类型：scatter/heatmap/boxplot/violin 的 x/y 至少有一个必须是数值列
    # 防止 LLM 把身份证号、证件号码等字符串列当数值轴，导致图表无意义
    _NEEDS_NUMERIC = {"scatter", "heatmap", "boxplot", "violin"}
    chart_type = chart.get("chart_type", "")
    if chart_type in _NEEDS_NUMERIC:
        x_col = chart.get("x_column", "")
        y_col = chart.get("y_column", "")
        x_dtype = col_dtypes.get(x_col, "")
        y_dtype = col_dtypes.get(y_col, "")
        x_is_numeric = any(t in x_dtype for t in ("int", "float"))
        y_is_numeric = any(t in y_dtype for t in ("int", "float"))
        # scatter/heatmap: 至少 y 轴必须是数值列
        if not y_is_numeric:
            return (t('analysis.analysis_gen_code.chart_type_has_y_column_with_nonnumeric', v1=chart_type, v2=y_col, v3=y_dtype))
        # scatter: x 轴也必须是数值或 datetime（字符串 ID 列做 X 轴无意义）
        if chart_type == "scatter" and not x_is_numeric:
            x_is_time = "datetime" in x_dtype
            if not x_is_time:
                return (t('analysis.analysis_gen_code.scatter_x_column_has_dtype_neither_numeric', v1=x_col, v2=x_dtype))

    # ★ 标识符列放错位置（2026-08-28 补，覆盖上面 dtype 检查拦不住的那半）：
    #   上面查的是"dtype 是不是数值"，**纯数字的**身份证号/订单号 dtype 就是 int64,
    #   一路放行 —— 真机 CustNo=110101199003078888 正是这种。
    #   而且上面那段只对 {scatter, heatmap, boxplot, violin} 四种图型生效，
    #   柱状图拿订单号当 y 轴求和、拿 1000 个订单号当 x 轴，此前**完全没有判据**。
    #   这条按"标识符 × 用在什么位置"判，不一律排除（低基数的 `产品代码`
    #   当分类轴是合法的），理由见 tools/viz_column_guard.py 模块头。
    from ...tools.viz_column_guard import chart_axis_problem
    _axis_reason = chart_axis_problem(chart, data_profile)
    if _axis_reason:
        return _axis_reason

    return ""


def _chart_directive(chart: dict) -> str:
    """把 ChartSpec 转成注入 prompt 的施工指令（WHAT）。"""
    return (
        load_prompt('analysis_codegen', 'chart_directive').format(v1=chart['chart_id'], v2=chart['chart_type'], v3=chart['title'], v4=chart['x_column'], v5=chart['y_column'], v6=chart.get('color_column') or t('analysis.data_cleaning.none'), v7=chart.get('position', ''))
    )


def create_analysis_subgraph(
    base_url: str,
    api_key: str,
    model: str,
    sandbox_mgr: DaytonaSandboxManager,
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model_name: str = "",
):
    """创建数据分析子图（ChartSpec 循环），返回编译好的 LangGraph。"""

    visual_reviewer_llm = None
    if vision_base_url and vision_api_key and vision_model_name:
        visual_reviewer_llm = create_visual_reviewer(
            vision_base_url, vision_api_key, vision_model_name
        )

    # ★★ 2026-09-08 真机修："Streamlit 是否已启动"这个标记原来放在这里
    # （`_streamlit_started = {"value": False}`），是个跨全部真机请求共享的
    # 闭包变量——但 Streamlit 服务的生命周期是**跟沙箱绑定的**，每一轮新
    # 任务都会建全新的沙箱。后果：只要进程不重启，从第二轮请求开始这个
    # 标记永远是 True，代码认为"已经启动过，不用再启动"，实际新沙箱里
    # 什么都没跑，截图直接 `net::ERR_CONNECTION_REFUSED`——不是网络抖动，
    # 是逻辑必然出错。状态已经挪进 `sandbox_mgr.ensure_streamlit_started()`
    # （生命周期跟着沙箱走，`create_sandbox()` 建新沙箱时自动重置），
    # 这里不再需要自己维护标记。

    # ============================================================
    # 节点
    # ============================================================

    def chart_router(state: CodeGenState) -> dict:
        """工作序列路由器 — 按 current_chart_index 推进。"""
        # 确保子图日志也带 thread_id（主图已绑定，但子图可能被单独测试）
        tid = state.get("thread_id", "")
        if tid:
            logger.configure(extra={"thread_id": tid})

        writer = get_stream_writer()
        items = _work_list(state)
        idx = state.get("current_chart_index", 0)

        if idx >= len(items):
            logger.info("analysis: 所有工作项完成")
            writer({"type": "progress", "message": t('analysis.analysis_gen_code.all_analysis_stages_complete')})
            return {"current_stage": "done"}

        item = items[idx]
        label = item["chart"]["title"] if item["kind"] == "chart" else item["skill"]
        logger.info(f"analysis: 进入工作项 [{idx + 1}/{len(items)}] {item['key']} ({label})")
        writer({"type": "progress", "message": t('analysis.analysis_gen_code.entering_stage', v1=idx + 1, v2=len(items), v3=label)})

        return {
            "current_stage": item["key"],
            "current_chart_index": idx + 1,
            "retry_count": 0,
        }

    def codegen_node(state: CodeGenState) -> dict:
        """代码生成 — 前置技能自由挑列；ChartSpec 按图施工。"""
        writer = get_stream_writer()
        idx = state.get("current_chart_index", 1) - 1
        items = _work_list(state)
        item = items[idx]
        skill = item["skill"]
        chart = item["chart"]
        data_schema = state.get("data_profile", {})

        # ---- 逃生口：ChartSpec 不可实现 → 标记跳过，不硬画 ----
        if item["kind"] == "chart":
            reason = _chart_unrealizable_reason(chart, data_schema)
            if reason:
                logger.warning(f"analysis: {chart['chart_id']} 不可实现 — {reason}")
                writer({"type": "error", "message": t('analysis.analysis_gen_code.chart_is_unrealizable', v1=chart['chart_id'], v2=reason[:80])})
                # 吸取教训：即时沉淀到 memory/lessons/，下次生成同类 skill 会注入
                # data_schema 传进去补 file_fingerprint/table_shape（教训是"这类表别这么画"）
                _record_unrealizable_lesson(chart, reason, data_schema,
                                            state.get("user_intent", ""),
                                            thread_id=state.get("thread_id", ""))
                chart_results = state.get("chart_results", []).copy()
                chart_results.append({
                    "chart_id": chart["chart_id"],
                    "chart_type": chart["chart_type"],
                    "skill_hint": skill,
                    "success": False,
                    "unrealizable": True,
                    "reason": reason,
                    "code": "",
                })
                # 空代码 + 无错误 → 路由直接跳到下一项（不进语法检查失败回路）
                # `_retry_codegen: False` 一并清：上一项若因网络故障置过位，
                # 不清会让这一项被误判成"还在网络重试"（路由在 _skip_current 之前查它）。
                return {"pending_code": "", "check_errors": [], "chart_results": chart_results,
                        "_skip_current": True, "_retry_codegen": False, "_net_retry": 0}

        writer({"type": "progress", "message": t('analysis.analysis_gen_code.generating_code_for', v1=skill)})

        try:
            agent = create_stage_agent(
                skill_name=skill, data_schema=data_schema,
                base_url=base_url, api_key=api_key, model=model,
            )
        except Exception as e:
            logger.error(f"analysis: 创建 Agent 失败: {e}")
            # `_retry_codegen: False` 同其余出口：漏一条就是死循环（见下方注释）
            return {"pending_code": "", "_retry_codegen": False, "_net_retry": 0,
                    "check_errors": [t('analysis.analysis_gen_code.agent_creation_failed', v1=str(e))]}

        messages: list[str] = []

        # 已执行代码上下文（最近 3 段）
        executed_code = state.get("executed_code", [])
        if executed_code:
            parts = [load_prompt('analysis_codegen', 'executed_heading')]
            for i, rec in enumerate(executed_code[-3:], 1):
                parts.append(load_prompt('analysis_codegen', 'code_heading').format(v1=i, v2=rec.get('stage', 'unknown')))
                parts.append(f"```python\n{rec['code']}\n```")
                if rec.get("output"):
                    parts.append(load_prompt('analysis_codegen', 'output').format(v1=rec['output'][:200]))
            messages.append("\n".join(parts))

        # 已生成 viz 段摘要（结构化的"前面各图用了哪些列"）——只对 chart 段有意义。
        # ★ 8 个 viz 基座的 `## 上下文感知` 都写着"如果上下文中提示【已生成 viz 段摘要】
        #   已使用了某个列，本段应优先选择不同的列"，但这个字符串此前
        #   **没有任何代码产生过** —— 于是"避免重复"这条约束一直空转。
        #   靠上面那 3 段完整源码让 LLM 自己反推已用列是不够的：min_charts=4，
        #   画第 4 张图时第 1 张已经滑出 3 段窗口；实测真机产物里确实出现了
        #   同一个列被 3 张图重复使用（会员等级/客单价）。
        if item["kind"] == "chart":
            try:
                from ...tools.chart_evidence import (build_chart_evidence,
                                                    format_used_columns_for_codegen)
                _prev = build_chart_evidence(state.get("chart_results", []), data_schema)
                _summary = format_used_columns_for_codegen(_prev)
                if _summary:
                    messages.append("## " + _summary)
                    # ★ 记 INFO 而非 DEBUG：日志级别是 INFO（log_config.py），
                    #   记 DEBUG 等于真机跑完也无法证明这段上下文到底有没有喂进去
                    #   —— 2026-08-19 那轮就是因此留下证据缺口、无法验收 2.4。
                    logger.info(f"analysis: 为 {chart.get('chart_id')} 注入已用列摘要"
                                f"（前 {len(_prev)} 张图，"
                                f"已用 {len({c for e in _prev for c in e.get('columns', [])})} 列）")
            except Exception as e:  # noqa: BLE001
                # 摘要只是"帮助避免重复"的增益，拿不到不该拖垮出图
                logger.warning(f"analysis: 已用列摘要生成失败（忽略，不影响出图）: {e}")

        # 历史教训注入（吸取教训）：对 viz chart 类型，读回该 skill 的历史教训
        # 优先复用 skill_select 固定步骤已查阅的 skill_lessons，未命中再实时查询兜底。
        # 来源包括 unrealizable 即时沉淀 + 完整经验摘要，让 LLM 避免重蹈覆辙。
        if item["kind"] == "chart":
            skill_lessons = state.get("skill_lessons", {}) or {}
            lessons = skill_lessons.get(skill)
            if lessons is None:  # skill_select 未预查到 → 实时兜底查询
                from ...agents.memory_agent import get_lessons_for_stage
                # profile 传下去做"同一份表优先"（2026-09-13 治串味）：
                # 不传会把别份数据的教训与本份混排，让模型回避本表不存在的列。
                # ★ 用本函数上面那个 data_schema 局部变量（= state["data_profile"]）。
                #   别写 state.get("data_schema") —— state 里没有这个 key，
                #   取到的会恒为 None，于是"传了画像"变成静默的没传。
                # user_intent = 用户原话（CodeGenState 里有透传副本），
                # 喂检索层第③级"相似意图"。不喂那一级就恒为空 = 写了没人走。
                # 教训 wiki T10：wiki 下按 codegen 决策点、只取本 skill 的模式；classic 下不读这三个参数。
                #   本子图 state 隔离（CodeGenState），这条兜底的注入不记 hit —— 主路径在 skill_select 记。
                lessons = get_lessons_for_stage(
                    skill, limit=3, profile=data_schema or None, intent="analysis",
                    user_intent=state.get("user_intent", "") or "",
                    decision_point="codegen", state=state, scope_skill=True)
            if lessons:
                messages.append(
                    load_prompt('analysis_codegen', 'lessons_heading')
                    + "\n".join(f"- {l}" for l in lessons)
                )
                logger.info(f"analysis: 为 {chart.get('chart_id')} 注入 {len(lessons)} 条历史教训")

        # ChartSpec 施工指令（WHAT）
        if item["kind"] == "chart":
            messages.append(_chart_directive(chart))

        # 重试错误反馈
        check_errors = state.get("check_errors", [])
        if check_errors:
            messages.append(load_prompt('analysis_codegen', 'retry').format(v1=chr(10).join(check_errors)))

        messages.append(load_prompt('analysis_codegen', 'generate'))
        full_prompt = "\n".join(messages)

        try:
            code = ""
            for chunk in agent.stream(
                {"messages": [HumanMessage(content=full_prompt)]},
                stream_mode=["messages"], version="v2",
            ):
                if not isinstance(chunk, dict) or chunk.get("type") != "messages":
                    continue
                msg_chunk, _ = chunk["data"]
                if not isinstance(msg_chunk, AIMessageChunk):
                    continue
                if msg_chunk.content:
                    code += msg_chunk.content
                    writer({"type": "code_token", "stage": item["key"], "content": msg_chunk.content})
            writer({"type": "code_done", "stage": item["key"]})

            code = code.strip()
            if code.startswith("```python"):
                code = code[len("```python"):].strip()
            if code.startswith("```"):
                code = code[3:].strip()
            if code.endswith("```"):
                code = code[:-3].strip()

            logger.info(f"analysis: 代码已生成 ({len(code)} 字符) for {item['key']}")
            # ★ 生成成功就清掉网络重试状态：`_retry_codegen` 不清会让路由**永远**
            #   判 net_retry → codegen → net_retry 死循环（LangGraph 有递归上限，
            #   所以症状是跑到上限报错，不是卡住 —— 但那个报错完全指不到这里）。
            #   `_net_retry` 一并归零：下一项/下一次故障从头计数。
            return {"pending_code": code, "pending_purpose": t('analysis.analysis_gen_code.stage', v1=item['key']),
                    "check_errors": [], "_retry_codegen": False, "_net_retry": 0}

        except Exception as e:
            # ★★ 外部依赖故障**不能借用代码质量回路**（2026-09-03 真机 8330fe33，
            #   与 8-24 记的是同一件事、当时只修了一处判据没做成通用分流）。
            #   那轮 chart_06 连撞三次 `peer closed connection` / `Connection error.`，
            #   每次都被当成"代码生成失败"塞进 check_errors → error_handler 注入
            #   **同样的 prompt** 重试 → 三次全烧在同一个网络故障上，然后放弃这张图。
            #   问题既不在 skill 也不在代码里，让 LLM"改代码"改不动网络。
            from ...script_agents._util import (LLM_RETRY_BASE_SLEEP,
                                               is_transient_api_error)
            if is_transient_api_error(e):
                _n = state.get("_net_retry", 0) + 1
                if _n <= retry_config.max_code_retry:
                    _sleep = LLM_RETRY_BASE_SLEEP * (2 ** (_n - 1))   # 2s → 4s
                    logger.warning(f"analysis: {item['key']} 上游连接故障"
                                   f"（第 {_n}/{retry_config.max_code_retry} 次重试，"
                                   f"{_sleep:.0f}s 后）: {e}")
                    # ⚠ 措辞必须说清是**上游**：说"代码生成失败"用户会去查自己的数据
                    writer({"type": "progress",
                            "message": t('analysis.analysis_gen_code.model_service_connection_interrupted_not_a_data', v1=_sleep, v2=_n, v3=retry_config.max_code_retry)})
                    import time as _t
                    _t.sleep(_sleep)
                    # ★ 空 check_errors + 计数器自增 → 路由回 codegen 重来，
                    #   **不进 error_handler**，因此不消耗 retry_count 预算
                    #   （那个预算是给"代码写错了"用的）。
                    return {"pending_code": "", "check_errors": [],
                            "_net_retry": _n, "_retry_codegen": True}
                # 重试用尽：清掉 _retry_codegen（否则路由继续判 net_retry 死循环），
                # 把故障如实写进 check_errors 交给 give_up 记账 ——
                # 这样"因为上游断连丢了这张图"会**留在 chart_results 里**，
                # 而不是分母悄悄少一个（那正是同一轮真机的另一个 bug）。
                logger.error(f"analysis: {item['key']} 上游连接故障重试用尽，放弃该项: {e}")
                writer({"type": "error",
                        "message": t('analysis.analysis_gen_code.model_service_connection_interrupted_and_retries_exhausted', v1=item['key'])})
                return {"pending_code": "", "_net_retry": 0, "_retry_codegen": False,
                        "check_errors": [t('analysis.analysis_gen_code.upstream_model_service_connection_interrupted_retries_completed', v1=retry_config.max_code_retry, v2=str(e)[:200])]}

            logger.error(f"analysis: 代码生成失败: {e}")
            return {"pending_code": "", "_net_retry": 0, "_retry_codegen": False,
                    "check_errors": [t('analysis.data_cleaning.code_generation_failed', v1=str(e))]}

    def syntax_check_node(state: CodeGenState) -> dict:
        writer = get_stream_writer()
        code = state.get("pending_code", "")
        stage = state.get("current_stage", "")

        # 逃生口跳过的项：空代码但已标记，直接放行
        if state.get("_skip_current"):
            return {"check_errors": [], "_skip_current": False}

        if not code:
            writer({"type": "error", "message": t('analysis.analysis_gen_code.code_is_empty_skipping_syntax_checks')})
            return {"check_errors": [t('analysis.data_cleaning.code_is_empty')]}

        result = check_code(code, state.get("data_profile", {}))
        if result["valid"]:
            writer({"type": "progress", "message": t('analysis.analysis_gen_code.passed_syntax_checks', v1=stage)})
            return {"check_errors": []}
        writer({"type": "error", "message": t('analysis.analysis_gen_code.syntax_error', v1=stage, v2=result['errors'][0][:80])})
        return {"check_errors": result["errors"]}

    def collect_or_exec_node(state: CodeGenState) -> dict:
        """Streamlit 片段收集 or 沙箱执行。"""
        writer = get_stream_writer()
        idx = state.get("current_chart_index", 1) - 1
        items = _work_list(state)
        item = items[idx]
        stage = item["key"]
        code = state.get("pending_code", "")

        # 逃生口跳过项：无代码可收集，直接返回
        if state.get("_skip_current") or (item["kind"] == "chart" and not code):
            return {"_skip_current": False}

        # 收集型（dashboard_layout / chart）→ 存 streamlit_code，不执行
        if item["kind"] in ("collect_skill", "chart"):
            streamlit_code = state.get("streamlit_code", {}).copy()
            streamlit_code[stage] = code
            executed_code = state.get("executed_code", []).copy()
            executed_code.append({
                "stage": stage, "code": code,
                "output": t('analysis.analysis_gen_code.streamlit_code_fragment_collected_it_will_run'),
                "error": "", "success": True, "purpose": state.get("pending_purpose", ""),
            })
            updates = {"executed_code": executed_code, "check_errors": [], "streamlit_code": streamlit_code}
            if item["kind"] == "chart":
                chart = item["chart"]
                chart_results = state.get("chart_results", []).copy()
                chart_results.append({
                    "chart_id": chart["chart_id"], "chart_type": chart["chart_type"],
                    "skill_hint": item["skill"], "success": True,
                    "unrealizable": False, "reason": "", "code": code,
                })
                updates["chart_results"] = chart_results
            writer({"type": "progress", "message": t('analysis.analysis_gen_code.code_collected_streamlit_fragment', v1=stage)})
            return updates

        # 沙箱执行型（data_loading / statistical_analysis）
        writer({"type": "progress", "message": t('analysis.analysis_gen_code.executing', v1=stage)})
        result = sandbox_mgr.run_code(code)
        executed_code = state.get("executed_code", []).copy()
        executed_code.append({
            "stage": stage, "code": code, "output": result.stdout,
            "error": result.stderr, "success": result.success,
            "purpose": state.get("pending_purpose", ""),
        })
        chart_files = state.get("chart_files", []).copy()
        if result.success and "图表已保存" in result.stdout:
            chart_files.extend(re.findall(r'/home/daytona/data/charts/(.+?\.png)', result.stdout))

        if result.success:
            writer({"type": "progress", "message": t('analysis.analysis_gen_code.executed_successfully', v1=stage)})
        else:
            writer({"type": "error", "message": t('analysis.analysis_gen_code.execution_failed', v1=stage, v2=result.stderr[:120])})

        return {
            "executed_code": executed_code, "chart_files": chart_files,
            "check_errors": [] if result.success else [result.stderr],
        }

    def error_handler_node(state: CodeGenState) -> dict:
        writer = get_stream_writer()
        stage = state.get("current_stage", "")
        retry_count = state.get("retry_count", 0) + 1
        writer({"type": "progress", "message": t('analysis.analysis_gen_code.retrying', v1=stage, v2=retry_count, v3=retry_config.max_code_retry)})
        return {"retry_count": retry_count}

    def give_up_node(state: CodeGenState) -> dict:
        """重试超限放弃当前项 —— **把放弃这件事记进 chart_results**。

        ★ 为什么必须有这个节点（2026-09-03 真机 8330fe33 照出来的）：
          三条 give_up 边原先直接回 `chart_router`，**放弃的图不留任何记录**。
          于是 chart_06 连撞三次上游断连后被放弃，日志打出
          `分析子图完成，成功图表 5/5` —— **分母也少了一个**。
          "6 张里丢了 1 张"和"本来就规划了 5 张"在日志里长得**一模一样**，
          这正是铁律 3 的形态（`ok/len(chart_results)` 是个自洽的谎）。

        ★ 下游连带（不只是日志好看）：
          · `compute_chart_metrics` 的覆盖率/图型分布按 chart_results 算 ——
            少一条就等于那张图从没被规划过，读数偏乐观
          · 第 5 步的合并门槛比的正是这些读数（skill_trials），
            **"丢图"会被读成"这轮没问题"**
          · review_expert 拿到的"成功 N/M"也据此，评审看不到有图没画出来

        `success=False` 且 `unrealizable=False` 是刻意的区分：
          · unrealizable=True  = **合理地决定不画**（判据拦下来的，不是故障）
          · 这里 False         = **想画但没画成**（外部故障/代码反复出错）
        两者对评审的含义完全不同，不能混成一个标志。
        """
        writer = get_stream_writer()
        idx = state.get("current_chart_index", 1) - 1
        items = _work_list(state)
        item = items[idx] if 0 <= idx < len(items) else None
        errors = state.get("check_errors", []) or []
        reason = "; ".join(str(e) for e in errors)[:300] or t('analysis.analysis_gen_code.retry_limit_reached_could_not_generate_usable')

        if item is None or item["kind"] != "chart":
            # 前置技能（data_loading 等）放弃：它们不进 chart_results
            # （那是"每张图的结果"，不是"每个阶段的结果"），只留日志。
            logger.warning(f"analysis: 放弃前置项 {state.get('current_stage', '')} — {reason[:120]}")
            return {"check_errors": []}

        chart = item["chart"]
        chart_results = state.get("chart_results", []).copy()
        chart_results.append({
            "chart_id": chart["chart_id"],
            "chart_type": chart.get("chart_type", ""),
            "skill_hint": item["skill"],
            "success": False,
            "unrealizable": False,     # ★ 想画但没画成 ≠ 判据拦下不画
            "reason": reason,
            "code": "",
        })
        logger.warning(f"analysis: 放弃 {chart['chart_id']}（重试超限），已记入 chart_results — "
                       f"{reason[:120]}")
        writer({"type": "error",
                "message": t('analysis.analysis_gen_code.chart_could_not_be_generated_retry_limit', v1=chart['chart_id'], v2=reason[:80])})
        # 清空 check_errors：否则下一项进 syntax_check 时会看到上一项的残留错误
        return {"chart_results": chart_results, "check_errors": []}

    def screenshot_node(state: CodeGenState) -> dict:
        writer = get_stream_writer()
        stage = state.get("current_stage", "")
        writer({"type": "progress", "message": t('analysis.analysis_gen_code.taking_a_dashboard_screenshot')})

        try:
            streamlit_code = state.get("streamlit_code", {})
            analysis_plan = state.get("analysis_plan", [])
            sandbox_mgr.write_streamlit_app(streamlit_code, analysis_plan)

            # 状态跟着 sandbox_mgr 走（随 create_sandbox 建新沙箱重置），
            # 不再由这里的闭包变量维护——那正是"截图老是失败"的根源，见上方注释。
            sandbox_mgr.ensure_streamlit_started()

            expected = _expected_chart_count(state)
            # ★ 截图加重试（2026-08-20 真机 fbd5d23d）：
            #   `keepalive ping timeout (close code 1011)` 是沙箱 WebSocket 瞬时断连，
            #   一次失败就放弃的后果**不是"少一张图"，而是评审在看不到图的情况下打分**
            #   —— review_expert 的逻辑是"有截图+视觉模型→带图评审，否则纯文本"，
            #   于是那轮拿到了 score=9 一次通过，可权重里的"设计契合 15%"和
            #   "图文一致 20%" 根本没被验证过。分数好看、依据残缺，比判错更隐蔽。
            #   建沙箱侧早有同款重试（_CREATE_MAX_RETRY=3 + 指数退避，见 infra/sandbox.py），
            #   截图这条路径一直没加。判定复用 script 侧成熟的 is_transient_api_error
            #   （已实测认得 keepalive/timeout/RemoteDisconnected），不另写一份判据。
            import time as _time
            from ...script_agents._util import is_transient_api_error
            _SHOT_MAX_RETRY, _SHOT_BACKOFF = 3, 3.0
            screenshot_bytes, page_error, _shot_err = None, "", None
            for _attempt in range(1, _SHOT_MAX_RETRY + 1):
                try:
                    screenshot_bytes, page_error = sandbox_mgr.take_streamlit_screenshot(
                        stage, expected_charts=expected
                    )
                    _shot_err = None
                    break
                except Exception as _e:  # noqa: BLE001
                    _shot_err = _e
                    if not is_transient_api_error(_e) or _attempt == _SHOT_MAX_RETRY:
                        break
                    _sleep = _SHOT_BACKOFF * (2 ** (_attempt - 1))  # 3s → 6s
                    logger.warning(f"analysis: 截图瞬时失败（第 {_attempt}/"
                                   f"{_SHOT_MAX_RETRY - 1} 次重试，{_sleep:.0f}s 后）: {_e}")
                    writer({"type": "progress",
                            "message": t('analysis.analysis_gen_code.screenshot_connection_unstable_retrying_in_seconds_attempt', v1=_sleep, v2=_attempt, v3=_SHOT_MAX_RETRY - 1)})
                    _time.sleep(_sleep)
            if _shot_err is not None:
                raise _shot_err
            screenshot_b64 = base64.b64encode(screenshot_bytes).decode()
            screenshots = state.get("screenshots", {}).copy()
            screenshots[stage] = screenshot_b64

            writer({"type": "progress", "message": t('analysis.analysis_gen_code.screenshot_complete')})
            writer({"type": "screenshot", "stage": stage, "data": screenshot_b64})

            updates = {"screenshots": screenshots}
            if page_error:
                logger.warning(f"analysis: 截图页面报错: {page_error[:200]}")
                updates["check_errors"] = [t('analysis.analysis_gen_code.screenshot_page_detected_a_streamlit_exception', v1=page_error[:500])]

            # ---- ★★ 评审对象 ≠ 交付对象 的守门（2026-09-14，真机 32519bc8）----
            #   截图会把 CSS 隐藏的容器（st.tabs 的非当前面板、折叠的 expander…）
            #   一起截进来，于是"截图里 6 张图" vs "用户打开看到 4 张"。
            #   多模态评审读的是截图 → 给 9 分 → 分数与用户所见脱钩。
            #   ⚠ 必须**显式报出来**：这个失效形态的全部危害就在于它是静默的
            #     （截图好看、评分高、没有任何报错）。只写 logger.debug 等于没修。
            _stats = getattr(sandbox_mgr, "last_shot_stats", None) or {}
            _total = int(_stats.get("charts_total", 0) or 0)
            _visible = int(_stats.get("charts_visible", 0) or 0)
            if _total and _visible < _total:
                _hidden = _total - _visible
                _msg = (t('analysis.analysis_gen_code.screenshot_differs_from_the_user_visible_page', v1=_total, v2=_visible, v3=_hidden, v4=_total))
                logger.error(f"analysis: {_msg}")
                writer({"type": "error", "message": _msg})
                # 交给评审当缺陷处理：布局问题该由 ui_design 改，不是重试代码。
                updates["visibility_mismatch"] = {
                    "charts_total": _total, "charts_visible": _visible,
                    "message": _msg,
                }
            elif _total:
                logger.info(f"analysis: 截图可见性核对通过（{_visible}/{_total} 张图可见）")
            return updates
        except Exception as e:
            # ★ 把"这是外部故障"和"后果是什么"都说清（2026-09-04 真机 707734f5）：
            #   那轮 `keepalive ping timeout (close code 1011)` 连撞三次（重试机制
            #   正常工作、只是三次都断），而用户看到的只有"截图失败" ——
            #   他会去查自己的数据或图表代码，方向完全错了。
            #   ⚠ 真正的后果比"少一张图"重：没有截图 → chart_insights 交空、
            #     multimodal_review 无图可核 → **评审在看不到图的情况下下结论**
            #     （8-20 fbd5d23d 那轮就这样拿了 9 分）。这句必须让用户看见，
            #     否则他会把"分析完成"读成"图都验过了"。
            _transient = is_transient_api_error(e)
            _what = t('analysis.analysis_gen_code.sandbox_connection_interrupted') if _transient else t('analysis.analysis_gen_code.screenshot_failed')
            logger.warning(f"analysis: 截图失败（{'瞬时故障，重试已用尽' if _transient else '非瞬时'}）"
                           f"→ 本轮无图可读，chart_insights 与多模态核对都将拿不到截图: {e}")
            writer({"type": "error",
                    "message": t('analysis.analysis_gen_code.sandbox_network_issue_not_a_data_issue', v1=_what)})
            return {"visual_review_passed": True}

    def visual_review_node(state: CodeGenState) -> dict:
        """内层视觉评审 — 静态预检 + dry_run + 多模态打分（迁自旧 subgraph）。"""
        writer = get_stream_writer()
        stage = state.get("current_stage", "")
        screenshots = state.get("screenshots", {})
        streamlit_code = state.get("streamlit_code", {})
        expected = _expected_chart_count(state)

        def _build_fail_updates(fix_msg: str, fail_result: dict) -> dict:
            visual_retry_count = state.get("visual_retry_count", 0) + 1
            writer({"type": "visual_review", "stage": stage, "result": fail_result})
            updates = {
                "visual_review_passed": False,
                "visual_review_result": __import__("json").dumps(fail_result, ensure_ascii=False),
                "visual_retry_count": visual_retry_count,
                "check_errors": [t('analysis.analysis_gen_code.visual_review_failed_please_fix', v1=fix_msg)],
            }
            if visual_retry_count < retry_config.max_visual_retry:
                # 回退到首个 ChartSpec，清空所有 viz_ 片段（保留 dashboard_layout）
                cleaned = {k: v for k, v in streamlit_code.items() if not k.startswith("viz_")}
                updates["current_chart_index"] = _FIRST_CHART_INDEX
                updates["streamlit_code"] = cleaned
                updates["chart_results"] = []
                logger.warning(f"analysis: 视觉重试 {visual_retry_count}，回退到首个 ChartSpec")
            return updates

        # Step 0-：★★ 截图与用户所见不一致 → 直接判不通过（2026-09-14）。
        #   必须在多模态评审**之前**拦：一旦让 LLM 看那张含隐藏面板的截图，
        #   它数到的就是"图全都在"，会给高分 —— 那个分数与用户所见脱钩，
        #   而这正是要修的病（真机 32519bc8：截图 6 张 / 用户 4 张 / 评审 9 分）。
        #   ⚠ 这是布局缺陷，修的方向是别把图藏起来，不是重新生成图表代码。
        _vm = state.get("visibility_mismatch") or {}
        if _vm.get("charts_total") and _vm.get("charts_visible", 0) < _vm["charts_total"]:
            _msg = _vm.get("message", t('analysis.analysis_gen_code.visibility_mismatch'))
            logger.error(f"analysis: 视觉审查判负（可见性不一致）: {_msg}")
            writer({"type": "error", "message": t('analysis.analysis_gen_code.visual_review_failed', v1=_msg)})
            fail = {
                "passed": False, "score": 1,
                "chart_count": _vm.get("charts_visible", 0), "chart_types": [],
                "issues": [_msg],
                "suggestions": [t('analysis.analysis_gen_code.all_charts_must_be_directly_visible_do')],
                "fix_instructions": (
                    t('analysis.analysis_gen_code.lay_out_all_charts_on_one_page', v1=_msg)),
            }
            return _build_fail_updates(fail["fix_instructions"], fail)

        # Step 0: 页面报错
        page_error = next((e for e in state.get("check_errors", []) if t('analysis.analysis_gen_code.screenshot_page_detected') in e), None)
        if page_error:
            writer({"type": "error", "message": t('analysis.analysis_gen_code.page_error', v1=page_error[:120])})
            fail = {"passed": False, "score": 1, "chart_count": 0, "chart_types": [],
                    "issues": [page_error[:300]], "suggestions": [],
                    "fix_instructions": t('analysis.analysis_gen_code.page_rendering_error_please_check_column_names', v1=page_error[:300])}
            return _build_fail_updates(fail["fix_instructions"], fail)

        # Step 1: 静态预检（数 plotly_chart）
        precheck = static_chart_precheck(streamlit_code, expected_count=expected)
        if precheck is not None:
            writer({"type": "error", "message": t('analysis.analysis_gen_code.static_precheck_charts', v1=precheck['chart_count'], v2=expected)})
            return _build_fail_updates(precheck["fix_instructions"], precheck)

        # Step 2: 本地 dry_run
        from ...infra.local_dashboard import dry_run_app_code
        file_path = state.get("file_path", "")
        if file_path:
            writer({"type": "progress", "message": t('analysis.analysis_gen_code.running_dashboard_code_locally_for_validation')})
            try:
                ok, dry_err, failing = dry_run_app_code(
                    streamlit_code, file_path, state.get("analysis_plan", []), timeout=20.0,
                    # ★ 2026-09-09 真机：真正部署时会按 layout_plan.layout_type
                    #   决定用 Tabs 还是两列网格（见 local_dashboard 的长注释）。
                    #   dry_run 若不传同样的值，验证的是跟部署时不同的代码结构，
                    #   Tabs 包装若有语法/运行期问题会漏检。
                    layout_type=(state.get("layout_plan") or {}).get("layout_type", "two_col"),
                )
            except Exception as e:
                logger.warning(f"analysis: dry_run 调用失败，跳过: {e}")
                ok, dry_err, failing = True, "", []
            if not ok:
                fix = (t('analysis.analysis_gen_code.code_precheck_failed_app_py_raised_an', v1=dry_err[:300], v2=failing or t('analysis.analysis_gen_code.not_located')))
                writer({"type": "error", "message": t('analysis.analysis_gen_code.code_precheck_failed', v1=dry_err[:120])})
                fail = {"passed": False, "score": 1, "chart_count": 0, "chart_types": [],
                        "issues": [t('analysis.analysis_gen_code.code_runtime_error', v1=dry_err[:200])], "suggestions": [],
                        "fix_instructions": fix, "_dry_run_failed": True, "_failing_stages": failing}
                return _build_fail_updates(fix, fail)

        # Step 3: 无视觉 LLM / 无截图 → 通过
        if not visual_reviewer_llm or stage not in screenshots:
            return {"visual_review_passed": True, "visual_review_result": "", "check_errors": []}

        writer({"type": "progress", "message": t('analysis.analysis_gen_code.reviewing_the_dashboard_s_visual_output')})
        data_profile = state.get("data_profile", {})
        data_summary = (t('analysis.analysis_gen_code.data_rows_x_columns_columns', v1=data_profile.get('row_count', 0), v2=data_profile.get('column_count', 0), v3=[c['name'] for c in data_profile.get('columns', [])[:10]]))
        merged = "\n\n".join(
            f"# ===== {k} =====\n{v}" for k, v in streamlit_code.items() if k.startswith("viz_")
        )
        result = review_screenshot(
            llm=visual_reviewer_llm, screenshot_b64=screenshots[stage], stage=stage,
            current_code=merged, data_summary=data_summary, expected_chart_count=expected,
        )
        passed = result.get("passed", True)
        writer({"type": "visual_review", "stage": stage, "result": result})
        if passed:
            # ★ 区分"真通过"与"评审没跑起来的降级放行"（2026-08-20 真机）：
            #   review_screenshot 出错时 _default_pass 返回 passed=True + score=0，
            #   原先一律播报"视觉审查通过 (评分: 0/10)" —— 自相矛盾，且掩盖了
            #   "这一段其实没被审查过"这个事实（用户看到"通过"就以为查过了）。
            #   用应用层 review_status 识别降级，不依赖中英文提示内容。
            _score = result.get("score", 0)
            _issues = result.get("issues", []) or []
            _degraded = result.get("review_status") == "unavailable"
            if _degraded:
                _why = _issues[0] if _issues else t('analysis.analysis_gen_code.unknown_reason')
                logger.warning(f"analysis: {stage} 视觉审查未真正执行，降级放行 — {_why}")
                writer({"type": "progress",
                        "message": t('analysis.analysis_gen_code.visual_review_could_not_run_skipping_review', v1=_why)})
            else:
                writer({"type": "progress", "message": t('analysis.analysis_gen_code.visual_review_passed_score', v1=_score)})
            return {"visual_review_passed": True,
                    "visual_review_result": __import__("json").dumps(result, ensure_ascii=False),
                    "check_errors": []}
        writer({"type": "error", "message": t('analysis.analysis_gen_code.visual_review_failed', v1='; '.join(result.get('issues', [])[:2]))})
        return _build_fail_updates(result.get("fix_instructions", "") or t('analysis.analysis_gen_code.please_regenerate_the_visualization_charts'), result)

    # ============================================================
    # 路由
    # ============================================================

    def stage_router_decision(state: CodeGenState) -> str:
        return "done" if state.get("current_stage") == "done" else "continue"

    def check_result_router(state: CodeGenState) -> str:
        # ★ 上游连接故障的当项重试：直接回 codegen 重新生成（2026-09-03）。
        #   必须在"空代码"判定**之前**：网络故障返回的是空代码 + 空 check_errors，
        #   落到下面会被当成"没错误"一路放过去 —— 那张图就无声地没了。
        #   ⚠ 也不能走 error_handler：那会消耗 retry_count（"代码写错了"的预算），
        #     而问题不在代码里。
        if state.get("_retry_codegen"):
            return "net_retry"
        # 逃生口跳过项：无错误，直接推进（collect_or_exec 会 no-op）
        if state.get("_skip_current"):
            return "no_errors"
        errors = state.get("check_errors", [])
        if errors:
            if state.get("retry_count", 0) >= retry_config.max_code_retry:
                logger.error("analysis: 重试超限，放弃当前项")
                return "give_up"
            return "has_errors"
        return "no_errors"

    def execution_result_router(state: CodeGenState) -> str:
        last = state.get("executed_code", [])[-1] if state.get("executed_code") else {}
        # 逃生口跳过 / 收集片段：executed 可能未追加或已成功
        if not last or last.get("success"):
            # 判断是否最后一个 ChartSpec → 截图
            idx = state.get("current_chart_index", 0)
            items = _work_list(state)
            has_charts = any(it["kind"] == "chart" for it in items)
            if has_charts and idx >= len(items) and items[-1]["kind"] == "chart":
                return "screenshot"
            return "success"
        # 执行失败
        if state.get("retry_count", 0) >= retry_config.max_code_retry:
            logger.error("analysis: 执行失败且重试超限")
            return "give_up"
        return "retry"

    def visual_review_router(state: CodeGenState) -> str:
        if state.get("visual_review_passed", True):
            return "passed"
        if state.get("visual_retry_count", 0) >= retry_config.max_visual_retry:
            logger.warning("analysis: 视觉评审重试超限，放弃修复")
            return "give_up"
        return "fix_needed"

    # ============================================================
    # 构建子图
    # ============================================================

    g = StateGraph(CodeGenState)
    g.add_node("chart_router", chart_router)
    g.add_node("codegen", codegen_node)
    g.add_node("syntax_check", syntax_check_node)
    g.add_node("collect_exec", collect_or_exec_node)
    g.add_node("error_handler", error_handler_node)
    g.add_node("give_up", give_up_node)
    g.add_node("screenshot", screenshot_node)
    g.add_node("visual_review", visual_review_node)

    g.set_entry_point("chart_router")
    g.add_conditional_edges("chart_router", stage_router_decision,
                            {"continue": "codegen", "done": END})
    g.add_edge("codegen", "syntax_check")
    # ★ 三条 give_up 边都先过 give_up 节点再回 chart_router（2026-09-03）：
    #   原先直接回 chart_router，放弃的图不留任何记录 → "成功 5/5" 分母也少一个。
    #   ⚠ visual_review 的 give_up **不接**：那是"修不动了但图在"，
    #     chart_results 里已有 success=True 的记录，再追加一条会重复计数。
    # net_retry：上游连接故障 → 直接回 codegen 重生成（**绕过 error_handler**，
    # 不消耗 retry_count 这个"代码写错了"的预算）。计数走 _net_retry。
    g.add_conditional_edges("syntax_check", check_result_router,
                            {"has_errors": "error_handler", "no_errors": "collect_exec",
                             "net_retry": "codegen", "give_up": "give_up"})
    g.add_conditional_edges("collect_exec", execution_result_router,
                            {"retry": "error_handler", "success": "chart_router",
                             "screenshot": "screenshot", "give_up": "give_up"})
    g.add_edge("give_up", "chart_router")
    g.add_edge("screenshot", "visual_review")
    g.add_conditional_edges("visual_review", visual_review_router,
                            {"passed": "chart_router", "fix_needed": "chart_router",
                             "give_up": "chart_router"})
    g.add_edge("error_handler", "codegen")

    return g.compile()


def _expected_chart_count(state: CodeGenState) -> int:
    """期望图表数 = layout_plan 中可实现的 ChartSpec 数（M2 后从 layout_plan 读，替代硬编码 4）。"""
    layout_plan = state.get("layout_plan") or {}
    charts = layout_plan.get("charts", [])
    profile = state.get("data_profile", {})
    realizable = [c for c in charts if not _chart_unrealizable_reason(c, profile)]
    return max(1, len(realizable))
