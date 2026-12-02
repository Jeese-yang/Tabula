"""意图路由节点 —— 主智能体入口的第一道分流。

职责（见 docs_开发日志/规划.txt）：
在进入具体子智能体之前，判断用户这次请求该走哪个，并把口语化、
带噪声的 query 重写成干净明确的任务描述喂给下游。

产出 RouteDecision：
- intent：analysis | mining | predict | script | chat（枚举锁死，见 ROUTE_INTENTS）
  （10-20 删了 web_search：联网搜索只在通用助手里有，要搜的请求走 chat，由 chat 引导用户切过去）
- cleaned_query：去噪声重写后的干净任务描述（下游 agent 直接用）
- target_column：mining 意图时从 query 提取的标签列名（用户提了才填）
- confidence：0~1，低于阈值触发澄清（由调用方决定反问）
- needs_clarify：意图不明/信息不足，建议反问用户
- clarify_question：需要反问时给用户看的问题
- reasoning：一句话判据（可观测）

设计对齐 v3/analysis_agents/agents/insight_agent.py：with_structured_output（function_calling+auto）
保证格式，LLM 失败或输出离谱时降级到确定性规则（_rule_based_route），不阻塞入口。
"""
from __future__ import annotations

import re

from v3.infra.i18n import t as _t
from v3.agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ..tools.llm_coerce import coerce_float

# 意图枚举（锁死，防 LLM 漂移）
# predict：用【已训练好的模型】对新数据出预测值，与 mining（训练模型）是两件事。
# script：生成一个能反复使用的 Python 脚本交给用户，与 analysis（我们跑、出报告）是两件事。
ROUTE_INTENTS = {"analysis", "mining", "predict", "script", "chat"}

# 低于此置信度 → 建议反问澄清（调用方据 needs_clarify/confidence 决定）
DEFAULT_CONFIDENCE_FLOOR = 0.6


def _build_route_decision() -> type[BaseModel]:
    """按当前 APP_LANG 动态构造路由决策模型，避免热切语言后 tool schema 仍停留在启动期语言。"""
    class RouteDecision(BaseModel):
        """with_structured_output 使用的路由决策模型。"""
        __doc__ = _t('route.router_agent.schema_description')
        intent: str = Field(
            description=_t('route.router_agent.intent_selected_from_analysis_analyze_visualize_report_on_uploaded_data')
        )
        cleaned_query: str = Field(
            description=_t('route.router_agent.rewrite_the_original_input_as_a_clear_task_description_removing')
        )
        target_column: str = Field(
            description=_t('route.router_agent.fill_in_only_for_mining_when_the_user_explicitly_names')
        )
        confidence: float = Field(description=_t('route.router_agent.confidence_in_this_intent_classification_from_to'))
        needs_clarify: bool = Field(
            description=_t('route.router_agent.true_when_intent_is_unclear_or_key_information_is_missing')
        )
        clarify_question: str = Field(
            description=_t('route.router_agent.a_clarification_question_for_the_user_when_needs_clarify_true')
        )
        reasoning: str = Field(description=_t('route.router_agent.explain_the_classification_in_one_sentence'))

        # ★ confidence 兜底（同 review_expert.score，2026-09-01 真机 22ea00cd）：
        #   类型不合会让整个 with_structured_output 抛异常 → 路由降级，
        #   而路由是**总入口**，降级影响面比任何单个子系统都大。
        #   ⚠ "85%" 这种写法要按百分号折算成 0.85：裸取数字会得到 85.0 ——
        #     类型对了、值却错到离谱，而且**不会报错**，比抛异常更危险
        #     （置信度阈值 0.6，85.0 会让任何判断都"高置信"通过）。
        #     判据见 tools/llm_coerce.py 的 coerce_float。
        @field_validator("confidence", mode="before")
        @classmethod
        def _coerce_confidence(cls, v):
            return coerce_float(v, default=0.0)

    return RouteDecision


# 保留模块级符号兼容既有测试/调用方；create_router 内部按当前语言动态构造
RouteDecision = _build_route_decision()

_SYSTEM_PROMPT = load_prompt('router', 'system')

_USER_TEMPLATE = load_prompt('router', 'user')


def _format_file_brief(profile: dict | None) -> str:
    """把文件画像压成一行简报（列名 + 规模），帮助路由判断 analysis vs mining。"""
    if not profile:
        return _t('route.router_agent.no_file')
    cols = [c.get("name", "") for c in profile.get("columns", [])]
    return (_t('route.router_agent.file_profile_v_rows_v_columns_column_names_v', v1=profile.get('row_count', 0), v2=profile.get('column_count', 0), v3=cols[:15]))


