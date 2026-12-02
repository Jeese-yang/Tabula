"""生成 skill 节点 —— 挑模式 → 写 md。不写 yaml。

两种模式（2026-09-22 真机打回后改的）：
  imitate  清单里已有同类槽 → 喂该槽**全文**当仿写底（饼→viz_distribution）。
  skeleton 清单没有这类图 → **不喂任何现有基座全文**。
           只给章节骨架 + 闸门条款 + 固定列名。
           拿 viz_correlation 全文去「仿」气泡图，LLM 会写出热力图骨架
           再塞 hover_data，dry_run 列对不上整份打回（真机 20:08）。

用户输入只是意图（「气泡图」三字即可），不是范本。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.viz_studio.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from .._util import safe_stream_writer
from ..models import normalize_chart_type
from ..._paths import get_base_dir, get_skills_dir
from ...agents.viz_bases import format_chart_catalog, load_viz_bases


# 口语 → chart_type。只用于挑模式，不是仿写底。
# 长词优先，避免 pie 抢 pie_chart、散点抢气泡。
_PICK_HINTS: tuple[tuple[str, str], ...] = (
    ("doughnut", "pie_chart"), ("donut", "pie_chart"),
    ("pie_chart", "pie_chart"), ("piechart", "pie_chart"),
    ("环形", "pie_chart"), ("饼图", "pie_chart"), ("占比", "pie_chart"),
    ("pie", "pie_chart"),
    # 柱线复合必须排在「柱状」「折线」前面：hint 按词长优先，但「柱状加折线」
    # 会同时命中柱和线；选样板只看第一个，所以复合词要先被扫到。
    ("bar_line_combo", "bar_line_combo"), ("柱线复合", "bar_line_combo"),
    ("柱状加折线", "bar_line_combo"), ("柱线", "bar_line_combo"),
    ("复合图", "bar_line_combo"), ("组合图", "bar_line_combo"),
    ("双轴", "bar_line_combo"),
    ("帕累托", "bar_line_combo"), ("帕雷托", "bar_line_combo"),
    ("pareto_chart", "bar_line_combo"), ("pareto", "bar_line_combo"),
    ("abc分析", "bar_line_combo"),
    # 柱点也要排在「柱状」「散点」前面，否则「柱上加点」会被拆成两张图。
    ("bar_dot", "bar_dot"), ("柱点对照", "bar_dot"), ("柱点", "bar_dot"),
    ("计划对比实际", "bar_dot"), ("柱上加点", "bar_dot"),
    ("grouped_bar", "grouped_bar"), ("stacked_bar", "stacked_bar"),
    ("分组柱", "grouped_bar"), ("堆叠", "stacked_bar"),
    ("groupedbar", "grouped_bar"),
    ("bar_chart", "bar_chart"), ("barchart", "bar_chart"),
    ("柱状", "bar_chart"), ("条形", "bar_chart"), ("柱图", "bar_chart"),
    ("bar", "bar_chart"),
    ("line_chart", "line_chart"), ("linechart", "line_chart"),
    ("折线", "line_chart"), ("趋势", "line_chart"), ("line", "line_chart"),
    ("heatmap", "heatmap"), ("热力", "heatmap"), ("相关", "heatmap"),
    # 气泡必须排在散点前面：用户常写「气泡图是散点图的扩展」
    ("bubble_chart", "bubble_chart"), ("bubblechart", "bubble_chart"),
    ("气泡图", "bubble_chart"), ("气泡", "bubble_chart"), ("bubble", "bubble_chart"),
    ("scatter", "scatter"), ("散点", "scatter"),
    ("boxplot", "boxplot"), ("box_plot", "boxplot"),
    ("箱线", "boxplot"), ("小提琴", "violin"), ("violin", "violin"),
    ("treemap", "treemap"), ("sunburst", "sunburst"),
    ("矩形树", "treemap"), ("树图", "treemap"), ("树状", "treemap"),
    ("旭日", "sunburst"),
    ("sankey", "sankey"), ("桑基", "sankey"), ("漏斗", "funnel"),
    ("funnel", "funnel"),
    ("radar", "radar_chart"), ("雷达", "radar_chart"),
    ("waterfall", "waterfall"), ("瀑布", "waterfall"),
    ("bullet_chart", "bullet_chart"), ("bullet", "bullet_chart"),
    ("子弹", "bullet_chart"), ("达成率", "bullet_chart"),
    ("area chart", "area_chart"), ("area_chart", "area_chart"),
    ("stacked bar", "stacked_bar"), ("grouped bar", "grouped_bar"),
    ("bar line combo", "bar_line_combo"), ("bar dot", "bar_dot"),
)


# 无槽图型的一句话画法。只进 skeleton prompt，不指向某个现有 md。
_SKELETON_HINTS: dict[str, str] = {
    "bubble_chart": _t('vizstudio.gen_agents.use_px_scatter_df_x_transaction_amount_y_transaction_balance_size_transaction_amount_'),
    "radar_chart": _t('vizstudio.gen_agents.use_go_scatterpolar_or_px_line_polar_category_retrieval_bank_value_transaction_amount'),
    "bar_line_combo": (
        _t('vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_trace_bars_sum_of_transaction_amount_li')
    ),
    "bar_dot": (
        _t('vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_mode_markers_trace_do_not_connect_the_d')
    ),
    "waterfall": (
        _t('vizstudio.gen_agents.use_go_waterfall_with_several_relative_entries_followed_by_a_total_entry_in_measure_x')
    ),
    "bullet_chart": (
        _t('vizstudio.gen_agents.use_px_bar_for_horizontal_actual_value_bars_orientation_h_fig_add_shape_layer_below_f')
    ),
}


# 参考案例只许用这几列（与 8 个基座一致）。dry_run 按列名造表。
_SAFE_COLS = _t('vizstudio.gen_agents.retrieval_bank_payment_direction_transaction_amount_transaction_balance_transaction_t')


def hint_chart_types(text: str) -> list[str]:
    """从用户一句话里抽出 chart_type，长词优先、去重。"""
    raw = text or ""
    lowered = raw.lower().replace("-", "_")
    found: list[str] = []
    for alias, ct in sorted(_PICK_HINTS, key=lambda kv: -len(kv[0])):
        hit = alias in raw or alias.lower() in lowered
        if hit and ct not in found:
            found.append(ct)
    return found


def pick_exemplar_name(user_request: str, bases=None) -> str:
    """清单里有同类槽才返回根名；没有返回空（走 skeleton）。

    ★ 只认**第一个**图型。长文「气泡图是散点图的扩展」会同时抽出
      bubble 和 scatter，若继续往后扫，scatter 会命中 viz_correlation，
      等于拿热力图全文仿气泡（2026-09-22 真机两次都是这条路）。
    """
    slots = list(bases if bases is not None else load_viz_bases())
    hints = hint_chart_types(user_request)
    if not hints:
        return ""
    want = normalize_chart_type(hints[0]) or hints[0]
    for b in slots:
        if want in b.chart_types:
            return b.name
    return ""


def unwrap_md_fence(text: str) -> str:
    """去掉 LLM 常见的外层 ```markdown / ``` 包裹。不碰正文内部的 python 围栏。"""
    draft = (text or "").strip()
    if draft.startswith("```markdown"):
        draft = draft[len("```markdown"):].strip()
    elif draft.startswith("```md"):
        draft = draft[len("```md"):].strip()
    elif draft.startswith("```"):
        draft = draft[3:].strip()
    if draft.endswith("```"):
        draft = draft[:-3].strip()
    return draft


_GATE = load_prompt('generate', 'gate')


_IMITATE_SYSTEM = load_prompt('generate', 'imitate_system')


_SKELETON_SYSTEM = load_prompt('generate', 'skeleton_system')


_IMITATE_USER = load_prompt('generate', 'imitate_user')


_SKELETON_USER = load_prompt('generate', 'skeleton_user')


def pick_node(state: dict) -> dict:
    """有槽 → imitate + 全文；无槽 → skeleton，不读任何现有 md。"""
    writer = safe_stream_writer()
    request = (state.get("user_request") or "").strip()
    if not request:
        return {"error": _t('vizstudio.gen_agents.describe_the_chart_you_want_to_generate'), "mode": "",
                "exemplar_name": "", "exemplar_md": "", "chart_hint": ""}

    hints = hint_chart_types(request)
    chart_hint = hints[0] if hints else ""
    bases = load_viz_bases()
    name = pick_exemplar_name(request, bases)

    if name:
        slot = next((b for b in bases if b.name == name), None)
        md_path = get_base_dir() / ((slot.file if slot else "") or f"{name}.md")
        if not md_path.is_file():
            return {"error": _t('vizstudio.gen_agents.exemplar_markdown_file_is_missing', p0=name), "mode": "imitate",
                    "exemplar_name": name, "exemplar_md": "", "chart_hint": chart_hint}
        body = md_path.read_text(encoding="utf-8")
        writer({"type": "progress", "message": _t('vizstudio.gen_agents.matching_type_found_using_its_full_text_as_the_exemplar', p0=name)})
        logger.info(f"viz_gen.pick: request={request[:40]!r} mode=imitate → {name}")
        return {"mode": "imitate", "exemplar_name": name, "exemplar_md": body,
                "chart_hint": chart_hint or (slot.chart_types[0] if slot and slot.chart_types else ""),
                "error": ""}

    writer({"type": "progress",
            "message": _t('vizstudio.gen_agents.no_matching_chart_type_in_the_catalog_generating_from_a_skeleton', p0=chart_hint or _t('vizstudio.gen_agents.unrecognized'))})
    logger.info(f"viz_gen.pick: request={request[:40]!r} mode=skeleton hint={chart_hint}")
    return {"mode": "skeleton", "exemplar_name": "", "exemplar_md": "",
            "chart_hint": chart_hint, "error": ""}


def create_write_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """写 md。测试可走 forced_draft；未配 LLM 则报错不写盘。"""
    llm = None
    if base_url and api_key:
        llm = ChatOpenAI(
            base_url=base_url, api_key=api_key, model=model,
            temperature=0.2, max_tokens=8192,
        )

    def write_node(state: dict) -> dict:
        writer = safe_stream_writer()
        if state.get("error"):
            return {"draft_md": ""}

        forced = state.get("forced_draft")
        if isinstance(forced, str) and forced.strip():
            draft = unwrap_md_fence(forced)
            writer({"type": "progress", "message": _t('vizstudio.gen_agents.using_the_supplied_draft_llm_skipped')})
            return {"draft_md": draft, "error": ""}

        if llm is None:
            msg = _t('vizstudio.gen_agents.llm_is_not_configured_cannot_generate_a_skill')
            writer({"type": "progress", "message": msg})
            return {"draft_md": "", "error": msg}

        mode = state.get("mode") or "skeleton"
        request = state.get("user_request") or ""
        catalog = format_chart_catalog() or _t('vizstudio.init.empty_catalog')
        if mode == "imitate":
            sys_p = _IMITATE_SYSTEM
            user_p = _IMITATE_USER.format(
                request=request, catalog=catalog,
                exemplar=state.get("exemplar_md") or "",
            )
            tag = state.get("exemplar_name") or _t('vizstudio.gen_agents.exemplar')
        else:
            hint = state.get("chart_hint") or ""
            sys_p = _SKELETON_SYSTEM
            user_p = _SKELETON_USER.format(
                request=request,
                chart_hint=hint or _t('vizstudio.gen_agents.unrecognized_infer_the_chart_type_from_the_original_request'),
                how=_SKELETON_HINTS.get(hint, _t('vizstudio.gen_agents.use_plotly_express_to_draw_exactly_one_chart_of_the_requested_type')),
                catalog=catalog,
                safe_cols=_SAFE_COLS,
            )
            tag = _t('vizstudio.gen_agents.skeleton')

        writer({"type": "progress", "message": _t('vizstudio.gen_agents.generating_a_template_from', p0=tag)})
        try:
            result = llm.invoke([
                SystemMessage(content=sys_p),
                HumanMessage(content=user_p),
            ])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"viz_gen.write LLM 失败: {e}")
            writer({"type": "progress", "message": _t('vizstudio.gen_agents.generation_failed', p0=e)})
            return {"draft_md": "", "error": _t('vizstudio.gen_agents.generation_failed', p0=e)}

        content = getattr(result, "content", None)
        if not content or not str(content).strip():
            logger.warning("viz_gen.write: LLM 返回空内容")
            writer({"type": "progress", "message": _t('vizstudio.gen_agents.generation_returned_empty_content')})
            return {"draft_md": "", "error": _t('vizstudio.gen_agents.generation_returned_empty_content')}

        from v3.infra.skill_contracts import localize_headings
        draft = localize_headings(unwrap_md_fence(str(content)))
        think = _t('vizstudio.gen_agents.generated_characters', p0=mode, p1=tag, p2=request, p3=len(draft))
        writer({"type": "think", "stage": "viz_gen", "content": think})
        writer({"type": "think_done", "stage": "viz_gen"})
        writer({"type": "progress", "message": _t('vizstudio.gen_agents.template_generated_characters_passing_to_insertion_validation', p0=len(draft))})
        logger.info(f"viz_gen.write: {len(draft)} 字，mode={mode} tag={tag}")
        return {"draft_md": draft, "error": ""}

    return write_node


# 旧测试名。仿写模式的那份才是「有槽时」的提示词。
_GEN_SYSTEM = _IMITATE_SYSTEM
_GEN_USER = _IMITATE_USER
