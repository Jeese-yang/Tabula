"""Skill 选配节点 — 将 LayoutPlan 映射到具体 Skill 执行列表。

两条路径：
- complex 路径：从 layout_plan.charts 的 skill_hint 映射 Skill，构建 workflow_plan
- simple 路径：default_layout_builder() 基于 InsightReport 确定性生成默认 LayoutPlan

CHART_TO_SKILL 映射表供主图和子图共享使用。
"""
from __future__ import annotations

from v3.infra.i18n import t

from loguru import logger
from langgraph.config import get_stream_writer

from ...agents.models import ChartSpec, InsightReport, LayoutPlan
from ...agents.viz_bases import build_chart_to_skill, load_viz_bases, viz_base_names
from ...config import retry_config


# ============================================================
# 映射表（单一事实源：skills/_viz_bases.yaml）
# ============================================================

class _LiveChartToSkill:
    """兼容旧的 CHART_TO_SKILL.get / in / []。每次读 yaml 缓存，不是 import 时拍死的 dict。"""

    def _data(self) -> dict[str, str | None]:
        return build_chart_to_skill()

    def get(self, key, default=None):
        return self._data().get(key, default)

    def __contains__(self, key):
        return key in self._data()

    def __getitem__(self, key):
        return self._data()[key]

    def items(self):
        return self._data().items()

    def keys(self):
        return self._data().keys()

    def values(self):
        return self._data().values()

    def __iter__(self):
        return iter(self._data())

    def __len__(self):
        return len(self._data())


# 外部仍 `from .skill_select import CHART_TO_SKILL`。
# ★ `.get(chart_type)` 在「未登记」和「登记为 skill_gen」时都返回 None。
#   新代码请用 resolve_chart_skill，不要用 .get 决定要不要走 skill_gen。
CHART_TO_SKILL = _LiveChartToSkill()


def resolve_chart_skill(chart_type: str) -> tuple[str, str | None]:
    """chart_type 在清单里的身份。

    返回 (kind, skill)：
      mapped        用户预置基座
      skill_gen     故意留给任务级生成（waterfall / custom_chart）
      unregistered  清单没这号图型 —— **不得**拿 skill_gen 顶替
    """
    mapping = build_chart_to_skill()
    if chart_type not in mapping:
        return "unregistered", None
    skill = mapping[chart_type]
    if skill is None:
        return "skill_gen", None
    return "mapped", skill


# ============================================================
# 默认布局构建器（simple 路径，确定性，不调用 LLM）
# ============================================================

