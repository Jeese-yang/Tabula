"""多模态审查节点 — 对比 layout_plan 设计稿 vs Playwright 截图。

与子图内的 visual_review_node 并存：
- visual_review_node（子图内）：检查每个 viz 段代码质量，基于固定评分维度
- multimodal_review_node（主管图）：检查整体仪表盘是否符合设计方案，基于 layout_plan 对比

失败回退策略：
- passed=False 时，仅重新生成 missing_charts 对应的 Skill 阶段
- 回退上限 1 次（防死循环），超限后强制通过并记录 warning
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

import json

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ...tools.llm_coerce import coerce_int
from ...agents.models import ChartComparison, ComparisonResult, LayoutPlan
from .skill_select import CHART_TO_SKILL


# ============================================================
# Pydantic 模型（with_structured_output）
# ============================================================

class ChartComparisonModel(BaseModel):
    chart_id: str
    expected_type: str
    found: bool = Field(description=t('analysis.multimodal_review.whether_the_chart_is_visible_in_the'))
    type_match: bool = Field(description=t('analysis.multimodal_review.whether_its_chart_type_matches_the_design'))
    position_match: bool = Field(description=t('analysis.multimodal_review.whether_its_position_roughly_matches_the_expected'))
    issues: list[str] = Field(description=t('analysis.multimodal_review.specific_issues_with_this_chart_or_an'))


class ComparisonResultModel(BaseModel):
    passed: bool = Field(
        description=t('analysis.multimodal_review.your_overall_judgment_true_when_all_charts')
    )
    overall_score: int = Field(
        description=t('analysis.multimodal_review.overall_score_from_to_for_human_observation')
    )
    has_garbled_text: bool = Field(
        default=False,
        description=t('analysis.multimodal_review.whether_chinese_text_is_garbled_in_the'),
    )
    chart_comparisons: list[ChartComparisonModel] = Field(
        description=t('analysis.multimodal_review.one_comparison_for_every_chart_id_in')
    )
    missing_charts: list[str] = Field(
        description=t('analysis.multimodal_review.chart_id_values_required_by_the_design')
    )
    extra_charts: list[str] = Field(
        description=t('analysis.multimodal_review.charts_visible_in_the_screenshot_but_absent'),
        default_factory=list,
    )
    fix_instructions: str = Field(
        description=t('analysis.multimodal_review.specific_fixes_citing_chart_id_and_column')
    )

    # ★ overall_score 的小数兜底：它虽已降级为纯观测值（不参与判定），
    #   但**类型不合仍会让整个 with_structured_output 抛异常** → 本节点降级放行。
    #   "这个字段不重要"≠"这个字段炸了不要紧"。同 review_expert.score
    #   （2026-09-01 真机 22ea00cd），判据见 tools/llm_coerce.py。
    @field_validator("overall_score", mode="before")
    @classmethod
    def _coerce_score(cls, v):
        return coerce_int(v, default=0)


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('multimodal_review', 'system')

_USER_PROMPT_TEMPLATE = load_prompt('multimodal_review', 'user')


def _format_charts_for_prompt(layout_plan: LayoutPlan) -> str:
    lines = []
    for c in layout_plan.get("charts", []):
        lines.append(
            t('analysis.multimodal_review.type_title_x_y_position', v1=c['chart_id'], v2=c['chart_type'], v3=c['title'], v4=c['x_column'], v5=c['y_column'], v6=c['position'])
        )
    return "\n".join(lines) if lines else t('analysis.multimodal_review.no_chart_specifications')


# ============================================================
# 降级默认值
# ============================================================

def _default_pass_result(layout_plan: LayoutPlan) -> ComparisonResult:
    """LLM 不可用时的保守降级：强制通过，不阻塞流程"""
    return ComparisonResult(
        passed=True,
        overall_score=0,
        chart_comparisons=[],
        missing_charts=[],
        extra_charts=[],
        fix_instructions=t('analysis.multimodal_review.multimodal_review_degraded_review_skipped'),
        has_garbled_text=False,
        llm_passed=True,
        verdict_reasons=[],
        evidence_incomplete=False,
    )


# ============================================================
# 结论推导（确定性，不取 LLM 自报的 passed）
# ============================================================

def derive_verdict(result: ComparisonResultModel, layout_plan: LayoutPlan) -> dict:
    """从逐图字段**推导**通过与否，不用 LLM 自报的 passed，也不看 overall_score。

    Returns:
        {"passed": bool, "missing_charts": [...], "type_mismatch": [...],
         "retry_targets": [...], "verdict_reasons": [...],
         "evidence_incomplete": bool}

    ★ 为什么要推导（2026-08-27 真机 75878d5f，文档第八节待办）：
      `_SYSTEM_PROMPT` 列的通过标准是三条**硬指标**（图在不在/类型对不对/有没有乱码），
      而 `overall_score` 原先没有任何评分标准 → LLM 拿"设计美观度"自由心证打分，
      产出过 `passed=False + missing=[]` 这种**自相矛盾**的结果
      （按它自己列的三条，图全在、类型对、无乱码，本该 passed=True）。
      改 prompt 只是"请你别这样"，模型下次照样能这样；判据落在代码里才是确定的。
      同 `ReviewVerdictModel` 那个"在模型层兜而不是改 prompt"的形态。

    ★ overall_score 保留但降级为纯观测值：给它补评分标准 = 让这个节点开始
      "评设计质量"，与 review_expert 职责重叠（那才是看业务符合度的地方）。

    ★ 幻觉 chart_id 一律丢掉：`_calc_retry_stages` 对认不出的 id 会**兜底重做全部
      viz 段**，而"LLM 编了个 chart_99"和"真缺一张图"在那个兜底里长得一样。
      过滤在这里做一次，下游拿到的 id 保证都在 layout_plan 里。
    """
    expected = [c["chart_id"] for c in (layout_plan.get("charts") or [])]
    expected_set = set(expected)

    seen: dict[str, ChartComparisonModel] = {}
    for c in result.chart_comparisons:
        if c.chart_id in expected_set and c.chart_id not in seen:
            seen[c.chart_id] = c

    # 逐图硬标准
    not_found = [cid for cid in expected
                 if cid in seen and not seen[cid].found]
    type_mismatch = [cid for cid in expected
                     if cid in seen and seen[cid].found and not seen[cid].type_match]
    # LLM 另填的 missing_charts 也算，但只认 layout_plan 里存在的 id
    llm_missing = [cid for cid in expected
                   if cid in set(result.missing_charts) and cid not in not_found]

    missing = [cid for cid in expected if cid in set(not_found) | set(llm_missing)]
    retry = [cid for cid in expected if cid in set(missing) | set(type_mismatch)]

    # ★ 漏报 ≠ 缺图：LLM 少填一条对比，是**证据缺口**，不能当"这张图没了"。
    #   同 review_evidence_gap 的教训（证据不足≠有问题），也同 5a 的
    #   `parse_failed_count` 拒绝比较 —— 拿缺口当结论会凭空造出问题。
    #   缺口不影响已明确报出问题的那些图（它们仍是可定位的修复目标）。
    unreported = [cid for cid in expected if cid not in seen]

    reasons: list[str] = []
    if missing:
        reasons.append(t('analysis.multimodal_review.charts_missing_from_the_screenshot', v1=missing))
    if type_mismatch:
        reasons.append(t('analysis.multimodal_review.chart_types_do_not_match_the_design', v1=type_mismatch))
    if result.has_garbled_text:
        reasons.append(t('analysis.multimodal_review.screenshot_contains_garbled_chinese_text'))
    if unreported:
        reasons.append(t('analysis.multimodal_review.llm_provided_no_comparison_for_these_charts', v1=unreported))

    # 通过 = 三条硬标准全过。证据缺口不算不通过。
    passed = not retry and not result.has_garbled_text

    return {"passed": passed, "missing_charts": missing,
            "type_mismatch": type_mismatch, "retry_targets": retry,
            "verdict_reasons": reasons, "evidence_incomplete": bool(unreported)}


# ============================================================
# 回退阶段计算
# ============================================================

def _calc_retry_stages(
    missing_chart_ids: list[str],
    layout_plan: LayoutPlan,
    current_plan: list[str],
) -> tuple[list[str], int]:
    """根据 missing_charts 计算需要重新生成的 Skill 阶段和回退 index。

    返回 (failed_skills, first_failed_index_in_plan)
    """
    chart_map = {c["chart_id"]: c for c in layout_plan.get("charts", [])}
    failed_skills: list[str] = []
    for cid in missing_chart_ids:
        chart = chart_map.get(cid)
        if not chart:
            continue
        skill = chart.get("skill_hint") or CHART_TO_SKILL.get(chart.get("chart_type", ""))
        if skill and skill not in failed_skills:
            failed_skills.append(skill)

    if not failed_skills:
        # 兜底：重新生成所有 viz 阶段。
        # ★ 这个兜底只该接"确实缺图、但那些 chart_id 对不上任何 skill_hint"。
        #   它原先还吞掉了两种不该进来的输入：
        #     ① missing=[]（没缺图）—— 已由节点里的 `if not missing` 守卫拦在上游
        #     ② LLM 编出来的 chart_id（不在 layout_plan 里）—— 已由 derive_verdict 过滤
        #   这两种情况在这里都长得一样（chart_map 查不到 → failed_skills 空 → 全量重做），
        #   所以必须在**进来之前**分开，进了这个分支就无从区分了。
        failed_skills = [s for s in current_plan if s.startswith("viz_")]

    # 找到 plan 中第一个失败阶段的 index
    first_idx = len(current_plan)
    for skill in failed_skills:
        if skill in current_plan:
            idx = current_plan.index(skill)
            first_idx = min(first_idx, idx)

    return failed_skills, first_idx


# ============================================================
# 节点工厂
# ============================================================

def create_multimodal_review_node(
    vision_base_url: str,
    vision_api_key: str,
    vision_model: str,
):
    """返回可挂到主管图的多模态审查节点函数。

    节点签名：(state: dict) -> dict
    读取：state["screenshots"]、state["layout_plan"]、state["analysis_plan"]
    写入：state["review_comparison"]、state["visual_review_passed"]
          失败时额外写入：state["analysis_plan"]（回退到失败阶段）、state["streamlit_code"]（清空 viz 段）
    """
    if not (vision_base_url and vision_api_key and vision_model):
        # 未配置视觉模型，返回空操作节点
        logger.warning("multimodal_review: 视觉模型未配置，节点将直接通过")

        def _noop_node(state: dict) -> dict:
            return {"visual_review_passed": True, "review_comparison": {}}

        return _noop_node

    # ★ 不设 max_tokens（2026-09-26，同 infra/visual_reviewer.py）：
    #   输出上限交给模型服务商的默认值。我们自己封的数字（先 1000 后 4000）
    #   对推理模型是思考和正文共用的一笔预算，封小了正文被截成空串。
    llm = ChatOpenAI(
        base_url=vision_base_url,
        api_key=vision_api_key,
        model=vision_model,
        temperature=0.1,
        timeout=180,
    ).with_structured_output(ComparisonResultModel, method="function_calling", tool_choice="auto")

    def multimodal_review_node(state: dict) -> dict:
        writer = get_stream_writer()
        layout_plan: LayoutPlan | None = state.get("layout_plan")
        screenshots: dict = state.get("screenshots", {})
        analysis_plan: list[str] = state.get("analysis_plan", [])
        review_retry: int = state.get("multimodal_review_retry", 0)

        # 无布局方案 → 降级跳过（simple 路径无 custom layout）
        if not layout_plan or not layout_plan.get("charts"):
            logger.info("multimodal_review: 无 layout_plan，跳过审查")
            return {"visual_review_passed": True, "review_comparison": {}}

        # ---- ★★ 期望清单里剔掉"根本没画出来"的图（2026-09-14 真机 88c41b06）----
        #   现象：chart_03 的 y_column='信用评分' 是 object 类型，逃生口判定
        #   **合理不画**（unrealizable）；截图里本来就没有它，
        #   而本节点仍拿 layout_plan 的全部 6 张当 design_charts 去核对
        #   → "截图中缺失图表: ['chart_03']" → 判 passed=False → 白烧一轮重做。
        #   ⇒ 系统正确地拒绝画一张画不了的图，却因此被自己的评审扣分。
        #   ★ 判据与 chart_insights 完全一致（success 且非 unrealizable）——
        #     那边早就在跳过这类图了（日志"跳过未画出的图"），本节点漏了同一处理，
        #     同 skill_upgrade 排除 unrealizable 是同一类问题的第三处（铁律 16）。
        #   ⚠ 只在 chart_results 有内容时收窄：空列表意味着"还没开始画"，
        #     那时收窄会把期望清单清空 → 无图可核 → 评审形同虚设。
        _chart_results = state.get("chart_results") or []
        if _chart_results:
            _drawn = {c["chart_id"] for c in _chart_results
                      if c.get("chart_id") and c.get("success")
                      and not c.get("unrealizable")}
            _all_ids = [c["chart_id"] for c in layout_plan.get("charts", [])]
            _excluded = [cid for cid in _all_ids if cid not in _drawn]
            if _excluded:
                layout_plan = {**layout_plan,
                               "charts": [c for c in layout_plan["charts"]
                                          if c["chart_id"] in _drawn]}
                logger.info(
                    f"multimodal_review: 期望清单剔掉未画出的图 {_excluded}"
                    f"（unrealizable 或生成失败，截图里本来就没有，"
                    f"核对它们只会白判一轮不通过）")
            # 一张都没画出来 → 没有可核对的对象，交给上游的"成功图表 N/M"去判
            if not layout_plan.get("charts"):
                logger.warning("multimodal_review: 没有任何画出来的图，跳过审查")
                return {"visual_review_passed": True, "review_comparison": {}}

        # 取最后一张截图（最完整）
        screenshot_b64 = None
        viz_stages = [s for s in analysis_plan if s.startswith("viz_")]
        for stage in reversed(viz_stages):
            if stage in screenshots:
                screenshot_b64 = screenshots[stage]
                break
        if not screenshot_b64 and screenshots:
            screenshot_b64 = list(screenshots.values())[-1]

        if not screenshot_b64:
            logger.warning("multimodal_review: 无截图，跳过审查")
            return {"visual_review_passed": True, "review_comparison": {}}

        writer({"type": "progress", "message": t('analysis.multimodal_review.comparing_the_dashboard_with_the_design')})

        user_prompt = _USER_PROMPT_TEMPLATE.format(
            page_title=layout_plan.get("page_title", ""),
            layout_type=layout_plan.get("layout_type", ""),
            design_rationale=layout_plan.get("design_rationale", "")[:400],
            charts_json=_format_charts_for_prompt(layout_plan),
        )

        try:
            result: ComparisonResultModel = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=[
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {
                        "url": f"data:image/png;base64,{screenshot_b64}"
                    }},
                ]),
            ])

            # ★★ 结果可能是 None（2026-09-04 真机 707734f5，连续两轮）：
            #   `with_structured_output` **不总是抛异常** —— 上游没吐出 tool_call 时
            #   它安静地返回 None。原先直接 `result.chart_comparisons`，
            #   于是报 `'NoneType' object has no attribute 'chart_comparisons'`
            #   被外层 except 兜成"LLM 调用失败，降级通过" ——
            #   **降级放行了两轮，那两轮的多模态判据完全没生效**，
            #   而日志长得像普通的 LLM 故障。
            #   ⇒ 这是 llm_coerce 那类坑的**第三种形态**：
            #     ① 字段类型不对（strengths str→list）
            #     ② 数值不合 schema（score=8.5）
            #     ③ **整个结果为 None** ← 本次
            #     前两种都在"字段级"补兜底，这一种要在**结果级**判。
            #   显式判 + 单独的日志措辞，别让它和真异常混在一条里。
            if result is None:
                raise ValueError(
                    t('analysis.chart_insights.structured_output_returned_none_no_upstream_tool'))

            # ★ passed / missing_charts 取**推导值**而非 LLM 自报（见 derive_verdict）
            v = derive_verdict(result, layout_plan)
            if v["passed"] != result.passed:
                # 分歧本身值得看见：LLM 自报与硬标准推导不一致，多半是它在
                # 拿美观度打分。只记录不干预，判定一律以推导为准。
                logger.warning(
                    f"multimodal_review: LLM 自报 passed={result.passed} "
                    f"score={result.overall_score}，硬标准推导 passed={v['passed']}"
                    f"（理由: {v['verdict_reasons'] or '三条硬标准全过'}）—— 以推导为准"
                )
            comparison = ComparisonResult(
                passed=v["passed"],
                overall_score=result.overall_score,
                chart_comparisons=[
                    ChartComparison(
                        chart_id=c.chart_id,
                        expected_type=c.expected_type,
                        found=c.found,
                        type_match=c.type_match,
                        position_match=c.position_match,
                        issues=c.issues,
                    )
                    for c in result.chart_comparisons
                ],
                # 推导后的 missing 已剔除幻觉 id；类型不符的图也要重做，
                # 所以回退目标用 retry_targets（missing ∪ type_mismatch）。
                missing_charts=v["retry_targets"],
                extra_charts=result.extra_charts,
                fix_instructions=result.fix_instructions,
                has_garbled_text=result.has_garbled_text,
                llm_passed=result.passed,
                verdict_reasons=v["verdict_reasons"],
                evidence_incomplete=v["evidence_incomplete"],
            )

        except Exception as e:
            # ★ 降级**放行**是有代价的：这一轮"图在不在"根本没被检查过，
            #   而下游只看到 passed=True。所以日志要说清"没被检查"这件事，
            #   而不只是"LLM 挂了"—— 8-20 那轮就是靠"通过"字样瞒过去的。
            logger.warning(f"multimodal_review LLM 调用失败，本轮未做图表核对、"
                           f"降级放行（下游拿到的 passed=True 不代表图都在）: {e}")
            writer({"type": "progress", "message": t('analysis.multimodal_review.multimodal_review_could_not_run_model_unavailable')})
            comparison = _default_pass_result(layout_plan)

        passed = comparison["passed"]
        score = comparison["overall_score"]
        missing = comparison["missing_charts"]
        reasons = comparison.get("verdict_reasons") or []

        # score 仍照旧发给前端（评审卡片在用），但它现在明确是观测值：
        # passed 由 reasons 决定，两者不再互相解释。
        writer({"type": "design_review", "passed": passed,
                "missing_charts": missing, "score": score,
                "reasons": reasons})

        if passed:
            logger.info(f"multimodal_review: 通过（三条硬标准全过，观测评分 score={score}）")
            writer({"type": "progress",
                    "message": t('analysis.multimodal_review.dashboard_design_review_passed_all_charts_present', v1=score)})
            return {
                "visual_review_passed": True,
                "review_comparison": comparison,
                "multimodal_review_retry": review_retry,
            }

        # --- 未通过 ---
        logger.warning(
            f"multimodal_review: 未通过（理由: {reasons}），"
            f"missing={missing}, retry={review_retry}, 观测评分 score={score}"
        )
        writer({
            "type": "error",
            "message": t('analysis.multimodal_review.design_review_failed', v1=t('analysis.text.semicolon').join(reasons) or t('analysis.multimodal_review.missing_charts', v1=missing)),
        })

        # 超限 → 强制通过，记录 warning
        if review_retry >= 1:
            logger.warning("multimodal_review: 重试超限，强制通过")
            writer({"type": "progress", "message": t('analysis.multimodal_review.design_review_retry_limit_reached_accepting_the')})
            return {
                "visual_review_passed": True,
                "review_comparison": comparison,
                "multimodal_review_retry": review_retry,
            }

        # ★ missing 为空 → **不做破坏性回退**（2026-08-27 真机 75878d5f）：
        #   那轮是 score=7 未达门槛但 missing=[]（一张图都没缺，纯粹是评分低）。
        #   `_calc_retry_stages` 的兜底本意是"缺图但对不上 skill_hint"，
        #   可它写成"failed_skills 为空 → 重做所有 viz 段"，于是把
        #   "没缺图、只是分数低"也吞进同一分支 → 6 张图全判要重跑、
        #   streamlit_code 的 viz 段被整体清空。
        #   那轮侥幸没损失（外层评审随后给 9 分放行、清空后的 state 没再被用到），
        #   但只要外层评审判回 analysis/skill，就会白烧一整轮六张图的生成。
        #   本节点的职责是"图在不在"（判据是 design_charts 逐一 found=true）——
        #   没缺图就没有它能定位的修复目标，该把判断交给外层评审（它看的是业务符合度），
        #   而不是拿一个自己也定位不到的问题去清掉全部产物。
        #
        #   2026-09-01 起 passed 改为确定性推导，"分数低但图全"已不会再走到这里
        #   （score 不再参与判定）。**这条守卫仍然留着**，因为它现在兜的是另一种
        #   同形状的情况：唯一不通过理由是"整页乱码"时 retry_targets 为空 ——
        #   乱码是字体/渲染层面的问题，重做某个 viz 段修不了它，同样没有定位目标。
        #   ⇒ 守卫的判据是"有没有可定位的修复目标"，不是"分数高不高"，
        #     所以换掉判定方式后它照样成立。
        if not missing:
            logger.warning(
                f"multimodal_review: 未通过但无可定位的修复目标（理由: {reasons}），"
                f"不做回退、交由交付评审判断（避免无目标地重跑全部 viz 段）"
            )
            writer({"type": "progress",
                    "message": t('analysis.multimodal_review.design_review_found_issues_but_could_not')})
            return {
                # 这里不置 False：置 False 也会被随后的 review_expert 覆写，
                # 但会顺带把破坏性回退字段一起写进 state，得不偿失。
                "visual_review_passed": True,
                "review_comparison": comparison,
                "multimodal_review_retry": review_retry,
            }

        # 计算需要回退的阶段
        failed_skills, first_idx = _calc_retry_stages(missing, layout_plan, analysis_plan)
        logger.info(f"multimodal_review: 回退阶段 failed_skills={failed_skills}, idx={first_idx}")

        # 清空失败阶段的 streamlit_code
        streamlit_code = dict(state.get("streamlit_code", {}))
        for skill in failed_skills:
            streamlit_code.pop(skill, None)

        return {
            "visual_review_passed": False,
            "review_comparison": comparison,
            "multimodal_review_retry": review_retry + 1,
            # 回退：将 current_stage_index 重置到第一个失败阶段
            "current_stage_index": first_idx,
            "streamlit_code": streamlit_code,
            "check_errors": [
                t('analysis.multimodal_review.multimodal_review_failed_regenerate_fix_instructions', v1=failed_skills, v2=comparison['fix_instructions'][:300])
            ],
        }

    return multimodal_review_node
