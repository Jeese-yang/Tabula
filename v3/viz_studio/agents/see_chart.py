"""看图 → 一句意图。不写 md、不写 yaml。

视觉模型只回答「这是什么图」，产出短中文意图（「气泡图」），
再交给 pick/write。列名、业务例子一律不要 —— 那些会写进参考案例
被 dry_run 打回（2026-09-22 真机）。

★ 2026-09-23 真机：用户同时传了长文（「趋势类图表……」）和一张
  折线+树图的复合截图。旧逻辑「有文字就不看图」→ 长文里的「趋势」
  命中 viz_trend 全文仿写 → 来稿几乎是原版、弹覆盖对比。
  改成：**有图就看图**。文字只作补充，不决定图型。
  复合图且清单里每种都已有槽 → 直接说明、不生成（一张 skill 只能一张图）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.viz_studio.prompts import load_prompt

from loguru import logger
from pydantic import BaseModel, Field, field_validator

from .._util import safe_stream_writer
from ...agents.viz_bases import load_viz_bases


class ChartIntent(BaseModel):
    """视觉模型只填看见了什么图，不填怎么实现。"""
    __doc__ = _t('vizstudio.see_chart.schema_description')

    chart_types: list[str] = Field(
        default_factory=list,
        description=_t('vizstudio.see_chart.every_chart_type_visible_lowercase_english_multiple_allowed_pie_line_bar_heatmap_scat'),
    )
    chart_type: str = Field(
        default="",
        description=_t('vizstudio.see_chart.primary_chart_type_largest_chart_lowercase_english_also_required_for_composites'),
    )
    is_composite: bool = Field(
        default=False,
        description=_t('vizstudio.see_chart.whether_the_screenshot_contains_at_least_two_distinct_chart_types_dashboard_composite'),
    )
    intent: str = Field(
        default="",
        description=_t('vizstudio.see_chart.a_short_english_chart_name_e_g_bubble_chart_donut_chart_line_chart_use_composite_char'),
    )
    comment: str = Field(default="", description=_t('vizstudio.see_chart.a_brief_english_description_of_the_chart_observed'))

    @field_validator("chart_types", mode="before")
    @classmethod
    def _coerce_types(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.replace("，", ",").split(",") if x.strip()]
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    @field_validator("is_composite", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes", "y", "是", "有")
        return bool(v) if v is not None else False

    @field_validator("chart_type", "intent", "comment", mode="before")
    @classmethod
    def _coerce_str(cls, v):
        if isinstance(v, (list, tuple)):
            return "；".join(str(x) for x in v)[:80]
        return "" if v is None else str(v).strip()[:80]


# 视觉模型英文图型 → 中文短意图。pick 认中文关键词。
_TYPE_TO_INTENT: dict[str, str] = {
    "pie": _t('vizstudio.see_chart.pie_chart'), "donut": "环形饼图", "doughnut": _t('vizstudio.see_chart.donut_chart'),
    "line": _t('vizstudio.see_chart.line_chart'), "area": _t('vizstudio.see_chart.area_chart'),
    "bar": "柱状图", "column": _t('vizstudio.see_chart.bar_chart'),
    "heatmap": _t('vizstudio.see_chart.heatmap'),
    "scatter": _t('vizstudio.see_chart.scatter_chart'), "bubble": _t('vizstudio.see_chart.bubble_chart'),
    "box": "箱线图", "boxplot": _t('vizstudio.see_chart.boxplot'), "violin": _t('vizstudio.see_chart.violin_chart'),
    "treemap": "树图", "sunburst": _t('vizstudio.see_chart.sunburst'), "tree": _t('vizstudio.see_chart.treemap'),
    "sankey": _t('vizstudio.see_chart.sankey'), "funnel": _t('vizstudio.see_chart.funnel'),
    "radar": _t('vizstudio.see_chart.radar_chart'),
    "waterfall": _t('vizstudio.see_chart.waterfall'), "bullet": _t('vizstudio.see_chart.bullet_chart'), "combo": _t('vizstudio.see_chart.bar_line_combo'),
    "pareto": _t('vizstudio.see_chart.bar_line_combo'), "bar_dot": _t('vizstudio.see_chart.bar_dot'),
    "composite": "组合图", "dashboard": _t('vizstudio.see_chart.composite_chart'),
}

# 视觉英文 → yaml chart_type（和基座清单对齐）
_TYPE_TO_YAML: dict[str, str] = {
    "pie": "pie_chart", "donut": "pie_chart", "doughnut": "pie_chart",
    "line": "line_chart", "area": "area_chart",
    "bar": "bar_chart", "column": "bar_chart",
    "heatmap": "heatmap",
    "scatter": "scatter", "bubble": "bubble_chart",
    "box": "boxplot", "boxplot": "boxplot", "violin": "violin",
    "treemap": "treemap", "sunburst": "sunburst", "tree": "treemap",
    "sankey": "sankey", "funnel": "funnel",
    "radar": "radar_chart",
    "waterfall": "waterfall", "bullet": "bullet_chart",
    "combo": "bar_line_combo", "pareto": "bar_line_combo",
    "bar_dot": "bar_dot",
}


def _norm_type(raw: str) -> str:
    s = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return s


def yaml_types_from_observation(obs: ChartIntent | None) -> list[str]:
    if obs is None:
        return []
    raw = list(obs.chart_types or [])
    if obs.chart_type:
        raw = [obs.chart_type] + raw
    out: list[str] = []
    for t in raw:
        n = _norm_type(t)
        y = _TYPE_TO_YAML.get(n, n if n and n != "other" else "")
        if y and y not in out:
            out.append(y)
    return out


def intent_from_observation(obs: ChartIntent | None) -> str:
    """结构化结果 → 一句意图。复合图固定「组合图」。"""
    if obs is None:
        return ""
    types = yaml_types_from_observation(obs)
    if obs.is_composite or len(types) > 1:
        return _t('vizstudio.see_chart.composite_chart')
    ct = _norm_type(obs.chart_type)
    mapped = _TYPE_TO_INTENT.get(ct, "")
    if mapped:
        return mapped
    if types:
        # 反查中文
        for en, y in _TYPE_TO_YAML.items():
            if y == types[0]:
                return _TYPE_TO_INTENT.get(en, types[0])
    text = (obs.intent or "").strip()
    return text[:8] if text else ""


def decide_from_observation(obs: ChartIntent, existing: str = "",
                             bases=None) -> dict:
    """看图结果 → 下一步。纯函数，供节点和测试共用。"""
    types = yaml_types_from_observation(obs)
    composite = bool(obs.is_composite or len(types) > 1)
    slotted = slotted_names_for(types, bases)
    unknown = [t for t in types if t not in slotted]

    if composite and types and not unknown:
        names = "、".join(f"{t}→{slotted[t]}" for t in types)
        msg = (
            _t('vizstudio.see_chart.this_image_contains_chart_types_all_already_covered_by_bases_a_template_must_draw_a_s', p0=len(types), p1=names)
        )
        return {"error": msg, "user_request": existing}

    if unknown:
        intent = _TYPE_TO_INTENT.get(
            next((en for en, y in _TYPE_TO_YAML.items() if y == unknown[0]), ""),
            _t('vizstudio.see_chart.composite_chart') if composite else intent_from_observation(obs),
        ) or intent_from_observation(obs)
        return {"user_request": intent, "error": ""}

    intent = intent_from_observation(obs)
    if not intent:
        if existing:
            return {"user_request": existing, "error": ""}
        return {"error": _t('vizstudio.see_chart.cannot_identify_the_chart_describe_it_in_text_e_g_bubble_chart')}
    return {"user_request": intent, "error": ""}


def slotted_names_for(yaml_types: list[str], bases=None) -> dict[str, str]:
    """yaml chart_type → 已有槽名。没有槽的不出现。"""
    slots = list(bases if bases is not None else load_viz_bases())
    found: dict[str, str] = {}
    for y in yaml_types:
        for b in slots:
            if y in b.chart_types:
                found[y] = b.name
                break
    return found


_SEE_SYSTEM = load_prompt('see_chart', 'system')


def create_see_node(
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model: str = "",
):
    """有图才看。测试可走 forced_intent。"""
    has_vision = bool(vision_base_url and vision_api_key and vision_model)
    llm = None
    if has_vision:
        from langchain_openai import ChatOpenAI
        # ★ 不设 max_tokens（2026-09-26，同 infra/visual_reviewer.py）：输出上限
        #   交给模型服务商的默认值。
        llm = ChatOpenAI(
            base_url=vision_base_url, api_key=vision_api_key, model=vision_model,
            temperature=0.1,
        ).with_structured_output(ChartIntent, method="function_calling", tool_choice="auto")

    def see_node(state: dict) -> dict:
        writer = safe_stream_writer()
        existing = (state.get("user_request") or "").strip()
        forced = (state.get("forced_intent") or "").strip()
        if forced:
            writer({"type": "progress", "message": _t('vizstudio.see_chart.using_the_specified_intent', p0=forced)})
            return {"user_request": forced, "error": ""}

        raw_obs = state.get("forced_observation")
        obs: ChartIntent | None = None
        if isinstance(raw_obs, dict) and raw_obs:
            try:
                obs = ChartIntent.model_validate(raw_obs)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"viz_gen.see: forced_observation 无效: {e}")
                obs = None
            if obs is not None:
                out = decide_from_observation(obs, existing)
                if out.get("error"):
                    writer({"type": "progress", "message": out["error"]})
                elif out.get("user_request"):
                    writer({"type": "progress",
                            "message": _t('vizstudio.see_chart.interpreted_as_generating_accordingly', p0=out['user_request'])})
                return out

        b64 = (state.get("image_b64") or "").strip()
        if not b64:
            if existing:
                return {}
            return {"error": _t('vizstudio.see_chart.describe_the_chart_to_generate_or_upload_an_image')}

        if llm is None:
            # 没配视觉模型：有文字就按文字兜底，不把「没看图」说成「图没问题」
            if existing:
                writer({"type": "progress",
                        "message": _t('vizstudio.see_chart.vision_model_is_not_configured_generating_from_text_image_not_inspected')})
                return {}
            return {"error": _t('vizstudio.see_chart.vision_model_is_not_configured_describe_the_chart_in_text_instead')}

        writer({"type": "progress", "message": _t('vizstudio.see_chart.identifying_the_chart_type_in_this_image')})
        obs: ChartIntent | None = None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            mime = (state.get("image_mime") or "image/png").split(";")[0]
            if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                mime = "image/png"
            extra = _t('vizstudio.see_chart.the_user_also_wrote', p0=existing[:80]) if existing else ""
            obs = llm.invoke([
                SystemMessage(content=_SEE_SYSTEM),
                HumanMessage(content=[
                    {"type": "text", "text": _t('vizstudio.see_chart.which_chart_types_are_present_in_this_screenshot') + extra},
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ]),
            ])
            if obs is None:
                logger.warning("viz_gen.see: 结构化输出返回 None（未产出 tool_call）")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"viz_gen.see: 视觉模型调用失败: {e}")
            obs = None

        if obs is None:
            if existing:
                writer({"type": "progress", "message": _t('vizstudio.see_chart.image_inspection_failed_generating_from_text')})
                return {}
            return {"error": _t('vizstudio.see_chart.cannot_identify_the_chart_describe_it_in_text_e_g_bubble_chart')}

        think = (obs.comment or "").strip() or "、".join(yaml_types_from_observation(obs)) or (obs.intent or "")
        writer({"type": "think", "stage": "viz_gen", "content": _t('vizstudio.see_chart.interpreted_from_the_image', p0=think)})
        writer({"type": "think_done", "stage": "viz_gen"})
        out = decide_from_observation(obs, existing)
        if out.get("error"):
            writer({"type": "progress", "message": out["error"]})
        elif out.get("user_request"):
            writer({"type": "progress",
                    "message": _t('vizstudio.see_chart.interpreted_as_generating_accordingly', p0=out['user_request'])})
        logger.info(f"viz_gen.see: out={out}")
        return out

    return see_node