def _format_model_brief() -> str:
    """列出已训练好的可用模型（目标列 + 需要哪些输入列）。

    mining/predict 的判据 3、4 都要它：判据 3 要比对"数据里有没有目标列"，
    判据 4 要知道"是不是压根没有模型可用"。
    读注册表失败不阻断路由（当作无模型），因为路由是入口、不能因为附加信息挂掉。
    """
    try:
        from ..ann_predict.registry import list_models
        models = list_models()
    except Exception as e:  # noqa: BLE001
        logger.debug(f"router: 读取模型注册表失败（按无模型处理）: {e}")
        return _t('route.router_agent.available_trained_models_could_not_read_registry_treating_as_no')
    if not models:
        return _t('route.router_agent.available_trained_models_none_no_models_trained_yet')
    brief = _t('analysis.text.semicolon').join(
        _t('route.router_agent.predicting_v_requires_columns_v', v1=m.get('target_column','?'), v2=m.get('raw_input_columns', [])[:8])
        for m in models[:5])
    return _t('route.router_agent.available_trained_models_v_total_v', v1=len(models), v2=brief)


# ============================================================
# 确定性规则兜底（LLM 失败/离谱时用）
# ============================================================

_MINING_KWS = ("训练", "建模", "预测", "分类", "回归", "机器学习", "模型", "ann", "神经网络", "深度学习",
               "随机森林")   # 10-21：点名模型（"线性回归""逻辑回归"已含"回归"）
_ANALYSIS_KWS = ("分析", "可视化", "图表", "趋势", "报告", "仪表盘", "看看", "规律", "统计", "概览")
# script 专属词：都是"要一个能自己反复跑的程序"或"把表加工成另一张表"的信号。
# "脚本/工具/程序/代码"是交付物名词；"以后/每次/每个月"是复用信号；其余是数据加工动作。
#
# ★★ 什么词【不能】收进来（2026-08-05 扩表时定的判据，别放宽）：
#   · "处理" —— 对 analysis/script 中立（"处理下这个表"两义），收了会误吞分析需求
#   · "统计" —— 同样中立（"统计一下各部门情况"既像出汇总表又像看结论），
#     而且它就在 _ANALYSIS_KWS 里。只收"分组统计"这种【复合词】，不收裸"统计"
#   · "计算" —— 太泛（"计算一下增长率"可能只是想知道数值）；只收"算一列/计算列"这类
#     明确指向"给表加列"的说法
#   判断标准：这个词是否**单独出现时**就已经指明"产出是一张新表"。
#   宁可漏判（用户会再说一遍，或走歧义中断），不要错判（用户要报告却拿到脚本）。
_SCRIPT_KWS = (
    # 交付物名词
    "脚本", "工具", "程序", "代码", "exe", "自动化",
    # 复用信号
    "以后", "每次", "每个月", "每周", "定期", "我自己",
    # 形态①：拆表/合表
    "拆表", "拆分", "合并", "分表", "按列分",
    # 形态②：分组汇总出新表（"汇总/透视/求和/计数"都是要一张加工后的表）
    "汇总", "透视", "分组统计", "求和", "计数", "排序",
    # 形态③：加计算列
    "加一列", "算一列", "新增列", "计算列", "增加列", "补一列",
    # 形态④：清洗去重
    "去重", "清洗", "补全", "填充", "替换", "去空", "格式转换",
    # 列级整形
    "拆列", "合列", "批量",
)
# predict 专属词：都是"用现成模型"的强信号。注意不能放"预测"——它对 mining/predict 中立
# （"预测销售额"两义），放进来会把训练需求全误判成 predict。
_PREDICT_KWS = ("已有模型", "现成模型", "之前训好", "之前训练", "训好的模型", "已训练",
                "套用模型", "用模型算", "批量预测", "打分", "推理")


