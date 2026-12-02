"""UI 设计子智能体 — LangGraph 子图实现。

子图结构：design_gen → design_validate → design_fix（最多2次重试）
输入：InsightReport + 可用 Skill 列表 + data_profile
输出：LayoutPlan JSON（含 ChartSpec 列表）

支持独立 LLM 配置（ui_base_url / ui_api_key / ui_model），
未配置时透传主图的 base_url / api_key / model。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

import json
from typing import Annotated, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, StateGraph
from loguru import logger
from pydantic import BaseModel, Field

from ...agents.models import ChartSpec, InsightReport, LayoutPlan
from ...agents.viz_bases import (
    builtin_skill_hints,
    format_chart_catalog,
    format_viz_design_hints,
    valid_chart_types,
)
from .viz_eligibility import assess_richer, count_richer_used, quota
from ...config import retry_config
from ...tools.viz_column_guard import chart_axis_problem as _chart_axis_problem


# ============================================================
# Pydantic 模型（with_structured_output）
# ============================================================

class ChartSpecModel(BaseModel):
    chart_id: str = Field(description=t('analysis.ui_design.unique_id_such_as_chart_or_chart'))
    chart_type: str = Field(
        description=t('analysis.ui_design.chart_type_must_be_selected_from_the')
    )
    title: str = Field(description=t('analysis.ui_design.chart_title_in_english'))
    x_column: str = Field(description=t('analysis.ui_design.x_axis_column_name_must_come_from'))
    y_column: str = Field(description=t('analysis.ui_design.y_axis_column_name_must_come_from'))
    color_column: str | None = Field(description=t('analysis.ui_design.color_grouping_column_name_or_null_if'))
    position: str = Field(
        description=t('analysis.ui_design.position_top_left_top_right_full_width')
    )
    skill_hint: str = Field(
        description=t('analysis.ui_design.suggested_skill_name_must_come_from_the')
    )


class LayoutPlanModel(BaseModel):
    page_title: str = Field(description=t('analysis.ui_design.dashboard_page_title_in_english'))
    # ★ 2026-09-14 去掉了 tabs 这个取值（原描述："tabs（>4图或有主副关系）"）。
    #   渲染层不再实现 Tabs（见 infra/local_dashboard._assemble_sections 的 docstring）：
    #   Tabs 会把图藏进非当前面板，用户看不到、而截图能截到，造成评审对象≠交付对象。
    #   ⚠ 关键是**规划侧和渲染侧一起删**：只在渲染层忽略就成了
    #     "规划了但没人实现"（B14 那个病），评审会因为"没有 Tabs 分层"扣分，
    #     而那个扣分是对的 —— 模型确实规划了、系统确实没做到。
    layout_type: str = Field(
        description=(t('analysis.ui_design.layout_type_one_of_single_col_charts'))
    )
    top_section: list[dict] = Field(
        description=t('analysis.ui_design.top_section_configuration_e_g_kpi_cards'),
        default_factory=list,
    )
    main_sections: list[dict] = Field(
        description=t('analysis.ui_design.main_content_row_configuration_describing_the_chart'),
        default_factory=list,
    )
    sidebar_filters: list[dict] = Field(
        description=t('analysis.ui_design.sidebar_filters_e_g'),
        default_factory=list,
    )
    charts: list[ChartSpecModel] = Field(
        description=t('analysis.ui_design.detailed_specifications_for_all_charts')
    )
    design_rationale: str = Field(
        description=t('analysis.ui_design.layout_design_rationale_explaining_the_arrangement_used')
    )


# ============================================================
# 子图状态
# ============================================================

class UIDesignState(TypedDict):
    insight_report: InsightReport
    available_skills: list[str]   # AVAILABLE_SKILLS 列表
    data_profile: dict
    user_intent: str              # 用户意图（可为空）
    layout_plan: LayoutPlan | None
    validate_errors: list[str]    # 校验错误，非空则触发 fix
    retry_count: int
    # ---- 评审驱动重排版（2026-08-19 真机暴露的空转）----
    # ★ 背景：外层评审判"图表选型与结论不匹配 / 列复用过高"后分派 target=ui_design，
    #   但本子图此前**收不到任何评审信息** —— prompt 只吃 insight/列清单/skill 列表/意图，
    #   于是重排版是"从同一份输入盲重来一遍"，等于再抽一次随机结果。
    #   真机实测：第 2 轮重排版后 销售额复用 4→5 张、产品类别 2→4 张、覆盖率 47% 没动。
    #   评审那句"报告重点分析利润率和地区盈利差异，但现有地区图表匹配度不足"被整句丢弃。
    # 为什么改这里就够：codegen 是"按图施工"（_chart_directive 明写"不要自由挑列"，
    #   列与图型被 ChartSpec 锁死），所以 ui_design 改了 x/y_column、chart_type，
    #   codegen 必然照做 —— 传导是确定性的，不需要动 codegen。
    review_suggestion: str        # 评审的 suggestion/reason（评审驱动时非空）
    chart_metrics: dict           # 上一轮的确定性读数（列复用/图型分布/覆盖率/未用列）
    previous_plan: LayoutPlan | None  # 上一版布局（让它"改哪儿"而不是从零重抽）
    # 教训 wiki T10：经验知识库块（主图透传；classic 下为空串）。必须声明，否则 LangGraph 丢弃。
    lesson_block: str
    # 资格结构条。和 _raw_model 一样必须声明，否则 LangGraph 会丢掉。
    # 不放进 LayoutPlanModel：那是给 LLM 填的，模型填的 eligible 不可信。
    richer_bar: dict
    # ★★ 必须声明（2026-08-29 真机 d80cc55b 暴露，静默失效第六例）：
    #   design_gen_node 返回 {"layout_plan":..., "_raw_model": result}，但此前
    #   本 State **没声明 _raw_model** → LangGraph 丢弃 schema 外字段 →
    #   design_validate_node 的 `state.get("_raw_model")` 永远是 None →
    #   走"plan_dict is None or raw_model is None"那条**提前 return**
    #   （唯一不打日志的分支）→ 返回 ["布局方案为空"] → fix → 重试 → 超限放行。
    #   **`_validate_layout_plan` 从头到尾一次都没被调用过。**
    #   真机症状：每轮都是"生成布局 图表数=6" → "重试超限，接受当前方案"×2 轮，
    #   而"校验失败(N 项)"和"校验通过"两条日志**一条都没出现** ——
    #   这个"两条都没有"本该立刻可疑，它比任何一条报错都更能说明分支走飞了。
    #   后果：列名存在性/skill 合法性/图表类型/min_charts 四层校验全程空转，
    #   本轮新加的标识符列判据也挂在这一层（等于没加）。
    _raw_model: object | None     # LayoutPlanModel（pydantic），仅子图内部流转


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT_TEMPLATE = load_prompt('ui_design', 'system')

_USER_PROMPT_TEMPLATE = load_prompt('ui_design', 'user')

_FIX_PROMPT_TEMPLATE = load_prompt('ui_design', 'fix')

# 评审驱动重排版（第三条路，与上面两条区分开）：
#   _USER_PROMPT_TEMPLATE  → 首次生成（retry==0）
#   _FIX_PROMPT_TEMPLATE   → schema 校验不过（validate_errors，是"格式不合规"）
#   _REVIEW_PROMPT_TEMPLATE→ 外层评审判不合格后重排版（业务层问题）★ 本次新增
# 三者不能混：把评审意见塞进 _FIX 会和校验错误混在一个"问题列表"里，
# LLM 分不清"格式要修"和"选型要改"，而后者需要它主动换列、前者只要补字段。
_REVIEW_PROMPT_TEMPLATE = load_prompt('ui_design', 'review')


def _format_metrics_for_ui(metrics: dict | None) -> str:
    """把 chart_metrics 渲染成 ui_design 能直接用的读数摘要。

    ★ 只讲"事实 + 该往哪个方向改"，不替 LLM 做决定（选哪一列是它的工作）。
      读不到时要**明说没有读数**，不能写"（无）"—— 那会被读成"上一版没问题"。
    """
    m = metrics or {}
    if not m:
        return t('analysis.ui_design.no_previous_metrics_redesign_using_only_review')
    lines: list[str] = []
    reused = {k: v for k, v in (m.get("column_usage") or {}).items() if v > 1}
    if reused:
        lines.append(t('analysis.ui_design.columns_reused_across_multiple_charts')
                     + t('analysis.text.semicolon').join(t('analysis.ui_design.charts', v1=k, v2=v) for k, v in reused.items())
                     + t('analysis.ui_design.reuse_duplicates_the_analytical_perspective_switch_some'))
    else:
        lines.append(t('analysis.ui_design.no_columns_reused_across_multiple_charts'))
    if m.get("unused_columns"):
        lines.append(t('analysis.ui_design.columns_not_used_by_any_chart_prioritize', v1=t('analysis.text.list_separator').join(m['unused_columns'])))
    td = m.get("chart_type_dist") or {}
    if td:
        lines.append(t('analysis.ui_design.chart_type_distribution_types_total', v1=t('analysis.text.list_separator').join((f'{k}×{v}' for k, v in td.items())), v2=m.get('distinct_chart_types', 0)))
    cov = m.get("column_coverage") or {}
    if cov.get("total"):
        lines.append(t('analysis.ui_design.column_coverage', v1=cov.get('used'), v2=cov.get('total'), v3=cov.get('ratio', 0) * 100))
    unreal = m.get("unrealizable") or []
    if unreal:
        lines.append(t('analysis.ui_design.charts_not_generated_in_the_previous_version') + t('analysis.text.semicolon').join(
            t('analysis.ui_design.unrendered_chart', v1=u.get('chart_id', '?'), v2=u.get('reason', '')[:60]) for u in unreal)
            + t('analysis.ui_design.switch_columns_or_chart_types_to_avoid'))
    return "\n".join(lines)


def _format_columns_summary(profile: dict) -> str:
    lines = []
    for col in profile.get("columns", []):
        cats = t('analysis.ui_design.categories', v1=col['categories'][:6]) if "categories" in col else ""
        lines.append(t('analysis.ui_design.null_rate', v1=col['name'], v2=col['dtype'], v3=col['null_rate'], v4=cats))
    out = "\n".join(lines)

    # ★ 标识符列标注（2026-08-28）：接在列清单后面而不是塞进 _SYSTEM_PROMPT，
    #   因为这份标注是**逐数据集**算出来的（哪些列是标识符取决于当前表），
    #   而 system prompt 是静态的。接在这里的另一个好处是三条 user prompt
    #   （首次 / FIX / 评审驱动）都用 columns_summary，一处改动全覆盖 ——
    #   漏掉评审驱动那条正是"变差"类 bug 的老来源。
    from ...tools.viz_column_guard import format_identifier_hint
    hint = format_identifier_hint(profile)
    return out + hint if hint else out


# ============================================================
# 校验逻辑（确定性，不用 LLM）
# ============================================================

def _builtin_skill_hints() -> set[str]:
    """规划层合法的内置 skill_hint：读 yaml，不是模块级拍死的集合。"""
    return builtin_skill_hints()


# 向后兼容别名（import 时快照；新代码请调 _builtin_skill_hints()）
_BUILTIN_SKILL_HINTS = _builtin_skill_hints()
VALID_SKILL_HINTS = set(_BUILTIN_SKILL_HINTS)


def _valid_skill_hints(available_skills: list[str]) -> set[str]:
    """哪些 skill_hint 算合法 = 内置白名单 ∪ 传入清单里的 viz_* 变体。

    ★ 为什么要放开变体（2026-08-28，第 5 步前置）：
      原先是 `set(available_skills) & VALID_SKILL_HINTS`，而 VALID_SKILL_HINTS 是
      9 个**内置名**的硬编码集合 —— 于是 skill_upgrade 刚生成的 `viz_trend_v2`
      永远过不了校验：
        skill_upgrade 直接改 layout_plan 的 skill_hint（绕过本校验）→ 能跑一轮 ✅
        但这轮若被判回 ui_design 重排版 → 重新生成 layout_plan → 校验 → v3 不在
        白名单里 → **被当成"skill_hint 不合法"报错，退回基座**，且日志里只说
        "不合法"，看不出"刚升级的那版被丢了"。
      结果是变体活不过一轮重排版。第 5 步要求"同一变更在 N 个不同 fingerprint 上
      都通过才允许合并回基座"，而变体连一轮都留不住，那个计数**永远攒不满**。
      所以这是第 5 步主体的前置，不是顺手优化。

      只放开 `viz_` 前缀的变体（而非 available_skills 全集）：前置阶段
      （data_loading 等）不该出现在 chart.skill_hint 上，放开会让 LLM 有机会
      把 chart 挂到 data_cleaning 上。变体的命名规则是 `<root>_vN`（见
      skill_gen_agent._next_version_name），根名带 viz_ 前缀，所以前缀判据够用。
    """
    builtin = _builtin_skill_hints()
    variants = {s for s in available_skills
                if s.startswith("viz_") and s not in builtin}
    return (set(available_skills) & builtin) | variants


def _valid_chart_types() -> set[str]:
    return valid_chart_types()


# 向后兼容快照（import 时拍死；校验请用 _valid_chart_types()）
VALID_CHART_TYPES = _valid_chart_types()

# 规划层强制的最少可视化图表数从 .env 读（MIN_CHARTS，默认 4）


def _validate_layout_plan(
    plan: LayoutPlanModel,
    data_profile: dict,
    available_skills: list[str],
    richer: dict | None = None,
) -> list[str]:
    """三层校验：列名存在性 + Skill 合法性 + 图表类型合法性。返回错误列表，空则通过。"""
    errors = []
    valid_cols = {c["name"] for c in data_profile.get("columns", [])}
    valid_skills = _valid_skill_hints(available_skills)

    seen_ids: set[str] = set()
    for chart in plan.charts:
        cid = chart.chart_id

        # chart_id 唯一性
        if cid in seen_ids:
            errors.append(t('analysis.ui_design.duplicate_chart_id', v1=cid))
        seen_ids.add(cid)

        # 图表类型合法性（读清单，不是模块级快照）
        allowed_types = _valid_chart_types()
        if chart.chart_type not in allowed_types:
            errors.append(t('analysis.ui_design.chart_type_is_invalid_must_be_one', v1=cid, v2=chart.chart_type, v3=sorted(allowed_types)))

        # 列名存在性
        for field_name, col_name in [("x_column", chart.x_column), ("y_column", chart.y_column)]:
            if col_name and col_name not in valid_cols:
                errors.append(t('analysis.ui_design.is_not_a_data_column_available_columns', v1=cid, v2=field_name, v3=col_name, v4=sorted(valid_cols)))
        if chart.color_column and chart.color_column not in valid_cols:
            errors.append(t('analysis.ui_design.color_column_is_not_a_data_column', v1=cid, v2=chart.color_column))

        # Skill 合法性
        if chart.skill_hint not in valid_skills:
            errors.append(t('analysis.ui_design.skill_hint_is_invalid_available', v1=cid, v2=chart.skill_hint, v3=sorted(valid_skills)))

        # ★ 标识符列放错位置（2026-08-28）：在规划层就拦，别等到 codegen 逃生口。
        #   逃生口拦下来的结果是**那张图直接没了** —— min_charts=4 是硬门槛，
        #   逃生口每拦一张就少一张图，评审再判"图表数不足"去重排版，白烧一轮。
        #   这里报成 validate_error 会走 _FIX_PROMPT_TEMPLATE 带着原因让它换列，
        #   代价是一次 LLM 调用，比一整轮重排版便宜得多。
        #   两处判据同源（都调 chart_axis_problem），不会出现"这边放行那边拦"。
        _axis_reason = _chart_axis_problem(
            {"chart_type": chart.chart_type, "x_column": chart.x_column,
             "y_column": chart.y_column, "color_column": chart.color_column},
            data_profile,
        )
        if _axis_reason:
            errors.append(t('analysis.ui_design.please_use_other_columns', v1=cid, v2=_axis_reason))

    # 最少 min_charts 个图表（从 .env 读，默认 4）
    min_charts = retry_config.min_charts
    if len(plan.charts) < min_charts:
        errors.append(
            t('analysis.ui_design.too_few_charts_currently_at_least_visual', v1=len(plan.charts), v2=min_charts)
        )

    # 更丰富图型的配额。eligible 由调用方按同一份画像算好传进来，
    # 这里不再自己判断「这张表深不深」（那是 viz_eligibility 的事）。
    if richer is not None:
        eligible = list(richer.get("eligible") or [])
        required, cap = quota(
            len(eligible),
            richer_min=retry_config.richer_min,
            richer_max=retry_config.richer_max,
        )
        used = count_richer_used(
            [{"chart_type": c.chart_type} for c in plan.charts], eligible,
        )
        # 选了目录外的 richer：模型看见了不该看见的图型，打回让它换。
        # 普通单一不在 richer_chart_types 里，不受这条影响。
        from ...agents.viz_bases import richer_chart_types
        richer_types = set(richer_chart_types())
        allow = set(eligible)
        illegal = sorted({
            c.chart_type for c in plan.charts
            if c.chart_type in richer_types and c.chart_type not in allow
        })
        if illegal:
            errors.append(
                t('analysis.ui_design.these_chart_types_do_not_qualify_for', v1=illegal)
            )
        if len(used) < required:
            errors.append(
                t('analysis.ui_design.too_few_richer_charts_available_types_at', v1=eligible, v2=required, v3=len(used))
            )
        elif len(used) > cap:
            errors.append(
                t('analysis.ui_design.too_many_richer_charts_at_most_allowed', v1=cap, v2=len(used), v3=used)
            )

    return errors


def _normalize_layout_type(layout_type: str, n_charts: int) -> str:
    """把 LLM 给的 layout_type 收敛到**渲染层真的实现了的**取值。

    ★★ 为什么需要这个确定性兜底（2026-09-14）：prompt 里写"禁止输出 tabs"
      只是**请求**，不是保证 —— 本项目已经反复吃过"prompt 说了模型没照做"的亏。
      而 `tabs` 漏过来的后果是静默的：渲染层会忽略它照样出两列网格，
      但 `layout_plan.layout_type` 里存着 "tabs"，
      多模态评审 prompt 会拿它当"设计意图"去核对截图
      （见 multimodal_review 的"核对布局位置是否大致符合 layout_type 描述"），
      于是评审对着两列网格找 Tabs 分层、判"没实现规划" —— 又变成 B14 那个
      "规划了没兑现"的扣分，只不过这次系统是对的、字段是错的。
    ⇒ 在**进 state 之前**就把值收敛掉：下游读到的永远是渲染层认得的值。

    ⚠ 这里不报错、只降级并 warning：layout_type 不是正确性字段
      （错了不会画错图），为它把整个规划打回重跑不值当。
    """
    _RENDERABLE = {"single_col", "two_col", "mixed"}
    lt = (layout_type or "").strip()
    if lt in _RENDERABLE:
        return lt
    fallback = "single_col" if n_charts <= 2 else "two_col"
    extra = ("（Tabs 布局已于 2026-09-14 移除：它会把图藏进非当前面板，"
             "用户看不到而截图截得到）" if lt == "tabs" else "")
    logger.warning(
        f"ui_design: layout_type={lt!r} 渲染层不支持（可用：{sorted(_RENDERABLE)}），"
        f"按图表数 {n_charts} 降级为 {fallback}{extra}"
    )
    return fallback


def _plan_model_to_dict(plan: LayoutPlanModel) -> LayoutPlan:
    """将 Pydantic 模型转为 TypedDict"""
    return LayoutPlan(
        page_title=plan.page_title,
        # ★ 收敛到渲染层认得的取值，见 _normalize_layout_type
        layout_type=_normalize_layout_type(plan.layout_type, len(plan.charts)),
        top_section=plan.top_section,
        main_sections=plan.main_sections,
        sidebar_filters=plan.sidebar_filters,
        charts=[
            ChartSpec(
                chart_id=c.chart_id,
                chart_type=c.chart_type,
                title=c.title,
                x_column=c.x_column,
                y_column=c.y_column,
                color_column=c.color_column,
                position=c.position,
                skill_hint=c.skill_hint,
            )
            for c in plan.charts
        ],
        design_rationale=plan.design_rationale,
    )


def _attach_richer_bar(plan: LayoutPlan, profile: dict) -> dict:
    """按画像重算结构条并写进布局。返回同一份 bar，供 state 留底。

    ★ 不信任模型填的 eligible / used。每次校验都重算，
      重试一轮也不会把上一轮的资格带过来。
    """
    assessed = assess_richer(profile)
    eligible = list(assessed["eligible"])
    skipped = list(assessed["skipped"])
    required, _cap = quota(
        len(eligible),
        richer_min=retry_config.richer_min,
        richer_max=retry_config.richer_max,
    )
    used = count_richer_used(plan.get("charts"), eligible)
    plan["richer_eligible"] = eligible
    plan["richer_used"] = used
    plan["richer_skipped"] = skipped
    plan["richer_required"] = required
    return {
        "eligible": eligible,
        "used": used,
        "skipped": skipped,
        "required": required,
    }


def _catalog_for(profile: dict) -> str:
    """给模型看的目录：不够格的 richer 图型不出现。"""
    return format_chart_catalog(assess_richer(profile)["eligible"])


# ============================================================
# 子图工厂
# ============================================================

def create_ui_design_subgraph(
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1",
    ui_base_url: str = "",
    ui_api_key: str = "",
    ui_model: str = "",
):
    """创建 UI 设计子图，返回编译好的 LangGraph。

    ui_base_url / ui_api_key / ui_model 未配置时，透传主图参数。
    """
    effective_base_url = ui_base_url or base_url
    effective_api_key = ui_api_key or api_key
    effective_model = ui_model or model

    llm = ChatOpenAI(
        base_url=effective_base_url,
        api_key=effective_api_key,
        model=effective_model,
        temperature=0.2,
    ).with_structured_output(LayoutPlanModel, method="function_calling", tool_choice="auto")

    # ---- 节点 ----

    def design_gen_node(state: UIDesignState) -> dict:
        writer = get_stream_writer()
        insight = state["insight_report"]
        profile = state["data_profile"]
        # ★ 喂 prompt 的清单必须与校验器判合法的集合**同一个判据**（2026-08-28）：
        #   主图现在传 get_available_skills()，里面混着 10 个 ann_* 变体
        #   （registry 是三个子系统共用的）。原样喂进 prompt 就是让 LLM
        #   在"可用 Skill 列表"里看到 ann_classification_v9 这种画不出图的名字 ——
        #   它挑了就被校验打回，白烧一次重试。
        #   校验器那三个 bug 的教训是"prompt 与判据必须同源"，所以这里直接复用
        #   _valid_skill_hints，而不是另写一遍过滤条件。
        skills = sorted(_valid_skill_hints(state.get("available_skills", [])))
        retry = state.get("retry_count", 0)

        if retry == 0:
            writer({"type": "ui_design_start"})
            logger.info("ui_design: 开始生成布局方案")
        else:
            logger.info(f"ui_design: 第 {retry} 次修正重试")

        columns_summary = _format_columns_summary(profile)
        review_suggestion = (state.get("review_suggestion") or "").strip()
        previous_plan = state.get("previous_plan") or state.get("layout_plan")

        # ---- 评审驱动重排版（优先级最高）----
        # 有评审意见 + 有上一版布局 → 走第三条路：带着意见和读数去改，而不是盲重生成。
        # 放在最前面判断的原因：retry==0 时原逻辑会走"首次生成"分支，
        # 而评审驱动进来时 retry 正好是 0（主图重新 invoke 子图），
        # 若不先判就会又一次从零重抽 —— 这正是真机第 2 轮读数反而变差的机制。
        if review_suggestion and previous_plan:
            logger.info(f"ui_design: 评审驱动重排版（意见 {len(review_suggestion)} 字，"
                        f"读数 {'有' if state.get('chart_metrics') else '无'}）")
            writer({"type": "progress",
                    "message": t('analysis.ui_design.redesigning_the_layout_based_on_final_review')})
            catalog = _catalog_for(profile)
            user_prompt = _REVIEW_PROMPT_TEMPLATE.format(
                review_suggestion=review_suggestion,
                metrics_summary=_format_metrics_for_ui(state.get("chart_metrics")),
                previous_plan=json.dumps(previous_plan, ensure_ascii=False, indent=2)[:2500],
                columns_summary=columns_summary,
                available_skills=skills,
                chart_catalog=catalog,
                user_intent=state.get("user_intent") or t('analysis.chart_insights.general_data_analysis'),
            )
        elif retry == 0 or not state.get("layout_plan"):
            user_prompt = _USER_PROMPT_TEMPLATE.format(
                data_type=insight.get("data_type", t('analysis.data_cleaning.unknown')),
                key_dimensions=insight.get("key_dimensions", []),
                key_metrics=insight.get("key_metrics", []),
                time_column=insight.get("time_column") or t('analysis.data_cleaning.none'),
                recommended_analyses=insight.get("recommended_analyses", []),
                analysis_notes=insight.get("analysis_notes", ""),
                columns_summary=columns_summary,
                available_skills=skills,
                chart_catalog=_catalog_for(profile),
                user_intent=state.get("user_intent") or t('analysis.chart_insights.general_data_analysis'),
            )
        else:
            # 带错误反馈的修正 prompt
            prev_plan = json.dumps(state["layout_plan"], ensure_ascii=False, indent=2)
            user_prompt = _FIX_PROMPT_TEMPLATE.format(
                errors="\n".join(f"- {e}" for e in state.get("validate_errors", [])),
                previous_plan=prev_plan[:2000],
                columns_summary=columns_summary,
                available_skills=skills,
                chart_catalog=_catalog_for(profile),
            )

        # 教训 wiki T10：主图 ui_design_node 透传的经验块（classic / 0 条时为空串，prompt 不变）
        if state.get("lesson_block"):
            user_prompt = f"{user_prompt}\n\n{state['lesson_block']}"

        try:
            result: LayoutPlanModel = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT_TEMPLATE.format(
                    viz_design_hints=format_viz_design_hints() or t('analysis.ui_design.no_viz_base_catalog_currently_available'),
                )),
                HumanMessage(content=user_prompt),
            ])
            layout_plan = _plan_model_to_dict(result)
            logger.info(f"ui_design: 生成布局 layout_type={result.layout_type}, 图表数={len(result.charts)}")
            return {"layout_plan": layout_plan, "_raw_model": result}
        except Exception as e:
            logger.error(f"ui_design LLM 调用失败: {e}")
            return {"layout_plan": None, "_raw_model": None,
                    "validate_errors": [t('analysis.ui_design.llm_call_failed', v1=str(e)[:200])]}

    def design_validate_node(state: UIDesignState) -> dict:
        plan_dict = state.get("layout_plan")
        raw_model = state.get("_raw_model")

        if plan_dict is None or raw_model is None:
            return {"validate_errors": state.get("validate_errors") or [t('analysis.ui_design.layout_plan_is_empty')]}

        errors = _validate_layout_plan(
            raw_model,
            state["data_profile"],
            state.get("available_skills", []),
            richer=assess_richer(state["data_profile"]),
        )

        bar: dict = {}
        if plan_dict is not None:
            bar = _attach_richer_bar(plan_dict, state["data_profile"])

        if errors:
            logger.warning(f"ui_design 校验失败 ({len(errors)} 项): {errors[:3]}")
        else:
            logger.info(
                f"ui_design 校验通过（richer eligible={bar.get('eligible')} "
                f"used={bar.get('used')} required={bar.get('required')}）"
            )

        return {"validate_errors": errors, "layout_plan": plan_dict, "richer_bar": bar}

    def design_fix_node(state: UIDesignState) -> dict:
        retry = state.get("retry_count", 0) + 1
        logger.info(f"ui_design: 进入修正节点，retry_count → {retry}")
        return {"retry_count": retry}

    # ---- 路由 ----

    def validate_router(state: UIDesignState) -> str:
        errors = state.get("validate_errors", [])
        if not errors:
            return "valid"
        retry = state.get("retry_count", 0)
        if retry >= 2:
            logger.warning("ui_design: 重试超限，接受当前方案（可能有瑕疵）")
            return "give_up"
        return "invalid"

    # ---- 构建子图 ----

    subgraph = StateGraph(UIDesignState)
    subgraph.add_node("design_gen", design_gen_node)
    subgraph.add_node("design_validate", design_validate_node)
    subgraph.add_node("design_fix", design_fix_node)

    subgraph.set_entry_point("design_gen")
    subgraph.add_edge("design_gen", "design_validate")
    subgraph.add_conditional_edges(
        "design_validate",
        validate_router,
        {
            "valid": END,
            "give_up": END,
            "invalid": "design_fix",
        },
    )
    subgraph.add_edge("design_fix", "design_gen")

    return subgraph.compile()
