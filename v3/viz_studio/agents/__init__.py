"""插入图节点：内容闸 / 归类 / 对比中断 / 固化命令 / 调接收端。"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.viz_studio.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.types import interrupt
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ...agents.skill_gen_agent import _validate_skill_md
from ...agents.viz_bases import (
    SIMPLE_WHEN,
    apply_viz_command,
    format_chart_catalog,
    is_valid_root_name,
    load_viz_bases,
    sanitize_display_title,
)
from .._util import safe_stream_writer
from ..models import (
    ClassifyResult,
    InsertDecision,
    build_compare_payload,
    decide_action,
    normalize_chart_type,
    normalize_skill_name,
    resolve_compare_choice,
)


# ============================================================
# 1. 内容闸（代码层，无 LLM）
# ============================================================

def validate_node(state: dict) -> dict:
    """复用 skill_gen 的章节 / plotly / dry_run。失败 → 后面直接 reject。"""
    writer = safe_stream_writer()
    draft = state.get("draft_md") or ""
    source = state.get("source_name") or "viz_incoming"
    hint = normalize_skill_name(source) or "viz_incoming"
    writer({"type": "progress", "message": _t('vizstudio.init.validating_the_skill_template')})
    errors = _validate_skill_md(draft, hint)
    if errors:
        logger.warning(f"viz_insert.validate: {errors[:4]}")
        writer({"type": "progress", "message": _t('vizstudio.init.template_rejected', p0=errors[0])})
    else:
        writer({"type": "progress", "message": _t('vizstudio.init.template_validation_passed')})
    return {"content_errors": errors}


# ============================================================
# 2. 归类（LLM；测试可用 forced_classify 跳过）
# ============================================================

class ClassifyModel(BaseModel):
    """暴露给 LLM 的归类结果。字段按邻近类型兜。"""
    __doc__ = _t('vizstudio.init.schema_description')
    chart_types: list[str] = Field(
        description=_t('vizstudio.init.chart_type_supported_by_this_draft_in_snake_case_e_g_pie_chart_line_chart_determine_i')
    )
    match_slot: str = Field(
        description=_t('vizstudio.init.existing_root_skill_with_the_same_semantic_chart_type_e_g_viz_distribution_or_an_empt')
    )
    match_kind: str = Field(
        description=_t('vizstudio.init.none_no_matching_type_similar_same_type_requiring_user_comparison_same_almost_identic')
    )
    proposed_name: str = Field(
        description=_t('vizstudio.init.proposed_root_name_lowercase_viz_with_underscores_never_a_variant_such_as_viz_foo_v2_')
    )
    simple_when: str = Field(
        description=_t('vizstudio.init.never_time_metric_cat_metric_two_numeric_two_cat_metric_pad_use_never_if_uncertain_do')
    )
    simple_title: str = Field(
        description=_t('vizstudio.init.short_english_card_title_e_g_bubble_chart_or_area_trend_no_icons_emoji_mixed_language')
    )
    simple_position: str = Field(description=_t('vizstudio.init.full_width_top_left_top_right_etc'))
    when_to_use: str = Field(description=_t('vizstudio.init.one_design_principle_for_ui_design'))
    content_ok: bool = Field(
        description=_t('vizstudio.init.whether_the_content_is_suitable_as_a_base_false_if_column_selection_is_nonsensical_or')
    )
    content_reject_reason: str = Field(
        description=_t('vizstudio.init.user_facing_reason_when_content_ok_false_otherwise_an_empty_string')
    )
    reason: str = Field(description=_t('vizstudio.init.one_sentence_explaining_the_chart_type_and_whether_to_overwrite'))
    reasoning: str = Field(description=_t('vizstudio.init.reasoning_displayed_incrementally'))

    @field_validator("chart_types", mode="before")
    @classmethod
    def _coerce_types(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        if isinstance(v, list):
            return v
        return []


_CLASSIFY_SYSTEM = load_prompt('classify', 'system')

_CLASSIFY_USER = load_prompt('classify', 'user')


def create_classify_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    llm = None
    if base_url and api_key:
        llm = ChatOpenAI(
            base_url=base_url, api_key=api_key, model=model, temperature=0.1,
        ).with_structured_output(ClassifyModel, method="function_calling", tool_choice="auto")

    def classify_node(state: dict) -> dict:
        # 同步：本图要能被 stream()/invoke() 直接跑（离线验收、以后 HTTP）。
        # think 整段一次发出，不走 stream_think（那个必须 async 节点）。
        writer = safe_stream_writer()
        if state.get("content_errors"):
            return {"classify": ClassifyResult().as_dict()}
        forced = state.get("forced_classify")
        if isinstance(forced, dict) and forced:
            clf = ClassifyResult.from_dict(forced)
            return {"classify": clf.as_dict()}

        if llm is None:
            clf = ClassifyResult(
                content_ok=False,
                content_reject_reason=_t('vizstudio.init.llm_is_not_configured_classification_unavailable_nothing_written'),
            )
            return {"classify": clf.as_dict()}

        writer({"type": "progress", "message": _t('vizstudio.init.comparing_with_existing_bases_to_classify_the_template')})
        catalog = format_chart_catalog()
        try:
            result: ClassifyModel | None = llm.invoke([
                SystemMessage(content=_CLASSIFY_SYSTEM),
                HumanMessage(content=_CLASSIFY_USER.format(
                    source_name=state.get("source_name") or "",
                    user_request=(state.get("user_request") or "").strip() or _t('vizstudio.init.none_manual_upload'),
                    chart_hint=(state.get("chart_hint") or "").strip() or _t('analysis.chart_insights.none'),
                    catalog=catalog or _t('vizstudio.init.empty_catalog'),
                    draft=(state.get("draft_md") or "")[:12000],
                )),
            ])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"viz_insert.classify LLM 失败，不写盘: {e}")
            writer({"type": "progress", "message": _t('vizstudio.init.classification_failed_write_rejected')})
            clf = ClassifyResult(
                content_ok=False,
                content_reject_reason=_t('vizstudio.init.classification_failed_nothing_written', p0=e),
            )
            return {"classify": clf.as_dict()}

        if result is None:
            logger.warning("viz_insert.classify: with_structured_output 返回 None，拒绝写入")
            clf = ClassifyResult(
                content_ok=False,
                content_reject_reason=_t('vizstudio.init.classification_returned_no_structured_result_nothing_written'),
            )
            return {"classify": clf.as_dict()}

        types = [normalize_chart_type(t) for t in (result.chart_types or [])]
        types = [t for t in types if t]
        proposed = normalize_skill_name(result.proposed_name)
        slot = (result.match_slot or "").strip()
        if slot and not is_valid_root_name(slot):
            slot = ""
        known = {b.name for b in load_viz_bases()}
        if slot and slot not in known:
            slot = ""
        when = (result.simple_when or "never").strip()
        if when not in SIMPLE_WHEN:
            when = "never"
        kind = (result.match_kind or "none").strip().lower()
        if kind not in ("none", "similar", "same"):
            kind = "similar" if slot else "none"
        clf = ClassifyResult(
            chart_types=types,
            match_slot=slot,
            match_kind=kind,
            proposed_name=proposed,
            simple_when=when,
            simple_title=sanitize_display_title(result.simple_title or ""),
            simple_position=(result.simple_position or "full_width").strip() or "full_width",
            when_to_use=(result.when_to_use or "").strip(),
            content_ok=bool(result.content_ok),
            content_reject_reason=(result.content_reject_reason or "").strip(),
            reason=(result.reason or "").strip(),
        )
        think = (result.reasoning or "").strip()
        if think:
            writer({"type": "think", "stage": "viz_insert", "content": think})
            writer({"type": "think_done", "stage": "viz_insert"})
        writer({"type": "progress",
                "message": clf.reason or _t('vizstudio.init.classified_as_slot', p0=clf.chart_types, p1=clf.match_slot or _t('vizstudio.init.new'))})
        return {"classify": clf.as_dict()}

    return classify_node


# ============================================================
# 3. 决策（纯函数包装）
# ============================================================

def decide_node(state: dict) -> dict:
    writer = safe_stream_writer()
    decision = decide_action(
        source_name=state.get("source_name") or "",
        content_errors=list(state.get("content_errors") or []),
        classify=state.get("classify"),
        user_choice=state.get("user_choice") or "",
        chart_hint=state.get("chart_hint") or "",
    )
    writer({"type": "progress",
            "message": _t('vizstudio.init.insertion_decision', p0=decision.action, p1=decision.name).strip()})
    if decision.action == "confirm":
        payload = build_compare_payload(
            decision,
            state.get("draft_md") or "",
            state.get("source_name") or "",
        )
        return {
            "pending": decision.as_dict(),
            "compare_payload": payload,
            "needs_confirm": True,
        }
    cmd = decision.to_command(state.get("draft_md") or "")
    return {
        "pending": {},
        "compare_payload": {},
        "needs_confirm": False,
        "command": cmd,
    }


# ============================================================
# 4. 对比中断（只有 interrupt）
# ============================================================

def confirm_node(state: dict) -> dict:
    """人选原版/新版。resume 从头重跑，所以本节点不能调 LLM。"""
    writer = safe_stream_writer()
    if not state.get("needs_confirm"):
        return {}
    if state.get("user_choice") in ("original", "new"):
        return {}
    payload = dict(state.get("compare_payload") or {})
    payload.setdefault("kind", "viz_skill_compare")
    payload["thread_id"] = state.get("thread_id") or payload.get("thread_id") or ""
    payload["intent"] = "viz_insert"
    answer = interrupt(payload)
    shown = [payload.get("question") or ""]
    for opt in payload.get("options") or []:
        shown.append(opt.get("reason") or "")
        shown.append(opt.get("label") or "")
    choice = resolve_compare_choice(answer, shown)
    writer({"type": "progress",
            "message": _t('vizstudio.init.keep_original') if choice == "original" else _t('vizstudio.init.the_new_version_will_replace_the_base')})
    return {"user_choice": choice}


def finalize_node(state: dict) -> dict:
    """confirm 之后把 pending + 人选固化成命令。"""
    if not state.get("needs_confirm"):
        return {}
    pending = InsertDecision.from_dict(state.get("pending"))
    decision = decide_action(
        source_name=state.get("source_name") or "",
        content_errors=list(state.get("content_errors") or []),
        classify=state.get("classify"),
        user_choice=state.get("user_choice") or "original",
        chart_hint=state.get("chart_hint") or "",
    )
    cmd = decision.to_command(state.get("draft_md") or "")
    # 人选后不再需要中断
    return {
        "command": cmd,
        "needs_confirm": False,
        "pending": pending.as_dict(),
    }


# ============================================================
# 5. 调接收端
# ============================================================

def emit_node(state: dict) -> dict:
    writer = safe_stream_writer()
    cmd = dict(state.get("command") or {})
    action = cmd.get("action") or "reject"
    if action == "reject":
        writer({"type": "progress", "message": cmd.get("reason") or _t('vizstudio.init.rejected_yaml_unchanged')})
        return {"apply_result": {"ok": False, "skipped": True, "action": "reject",
                                 "reason": cmd.get("reason") or ""}}
    if not state.get("apply", True):
        writer({"type": "progress", "message": _t('vizstudio.init.command_generated_no_files_written_in_this_run', p0=action)})
        return {"apply_result": {"ok": True, "skipped": True, "action": action}}
    result = apply_viz_command(cmd)
    if result.get("ok"):
        writer({"type": "progress",
                "message": result.get("reason") or _t('vizstudio.init.completed', p0=action, p1=cmd.get('name'))})
    else:
        writer({"type": "progress",
                "message": result.get("reason") or _t('vizstudio.init.receiver_refused_to_write')})
    return {"apply_result": result}