_ORIGINAL_ROUTE_KEYWORDS = frozenset((*_MINING_KWS, *_ANALYSIS_KWS, *_SCRIPT_KWS, *_PREDICT_KWS))
_MINING_KWS += tuple(k for k in _t('route.router_keywords.ann_train_training_modeling_modelling_predict_classification_regression_machine_learning').split("|") if k not in _MINING_KWS)
_ANALYSIS_KWS += tuple(k for k in _t('route.router_keywords.analyze_analyse_analysis_visualization_visualisation_chart_trend_report_dashboard_look').split("|") if k not in _ANALYSIS_KWS)
_SCRIPT_KWS += tuple(k for k in _t('route.router_keywords.exe_script_tool_program_code_automation_automate_later_every_time').split("|") if k not in _SCRIPT_KWS)
_PREDICT_KWS += tuple(k for k in _t('route.router_keywords.existing_model_pretrained_pre_trained_previously_trained_trained_model_apply').split("|") if k not in _PREDICT_KWS)


def _keyword_hit(message: str, keywords: tuple[str, ...]) -> bool:
    """原有词保持子串匹配；新增英文词按完整词组匹配，兼容复数。"""
    return any(k in message if k in _ORIGINAL_ROUTE_KEYWORDS else
               re.search(r"(?<![a-z])" + re.escape(k) + r"(?:s|es)?(?![a-z])", message)
               for k in keywords)

def _has_usable_model() -> bool:
    """注册表里是否有可用模型。读失败按"无"处理（保守：宁可去训练，不去用不存在的模型）。"""
    try:
        from ..ann_predict.registry import list_models
        return bool(list_models())
    except Exception:  # noqa: BLE001
        return False


def _looks_like_predict_data(profile: dict | None) -> bool:
    """新数据看起来是"待预测"（缺目标列）还是"待训练"（带目标列）。

    与 LLM 侧判据 3 同源的确定性实现：拿注册表里每个模型的 target_column 去比对新数据列名。
    - 任一模型的目标列出现在数据里 → 带标签 → 训练（返回 False）
    - 有可用模型、但没有任何一个的目标列在数据里 → 求答案 → 预测（返回 True）
    - 没有可用模型 → 只能训练（返回 False）
    """
    if not profile:
        return False
    try:
        from ..ann_predict.registry import list_models
        models = list_models()
    except Exception:  # noqa: BLE001
        return False
    if not models:
        return False
    cols = {c.get("name", "") for c in (profile.get("columns") or [])}
    targets = {m.get("target_column", "") for m in models if m.get("target_column")}
    if not targets:
        return False
    return not (targets & cols)


def _rule_based_route(message: str, has_file: bool,
                      profile: dict | None = None) -> RouteDecision:
    """确定性关键词路由，作为 LLM 失败时的兜底。"""
    msg = (message or "").lower()
    hit_mining = _keyword_hit(msg, _MINING_KWS)
    hit_analysis = _keyword_hit(msg, _ANALYSIS_KWS)
    hit_predict = _keyword_hit(msg, _PREDICT_KWS)
    hit_script = _keyword_hit(msg, _SCRIPT_KWS)

    if has_file:
        # 有文件：predict 强信号最优先，其次训练关键词，否则默认 analysis
        if hit_predict and _has_usable_model():
            intent = "predict"
        elif hit_mining and not hit_analysis:
            # 与 LLM 侧判据 3 同源：数据里【没有】任何已有模型的目标列，且确有可用模型
            # → 更可能是"求答案"而非"学规律"。
            intent = "predict" if _looks_like_predict_data(profile) else "mining"
        elif hit_script:
            # ★ 放在 analysis 之前判：script 词是"要交付物"的强信号，
            #   而 analysis 词（"分析"）常与它同现（"写个脚本分析这表"——用户要的是脚本）。
            #   反过来把 analysis 判在前面，所有带"分析"的脚本需求都会被吞掉。
            intent = "script"
        elif hit_analysis or not hit_mining:
            intent = "analysis"
        else:
            intent = "analysis"
        return RouteDecision(
            intent=intent, cleaned_query=(message or _t('route.router_agent.analyze_the_uploaded_tabular_data')),
            target_column="", confidence=0.55, needs_clarify=False,
            clarify_question="", reasoning=_t('route.router_agent.rule_fallback_file_present_routed_by_keywords'),
        )
    # 无文件
    if hit_predict:
        return RouteDecision(
            intent="predict", cleaned_query=(message or ""), target_column="",
            confidence=0.6, needs_clarify=False, clarify_question="",
            reasoning=_t('route.router_agent.rule_fallback_no_file_routed_by_keywords'),
        )
    if hit_mining or hit_analysis:
        # 想分析/训练却没文件 → 反问
        return RouteDecision(
            intent="chat", cleaned_query=(message or ""), target_column="",
            confidence=0.4, needs_clarify=True,
            clarify_question=_t('route.router_agent.to_analyze_data_or_train_a_model_please_upload_an'),
            reasoning=_t('route.router_agent.rule_fallback_analysis_training_requested_without_an_uploaded_file'),
        )
    else:
        intent = "chat"
    return RouteDecision(
        intent=intent, cleaned_query=(message or ""), target_column="",
        confidence=0.5, needs_clarify=False, clarify_question="",
        reasoning=_t('route.router_agent.rule_fallback_no_file_routed_by_keywords'),
    )