def default_layout_builder(
    insight_report: InsightReport,
    data_profile: dict,
) -> LayoutPlan:
    """基于 InsightReport 确定性生成默认 LayoutPlan，不调用 LLM。

    用于 complexity_router → simple 路径，或 UI 设计子智能体失败时的降级。
    """
    columns = data_profile.get("columns", [])
    valid_cols = {c["name"] for c in columns}

    numeric_cols = [
        c["name"] for c in columns
        if "int" in c.get("dtype", "") or "float" in c.get("dtype", "")
    ]
    cat_cols = [
        c["name"] for c in columns
        if c.get("dtype") == "object" and 2 <= c.get("unique_count", 0) <= 30
    ]
    time_col = insight_report.get("time_column")
    key_metrics = [m for m in insight_report.get("key_metrics", []) if m in valid_cols]
    key_dims = [d for d in insight_report.get("key_dimensions", []) if d in valid_cols]

    # 兜底：从所有数值/分类列中补充
    if not key_metrics:
        key_metrics = numeric_cols[:2]
    if not key_dims:
        key_dims = cat_cols[:1]

    charts: list[ChartSpec] = []
    chart_counter = 1

    def _next_id() -> str:
        nonlocal chart_counter
        cid = f"chart_{chart_counter:02d}"
        chart_counter += 1
        return cid

    def _append(base, *, chart_type: str, title: str, x, y,
                color=None, position: str = "full_width") -> None:
        charts.append(ChartSpec(
            chart_id=_next_id(),
            chart_type=chart_type,
            title=title,
            x_column=x,
            y_column=y,
            color_column=color,
            position=position,
            skill_hint=base.name,
        ))

    # simple 路径读清单，不写死 8 个基座。when=never 的（treemap/sankey）不进保底布局。
    bases = load_viz_bases()
    pad_bases = [b for b in bases if b.simple_when == "pad"]
    primary = [b for b in bases if b.simple_when not in ("never", "pad")]

    for base in primary:
        chart_type = base.chart_types[0]
        title = base.simple_title or base.name
        pos = base.simple_position
        when = base.simple_when
        if when == "time_metric":
            if time_col and time_col in valid_cols and key_metrics:
                _append(base, chart_type=chart_type, title=title,
                        x=time_col, y=key_metrics[0], position=pos)
        elif when == "cat_metric":
            if key_dims and key_metrics:
                _append(base, chart_type=chart_type, title=title,
                        x=key_dims[0], y=key_metrics[0], position=pos)
            elif key_dims and not key_metrics and numeric_cols and chart_type == "pie_chart":
                # 旧行为：占比图在只有分类、没有 key_metrics 时仍可用数值列兜底
                _append(base, chart_type=chart_type, title=title,
                        x=key_dims[0], y=numeric_cols[0], position=pos)
        elif when == "two_numeric":
            if len(numeric_cols) >= 2:
                _append(base, chart_type=chart_type, title=title,
                        x=numeric_cols[0], y=numeric_cols[1], position=pos)
        elif when == "two_cat_metric":
            if len(cat_cols) >= 2 and key_metrics:
                _append(base, chart_type=chart_type, title=title,
                        x=cat_cols[0], y=key_metrics[0],
                        color=cat_cols[1], position=pos)

    # 补齐到至少 min_charts 张（与 ui_design 的规划约束保持一致，从 .env 读）
    min_charts = retry_config.min_charts
    _used_metrics = {c["y_column"] for c in charts}
    _extra_metrics = [m for m in numeric_cols if m not in _used_metrics] or numeric_cols
    _mi = 0
    while len(charts) < min_charts and pad_bases and numeric_cols:
        base = pad_bases[_mi % len(pad_bases)]
        metric = _extra_metrics[_mi % len(_extra_metrics)]
        _mi += 1
        dim = cat_cols[0] if cat_cols else None
        title = f"{metric} {base.simple_title}".strip() if base.simple_title else t('analysis.skill_select.distribution', v1=metric)
        _append(base, chart_type=base.chart_types[0], title=title,
                x=dim or metric, y=metric, position=base.simple_position)
        if _mi > min_charts * 2:
            break

    # 确保至少 1 张图（极端兜底：无数值列时也要有图）
    if not charts and (numeric_cols or cat_cols):
        fallback = next((b for b in bases if b.simple_when == "cat_metric"), None)
        if fallback is None:
            fallback = next((b for b in bases if b.simple_when != "never"), None)
        if fallback is not None:
            col = numeric_cols[0] if numeric_cols else cat_cols[0]
            dim = cat_cols[0] if cat_cols else col
            _append(fallback, chart_type=fallback.chart_types[0], title=t('analysis.skill_select.data_distribution'),
                    x=dim, y=col, position="full_width")

    # layout_type
    # ★ 2026-09-14：去掉了 ">4 张 → tabs"（原式 `... if n <= 4 else "tabs"`）。
    #   渲染层不再实现 Tabs（会把图藏进非当前面板，用户看不到而截图截得到，
    #   见 infra/local_dashboard._assemble_sections）。
    #   ⚠ 这里与 ui_design_agent 的 prompt 是**同一条判据的两处实现**
    #     （simple 路径走这里、custom 路径走 LLM），必须一起改 ——
    #     只改一处的话，两条路径会给出不同的 layout_type，
    #     而这种分歧在日志里长得跟"模型这次选了别的"一样，查不出来。
    n = len(charts)
    layout_type = "single_col" if n <= 2 else "two_col"

    # KPI 卡片配置
    kpi_metrics = key_metrics[:3] if key_metrics else numeric_cols[:3]
    top_section = [{"type": "kpi_cards", "count": len(kpi_metrics), "metrics": kpi_metrics}] if kpi_metrics else []

    # 侧边栏筛选器（分类列）
    sidebar = [{"column": d, "type": "selectbox"} for d in key_dims[:2]]

    logger.info(
        f"default_layout_builder: layout_type={layout_type}, 图表数={len(charts)}, "
        f"charts={[c['skill_hint'] for c in charts]}"
    )

    return LayoutPlan(
        page_title=t('analysis.skill_select.analysis_dashboard', v1=data_profile.get('file_name', t('analysis.skill_select.data'))),
        layout_type=layout_type,
        top_section=top_section,
        main_sections=[],
        sidebar_filters=sidebar,
        charts=charts,
        design_rationale=(
            t('analysis.skill_select.default_layout_generated_automatically_from_data_characteristics', v1=insight_report.get('data_type', t('analysis.insight.mixed')), v2=insight_report.get('recommended_analyses', []))
        ),
        # simple 路径不强制更丰富的图。结构条写明 required=0，
        # 外评审才不会把「保底全是折线柱状」读成「深度不够」打回 ui。
        richer_eligible=[],
        richer_used=[],
        richer_skipped=[{"type": "*", "reason": t('analysis.skill_select.the_simple_path_does_not_require_richer')}],
        richer_required=0,
    )


# ============================================================
# 固定步骤：查阅历史教训
# ============================================================

