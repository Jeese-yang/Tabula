"""外评审二选一中断 —— 让用户拍板"往哪个方向重做"，并把他的意见变成具体改法。

设计见 docs_开发日志/9.10开发流程.txt。这里只记落地时定下的判据。

═══════════════════════════════════════════════════════════════════════
为什么要有这个中断
═══════════════════════════════════════════════════════════════════════
  review_expert 判不合格后从 5 个 target 里选一个，**LLM 单方面决定**。
  其中 `skill`（重写图表技能）至今零真机证据：它靠纯语义判断
  （"这张图选型明显不对"），没有 ui_design 那样的确定性指标（duplicate_pairs）
  兜底。造过两版针对性数据想诱导评审选它，两次都被选中了别的路径
  —— 且那两次都是**合理**选择，不是数据没设计好，是 skill 的降级路径太多、堵不完。
  ⇒ 把决定权交还用户：target ∈ {skill, ui_design} 时弹二选一，
    用户点哪个走哪个。skill 路径终于能被人工点中触发。

═══════════════════════════════════════════════════════════════════════
为什么拆成两个节点（而不是插在 review_expert_node 里）
═══════════════════════════════════════════════════════════════════════
  ★ 硬约束：LangGraph 里含 `interrupt()` 的节点在 resume 时**从函数头部重跑**，
    interrupt() 返回注入的答复。所以 interrupt **之前**的副作用会执行两次。
    `review_expert_node` 在算出 target 之前做了三件有副作用的事：
      ① 调评审 LLM（可能带视觉）—— 重复计费，且**第二次可能给出不同的 verdict**，
         于是用户刚选的 target 和新算出来的对不上（比多花钱严重得多）
      ② `_record_skill_trials` 往**生产账本** `v3/skills/_trials.json` 写记录
         —— 那是合并门槛的唯一数据源，重复写会污染判据
      ③ `await stream_think` —— 前端思考气泡会重放一遍（前端已踩过这个坑）
    这不是风格选择。项目里 mining（mining_insight / confirm_target）与
    script（script_intake / confirm_spec）都是这么拆的，照抄。

  ★ 三个节点各干一件事：
      review_expert      评审出 target/reason/suggestion（本文件不动它）
      review_choice      **只有** interrupt：摊出二选一 + 收 feedback（同步函数）
      refine_directive   用户定的 target + 他的意见 → 想一遍具体改法（async，可 think）

  ★ 为什么 review_choice 必须是**同步**函数：它是全项目第一个可能出现在
    async 节点里的 interrupt。LangGraph 1.1.3 文档说 async 节点里同步调
    interrupt() 可行，但本项目零先例（现有 5 处 interrupt 全在同步节点里）。
    拆开后这个未知就不需要验证了 —— 不确定的事能绕开就绕开，别拿它当赌注。

═══════════════════════════════════════════════════════════════════════
refine_directive 的边界：**只能改 suggestion，不许改 target**
═══════════════════════════════════════════════════════════════════════
  用户已经拍板了方向，这一步的职责只是"把他的话翻译成给下游节点的具体改法"。
  若允许它改 target，就会出现"用户点了 skill，后端再想一遍改成了 accept"
  —— 那这个中断就白弹了，比不弹更糟（用户以为自己做了决定）。
  ⇒ target 由确定性代码写回，LLM 的输出只进 suggestion。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.types import interrupt
from loguru import logger
from pydantic import BaseModel, Field

from ...infra.streaming import stream_think


# 二选一的两个合法目标。**刻意只做这两个**：
# analysis / planning / accept 三个都缺"清晰的对立选项"
# （accept 语义上是"放弃"，planning/accept 又缺真机证据撑不起选项文案），
# 硬凑成多选一只会让中断变啰嗦。等这三个也攒够证据再考虑扩展。
CHOICE_TARGETS = ("skill", "ui_design")

_LABEL = {
    "skill": t('analysis.review_choice.rebuild_this_chart_s_chart_skill'),
    "ui_design": t('analysis.review_choice.redesign_the_entire_dashboard_layout'),
}

# 第二项（非推荐项）的固定文案。
# ★ 理由留空是刻意的：review_expert 只被要求评估**它推荐的那个** target，
#   硬要它给"如果换成另一个会怎样"的理由，容易编出经不起推敲的假理由
#   （同 review_evidence_gap 那条老教训：编造的问题比证据不足更坏）。
_ALT_REASON = ""


def _safe_writer():
    """LangGraph 上下文内返回真实 writer，上下文外返回 no-op（供直接调节点的自测用）。"""
    try:
        from langgraph.config import get_stream_writer
        return get_stream_writer()
    except Exception:  # noqa: BLE001
        return lambda *a, **k: None


def _is_echo(feedback: str, shown: list[str]) -> bool:
    """feedback 是否只是把我们展示给用户的文字**回显**了一遍。

    ★ 为什么要挡（2026-09-12）：中断 payload 里带了 `reason` / `issues`，
      而前端很可能把推荐理由**预填进意见输入框**（"把理由摊出来让他改"是很自然的
      UI 做法）。用户一个字没动就换方向提交 ⇒ 前端把那段理由当 feedback 发回来。
      后端只看"非空"是**分不出**这是用户写的还是我们自己回显的。
      后果：白调一次 LLM，且 prompt 里会写"用户补充的意见：<刚给他看的那段理由>"，
      LLM 可能把它当成一条独立诉求再强调一遍。

    ⚠ 只判"整段等于展示过的某段"（去空白后逐段比），**不做模糊匹配**：
      用户完全可能引用我们的原话再补一句（"你说布局不对，那就改成两栏"），
      那是真意见，掐掉就是丢用户输入 —— 宁可漏判（多一次调用）也不能误判。
    """
    f = "".join((feedback or "").split())
    if not f:
        return False
    return any(f == "".join((s or "").split()) for s in shown if s)


def resolve_choice(answer, recommended: str, shown: list[str] | None = None) -> tuple[str, str]:
    """把 resume 注入的 answer 归一成 (target, feedback)。

    容错口径与 confirm_requirement / missing_target 一致 —— **一律不报错、不重新问**，
    认不出就当"确认推荐方案"。理由：这一步的作用是让用户有机会介入，
    而不是给他设一道必须答对的题；答不明白时按 LLM 的推荐走，等于回到改动前的行为。

      {"action":"confirm"}                      → (recommended, "")
      {"action":"pick","target":"ui_design"}    → ("ui_design", "")
      {"action":"pick","target":"胡说"}          → (recommended, "")   ← 跑偏值归 confirm
      两种都可带 {"feedback":"..."}              → (…, "用户的话")
      裸字符串 "先把重复的图去掉"                 → (recommended, "先把重复的图去掉")
      "" / None / {}                            → (recommended, "")
      前端 20 秒倒计时到点自动发                  → 同 confirm（后端不感知"超时"，见模块头）

    ★ 裸字符串当 feedback 而非 target：用户手打的自然语言几乎不可能正好等于
      `skill`/`ui_design` 这两个内部枚举名，当 target 解析必然全部落到兜底、
      把他真正说的话丢掉。（同 confirm_requirement 的处置。）
    """
    if answer is None:
        return recommended, ""
    _shown = shown or []
    if isinstance(answer, str):
        s = answer.strip()
        if s == "" or s.lower() == "confirm":
            return recommended, ""
        if s in CHOICE_TARGETS:          # 前端也可能直接回传枚举值
            return s, ""
        return recommended, ("" if _is_echo(s, _shown) else s)
    if isinstance(answer, dict):
        fb = (answer.get("feedback") or answer.get("message") or "").strip()
        if _is_echo(fb, _shown):
            logger.info("review_choice: feedback 与展示给用户的文字完全一致，"
                        "按'未填写意见'处理（疑似前端预填回显）")
            fb = ""
        picked = (answer.get("target") or answer.get("value") or "").strip()
        if picked in CHOICE_TARGETS:
            return picked, fb
        return recommended, fb
    return recommended, ""


def create_review_choice_node():
    """返回二选一中断节点（无 LLM、无 think，纯交互）。

    节点签名：(state: dict) -> dict
    读取：state["supervisor_directive"]、state["visual_review_passed"]
    写入：state["supervisor_directive"]（target 换成用户选的）、
          state["review_choice_feedback"]（用户的补充意见，供 refine 用）、
          state["review_choice_round"]（已问过用户的那一轮 review_retry，防重复中断）

    ★ 本节点刻意【不做任何昂贵操作】：含 interrupt 的节点 resume 时从头重跑，
      放什么进来就重复执行什么。这里只有读 state + interrupt + 写 state。
    """

    def review_choice_node(state: dict) -> dict:
        writer = _safe_writer()
        directive: dict = state.get("supervisor_directive") or {}
        target = directive.get("target", "")

        # 评审通过 → 没有"要不要重做"这回事，直接过（本节点在通过路径上不该被走到，
        # 但图上它在 review_expert 之后，加这道判断比依赖路由不出错更稳）
        if state.get("visual_review_passed", True):
            return {}

        # 不在二选一范围内（analysis / planning / accept）→ 原样透传，不打扰用户。
        # ★ 这是本次改动的**最关键判据**：其余三个 target 的行为必须与改动前一模一样。
        if target not in CHOICE_TARGETS:
            logger.info(f"review_choice: target={target} 不在二选一范围，不中断，原样分派")
            return {}

        # 本轮已经问过了 → 不重复问。
        # ★ 按**轮次**判而不是布尔标记：MAX_REVIEW_RETRY=2 时评审可判两轮不合格，
        #   用 bool 会让第二轮不再问用户（第一轮置 True 后再也回不去），
        #   等于第二轮悄悄退回"LLM 单方面决定"—— 正是本次改动要消除的行为。
        # review_expert 在写 directive 的同时把 review_retry 递增了，所以这里读到的
        # 是"本轮的编号"；同一轮内因回边二次经过本节点时该值不变 → 不重复中断。
        _round = state.get("review_retry", 0)
        if state.get("review_choice_round", -1) == _round:
            logger.info(f"review_choice: 第 {_round} 轮已问过用户，不重复中断")
            return {}

        alt = next(t for t in CHOICE_TARGETS if t != target)
        # 推荐项排第一。reason 用 review_expert **已经算出来的**字段，不另调 LLM。
        options = [
            {"value": target, "label": _LABEL[target], "recommended": True,
             "reason": (directive.get("reason") or "").strip()
                       or (directive.get("suggestion") or "").strip()},
            {"value": alt, "label": _LABEL[alt], "recommended": False,
             "reason": _ALT_REASON},
        ]
        question = (
            t('analysis.review_choice.i_judged_this_delivery_below_the_threshold', v1=_LABEL[target], v2=_LABEL[alt])
        )

        _cmp: dict = state.get("review_comparison") or {}
        _p_issues = (_cmp.get("issues") or [])[:3]

        # interrupt 在此暂停，等 /route resume 分支通过 Command(resume=...) 注入答复
        answer = interrupt({
            "kind": "review_choice",
            "question": question,
            "options": options,
            # 让用户看到判定依据（分数 + 问题清单），否则他无从判断该选哪个
            "score": _cmp.get("score", 0),
            "pass_score": _cmp.get("pass_score", 0),
            "issues": _p_issues,
        })

        # 把"展示给用户看过的文字"一并传进去，用于识别前端预填回显（见 _is_echo）。
        # 判据取自**本次 payload 里真的发出去的那些字段**，不是凭想象列举。
        _shown = [o.get("reason") or "" for o in options] + \
                 [question] + list(_p_issues)
        chosen, feedback = resolve_choice(answer, target, _shown)
        logger.info(f"review_choice: 用户选定 {chosen}（推荐={target}）"
                    f"{'，附意见: ' + feedback[:60] if feedback else '，无补充意见'}")
        writer({"type": "progress",
                "message": t('analysis.review_choice.continuing_with_your_choice', v1=_LABEL[chosen])})

        return {
            "supervisor_directive": {**directive, "target": chosen},
            "review_choice_feedback": feedback,
            "review_choice_round": _round,
        }

    return review_choice_node


# ============================================================
# refine_directive：把用户的意见想成具体改法
# ============================================================

class RefinedSuggestionModel(BaseModel):
    """结合用户意见重新组织的改进指令。

    ★ **刻意不含 target 字段**：方向已由用户拍板，这一步只负责把他的话
      翻译成给下游节点的具体改法。见模块头"refine_directive 的边界"。
    """
    suggestion: str = Field(
        description=t('analysis.review_choice.specific_instructions_for_the_rework_stage_turn')
    )
    reasoning: str = Field(
        description=t('analysis.review_choice.how_you_interpreted_this_rework_in_light')
    )


_REFINE_SYSTEM_PROMPT = load_prompt('refine_directive', 'system')

_REFINE_USER_TEMPLATE = load_prompt('refine_directive', 'user')

_TARGET_CN = {
    "skill": t('analysis.review_choice.rebuild_chart_skills'),
    "ui_design": t('analysis.review_choice.redesign_the_layout'),
}


def create_refine_directive_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回"结合用户意见重想改法"的节点。

    节点签名：async (state: dict) -> dict
    读取：state["supervisor_directive"]（target 已是用户选定的）、
          state["review_choice_feedback"]、state["review_comparison"]、
          state["chart_metrics"]、state["user_intent"]
    写入：state["supervisor_directive"].suggestion（**只改这一个字段**）

    async：为了用 stream_think 把"我怎么结合你的意见"讲给用户听。
    本节点在 interrupt **之后**，不会被 resume 重放，可以安全地调 LLM + think。

    ★ 无 feedback 时**不调 LLM**：用户点了"就按你说的来"，原 suggestion 已经够用，
      再想一遍纯属多花一次调用、还可能把原本准确的建议改糊。
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.2,
    ).with_structured_output(RefinedSuggestionModel,
                             method="function_calling", tool_choice="auto")

    async def refine_directive_node(state: dict) -> dict:
        writer = _safe_writer()
        directive: dict = state.get("supervisor_directive") or {}
        chosen = directive.get("target", "")
        feedback = (state.get("review_choice_feedback") or "").strip()

        # 不在二选一范围（analysis/planning/accept）→ 与改动前完全一致，什么都不做
        if chosen not in CHOICE_TARGETS:
            return {}

        comparison: dict = state.get("review_comparison") or {}
        # 原推荐方向：用户可能改了选择，这里要如实告诉 LLM"你原本推荐的是另一个"
        orig_target = comparison.get("target", chosen)
        switched = orig_target != chosen

        # ★★ 2026-09-11 真机 4c949ec2 修：跳过条件原本只看 `not feedback`，
        #   隐含假设"没写意见 = 认同方向"。但用户**改了方向**时这个假设不成立：
        #   实测评审推荐 ui_design、reason 讲的是"布局没按 Tabs 编排、KPI 位置不符"，
        #   用户改选 skill 后这句话被原样当成 `upgrade_suggestion` 喂给了
        #   viz_trend 的升级 —— 单张折线图的模板管不了整盘布局，
        #   于是 viz_trend_v4 是"照着一条不相干的建议改出来的"（与基座几乎无差别）。
        #   ⇒ 只要方向被改过，就得把"原本针对 A 的意见"翻译成"针对 B 该怎么改"，
        #     即便用户一个字都没写。
        #   ★ 三种情形的开销：认同方向且无意见 → 0 次调用（最常见，保持省）；
        #     写了意见 → 1 次；改了方向 → 1 次。
        if not feedback and not switched:
            logger.info(f"refine_directive: 用户认同推荐方向且无补充意见，"
                        f"沿用原建议（target={chosen}）")
            return {}

        switched_note = (t('analysis.review_choice.the_user_did_not_adopt_your_recommendation', v1=_TARGET_CN.get(orig_target, orig_target))) if switched else ""

        # 图表证据：refine 要指名道姓地写"改哪张图哪个列"，光靠 issues 的散文不够。
        # 拿不到就如实写缺失（"证据不足 ≠ 有问题"铁律的两头都要守）。
        try:
            from ...tools.chart_evidence import (build_chart_evidence,
                                                format_evidence_for_review)
            _ev = build_chart_evidence(state.get("chart_results", []),
                                      state.get("data_profile"))
            evidence_text = format_evidence_for_review(
                _ev, state.get("chart_metrics") or {})
        except Exception as e:  # noqa: BLE001
            logger.warning(f"refine_directive: 图表证据解析失败（按证据缺失处理）: {e}")
            evidence_text = t('analysis.review_choice.chart_evidence_parsing_failed_this_is_missing')

        # 播报要分清两种触发原因，否则用户会看到"正在结合你的意见"而他并没写意见
        writer({"type": "progress",
                "message": (t('analysis.review_choice.revising_the_improvement_plan_based_on_your') if feedback
                            else t('analysis.review_choice.you_changed_the_rework_direction_revising_the'))})

        try:
            result: RefinedSuggestionModel = await llm.ainvoke([
                SystemMessage(content=_REFINE_SYSTEM_PROMPT),
                HumanMessage(content=_REFINE_USER_TEMPLATE.format(
                    user_intent=state.get("user_intent") or t('analysis.chart_insights.general_data_analysis'),
                    score=comparison.get("score", 0),
                    pass_score=comparison.get("pass_score", 0),
                    issues=t('analysis.text.semicolon').join(comparison.get("issues") or []) or t('analysis.chart_insights.none'),
                    orig_target_cn=_TARGET_CN.get(orig_target, orig_target),
                    orig_suggestion=(comparison.get("suggestion")
                                     or directive.get("suggestion") or t('analysis.chart_insights.none')),
                    chosen_target_cn=_TARGET_CN.get(chosen, chosen),
                    switched_note=switched_note,
                    # ★ 空 feedback 要如实说"没写"，不能留空字符串：
                    #   模板里那行会变成"用户补充的意见："后面什么都没有，
                    #   LLM 容易把它当成"意见丢失了"而去猜用户想说什么。
                    #   （同"证据不足 ≠ 有问题"：没写意见就是没写，不是有个隐含要求。）
                    feedback=(feedback or t('analysis.review_choice.the_user_provided_no_additional_feedback_they')),
                    chart_evidence=evidence_text,
                )),
            ])
            # ★ 结构化输出可能安静返回 None（铁律 9：上游没吐 tool_call 时不抛异常）。
            #   不判的话下面 result.suggestion 直接 AttributeError 炸掉整个节点。
            if result is None:
                raise ValueError(t('analysis.review_choice.structured_output_returned_none_no_upstream_tool'))
        except Exception as e:  # noqa: BLE001
            # ★ 降级要说清"用户的意见没被消化过"（铁律 10：不能只说"依赖挂了"）。
            #   把 feedback 原样拼进 suggestion —— 消化不了至少不能丢掉，
            #   下游节点的 prompt 里仍能看到用户原话。
            logger.warning(f"refine_directive: LLM 不可用，降级"
                           f"（用户意见/换向**未经消化**）: {e}")
            _parts = [(directive.get("suggestion") or "").strip()]
            if feedback:
                _parts.append(t('analysis.review_choice.additional_user_feedback_not_reinterpreted_follow_it', v1=feedback))
            if switched:
                # ★ 换向时必须留痕：这条 suggestion 是针对**另一个方向**写的，
                #   执行环节不知道这件事就会照着不相干的建议改
                #   （真机 4c949ec2 的原始症状）。降级也要把这句话带上。
                _parts.append(
                    t('analysis.review_choice.note_the_suggestions_above_were_originally_written', v1=_TARGET_CN.get(orig_target, orig_target), v2=_TARGET_CN.get(chosen, chosen)))
            merged = "\n".join(p for p in _parts if p).strip()
            writer({"type": "progress",
                    "message": (t('analysis.review_choice.could_not_integrate_the_improvement_plan_forwarded')
                                if feedback else
                                t('analysis.review_choice.could_not_integrate_the_improvement_plan_continuing'))})
            return {"supervisor_directive": {**directive, "suggestion": merged}}

        await stream_think(writer, result.reasoning, stage="refine_directive")
        logger.info(f"refine_directive: 已结合用户意见重组指令（target={chosen}，"
                    f"{len(result.suggestion)} 字符）")
        writer({"type": "review_refined",
                "target": chosen,
                "switched": switched,
                "suggestion": result.suggestion[:500],
                "message": t('analysis.review_choice.adjusted_the_rework_plan_based_on_your', v1=_TARGET_CN.get(chosen, chosen))})

        # ★ 只改 suggestion。target 由确定性代码（review_choice）写定，
        #   LLM 碰不到它 —— 否则会出现"用户点了 skill，后端又改成 accept"。
        return {"supervisor_directive": {**directive,
                                         "suggestion": result.suggestion}}

    return refine_directive_node
