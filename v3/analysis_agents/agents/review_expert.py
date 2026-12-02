"""外层评审专家子智能体 —— IMPLEMENTATION_PLAN.md §4、阶段 3。

═══════════════════════════════════════════════════════════════════════
定位（与内层 visual_review 严格区分，见 §4）
═══════════════════════════════════════════════════════════════════════
                内层 visual_review（已在 analysis 子图内）  外层 review_expert（本文件）
  判断          代码"画对了没"（渲染/乱码/列错/图数）      结果"符合任务没"（业务符合度）
  依据          截图 + 代码 + 数据                         user_intent + layout_plan + report + 截图
  路由          只回本子图代码生成节点                     回 planning_node（主管），带 directive

═══════════════════════════════════════════════════════════════════════
评审 → 主管分派回路（§4.1）
═══════════════════════════════════════════════════════════════════════
  review_expert_node:
      结合 user_intent + layout_plan 效果 + report 打分
      通过（score ≥ 门槛）  → visual_review_passed=True，继续 memory → END
      不合格               → directive {target, reason, suggestion}，回 planning_node

死循环兜底（§4.2，三件套）
- review_retry 独立计数（config.retry_config.max_review_retry）。
- global_iteration 全局迭代上限，防 A→B→A 互踢（在 supervisor 分派处判定）。
- 明确终态：超限 → 强制通过（visual_review_passed=True），交付当前最优。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

import asyncio
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ...config import retry_config
from ...infra.streaming import stream_think
from ...tools.llm_coerce import coerce_float
from ...agents.models import SUPERVISOR_TARGETS
from .viz_eligibility import apply_depth_ban, assess_richer, count_richer_used, quota


# ============================================================
# Pydantic 模型（with_structured_output）
# ============================================================

class ReviewVerdictModel(BaseModel):
    """外层评审结论"""
    passed: bool = Field(description=t('analysis.review_expert.whether_the_delivery_meets_the_user_s'))
    score: float = Field(description=t('analysis.review_expert.business_alignment_score_from_to_score_strictly'))
    strengths: list[str] = Field(description=t('analysis.review_expert.strengths'), default_factory=list)
    issues: list[str] = Field(description=t('analysis.review_expert.issues_such_as_unmet_task_intent_insufficient'))
    target: str = Field(
        description=(
            t('analysis.review_expert.recommended_rework_target_when_below_threshold_selected')
        )
    )
    reason: str = Field(description=t('analysis.review_expert.reason_for_choosing_this_target'))
    suggestion: str = Field(description=t('analysis.review_expert.specific_improvement_suggestions_for_the_rework_stage'))

    # ★★ 字符串→列表兜底（2026-08-19 真机踩出来的）：
    #   deepseek-v4-flash 把 strengths/issues 返回成**编号字符串**
    #   （'\n1. 图表生成完整…\n2. …\n'）而不是数组，pydantic 直接拒收：
    #     2 validation errors for ReviewVerdictModel
    #     strengths / issues: Input should be a valid list
    #   后果不是"少两个字段"，而是**整个 with_structured_output 抛异常**
    #   → 走 except 的降级分支 → target=accept 强制交付
    #   → 评分/分派/skill 升级**一次都没执行**，整条评审回路等于没跑。
    #   （真机首次跑通时就是这样：日志只留一行"LLM 调用失败，降级通过"。）
    #
    #   为什么在这里兜而不是改 prompt："输出成数组"这种要求靠 prompt 约束是概率性的，
    #   而这里是确定性的。已有先例：DeepSeek/千问必须
    #   method=function_calling + tool_choice=auto 才能出结构化（本项目全线踩过），
    #   但那一层只保证"有结构化输出"，管不到"字段类型对不对"。
    #   宁可接受格式脏、也不能让整轮评审因为两个列表字段而作废。
    @field_validator("strengths", "issues", mode="before")
    @classmethod
    def _coerce_str_to_list(cls, v):
        """把 '1. A\\n2. B' / 'A；B' 这类字符串拆成 list[str]；其他类型原样透传。"""
        if v is None:
            return []
        if isinstance(v, str):
            # 按换行/分号/中文分号切；再剥掉行首的 "1." "1、" "-" "*" 等编号符
            parts = re.split(r"[\n;；]+", v)
            out = []
            for p in parts:
                p = re.sub(r"^\s*(?:\d+\s*[.、)）]|[-*•])\s*", "", p).strip()
                if p:
                    out.append(p)
            return out
        if isinstance(v, (list, tuple)):
            # 元素里可能混入非字符串（数字/None），统一成 str 并丢掉空值
            return [str(x).strip() for x in v if x is not None and str(x).strip()]
        # 其他标量（数字等）：包成单元素列表，不让它炸掉整次评审
        return [str(v).strip()] if str(v).strip() else []

    # ★★ score 的小数支持与兜底（2026-09-01 真机 22ea00cd；2026-11-27 放开小数门槛支持）：
    #   LLM 可能返回 8.5 / "8.5分" / None 等格式；放开小数门槛（如 8.5）后不能再向下取整成 8
    #   （否则模型打 8.5 也会被截断成 8 而过不了 8.5 门槛）。改用 coerce_float 保留真实小数。
    @field_validator("score", mode="before")
    @classmethod
    def _coerce_score(cls, v):
        return coerce_float(v, default=0.0)


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('review_expert', 'system')

_USER_TEMPLATE = load_prompt('review_expert', 'user')


def _charts_brief(layout_plan: dict) -> str:
    lines = []
    for c in layout_plan.get("charts", []):
        lines.append(f"{c['chart_id']}({c['chart_type']}): {c['title']}")
    return "; ".join(lines) if lines else t('analysis.review_expert.none')


def _richer_bar_for_prompt(layout_plan: dict, profile: dict | None) -> dict:
    """外评审看到的结构条。布局里已有就用；没有则按画像重算。

    simple 路径的 default_layout 不写这四项。不重算的话，prompt 会把
    「没有结构条」渲染成空，模型会当成「没资格」——那是另一回事。
    重算结果不写回 state：simple 路径本来就不强制 richer。
    """
    if "richer_required" in (layout_plan or {}):
        return {
            "eligible": layout_plan.get("richer_eligible") or [],
            "used": layout_plan.get("richer_used") or [],
            "skipped": layout_plan.get("richer_skipped") or [],
            "required": int(layout_plan.get("richer_required") or 0),
        }
    assessed = assess_richer(profile)
    eligible = list(assessed["eligible"])
    required, _cap = quota(
        len(eligible),
        richer_min=retry_config.richer_min,
        richer_max=retry_config.richer_max,
    )
    return {
        "eligible": eligible,
        "used": count_richer_used((layout_plan or {}).get("charts"), eligible),
        "skipped": [
            f"{s.get('type')}: {s.get('reason')}" for s in assessed["skipped"]
        ],
        "required": required,
    }


def _record_skill_trials(state: dict, chart_results: list[dict],
                         metrics: dict, passed: bool) -> None:
    """把这一轮实际用到的每个 viz skill 记一条 trial（第 5 步门槛 2 的数据源）。

    ★ 为什么按 skill 逐个记同一份读数：`chart_metrics` 是**整个仪表盘**的读数
      （列复用、覆盖率都是全局量），拆不到单张图。所以每个参与的 skill 共享这轮读数
      —— 这对合并判定是够的：判定比的是"同一 fingerprint 上，用了变体的那轮
      vs 用了基座的那轮"，两轮都是整盘读数，同量纲可比。
      ⚠ 别把它读成"这个 skill 自己的得分"，它不是。

    ★ 只记 viz_ 前缀：data_loading / statistical_analysis 这些不产图，
      整盘读数对它们没有归因意义，记了只会让账变噪。
    """
    try:
        from ...tools.lesson_meta import fingerprint_profile
        from ...tools.skill_trials import record_trial

        profile = state.get("data_profile") or {}
        fingerprint = fingerprint_profile(profile)
        if not fingerprint:
            logger.debug("skill_trials: 无 data_profile，跳过记账")
            return

        skills = {c.get("skill_hint", "") for c in chart_results
                  if c.get("skill_hint", "").startswith("viz_")}
        for skill in sorted(skills):
            record_trial(skill, fingerprint=fingerprint,
                         thread_id=state.get("thread_id", ""),
                         metrics=metrics, passed=passed,
                         user_intent=state.get("user_intent", ""))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"skill_trials: 记账入口异常（不影响评审）: {e}")


def _unrealizable_note(chart_results: list[dict]) -> str:
    bad = [c["chart_id"] for c in chart_results if c.get("unrealizable")]
    return t('analysis.review_expert.unrealizable', v1=bad) if bad else ""


# 重做目标 → 中文方向（让思考里讲"重排版"而非机器术语 ui_design）
_TARGET_LABEL = {
    "skill": t('analysis.review_expert.rebuild_the_corresponding_chart_skill'),
    "ui_design": t('analysis.review_choice.redesign_the_layout'),
    "analysis": t('analysis.review_expert.redo_data_analysis'),
    "planning": t('analysis.review_expert.replan_the_entire_analysis'),
    "accept": t('analysis.review_expert.stop_fixing_and_deliver_the_current_best'),
}


def _review_think_text(comparison: dict, ok_charts: int, total_charts: int) -> str:
    """把一次外层评审组织成"观察→反思→决策"的连贯思考。

    素材全部来自真实评审字段：score/pass_score + strengths + 图表数（观察）、
    issues（反思）、target/suggestion（决策）。刻意不写"观察：/反思："标签，
    让它读起来像终审专家在复盘，而非贴标签。
    """
    score = comparison.get("score", 0)
    pass_score = comparison.get("pass_score", 0)
    passed = comparison.get("passed", False)
    strengths = comparison.get("strengths") or []
    issues = comparison.get("issues") or []

    # —— 观察：整体成色 ——
    obs = t('analysis.review_expert.after_reviewing_the_delivery_i_give_business', v1=score, v2=pass_score)
    if total_charts:
        obs += t('analysis.review_expert.charts_generated_successfully', v1=ok_charts, v2=total_charts)
    if strengths:
        obs += t('analysis.review_expert.strengths_label') + t('analysis.text.list_separator').join(strengths[:3]) + t('analysis.text.full_stop')

    # —— 通过：达标交付 ——
    if passed:
        return obs + t('analysis.review_expert.the_delivery_threshold_is_met_and_the')

    # —— 不合格：反思问题 + 决策重做方向 ——
    reflect = ""
    if issues:
        reflect = t('analysis.review_expert.however_some_areas_still_need_work') + t('analysis.text.list_separator').join(issues[:3]) + t('analysis.text.full_stop')
    target = comparison.get("target", "skill")
    target_cn = _TARGET_LABEL.get(target, target)
    reason = (comparison.get("reason") or "").strip().rstrip(t('analysis.text.full_stop'))
    decide = t('analysis.review_expert.below_the_threshold_i_decided_to', v1=target_cn)
    if reason:
        decide += f"——{reason}"
    suggestion = (comparison.get("suggestion") or "").strip().rstrip(t('analysis.text.full_stop'))
    if suggestion:
        decide += t('analysis.review_expert.specific_improvements', v1=suggestion)
    decide += t('analysis.text.full_stop')
    return obs + reflect + decide


# ============================================================
# 节点工厂
# ============================================================

def create_review_expert_node(
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1",
    vision_base_url: str = "",
    vision_api_key: str = "",
    vision_model: str = "",
):
    """返回可挂到主图的外层评审节点函数。

    节点签名：(state: dict) -> dict
    读取：user_intent / layout_plan / report / chart_results / review_retry / global_iteration
    写入：review_comparison / review_score / supervisor_directive /
          visual_review_passed（供回边路由）/ review_retry / global_iteration

    未配置文本 LLM → 降级直通（passed=True）。视觉模型可选，用于看最终截图。
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1, timeout=120,
    ).with_structured_output(ReviewVerdictModel, method="function_calling", tool_choice="auto")

    # 可选：看最终截图的视觉能力
    use_vision = bool(vision_base_url and vision_api_key and vision_model)
    vision_llm = None
    if use_vision:
        vision_llm = ChatOpenAI(
            base_url=vision_base_url, api_key=vision_api_key, model=vision_model,
            temperature=0.1, timeout=180,
        ).with_structured_output(ReviewVerdictModel, method="function_calling", tool_choice="auto")

    # async：为了用 stream_think 流式吐"观察→反思→决策"的终审复盘（sleep 让出事件循环）。
    async def review_expert_node(state: dict) -> dict:
        writer = get_stream_writer()
        review_retry = state.get("review_retry", 0)
        global_iter = state.get("global_iteration", 0)

        # 超限兜底：强制通过，交付当前最优
        if review_retry >= retry_config.max_review_retry:
            logger.warning(f"review_expert: 评审重试 {review_retry} 达上限，强制通过")
            writer({"type": "progress", "message": t('analysis.review_expert.review_retry_limit_reached_delivering_the_current')})
            return {"visual_review_passed": True,
                    "supervisor_directive": {"target": "accept", "reason": t('analysis.review_expert.review_retry_limit_reached'), "suggestion": ""}}

        writer({"type": "progress", "message": t('analysis.review_expert.the_final_review_expert_is_evaluating_the')})
        layout_plan = state.get("layout_plan", {})
        report = state.get("report", "")
        chart_results = state.get("chart_results", [])
        ok_charts = len([c for c in chart_results if c.get("success")])

        # 图表证据（确定性解析，不经 LLM）：每张图实际用了哪些列 + 四个读数。
        # ★ 这是本节点此前最大的缺口 —— 它原先只拿到"成功 N/M 张"一个数字，
        #   所以"这两张图重复了""这列不该出现在这张图里"物理上说不出来，
        #   拿不准时只能笼统扣分 + 选默认 target=skill，去重写不该改的 skill。
        #   解析失败不阻断评审：format 会明说"证据缺失"，配合 system prompt 里
        #   "证据不足 ≠ 有问题"的铁律，避免评审把"看不到"当成"有毛病"。
        try:
            from ...tools.chart_evidence import (build_chart_evidence,
                                                compute_chart_metrics,
                                                format_evidence_for_review)
            _ev = build_chart_evidence(chart_results, state.get("data_profile"))
            _metrics = compute_chart_metrics(_ev, state.get("data_profile"))
            chart_evidence_text = format_evidence_for_review(_ev, _metrics)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"review_expert: 图表证据解析失败（按证据缺失处理）: {e}")
            _metrics = {}
            chart_evidence_text = (t('analysis.review_expert.chart_evidence_parsing_failed_this_is_missing'))

        # 读图结论：判"图文一致"的第三方对照。此前只有截图 + 报告两方，
        # 而报告的图表描述本身就是从代码逻辑推的 —— 两方同源，对不出不一致。
        # 拿不到时渲染成"未能读图"（不是"（无）"），配合下面的"证据不足 ≠ 有问题"铁律。
        try:
            from ...tools.chart_evidence import format_insights_for_prompt
            _ins_text = format_insights_for_prompt(
                state.get("chart_insights", {}),
                [c.get("chart_id", "") for c in chart_results if c.get("chart_id")])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"review_expert: 渲染图表结论失败（按证据缺失处理）: {e}")
            _ins_text = t('analysis.review_expert.chart_conclusions_could_not_be_rendered_this')

        _bar_prompt = _richer_bar_for_prompt(layout_plan, state.get("data_profile"))
        _skipped = _bar_prompt["skipped"]
        if _skipped and isinstance(_skipped[0], dict):
            _skipped_text = t('analysis.text.semicolon').join(
                f"{s.get('type')}: {s.get('reason')}" for s in _skipped
            )
        else:
            _skipped_text = t('analysis.text.semicolon').join(str(s) for s in _skipped) or t('analysis.chart_insights.none')
        user_prompt = _USER_TEMPLATE.format(
            user_intent=state.get("user_intent") or t('analysis.chart_insights.general_data_analysis'),
            page_title=layout_plan.get("page_title", ""),
            layout_type=layout_plan.get("layout_type", ""),
            design_rationale=layout_plan.get("design_rationale", "")[:300],
            charts_brief=_charts_brief(layout_plan),
            richer_eligible=_bar_prompt["eligible"] or t('analysis.review_expert.no_richer_chart_types_qualify_for_this'),
            richer_used=_bar_prompt["used"] or t('analysis.review_expert.not_used'),
            richer_required=_bar_prompt["required"],
            richer_skipped=_skipped_text,
            report_excerpt=report[:2000] if report else t('analysis.review_expert.no_report'),
            ok_charts=ok_charts, total_charts=len(chart_results),
            unrealizable_note=_unrealizable_note(chart_results),
            chart_evidence=chart_evidence_text,
            chart_insights=_ins_text,
        )

        # ★ 无截图必须如实告知（2026-08-20 真机 fbd5d23d）：那轮截图因沙箱瞬时断连
        #   失败，评审于是走纯文本路径、**在没看到图的情况下给了 score=9 一次通过**。
        #   可评审权重里"设计契合 15%"和"图文一致 20%"都必须看图才能判 ——
        #   分数好看但依据残缺，比判错更隐蔽（判错至少会触发重做）。
        #   按本项目已定的"证据不足 ≠ 有问题"原则的另一半：证据不足也**不能算通过**，
        #   要让评审知道哪两项它无从判断、并在结论里写明，而不是默认它们没问题。
        _screenshots = state.get("screenshots", {})
        _last_shot = list(_screenshots.values())[-1] if _screenshots else None
        if not _last_shot:
            user_prompt += (
                load_prompt('review_expert', 'no_screenshot')
            )
            logger.warning("review_expert: 无截图 → 纯文本评审，已在 prompt 中标注"
                           "「设计契合/图文一致无法验证、不应给满分」")

        # 教训 wiki T10：核查清单块（仅 wiki + LESSON_REVIEW_CHECKLIST 打开时由包装层塞入）
        from ...lesson_wiki.consult import append_block
        user_prompt = append_block(user_prompt, state)

        try:
            # 有截图 + 视觉模型 → 带图评审；否则纯文本
            screenshots = _screenshots
            last_shot = _last_shot
            if vision_llm and last_shot:
                result: ReviewVerdictModel = await asyncio.to_thread(
                    vision_llm.invoke,
                    [
                        SystemMessage(content=_SYSTEM_PROMPT),
                        HumanMessage(content=[
                            {"type": "text", "text": user_prompt},
                            {"type": "image_url",
                             "image_url": {"url": f"data:image/png;base64,{last_shot}"}},
                        ]),
                    ],
                )
            else:
                result = await asyncio.to_thread(
                    llm.invoke,
                    [
                        SystemMessage(content=_SYSTEM_PROMPT),
                        HumanMessage(content=user_prompt),
                    ],
                )
            # ★★ 2026-09-06 补：`with_structured_output` 不总是抛异常 ——
            #   上游没吐 tool_call 时安静返回 None。此前 `result.score`
            #   在 try 块**外面**（下面），None 会在这里之外炸出 AttributeError，
            #   没有任何 except 兜得住 —— 不是静默通过，是直接把整个评审节点
            #   崩掉（比 B-新4 那次"看着像通过"还糟：那次至少还交付了结果）。
            #   同 multimodal_review.py 的修法：显式判 None，纳入下面的
            #   except 分支，得到一条如实的"评审 LLM 不可用"降级。
            if result is None:
                raise ValueError(t('analysis.chart_insights.structured_output_returned_none_no_upstream_tool'))
        except Exception as e:
            # ★ 区分"服务不可用"与"输出格式不合 schema"（2026-08-19 真机）：
            #   两者都会走到这里，但原因完全不同、该看的地方也不同。
            #   原先只记异常摘要，日志里就一行"LLM 调用失败，降级通过"，
            #   看不出到底是网络挂了还是模型把 list 返回成了字符串 ——
            #   而后者是**能修的**（见 ReviewVerdictModel._coerce_str_to_list）。
            #   所以格式类错误要单独标出来，并把原始异常全文留下（不截断），
            #   否则下次再出新的字段类型问题，还得靠猜。
            _msg = str(e)
            _is_schema_err = ("validation error" in _msg.lower()
                              or "should be a valid" in _msg.lower())
            if _is_schema_err:
                logger.error(f"review_expert: LLM 输出不合 schema（评审整轮作废，"
                             f"已降级交付）。模型={model}，原始错误：{_msg}")
                _reason = t('analysis.review_expert.review_model_output_violates_the_required_format')
            else:
                logger.warning(f"review_expert LLM 调用失败，降级通过: {_msg}")
                _reason = t('analysis.review_expert.review_llm_unavailable')
            writer({"type": "progress", "message": t('analysis.review_expert.final_review_degraded_delivering_the_current_result', v1=_reason)})
            # 降级也把确定性读数留下：这轮评审没跑，但图表证据是算出来的，
            # 事后要能看出"当时的列复用/覆盖率是多少"，否则真机白跑一趟。
            return {"visual_review_passed": True,
                    "chart_metrics": _metrics,
                    "supervisor_directive": {"target": "accept", "reason": _reason,
                                             "suggestion": ""}}

        # 通过门槛以可配置分数为准（不看 LLM 自评的 passed，避免 mini 模型偏宽松）：
        # score >= review_pass_score 才通过，否则判不合格触发 Skill 重写。
        pass_score = retry_config.review_pass_score
        passed = result.score >= pass_score

        # ---- Skill 试用记账（第 5 步门槛 2 的数据源，见 tools/skill_trials.py）----
        # ★ 记在这里的理由：本节点是全流程**唯一**同时握有
        #   chart_metrics（确定性读数）+ data_profile（算 fingerprint）+ passed（终审结论）
        #   的地方。记在 skill_gen 里不行 —— 那时这一轮还没跑，没有读数可记。
        # ★ 基座和变体都记：变体够不够格合并，是拿它和**同一 fingerprint 上的基座**
        #   比出来的，只记变体就没有基线。
        # 旁路：记账失败只告警，绝不影响评审结论（record_trial 内部已兜异常）。
        _record_skill_trials(state, chart_results, _metrics, passed)
        # 不合格时默认走 skill 重写（低分基本是图表质量问题）
        target = result.target if result.target in SUPERVISOR_TARGETS else "skill"
        # 第六节：观感深度的打回必须过结构条。prompt 只是请求，这里是改写。
        _bar = _richer_bar_for_prompt(layout_plan, state.get("data_profile"))
        target, _banned_reason = apply_depth_ban(
            target=target,
            reason=result.reason,
            suggestion=result.suggestion,
            issues=list(result.issues or []),
            richer_required=int(_bar["required"]),
            n_used=len(_bar["used"]),
        )
        if _banned_reason != result.reason:
            logger.info(
                f"review_expert: 观感深度打回被结构条拦住 "
                f"(required={_bar['required']} used={_bar['used']})，target→{target}"
            )
        comparison = {
            "passed": passed, "score": result.score, "pass_score": pass_score,
            "strengths": result.strengths, "issues": result.issues,
            "target": target, "reason": _banned_reason, "suggestion": result.suggestion,
        }
        # 终审复盘思考（观察→反思→决策），在 final_review 事件之前。
        # comparison/passed/target 已在上方算定，think 只念不改，不影响回边路由。
        await stream_think(writer, _review_think_text(comparison, ok_charts, len(chart_results)),
                           stage="review_expert")
        writer({"type": "final_review", "passed": passed, "score": result.score,
                "pass_score": pass_score, "issues": result.issues[:3]})

        if passed:
            logger.info(f"review_expert: 通过 (score={result.score} >= {pass_score})")
            writer({"type": "progress", "message": t('analysis.review_expert.final_review_passed_score_threshold', v1=result.score, v2=pass_score)})
            return {"visual_review_passed": True, "review_comparison": comparison,
                    "review_score": result.score, "chart_metrics": _metrics}

        # 不合格 → 产出 directive，回 planning（递增计数）
        logger.warning(f"review_expert: 不合格 (score={result.score} < {pass_score})，target={target}")
        # ★★ 2026-09-12 改（真机 00:38 暴露）：原文案直接把内部枚举名摊给用户
        #   （"建议重做: accept"），两处不对：
        #   ① `accept` 的语义是"放弃修复、交付当前最优"，写成"建议重做: accept"
        #     字面自相矛盾 —— 用户读到的是"要重做，重做方式是接受"。
        #     其余四个枚举（skill/ui_design/analysis/planning）同样是内部术语。
        #   ② 用 `type: error` 发 —— 这是**正常流程的一步**（判不合格就重做），
        #     不是故障，前端会渲染成红色报错。同 B2.5 记的 unrealizable 事件语义问题。
        #   ⇒ 枚举经 _TARGET_LABEL 映射成人话；accept 单独措辞（它不是"重做"）。
        _t_cn = _TARGET_LABEL.get(target, target)
        _msg = (t('analysis.review_expert.final_review_score_below_the_threshold_of', v1=result.score, v2=pass_score, v3=t('analysis.review_expert.the_issues_are_minor_so') + _t_cn if target == 'accept' else t('analysis.review_expert.will') + _t_cn))
        writer({"type": "progress", "message": _msg})
        return {
            "visual_review_passed": False,
            "review_comparison": comparison,
            "review_score": result.score,
            "supervisor_directive": {"target": target, "reason": _banned_reason,
                                     "suggestion": result.suggestion},
            # 确定性读数留痕：评审分数是饱和的（门槛 9 + "有瑕疵就扣到 8 以下"），
            # 改进前后都是 8 分以下、分数变化读不出效果，所以"这轮重写有没有用"
            # 只能靠这几个数字比（列复用/图型分布/覆盖率/unrealizable 计数）。
            "chart_metrics": _metrics,
            "review_retry": review_retry + 1,
            "global_iteration": global_iter + 1,
        }

    return review_expert_node