def _consult_lessons(layout_plan: LayoutPlan, writer=None,
                     data_profile: dict | None = None,
                     user_intent: str = "", *, state: dict | None = None,
                     injected_out: list | None = None) -> dict[str, list[str]]:
    """为 layout_plan 中每个将用到的 skill 查阅历史教训。

    这是"吸取教训"的固定入口 —— 选配 Skill 时必过。返回 {skill_name: [lessons]}。

    ★ data_profile 传下去做"同一份表优先"（2026-09-13）：不传的话，
      别份数据上的教训会和本份数据的混在一起按时间排，
      让模型去回避**本表根本不存在的列**（串味，失效方式是静默的）。
    命中的教训通过 writer 发 lessons_consulted 事件（前端可观测），并 log 出来。
    记忆库为空时返回空 dict，不影响主流程。
    """
    from ...agents.memory_agent import get_lessons_for_stage

    skill_lessons: dict[str, list[str]] = {}
    # 收集将用到的 viz skill（按 skill_hint，去重）
    target_skills: list[str] = []
    for chart in layout_plan.get("charts", []):
        hint = chart.get("skill_hint", "")
        if hint.startswith("viz_") and hint not in target_skills:
            target_skills.append(hint)

    total = 0
    for skill in target_skills:
        try:
            # 教训 wiki T10：wiki 模式下按 codegen 决策点查模式库，且只要本 skill 的模式
            #   （scope_skill：决策点级模式不分 skill，不限就会串到别的图型）；classic 下不读这些参数
            lessons = get_lessons_for_stage(skill, limit=3,
                                            profile=data_profile, intent="analysis",
                                            user_intent=user_intent,
                                            decision_point="codegen", state=state,
                                            scope_skill=True, injected_out=injected_out)
        except Exception as e:
            logger.warning(f"skill_select: 查阅 {skill} 教训失败: {e}")
            lessons = []
        if lessons:
            skill_lessons[skill] = lessons
            total += len(lessons)
            logger.info(f"skill_select: 查阅到 {skill} 的 {len(lessons)} 条历史教训")

    if writer:
        writer({
            "type": "lessons_consulted",
            "skills": list(skill_lessons.keys()),
            "total": total,
            "message": (t('analysis.skill_select.consulted_past_lessons_across_skills', v1=len(skill_lessons), v2=total)
                        if total else t('analysis.skill_select.no_past_experience_available_for_reference_yet')),
        })
    logger.info(f"skill_select: 历史教训查阅完成，共 {total} 条（覆盖 {len(skill_lessons)} 个 skill）")
    return skill_lessons


# ============================================================
# Skill 选配节点（工厂模式，阶段 6 改造）
# ============================================================

