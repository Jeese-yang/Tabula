"""读图得结论 —— 给仪表盘每张图配一句"这张图说明了什么"。

【为什么需要（2026-08-26）】
在此之前，整条链路上**没有任何环节真正读过图**：
  · `multimodal_review` 只数图在不在（判据是 design_charts 逐一 found=true）
  · `visual_review`（子图内）只判代码质量
  · 报告节点 **压根不看图** —— REPORT_PROMPT_TEMPLATE 只吃
    data_profile / execution_history / dashboard_url，execution_history 是代码+stdout，
    所以报告里那些"销售额呈上升趋势"的句子全是**从代码逻辑推的**，不是看出来的。
真机佐证：某轮外层评审判 target=analysis，理由是"遗漏了对 chart_04 的分析、
结论建议过于笼统" —— 缺的正是这一环。

【产出与三个消费方】
产出 {chart_id: 结论文字}（**纯文字，不含代码**）：
  ① app.py 每张图下方的说明（infra/local_dashboard.py 组装时注入 st.caption）
  ② 报告（第一次拿到"图里看到了什么"这类素材）
  ③ review_expert 的"图文一致"判据（此前只有截图+报告两方，缺第三方对照）

【为什么不会引入幻觉（这是本模块的设计核心）】
LLM 只输出**纯文字**，`st.caption(...)` 那层代码外壳由 `_insight_line` 用 `!r` 生成。
LLM 的输出空间里因此不存在"写坏代码"这个失败模式 —— 它压根不产出可执行文本。
（对照反面做法：让 LLM 重写整段图表代码再插一句说明，那是拿语法正确性赌运气，
  而 LLM 只能全量重写、不能局部编辑，重写一次就多一次改坏原图的机会。）
剩下的真实风险只有"对不上号"：编一个不存在的 chart_id、或把结论安到错的图上。
前者靠**查表丢弃**（`_align_to_charts`，不猜不修）挡掉；后者无法完全消除，
但给足了每张图的用列证据做锚点，且看一眼截图就能发现，且不会让页面崩。

【实现方式：扩展节点，不新增子智能体】
沿用两条既有结论：script 侧砍 oneshot/tool 二分（少一个分支 = 少一半测试组合）、
ann_predict README §三（新功能优先加内核）。截图与用列证据都是**现成的**：
screenshots 在 analysis 结束时就齐了，用列清单来自 tools/chart_evidence。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.analysis_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field, field_validator


# ============================================================
# 结构化输出模型
# ============================================================

class ChartInsightModel(BaseModel):
    chart_id: str = Field(description=t('analysis.chart_insights.chart_id_must_come_strictly_from_the'))
    conclusion: str = Field(
        description=t('analysis.chart_insights.what_this_chart_tells_us_one_or')
    )

    @field_validator("chart_id", "conclusion", mode="before")
    @classmethod
    def _to_str(cls, v):
        """★ 同 ReviewVerdictModel 的教训（2026-08-19 真机）：
        deepseek/千问会把字段返回成 list 或数字，pydantic 直接拒收 →
        整个 with_structured_output 抛异常 → 本节点降级 → 结论一条都没有，
        而日志只有一行 WARNING。在模型层兜掉，比在 prompt 里祈求可靠。
        """
        if isinstance(v, (list, tuple)):
            return t('analysis.text.semicolon').join(str(x).strip() for x in v if str(x).strip())
        if v is None:
            return ""
        return str(v)


class ChartInsightsModel(BaseModel):
    insights: list[ChartInsightModel] = Field(
        description=t('analysis.chart_insights.one_conclusion_per_chart_id_in_the')
    )


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('chart_insights', 'system')

_USER_TEMPLATE = load_prompt('chart_insights', 'user')


# ============================================================
# 对齐与降级
# ============================================================

def _align_to_charts(raw: list, valid_ids: list[str]) -> dict:
    """把 LLM 返回的结论对齐到真实存在的 chart_id。

    ★ 查表丢弃，不猜不修：LLM 编出来的 viz_chart_07 直接扔掉。
      不做"猜它大概想说哪张图"这类修补 —— 猜错会把结论挂到错的图下面，
      而那正是"读图得结论"最不该出的错（呈现出去就是错误信息）。
    同一个 chart_id 出现多次时保留第一条（后来的多半是模型自我重复）。
    """
    # 允许 LLM 回 `viz_chart_01` 或 `chart_01` 任一写法 —— 这两个名字系统里都真实存在
    # （streamlit_code 的 key 带 viz_ 前缀，chart_results 的 chart_id 不带），
    # prompt 里给的是后者，但模型看到截图注释里的前者也很自然。
    # 归一到 valid_ids 的口径（即 chart_results 的口径），不因写法差异误杀真结论。
    canon = {c: c for c in valid_ids}
    for c in valid_ids:
        canon.setdefault(f"viz_{c}", c)
        if c.startswith("viz_"):
            canon.setdefault(c[4:], c)

    out: dict[str, str] = {}
    dropped: list[str] = []
    for item in raw or []:
        cid = (getattr(item, "chart_id", "") or "").strip()
        text = (getattr(item, "conclusion", "") or "").strip()
        if not cid or not text:
            continue
        real = canon.get(cid)
        if real is None:
            dropped.append(cid)
            continue
        out.setdefault(real, text)
    if dropped:
        logger.warning(f"chart_insights: 丢弃 {len(dropped)} 条对不上号的结论（"
                       f"LLM 给的 chart_id 不在清单里）: {dropped}")
    return out


def _charts_brief(chart_results: list[dict]) -> str:
    lines = []
    for c in chart_results or []:
        cid = c.get("chart_id", "")
        if not cid:
            continue
        tag = t('analysis.chart_insights.success') if c.get("success") else (t('analysis.chart_insights.unrealizable') if c.get("unrealizable") else t('analysis.chart_insights.failed'))
        lines.append(t('analysis.chart_insights.brief_line', v1=cid, v2=c.get('chart_type', '?'), v3=tag))
    return "\n".join(lines) if lines else t('analysis.chart_insights.none')


# ============================================================
# 节点工厂
# ============================================================

def create_chart_insights_node(
    vision_base_url: str,
    vision_api_key: str,
    vision_model: str,
):
    """返回可挂到主管图的读图结论节点。

    读取：state["screenshots"]、state["chart_results"]、state["data_profile"]
    写入：state["chart_insights"] = {chart_id: 结论文字}

    ★ 必须挂在 deploy_dashboard **之前** —— 结论要随组装写进 app.py，
      部署之后再产出就赶不上这一版页面了。
    """
    if not (vision_base_url and vision_api_key and vision_model):
        # 未配视觉模型 → 空操作。★ 不写任何占位文字：宁可页面上没有说明，
        # 也不能让报告拿到一句像结论的空话（沿用"证据缺失要如实标注"的原则）。
        logger.warning("chart_insights: 视觉模型未配置，跳过读图（报告将不含图表结论）")

        def _noop_node(state: dict) -> dict:
            return {"chart_insights": {}}

        return _noop_node

    # ★ 不设 max_tokens（2026-09-26，同 infra/visual_reviewer.py）：
    #   输出上限交给模型服务商的默认值。一次写多条结论也不再自己封数字——
    #   封小了思考和正文共用这笔预算，正文会被截成空串。
    llm = ChatOpenAI(
        base_url=vision_base_url,
        api_key=vision_api_key,
        model=vision_model,
        temperature=0.2,
        timeout=180,
    ).with_structured_output(ChartInsightsModel, method="function_calling",
                             tool_choice="auto")

    def chart_insights_node(state: dict) -> dict:
        # ★ writer 故意**不在函数开头取**（多数节点是那么写的）：
        #   get_stream_writer() 在 LangGraph runnable 上下文之外会抛
        #   RuntimeError("Called get_config outside of a runnable context")，
        #   于是"无截图 / 无图表就交空"这两条最该被测的保护路径反而没法单测。
        #   这两条路径不需要播报（它们只写日志），所以推迟到真要干活时再取。
        chart_results = state.get("chart_results", []) or []
        screenshots = state.get("screenshots", {}) or {}

        # ★ 只解读**真的画出来了**的图（2026-09-04 真机 707734f5 修）：
        #   原先取全部 chart_results，于是 unrealizable 的 chart_06 也进了名单 ——
        #   视觉模型被要求解读一张**判据主动决定不画**的图，它只能诚实回答
        #   "该图在截图中不可辨识，未能读出结论"，这句废话再一路流到
        #   `_assemble_sections`，每轮都报 `部分读图结论没挂上 ... key=['chart_06']`。
        #   ⚠ 那句 WARNING 长得像 8-27 修过的键名对不上，其实**根因完全不同**：
        #     这次是上游给了一张不该给的图。同一条日志对应两种根因，容易误诊。
        #   ⚠ 连带：`产出 6/6 条` 这个读数虚高（真实有效结论只有 5 条）——
        #     而"几张图有结论"是评审的判据之一，虚高等于给评审报了假数。
        #   success=False（想画但没画成，见 give_up_node）同样排除：
        #   截图里也没有它，问了只会得到同样的废话。
        drawn = [c for c in chart_results
                 if c.get("chart_id") and c.get("success") and not c.get("unrealizable")]
        valid_ids = [c["chart_id"] for c in drawn]
        _skipped = [c.get("chart_id", "") for c in chart_results
                    if c.get("chart_id") and c["chart_id"] not in set(valid_ids)]
        if _skipped:
            # 说清"为什么少"：否则下游看到 5 条会以为丢了一张
            logger.info(f"chart_insights: 跳过未画出的图 {_skipped}"
                        f"（unrealizable 或生成失败，截图里本来就没有）")
        if not valid_ids:
            logger.info("chart_insights: 无图表结果，跳过")
            return {"chart_insights": {}}

        # 取最后一张截图：viz 段是累积渲染的，最后一张包含全部图表。
        # （与 multimodal_review 取图逻辑一致，不另造一套。）
        last_shot = list(screenshots.values())[-1] if screenshots else None
        if not last_shot:
            # ★ 无截图不编造（2026-08-20 fbd5d23d 的同款坑）：那轮截图失败后
            #   评审在没看图的情况下给了 9 分。这里宁可交空，也不让下游拿到
            #   "看起来像读过图"的文字 —— 报告会照抄，而它没有任何依据。
            logger.warning("chart_insights: 无截图（沙箱截图失败？）→ 不产出结论，"
                           "报告与评审将据此知道'未能读图'")
            return {"chart_insights": {}}

        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.chart_insights.reading_each_chart_and_extracting_conclusions')})

        try:
            from ...tools.chart_evidence import (build_chart_evidence,
                                                format_evidence_for_review,
                                                compute_chart_metrics)
            _ev = build_chart_evidence(chart_results, state.get("data_profile"))
            evidence_text = format_evidence_for_review(
                _ev, compute_chart_metrics(_ev, state.get("data_profile")))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"chart_insights: 用列证据解析失败（不阻断读图）: {e}")
            evidence_text = t('analysis.chart_insights.could_not_extract_the_columns_used_by')

        user_prompt = _USER_TEMPLATE.format(
            user_intent=state.get("user_intent") or t('analysis.chart_insights.general_data_analysis'),
            # ★ 只列画出来的图：把 unrealizable 的图列给模型看，等于**邀请它**
            #   为一张截图里不存在的图编结论。
            #   下游 `_align_to_charts` 按 valid_ids 查表也会丢弃它（第二道防线），
            #   但那会每轮多打一条"丢弃 N 条对不上号"的告警 —— 与真正的键名
            #   对不上混在一起，反而降低那条告警的信噪比。
            charts_brief=_charts_brief(drawn),
            evidence=evidence_text,
        )

        try:
            result: ChartInsightsModel = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=[
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {
                        "url": f"data:image/png;base64,{last_shot}",
                        "detail": "high",
                    }},
                ]),
            ])
            # ★★ 2026-09-06 补：`with_structured_output` 不总是抛异常，
            #   上游没吐 tool_call 时安静返回 None。原先 `result.insights`
            #   在下面这个 try 块**外面**，None 会在此处炸出 AttributeError，
            #   没有 except 兜得住 —— 直接崩掉这个节点（比"看着像通过"还糟，
            #   那种至少交付了结果）。同 multimodal_review.py 的修法：
            #   显式判 None，纳入下面 except 分支，得到一条如实的降级。
            if result is None:
                raise ValueError(t('analysis.chart_insights.structured_output_returned_none_no_upstream_tool'))
        except Exception as e:  # noqa: BLE001
            # 降级 = 交空，不伪造。日志留全文：这里既可能是服务挂了，
            # 也可能是模型输出不合 schema（后者是能修的，见 _to_str 校验器）。
            logger.error(f"chart_insights: 读图失败，本轮不产出结论: {e!r}")
            writer({"type": "progress", "message": t('analysis.chart_insights.chart_reading_degraded_unable_to_read_charts')})
            return {"chart_insights": {}}

        insights = _align_to_charts(result.insights, valid_ids)

        missing = [c for c in valid_ids if c not in insights]
        if missing:
            logger.warning(f"chart_insights: {len(missing)} 张图没拿到结论"
                           f"（这些图下方将没有说明）: {missing}")

        logger.info(f"chart_insights: 产出 {len(insights)}/{len(valid_ids)} 条图表结论")
        # 里程碑事件（B2.5）：用户会在仪表盘每张图下方看到多出来的说明文字，
        # 有个事件呼应比较自然。载荷只给"几张图有结论"——**不带结论正文**：
        # 正文已经在 app.py 和报告里了，再走一遍事件只是把同一份内容传两次。
        # ⚠ 前端目前可以不渲染；事件先立起来，反过来（先做 UI 再补事件）会逼着改后端。
        writer({"type": "chart_insights_done",
                "count": len(insights), "expected": len(valid_ids),
                "message": t('analysis.chart_insights.read_charts_and_recorded_their_conclusions', v1=len(insights))})
        writer({"type": "progress",
                "message": t('analysis.chart_insights.chart_reading_complete_charts', v1=len(insights), v2=len(valid_ids))})
        return {"chart_insights": insights}

    return chart_insights_node
