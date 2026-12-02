"""截图评审 —— 看一眼海报，给这份 skill 一句精简质量评价。

★ 职责边界（照 agents/multimodal_review.py 的分工）：
  LLM **只报观测项**（图画出来了吗、是什么图型、有没有乱码、是不是白图），
  `derive_quality` 用确定性规则推导结论。**不取 LLM 自报的好坏**——
  真机踩过多模态评审拿"美观度"自由心证打分，产出 passed=False + missing=[]
  这种自相矛盾的结果（见 multimodal_review.derive_verdict 的长注释）。

★ 铁律：证据不足 ≠ 有问题。
  视觉模型未配 / 调用失败 / 返回 None，一律降级成"没被检查"，
  **不能**记成"图没问题"，也不能因此拦下已经拍到的 png。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.viz_studio.prompts import load_prompt

from loguru import logger
from pydantic import BaseModel, Field, field_validator


class ShotObservation(BaseModel):
    """视觉模型只填看见了什么，不填好坏。"""
    __doc__ = _t('vizstudio.shot_review.schema_description')

    chart_rendered: bool = Field(description=_t('vizstudio.shot_review.whether_the_screenshot_contains_a_formed_chart_rather_than_a_blank_or_error_page'))
    chart_type: str = Field(
        default="",
        description=_t('vizstudio.shot_review.observed_chart_type_lowercase_english_pie_line_bar_heatmap_scatter_box_treemap_sankey'),
    )
    is_blank: bool = Field(default=False, description=_t('vizstudio.shot_review.the_entire_image_is_blank_or_nearly_empty'))
    has_garbled_text: bool = Field(default=False, description=_t('vizstudio.shot_review.text_appears_as_boxes_or_garbled_characters'))
    comment: str = Field(default="", description=_t('vizstudio.shot_review.a_brief_english_description_of_what_is_visible'))

    # ★ 字段类型兜底：真机见过 LLM 把 bool 填成 "true" / "是"，把 comment 填成 list。
    #   同 multimodal_review 的 field_validator 教训（strengths str→list）。
    @field_validator("chart_rendered", "is_blank", "has_garbled_text", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes", "y", "是", "有")
        return bool(v) if v is not None else False

    @field_validator("chart_type", "comment", mode="before")
    @classmethod
    def _coerce_str(cls, v):
        if isinstance(v, (list, tuple)):
            return "；".join(str(x) for x in v)[:200]
        return "" if v is None else str(v)[:200]


# yaml 里的 chart_type → 视觉模型可能说出的同类词。用来判"图型对不对上"。
# 只做**同类变体**归一（柱≈条形、饼≈环形），不搞严格枚举：
# 判错方向的代价是误报 warn，而漏判只是少一句提醒。
_TYPE_ALIASES: dict[str, set[str]] = {
    "pie_chart": {"pie", "donut", "doughnut"},
    "line_chart": {"line", "area"},
    "bar_chart": {"bar", "column", "barh"},
    "grouped_bar": {"bar", "grouped_bar", "column"},
    "stacked_bar": {"bar", "stacked_bar", "column"},
    "heatmap": {"heatmap", "imshow", "matrix"},
    "scatter": {"scatter", "bubble"},
    "boxplot": {"box", "boxplot"},
    "violin": {"violin", "box"},
    "treemap": {"treemap", "sunburst"},
    "sunburst": {"sunburst", "treemap"},
    "sankey": {"sankey", "flow"},
    "funnel": {"funnel"},
}


def _type_matches(seen: str, expected: list[str]) -> bool | None:
    """图型是否对得上。无法判断时返回 None（不是 False）——没依据不扣分。"""
    seen = (seen or "").strip().lower()
    if not seen or seen == "other" or not expected:
        return None
    for exp in expected:
        aliases = _TYPE_ALIASES.get(str(exp).strip().lower())
        if aliases is None:
            continue
        if any(a in seen for a in aliases):
            return True
    # expected 里没有一个是我们认得的图型 → 判不了
    if not any(str(e).strip().lower() in _TYPE_ALIASES for e in expected):
        return None
    return False


def derive_quality(
    obs: ShotObservation | None,
    *,
    page_error: str = "",
    shot_stats: dict | None = None,
    expected_types: list[str] | None = None,
    png_ok: bool = True,
) -> dict:
    """确定性推导质量档位。不看 LLM 自报好坏，只看观测项 + 硬证据。

    bad  = 拍不到图 / 页面报错 / 可见图表 0 张 / 白图 —— 这份 skill 很可能跑不出图
    warn = 图在，但有乱码，或图型与清单声明的不符
    ok   = 图在、无乱码、图型对得上（或判不出图型）
    unchecked = 没有视觉模型看过（证据不足，不是"没问题"）
    """
    stats = shot_stats or {}
    visible = stats.get("charts_visible")

    if not png_ok:
        return {"quality": "bad", "comment": _t('vizstudio.shot_review.no_screenshot_captured_poster_unchanged'), "chart_type": ""}
    if page_error:
        return {"quality": "bad",
                "comment": _t('vizstudio.shot_review.page_error', p0=str(page_error)[:60]), "chart_type": ""}
    # charts_visible 缺失（老沙箱/假管理器没这属性）时不判，避免把"没数据"当"没图"
    if isinstance(visible, int) and visible == 0:
        return {"quality": "bad", "comment": _t('vizstudio.shot_review.no_visible_chart_on_the_page'), "chart_type": ""}

    if obs is None:
        return {"quality": "unchecked", "comment": _t('vizstudio.shot_review.not_inspected_by_a_vision_model'), "chart_type": ""}

    seen = (obs.chart_type or "").strip().lower()
    if obs.is_blank or not obs.chart_rendered:
        return {"quality": "bad",
                "comment": obs.comment.strip() or _t('vizstudio.shot_review.the_image_is_blank_this_skill_may_fail_to_render_a_chart'),
                "chart_type": seen}

    if obs.has_garbled_text:
        return {"quality": "warn",
                "comment": obs.comment.strip() or _t('vizstudio.shot_review.chart_rendered_but_text_is_garbled'),
                "chart_type": seen}

    matched = _type_matches(seen, expected_types or [])
    if matched is False:
        exp = "/".join(str(e) for e in (expected_types or []))
        return {"quality": "warn",
                "comment": _t('vizstudio.shot_review.rendered_chart_is_catalog_declares', p0=seen, p1=exp),
                "chart_type": seen}

    return {"quality": "ok",
            "comment": obs.comment.strip() or _t('vizstudio.shot_review.chart_rendered_normally'),
            "chart_type": seen}


_SYSTEM_PROMPT = load_prompt('shot_review', 'system')


def create_shot_review_node(
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model: str = "",
):
    """返回截图评审节点。视觉模型未配 → 返回 noop（quality=unchecked）。

    节点签名：(state: dict) -> dict，写入 state["review"]。
    """
    from .._util import safe_stream_writer

    if not (vision_base_url and vision_api_key and vision_model):
        logger.info("viz_preview.review: 未配视觉模型，海报不做质量评价")

        def _noop(state: dict) -> dict:
            v = derive_quality(
                None,
                page_error=state.get("page_error", ""),
                shot_stats=state.get("shot_stats") or {},
                png_ok=bool(state.get("png_b64")),
            )
            return {"review": v}

        return _noop

    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    # method="function_calling" + tool_choice="auto" 是 DeepSeek/千问的硬要求，
    # 换成 json_mode 会全线降级出错（见 MEMORY: deepseek_structured_output）。
    # ★ 不设 max_tokens（2026-09-26，同 infra/visual_reviewer.py）：输出上限
    #   交给模型服务商的默认值，不再用我们自己封的数字去截推理模型的思考。
    llm = ChatOpenAI(
        base_url=vision_base_url, api_key=vision_api_key, model=vision_model,
        temperature=0.1,
    ).with_structured_output(ShotObservation, method="function_calling", tool_choice="auto")

    def shot_review_node(state: dict) -> dict:
        writer = safe_stream_writer()
        png_b64 = state.get("png_b64") or ""
        expected = list(state.get("expected_types") or [])

        # 没拍到图就不必问视觉模型：推导层已经能判 bad
        if not png_b64:
            return {"review": derive_quality(
                None, page_error=state.get("page_error", ""),
                shot_stats=state.get("shot_stats") or {}, png_ok=False)}

        writer({"type": "progress", "message": _t('vizstudio.shot_review.inspecting_this_poster')})
        obs: ShotObservation | None = None
        try:
            obs = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=[
                    {"type": "text", "text": _t('vizstudio.shot_review.report_the_facts_you_can_see_in_this_screenshot')},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{png_b64}"}},
                ]),
            ])
            # ★ with_structured_output 不总是抛异常：上游没吐 tool_call 时安静返回 None。
            #   真机连续两轮踩过（multimodal_review 2026-09-04 707734f5）。
            #   显式判 + 单独措辞，别和真异常混成一条日志。
            if obs is None:
                logger.warning("viz_preview.review: 结构化输出返回 None（未产出 tool_call），"
                               "本次不做质量评价")
        except Exception as e:  # noqa: BLE001
            # 评审自身炸了 ≠ skill 有问题。降级成 unchecked，png 照样留下。
            logger.warning(f"viz_preview.review: 视觉模型调用失败，降级为未检查: {e}")
            obs = None

        v = derive_quality(
            obs,
            page_error=state.get("page_error", ""),
            shot_stats=state.get("shot_stats") or {},
            expected_types=expected,
            png_ok=True,
        )
        logger.info(f"viz_preview.review: quality={v['quality']} {v['comment']}")
        return {"review": v}

    return shot_review_node