def create_skill_select_node(base_url: str = "", api_key: str = "", model: str = "gpt-4.1"):
    """工厂：返回 skill_select 节点函数。

    需要 LLM 参数因为检测到缺失 Skill 时会同步触发 skill_gen 子图。
    base_url/api_key 为空时不触发 skill_gen（降级跳过，走逃生口）。
    """
    skill_gen_graph = None
    if base_url and api_key:
        from ...agents.skill_gen_agent import create_skill_gen_subgraph
        skill_gen_graph = create_skill_gen_subgraph(base_url, api_key, model)

    def skill_select_node(state: dict) -> dict:
        """从 layout_plan 映射到 analysis_plan（Skill 执行列表）。

        读取 state["layout_plan"]，写入 state["analysis_plan"]。
        layout_plan 为 None（simple 路径且未生成）时，自动调用 default_layout_builder。

        阶段 6 新增：检测 chart 的 skill_hint 映射到 None（CHART_TO_SKILL 无对应）时，
        触发 skill_gen_subgraph 动态生成新 Skill，生成成功则回写 chart["skill_hint"]。
        """
        from ...agents.skill_loader import get_available_skills

        layout_plan: LayoutPlan | None = state.get("layout_plan")
        insight_report: InsightReport = state.get("insight_report", {})
        data_profile: dict = state.get("data_profile", {})
        thread_id: str = state.get("thread_id", "unknown")

        # 取 stream writer；脱离 runnable 上下文（如单测直接调用）时降级为 no-op
        try:
            writer = get_stream_writer()
        except Exception:
            writer = lambda _e: None

        # simple 路径：layout_plan 可能为 None，按需生成默认布局
        if layout_plan is None:
            logger.info("skill_select: layout_plan 为空，使用 default_layout_builder")
            layout_plan = default_layout_builder(insight_report, data_profile)

        # ==================== 固定步骤：查阅历史教训 ====================
        # 选配 Skill 前，先查每个将用到的 skill 的历史教训。这是"吸取教训"的固定入口：
        # 无论走系统自带 skill 还是后续重写 skill，都先过一遍历史经验。
        # 命中的教训存入 state["skill_lessons"]，供 codegen 注入 + 观测。
        writer({"type": "progress", "message": t('analysis.skill_select.consulting_past_lessons')})
        _lw_injected: list = []
        skill_lessons = _consult_lessons(layout_plan, writer, data_profile,
                                         # 用户原话 → 检索层第③级（2026-09-14）。
                                         # ★ 2026-09-15 改喂 user_raw：教训里存的是
                                         #   原话，查询侧也必须是原话。此前喂的
                                         #   user_intent 是 route 重写句，实测会把
                                         #   不同任务洗成同一模板句 → 第③级从未触发。
                                         state.get("user_raw", "") or "",
                                         state=state, injected_out=_lw_injected)

        # 固定前置阶段
        plan: list[str] = ["data_loading", "data_cleaning", "statistical_analysis", "dashboard_layout"]

        # 从 charts 的 skill_hint 映射 viz 阶段
        # 阶段 6 改造：不再去重保序（ChartSpec 循环按图施工，不需要去重）
        # 只收集 analysis_plan 中有效的 viz 阶段名供 local_dashboard 排序用
        available = set(get_available_skills())
        seen_viz: set[str] = set()
        charts = layout_plan.get("charts", [])

        for chart in charts:
            hint = chart.get("skill_hint", "")
            chart_type = chart.get("chart_type", "")

            # 1. skill_hint 已是有效 Skill → 直接用
            if hint and hint in available:
                if hint.startswith("viz_") and hint not in seen_viz:
                    plan.append(hint)
                    seen_viz.add(hint)
                continue

            # 2. 从 chart_type 推断（清单登记过的用户基座）
            kind, mapped = resolve_chart_skill(chart_type)
            if kind == "mapped" and mapped and mapped in available:
                chart["skill_hint"] = mapped
                if mapped.startswith("viz_") and mapped not in seen_viz:
                    plan.append(mapped)
                    seen_viz.add(mapped)
                continue

            # 3a. 清单没这号图型 → 不得拿现场 skill_gen 顶替用户基座
            if kind == "unregistered":
                logger.warning(
                    f"skill_select: chart {chart.get('chart_id')} 的 chart_type="
                    f"{chart_type!r} 未在 viz 基座清单登记，将走逃生口（不触发 skill_gen）"
                )
                continue

            # 3b. 故意留给任务级 skill_gen（waterfall / custom_chart）
            if skill_gen_graph is not None:
                logger.info(f"skill_select: 触发 skill_gen for chart_type={chart_type}")
                try:
                    gen_result = skill_gen_graph.invoke({
                        "trigger_source": "chart_spec",
                        "chart_spec": chart,
                        "data_profile": data_profile,
                        # 用户原话 → memory_query_node 的第③级"相似意图"（2026-09-14）
                        # ★ 2026-09-15 改喂 user_raw（原话），理由同 _consult_lessons。
                        "user_intent": state.get("user_raw", "") or "",
                        "existing_skills": list(available),
                        "memory_context": [],
                        "thread_id": thread_id,
                        "retry_count": 0,
                    })
                    if gen_result.get("registered"):
                        new_skill = gen_result["skill_name"]
                        chart["skill_hint"] = new_skill
                        available.add(new_skill)
                        if new_skill.startswith("viz_") and new_skill not in seen_viz:
                            plan.append(new_skill)
                            seen_viz.add(new_skill)
                        logger.info(f"skill_select: 新 Skill '{new_skill}' 生成成功")
                        continue
                except Exception as e:
                    logger.warning(f"skill_select: skill_gen 失败: {e}")

            # 4. 生成失败或未配置 → 保持 skill_hint=None，走逃生口
            logger.warning(
                f"skill_select: chart {chart.get('chart_id')} 无可用 Skill "
                f"(type={chart_type})，将走逃生口"
            )

        # 兜底：至少保留一个 viz 阶段
        if not seen_viz:
            fallback = viz_base_names()[:4]
            logger.warning(
                f"skill_select: charts 中无有效 viz skill_hint，回退到清单前 {len(fallback)} 个: {fallback}"
            )
            plan.extend(fallback)

        logger.info(f"skill_select: analysis_plan = {plan}")
        from ...lesson_wiki.consult import merged_injected
        return {
            "analysis_plan": plan,
            "layout_plan": layout_plan,
            "skill_lessons": skill_lessons,  # 固定步骤查阅到的历史教训，供 codegen 复用
            **merged_injected(state, _lw_injected),  # T10：wiki 模式下被注入的模式（classic 恒空 → 不写键）
        }

    return skill_select_node


# 向后兼容：保留无参数版本供旧测试用（不触发 skill_gen）
skill_select_node = create_skill_select_node()