# ============================================================
# 路由函数工厂
# ============================================================

def create_router(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回意图路由函数 route(message, has_file, profile) -> dict。

    不是 LangGraph 节点（入口层用，非图内节点）：调用方（/route 端点）先拿决策，
    再据 intent 分发到对应 agent。降级、澄清判定都在这里完成。
    """
    from ..infra.i18n import get_lang

    base_llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1, timeout=60,
    )
    llm_by_lang: dict[str, object] = {}

    def _get_llm():
        lang = get_lang()
        cached = llm_by_lang.get(lang)
        if cached is None:
            cached = base_llm.with_structured_output(
                _build_route_decision(), method="function_calling", tool_choice="auto"
            )
            llm_by_lang[lang] = cached
        return cached

    def route(message: str, has_file: bool = False, profile: dict | None = None,
              confidence_floor: float = DEFAULT_CONFIDENCE_FLOOR) -> dict:
        try:
            system_prompt = load_prompt('router', 'system')
            user_template = load_prompt('router', 'user')
            user_prompt = user_template.format(
                message=message or _t('route.router_agent.empty'),
                has_file=_t('route.router_agent.yes') if has_file else _t('route.router_agent.no'),
                file_brief=_format_file_brief(profile) if has_file else "",
                # 只在有文件时给模型清单：无文件时 predict/mining 都走不了，
                # 多给这段只会干扰 chat 的判断。
                model_brief=_format_model_brief() if has_file else "",
            )
            result: RouteDecision = _get_llm().invoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ])
            intent = result.intent if result.intent in ROUTE_INTENTS else "chat"
            # 低置信度也触发澄清（与 LLM 自评的 needs_clarify 取或）
            needs_clarify = bool(result.needs_clarify or result.confidence < confidence_floor)

            # 硬防线①：有文件时 chat 高度可疑——用户既然传了表格数据，
            # 意图几乎不可能是纯闲聊。实测 LLM 会把"帮我做模型分析"+文件误判成 chat
            # （conf=0.35），导致连 clarify 分派到 analysis/mining 的门槛都够不上、interrupt 永不触发。
            # 故有文件且命中数据任务关键词时，用确定性规则把 chat 纠偏回 analysis/mining。
            if has_file and intent == "chat":
                msg_l = (message or "").lower()
                hit_mining = _keyword_hit(msg_l, _MINING_KWS)
                hit_analysis = _keyword_hit(msg_l, _ANALYSIS_KWS)
                hit_predict = _keyword_hit(msg_l, _PREDICT_KWS)
                hit_script = _keyword_hit(msg_l, _SCRIPT_KWS)
                if hit_predict and _has_usable_model():
                    # predict 强信号（"用之前训好的模型"）优先——这类措辞不可能是闲聊
                    intent, needs_clarify = "predict", False
                    logger.info(f"router: 有文件纠偏 {result.intent}→predict（predict 强信号）")
                elif hit_mining and hit_analysis:
                    # 两类词都命中（典型："模型分析"）→ 判歧义，交给下游 route_interrupt 让用户选。
                    # ★ 这一支必须留在 script 之前：训练/分析二义是真歧义，得让用户选，
                    #   不能因为句里恰好还有个"汇总"就擅自归到 script。
                    intent, needs_clarify = "analysis", True
                    logger.info(f"router: 有文件纠偏 {result.intent}→analysis（歧义待澄清）")
                elif hit_script:
                    # ★ 2026-08-05 补：原先这里没有 script 分支，于是"帮我按地区汇总"
                    #   这类【纯加工需求】被 LLM 误判 chat 后无人纠偏 —— mining/analysis
                    #   词表都不含"汇总/透视/去重"，纠偏条件不成立，就一路留在 chat 了。
                    # 排在 analysis 之前与 _rule_based_route 同序：script 词是"要交付物"
                    # 的强信号，而 analysis 词常与它同现（"写个脚本分析这表"要的是脚本）。
                    intent, needs_clarify = "script", False
                    logger.info(f"router: 有文件纠偏 {result.intent}→script（数据加工信号）")
                elif hit_mining or hit_analysis:
                    intent = "mining" if hit_mining else "analysis"
                    logger.info(f"router: 有文件纠偏 {result.intent}→{intent}（防 LLM 误判 chat）")

            # 硬防线②：仅当【已明确判为 mining 且有文件且高置信】时，压掉 clarify——
            # 这种情况下 clarify 的唯一理由只可能是"没说目标列"，而目标列该交给下游
            # confirm_target 图内中断确认，不在路由层澄清（防 LLM 无视 prompt 误触发）。
            # 注意：只收窄到 mining。analysis 无"目标列"概念，若它要 clarify 那是真·意图模糊
            #（如"模型分析"分不清训练还是分析），必须保留，不能一起压掉。
            if intent == "mining" and has_file and result.confidence >= confidence_floor:
                needs_clarify = False

            # 硬防线②b：规则与 LLM 在 analysis/script 之间【分歧】→ 视为歧义，问用户。
            #
            # ★ 2026-08-06 真机："按主力品类汇总每个品类所有用户的近一年投诉总次数"
            #   → LLM 判 analysis（conf=0.97），而规则兜底判 script（命中"汇总"）。
            #   两者矛盾，但当时没有任何机制调解：硬防线① 只在 intent 是
            #   chat 时才跑，所以 hit_script 根本没参与；而规则兜底
            #   只在 LLM 抛异常时才用。结果 LLM 高置信直接赢，用户拿到的是分析报告。
            #
            # 这句话确实是**真歧义**：没有任何交付物信号（没提"脚本/工具/以后每次"），
            # 既可以是"给我看各品类的投诉汇总"（analysis），也可以是"给我一张
            # 各品类投诉总次数的表"（script）。这种情况本该走 route_interrupt 让用户选，
            # 而不是由某一方替用户拍板。
            #
            # ★ 判据只收在 analysis↔script 这一对上，且**只在有文件时**生效：
            #   - 只有这一对是"同样的输入、同样的加工、只有交付物不同"，
            #     分歧本身就是歧义的证据（mining↔analysis 那种分歧另有硬防线①处理）。
            #   - 无文件时谈不上加工，不掺和。
            #   - 不看置信度：LLM 对这类歧义天然给高分（它并不知道还有 script 这条路
            #     的存在感有多强），拿 confidence 当门槛等于形同不设。
            if has_file and intent in ("analysis", "script") and not needs_clarify:
                rule_intent = _rule_based_route(message or "", True, profile).intent
                if rule_intent in ("analysis", "script") and rule_intent != intent:
                    logger.info(f"router: 规则判 {rule_intent}、LLM 判 {intent} —— "
                                f"analysis/script 分歧视为歧义，交用户选")
                    needs_clarify = True

            # 硬防线③：判了 predict 但注册表里【没有任何可用模型】→ 纠回 mining。
            # prompt 判据 4 已写明这条，但 LLM 可能无视（用户说"预测销售额"时很容易顺着
            # 字面判 predict）。若放行，predict 子图只能立刻报"还没有模型"再让用户重来一轮，
            # 而正确动作本就是先训练 —— 与其绕一圈，不如在入口纠偏。
            if intent == "predict" and not _has_usable_model():
                logger.info("router: predict→mining 纠偏（注册表无可用模型，只能先训练）")
                intent = "mining"

            decision = {
                "intent": intent,
                "cleaned_query": result.cleaned_query or (message or ""),
                "target_column": result.target_column or "",
                "confidence": float(result.confidence),
                "needs_clarify": needs_clarify,
                "clarify_question": result.clarify_question or (
                    _t('route.router_agent.could_you_clarify_whether_you_want_to_analyze_data_train')
                    if needs_clarify else ""),
                "reasoning": result.reasoning,
            }
            logger.info(f"router: intent={intent}, conf={result.confidence:.2f}, "
                        f"clarify={needs_clarify}, target={decision['target_column']}")
            return decision
        except Exception as e:
            logger.warning(f"router LLM 调用失败，规则兜底: {e}")
            d = _rule_based_route(message, has_file, profile)
            return {
                "intent": d.intent, "cleaned_query": d.cleaned_query,
                "target_column": d.target_column, "confidence": d.confidence,
                "needs_clarify": d.needs_clarify, "clarify_question": d.clarify_question,
                "reasoning": d.reasoning,
            }

    return route
