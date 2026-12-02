"""可建模性门控节点 —— ANN 训练子系统的洞察层。

职责（见 docs_开发日志/模型训练智能体.md §6）：
1. 判断数据是否具备建模条件（can_model）—— 不具备则走逃生口终止。
2. 判定任务类型（binary_cls / multi_cls / regression）。
3. 划分特征：numeric_features（可直接进 Linear）vs categorical_features（须编码）。
4. 识别标签列、类别数、类不平衡、缺失、是否需预处理。

设计对齐 v3/analysis_agents/agents/insight_agent.py：with_structured_output 保证格式，
LLM 失败时降级到纯规则判断（_rule_based_insight），不阻塞流程。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.ann_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.types import interrupt
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ...infra.streaming import stream_think
from ...tools.llm_coerce import coerce_int
from ..config import mining_config
from ..models import MiningInsight, MINING_TASK_TYPES


# ============================================================
# Pydantic 模型（with_structured_output 需要 BaseModel）
# ============================================================

class MiningInsightModel(BaseModel):
    """with_structured_output 使用的可建模性门控模型。"""
    can_model: bool = Field(
        description=t('mining.mining_insight.whether_the_data_supports_ann_modeling_false')
    )
    task_type: str = Field(
        description=t('mining.mining_insight.task_type_selected_from_binary_cls_binary')
    )
    target_column: str = Field(
        description=t('mining.mining_insight.target_column_name_an_actual_column_use')
    )
    numeric_features: list[str] = Field(
        description=t('mining.mining_insight.numeric_feature_columns_actual_names_directly_usable')
    )
    categorical_features: list[str] = Field(
        description=t('mining.mining_insight.categorical_feature_columns_actual_names_strings_low')
    )
    n_classes: int | None = Field(
        description=t('mining.mining_insight.number_of_classes_from_unique_target_values')
    )
    is_imbalanced: bool = Field(
        description=t('mining.mining_insight.whether_classification_classes_are_imbalanced_large_disparity')
    )
    has_null_issue: bool = Field(
        description=t('mining.mining_insight.whether_there_are_significant_missing_values_any')
    )
    needs_preprocessing: bool = Field(
        description=t('mining.mining_insight.whether_preprocessing_is_needed_categorical_features_need')
    )
    block_reason: str = Field(
        description=t('mining.mining_insight.explanation_when_can_model_false_an_empty')
    )
    notes: str = Field(
        description=t('mining.mining_insight.additional_context_and_modeling_priorities_to_be')
    )

    # ★ n_classes 兜底（同 review_expert.score，2026-09-01 真机 22ea00cd）：
    #   `int | None` 遇到模型给 3.0 / "3类" 会拒收 → 整个门控节点降级。
    #   这个字段下游用来定网络输出层维度，作废一次等于整轮训练规划退回基线。
    #   None 是**合法值**（回归任务），所以 default 必须是 None 而不是 0 ——
    #   0 类会让分类分支拿到一个荒谬的输出维度。判据见 tools/llm_coerce.py。
    @field_validator("n_classes", mode="before")
    @classmethod
    def _coerce_n_classes(cls, v):
        return coerce_int(v, default=None)


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('mining_insight', 'system')

_USER_TEMPLATE = load_prompt('mining_insight', 'user')


def _format_columns_detail(profile: dict) -> str:
    """将 data_profile 的 columns 列表格式化为 LLM 易读文本（对齐 insight_agent）。"""
    lines = []
    for col in profile.get("columns", []):
        parts = [f"- {col['name']} ({col['dtype']})"]
        parts.append(t('analysis.data_cleaning.null_rate', v1=col['null_rate']))
        parts.append(t('analysis.data_cleaning.unique_values', v1=col['unique_count']))
        if "min" in col and col["min"] is not None:
            parts.append(t('analysis.data_cleaning.range', v1=col['min'], v2=col['max']))
        if "categories" in col:
            parts.append(t('analysis.data_cleaning.categories', v1=col['categories'][:8]))
        if col.get("sample_values"):
            parts.append(t('analysis.insight.samples', v1=col['sample_values'][:3]))
        lines.append("  ".join(parts))
    return "\n".join(lines)


# ============================================================
# 纯规则降级（LLM 失败时使用）
# ============================================================

def _detect_leakage_columns(profile: dict, target_column: str) -> list[str]:
    """确定性排查疑似标签泄露列（名称/类别取值与标签高度重叠）。

    只依据画像可得的信息做保守启发式，抓最典型的泄露形态：
    - 特征列名包含标签的核心词（如标签"是否退货"→ 列"退货金额"/"退货原因"）。
    - 低基数分类列的某个取值与标签核心词重叠（如"订单状态"含取值"已退款"，
      预测"是否退货"时该列近乎等价标签）。
    返回疑似泄露的列名列表（供剔除 + notes 说明）。不确定的不报，交给 LLM/外评审兜底。
    """
    # 从标签名提取核心词：去掉"是否/有无/预测"等前缀修饰，保留实义词
    label = target_column or ""
    core = label
    for pre in ("是否", "有无", "预测", "会不会", "能否", "is_", "has_"):
        core = core.replace(pre, "")
    core = core.strip()
    # 核心词太短（如单字）不足以判定，避免误伤
    keywords = {core} if len(core) >= 2 else set()
    # 常见结果型同义扩展：退货↔退款、流失↔注销 等（保守，仅高置信同义）
    _synonyms = {"退货": ["退款", "退货"], "退款": ["退货", "退款"],
                 "流失": ["注销", "流失"], "违约": ["逾期", "违约"]}
    for k in list(keywords):
        keywords.update(_synonyms.get(k, []))
    if not keywords:
        return []

    suspects: list[str] = []
    for col in profile.get("columns", []):
        name = col.get("name", "")
        if name == target_column:
            continue
        hit = any(kw in name for kw in keywords)
        # 类别取值命中（如"订单状态"的取值里有"已退款"）
        if not hit:
            for v in col.get("categories", []):
                if any(kw in str(v) for kw in keywords):
                    hit = True
                    break
        if hit:
            suspects.append(name)
    return suspects


def _rule_based_insight(profile: dict, target_hint: str | None) -> MiningInsight:
    """确定性规则生成 MiningInsight，作为 LLM 失败时的兜底。

    规则：
    - 标签列：用户指定优先，否则取最后一列。
    - 任务类型：标签 object 或低基数整数 → 分类（2 类 binary，否则 multi）；
      连续数值 → 回归。
    - 特征划分：数值 dtype → numeric，object → categorical。
    """
    columns = profile.get("columns", [])
    n_samples = profile.get("row_count", 0)
    col_by_name = {c["name"]: c for c in columns}
    col_names = [c["name"] for c in columns]

    # 样本量门控
    if n_samples < mining_config.min_samples_to_model or len(col_names) < 2:
        return MiningInsight(
            can_model=False, task_type="regression", target_column="",
            feature_columns=[], numeric_features=[], categorical_features=[],
            n_samples=n_samples, n_features=0, n_classes=None,
            class_balance=None, is_imbalanced=False,
            has_null_issue=False, needs_preprocessing=False,
            block_reason=(
                t('mining.mining_insight.sample_size_is_below_the_minimum_or', v1=n_samples, v2=mining_config.min_samples_to_model, v3=len(col_names))
            ),
            notes=t('mining.mining_insight.modeling_gate_fallback_rules_only'),
        )

    # 标签列：用户指定优先，否则最后一列
    target = target_hint if (target_hint and target_hint in col_by_name) else col_names[-1]
    target_info = col_by_name[target]

    # 任务类型判定
    is_numeric = "int" in target_info["dtype"] or "float" in target_info["dtype"]
    n_unique = target_info["unique_count"]
    # 连续数值（唯一值多）→ 回归；离散 → 分类
    if is_numeric and n_unique > 20:
        task_type, n_classes = "regression", None
    else:
        n_classes = n_unique
        task_type = "binary_cls" if n_unique == 2 else "multi_cls"

    # 特征划分（排除标签）
    numeric_features, categorical_features = [], []
    for c in columns:
        if c["name"] == target:
            continue
        # 高基数疑似 ID 列，跳过（唯一值接近样本量且是 object/int）
        if c["unique_count"] > 0.9 * n_samples and c["unique_count"] > 50:
            continue
        # 日期/时间列默认排除：datetime 无法直接进网络（DatetimeArray 转 float 会崩），
        # 且结果型时间列常是标签泄露。降级兜底一律不选为特征。
        _dt = c["dtype"].lower()
        if "datetime" in _dt or "date" in _dt or "time" in _dt or "timestamp" in _dt:
            continue
        if "int" in _dt or "float" in _dt:
            # 低基数整数视为类别编码
            if "int" in _dt and c["unique_count"] <= 10:
                categorical_features.append(c["name"])
            else:
                numeric_features.append(c["name"])
        else:
            categorical_features.append(c["name"])

    feature_columns = numeric_features + categorical_features
    has_null = any(c["null_rate"] > 0.05 for c in columns)
    needs_prep = bool(categorical_features) or has_null

    # 类不平衡（仅分类，且标签有 categories 信息时粗判）
    is_imbalanced = False
    class_balance = None
    if task_type != "regression" and "categories" in target_info:
        # 无精确计数，保守置 False；精确判定留给 LLM 或后续预处理
        class_balance = None

    return MiningInsight(
        can_model=True, task_type=task_type, target_column=target,
        feature_columns=feature_columns,
        numeric_features=numeric_features,
        categorical_features=categorical_features,
        n_samples=n_samples,
        n_features=len(feature_columns),  # 编码前的粗略维度；预处理后回写精确值
        n_classes=n_classes,
        class_balance=class_balance,
        is_imbalanced=is_imbalanced,
        has_null_issue=has_null,
        needs_preprocessing=needs_prep,
        block_reason="",
        notes=t('mining.mining_insight.modeling_gate_fallback_rules_only_n_features'),
    )


# ============================================================
# 节点工厂
# ============================================================

def create_mining_insight_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回可挂到 ANN 训练主图的可建模性门控节点。

    节点签名：(state: dict) -> dict
    读取：state["data_profile"]、state["target_column"]、state["user_intent"]
    写入：state["mining_insight"]、state["can_model"]、state["task_type"]、state["block_reason"]
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1, timeout=120,
    ).with_structured_output(MiningInsightModel, method="function_calling", tool_choice="auto")

    # async：为了用 stream_think 流式吐"可建模性理由"（asyncio.sleep 让出事件循环，不阻塞并发）。
    async def mining_insight_node(state: dict) -> dict:
        writer = get_stream_writer()
        profile: dict = state.get("data_profile", {})
        target_hint: str | None = state.get("target_column")
        user_intent: str = state.get("user_intent") or t('mining.mining_insight.train_a_prediction_model')

        writer({"type": "progress", "message": t('mining.mining_insight.assessing_whether_the_data_supports_modeling')})
        logger.info("mining_insight_node 开始运行")

        col_by_name = {c["name"]: c for c in profile.get("columns", [])}

        try:
            user_prompt = _USER_TEMPLATE.format(
                file_name=profile.get("file_name", "unknown"),
                row_count=profile.get("row_count", 0),
                column_count=profile.get("column_count", 0),
                target_hint=target_hint or t('mining.mining_insight.not_specified_please_infer'),
                user_intent=user_intent,
                columns_detail=_format_columns_detail(profile),
                sample_rows=str(profile.get("sample_rows", []))[:800],
            )
            import asyncio
            result: MiningInsightModel = await asyncio.to_thread(
                llm.invoke,
                [
                    SystemMessage(content=_SYSTEM_PROMPT.format(
                        min_samples=mining_config.min_samples_to_model)),
                    HumanMessage(content=user_prompt),
                ],
            )

            task_type = result.task_type if result.task_type in MINING_TASK_TYPES else "multi_cls"
            feature_columns = list(result.numeric_features) + list(result.categorical_features)

            insight = MiningInsight(
                can_model=result.can_model,
                task_type=task_type,
                target_column=result.target_column,
                feature_columns=feature_columns,
                numeric_features=result.numeric_features,
                categorical_features=result.categorical_features,
                n_samples=profile.get("row_count", 0),
                n_features=len(feature_columns),
                n_classes=result.n_classes,
                class_balance=None,
                is_imbalanced=result.is_imbalanced,
                has_null_issue=result.has_null_issue,
                needs_preprocessing=result.needs_preprocessing,
                block_reason=result.block_reason,
                notes=result.notes,
            )
            logger.info(
                f"mining_insight 完成: can_model={insight['can_model']}, "
                f"task={insight['task_type']}, target={insight['target_column']}, "
                f"numeric={len(insight['numeric_features'])}, cat={len(insight['categorical_features'])}"
            )
        except Exception as e:
            logger.warning(f"mining_insight LLM 调用失败，降级: {e}")
            writer({"type": "progress", "message": t('mining.mining_insight.modeling_assessment_running_in_fallback_mode_rules')})
            insight = _rule_based_insight(profile, target_hint)

        # 确定性泄露兜底：剔除疑似标签泄露列（LLM 已排除的话这里为空，双保险）
        suspects = _detect_leakage_columns(profile, insight.get("target_column", ""))
        stripped = [c for c in suspects
                    if c in insight.get("numeric_features", [])
                    or c in insight.get("categorical_features", [])]
        if stripped:
            insight["numeric_features"] = [c for c in insight.get("numeric_features", []) if c not in stripped]
            insight["categorical_features"] = [c for c in insight.get("categorical_features", []) if c not in stripped]
            insight["feature_columns"] = insight["numeric_features"] + insight["categorical_features"]
            insight["n_features"] = len(insight["feature_columns"])
            note = t('mining.mining_insight.leakage_protection_removed_suspected_target_leakage_columns', v1=stripped)
            insight["notes"] = (insight.get("notes", "") + " " + note).strip()
            logger.warning(f"mining_insight: 剔除疑似泄露列 {stripped}")
            writer({"type": "leakage_guard", "stripped": stripped,
                    "message": t('mining.mining_insight.detected_and_removed_suspected_target_leakage_columns', v1=stripped)})

        # 流式吐"可建模性判断的理由"（用现成字段拼一句思考）：
        # 可建模 → 讲任务类型/目标列/特征概况 + notes + 各列适配性见解；
        # 不可建模 → 讲 block_reason。
        # 内容来自结构化输出/画像规则，这里只做打字机观感，让用户看到"模型为什么这么判"。
        if insight["can_model"]:
            think_text = (
                t('mining.mining_insight.this_dataset_supports_modeling_the_task_is', v1=insight['task_type'], v2=insight['target_column'], v3=insight['n_features'])
                + (f" {insight['notes']}" if insight.get("notes") else "")
            )
            # 追加各列的"适合当目标"见解（哪列适合回归/分类、哪列不适合），
            # 以思考的形式讲出来——不占前端渲染，用户看文字即可判断该选哪列。
            fit_text = _target_fit_insight_text(profile)
            if fit_text:
                think_text += " " + fit_text
        else:
            think_text = t('mining.mining_insight.this_dataset_does_not_currently_support_modeling', v1=insight['block_reason'])
        await stream_think(writer, think_text, stage="mining_insight")

        if insight["can_model"]:
            writer({"type": "insight_done", "task_type": insight["task_type"],
                    "target_column": insight["target_column"],
                    "n_features": insight["n_features"]})
        else:
            writer({"type": "error", "message": t('mining.mining_insight.cannot_model', v1=insight['block_reason'])})
            logger.warning(f"mining_insight: 判定不可建模 — {insight['block_reason']}")

        return {
            "mining_insight": insight,
            "can_model": insight["can_model"],
            "task_type": insight["task_type"],
            "block_reason": insight["block_reason"],
        }

    return mining_insight_node


# ============================================================
# 标签列确认节点（interrupt 交互）
# ============================================================
# 设计见 docs_开发日志/中断与终止设计.md §三.3。
# 位置：mining_insight 之后、mining_planning 之前。此时沙箱已建、数据已画像，
# 不能让用户重传文件重来，所以用 interrupt（有状态、原地续跑），而非无状态 clarify。
#
# 交互规则（用户决策）：
#   - 用户在入口已【显式指定】target_column → 跳过，不打断。
#   - 否则（模型猜出的），即便有猜测也【必须】拿去让用户确认。
#     · 用户确认猜测 → 采用，往下走。
#     · 用户自己编辑列名 → 校验该列是否存在于 data_profile：
#         存在 → 采用（若与洞察猜测不同，需回 mining_insight 按新标签重算特征）；
#         不存在 → 再次 interrupt 提示可选列，循环直到有效或超上限。
#   - 上限兜底：反复无效达 max_confirm_rounds 次 → 放弃确认，沿用洞察猜测继续（不阻塞交付）。

_MAX_CONFIRM_ROUNDS = 3


def _column_names(profile: dict) -> list[str]:
    """从数据画像取真实列名集合。"""
    return [c.get("name", "") for c in profile.get("columns", []) if c.get("name")]


def _target_fit_score(col: dict, n_samples: int) -> int:
    """给单列打"适合当预测目标"的分（越高越推荐）。纯画像规则，不训练。

    用于把 confirm_target 的可选列排序：好目标排前、坏目标垫底，
    让用户在纯列名下拉里天然先看到推荐项（数组仍是字符串，前端零改动）。

    评分依据（数据画像现成字段：dtype / unique_count / null_rate）：
      - 高基数≈行数的标识符（ID/单号）：几乎必是坏目标 → 最低分
      - 几乎全空的列：无监督信号 → 很低分
      - 自由文本（object 且高基数）：ANN 不能直接预测 → 低分
      - 单一取值（unique<=1）：没有可学的区分 → 低分
      - 低基数离散（2~~20 类，适合分类）：好目标 → 高分
      - 连续数值（适合回归）：好目标 → 较高分
    """
    dtype = str(col.get("dtype", "")).lower()
    n_unique = col.get("unique_count", 0) or 0
    null_rate = col.get("null_rate", 0.0) or 0.0
    is_numeric = "int" in dtype or "float" in dtype
    is_datetime = "datetime" in dtype or "date" in dtype

    # 坏目标：直接负分垫底
    if n_samples and n_unique > 0.9 * n_samples and n_unique > 50:
        return -100                      # 高基数标识符（ID/单号）
    if null_rate > 0.5:
        return -80                       # 一半以上缺失
    if n_unique <= 1:
        return -60                       # 常量列，无区分度
    if is_datetime:
        return -40                       # 时间列一般不作预测目标
    if not is_numeric and n_unique > 50:
        return -30                       # 自由文本/超高基数类别

    # 好目标：正分
    score = 0
    if 2 <= n_unique <= 20 and not (is_numeric and n_unique > 20):
        score += 50                      # 低基数离散 → 适合分类
    elif is_numeric:
        score += 40                      # 连续数值 → 适合回归
    else:
        score += 10                      # 其它（中等基数类别）
    if null_rate < 0.05:
        score += 5                       # 基本无缺失，加分
    return score


def _rank_columns_by_target_fit(profile: dict) -> list[str]:
    """按"适合当预测目标"降序排列列名（推荐列在前）。稳定排序：同分保持原始顺序。"""
    columns = profile.get("columns", [])
    n_samples = profile.get("row_count", 0) or 0
    named = [c for c in columns if c.get("name")]
    ranked = sorted(named, key=lambda c: _target_fit_score(c, n_samples), reverse=True)
    return [c["name"] for c in ranked]


def _target_fit_label(col: dict, n_samples: int) -> str:
    """把单列的"适合当预测目标"判断转成一句人话（供 mining_insight 的 think 讲出来）。

    与 _target_fit_score 同源判断，保证 think 说的和排序一致。返回如：
      "销售额（连续数值，适合回归）" / "是否退货（2 类，适合二分类）" /
      "订单ID（唯一值≈样本量，像标识符，不适合当目标）"
    """
    name = col.get("name", "")
    dtype = str(col.get("dtype", "")).lower()
    n_unique = col.get("unique_count", 0) or 0
    null_rate = col.get("null_rate", 0.0) or 0.0
    is_numeric = "int" in dtype or "float" in dtype
    is_datetime = "datetime" in dtype or "date" in dtype

    # 判断顺序：先按类型给精准理由（时间/文本），再落到通用的"标识符/缺失/常量"，
    # 免得文本列、时间列都被泛化成"像标识符"（结论对但理由不准）。
    if null_rate > 0.5:
        reason = t('mining.mining_insight.missing_rate_too_little_signal_to_use', v1=null_rate)
    elif n_unique <= 1:
        reason = t('mining.mining_insight.only_one_value_no_discriminative_signal_unsuitable')
    elif is_datetime:
        reason = t('mining.mining_insight.time_column_generally_unsuitable_as_a_prediction')
    elif not is_numeric and n_unique > 50:
        reason = t('mining.mining_insight.free_text_very_high_cardinality_unsuitable_as')
    elif n_samples and n_unique > 0.9 * n_samples and n_unique > 50:
        reason = t('mining.mining_insight.unique_values_almost_equal_the_sample_count')
    elif 2 <= n_unique <= 20 and not (is_numeric and n_unique > 20):
        kind = t('mining.mining_insight.suitable_for_binary_classification') if n_unique == 2 else t('mining.mining_insight.suitable_for_multiclass_classification')
        reason = t('mining.mining_insight.discrete_classes', v1=n_unique, v2=kind)
    elif is_numeric:
        reason = t('mining.mining_insight.continuous_numeric_values_suitable_for_regression')
    else:
        reason = t('mining.mining_insight.moderate_cardinality_category_can_serve_as_a')
    return t('analysis.ui_design.unrendered_chart', v1=name, v2=reason)


def _target_fit_insight_text(profile: dict, max_show: int = 6) -> str:
    """把各列"适不适合当预测目标"汇成一段人话，供 mining_insight 的 think 讲出来。

    按适配性降序，分"可考虑的目标"和"不建议当目标"两组表述，最多列 max_show 项防刷屏。
    纯画像规则，与 _rank_columns_by_target_fit / _target_fit_score 同源，说的和排序一致。
    """
    columns = [c for c in profile.get("columns", []) if c.get("name")]
    if not columns:
        return ""
    n_samples = profile.get("row_count", 0) or 0
    ranked = sorted(columns, key=lambda c: _target_fit_score(c, n_samples), reverse=True)
    good = [c for c in ranked if _target_fit_score(c, n_samples) > 0][:max_show]
    bad = [c for c in ranked if _target_fit_score(c, n_samples) <= 0][:max_show]

    parts = []
    if good:
        parts.append(t('mining.mining_insight.possible_prediction_targets') + t('analysis.text.list_separator').join(_target_fit_label(c, n_samples) for c in good) + t('analysis.text.full_stop'))
    if bad:
        parts.append(t('mining.mining_insight.not_recommended_as_targets') + t('analysis.text.list_separator').join(_target_fit_label(c, n_samples) for c in bad) + t('analysis.text.full_stop'))
    return t('mining.mining_insight.about_which_column_to_predict') + "".join(parts) if parts else ""


def create_confirm_target_node():
    """返回标签列确认节点（不需 LLM，纯交互 + 校验）。

    节点签名：(state: dict) -> dict
    读取：state["target_user_specified"]、state["target_column"]、
          state["mining_insight"]、state["data_profile"]、state["can_model"]
    写入：state["target_column"]（确认/编辑后的最终列）、state["target_confirmed"]、
          必要时回写 state["mining_insight"].target_column（触发上游按新列重算）
    """

    def confirm_target_node(state: dict) -> dict:
        writer = get_stream_writer()
        insight: dict = state.get("mining_insight", {}) or {}
        profile: dict = state.get("data_profile", {}) or {}
        # 校验用全集（无序），展示给用户用"适合当目标"排序过的（推荐列在前，纯字符串，前端零改动）
        available = _column_names(profile)
        available_ranked = _rank_columns_by_target_fit(profile)

        # 已确认过（改列名回流重算后二次经过本节点）→ 直接放行，避免重复中断
        if state.get("target_confirmed"):
            return {}

        # 用户入口已显式指定 → 信任，不打断（存在性交给下游/画像本就来自同一文件）
        if state.get("target_user_specified") and state.get("target_column"):
            logger.info(f"confirm_target: 用户已显式指定标签列 {state['target_column']}，跳过确认")
            return {"target_confirmed": True}

        # 不可建模：标签确认无意义，交给 gate_router 走终止逻辑
        if not state.get("can_model", False):
            return {}

        guessed = insight.get("target_column", "") or (available[-1] if available else "")

        # 交互循环：确认 / 编辑（编辑需校验存在），上限兜底防死循环
        chosen = guessed
        for round_i in range(_MAX_CONFIRM_ROUNDS):
            first = (round_i == 0)
            payload = {
                "kind": "missing_target",
                "guessed_column": guessed,
                "available_columns": available_ranked,
                "question": (
                    t('mining.mining_insight.you_have_not_specified_a_prediction_column', v1=guessed)
                    if first else
                    t('mining.mining_insight.column_is_not_in_the_data_select', v1=chosen)
                ),
            }
            # interrupt 会在此暂停，等待 /route resume 分支通过 Command(resume=...) 注入 answer。
            answer = interrupt(payload)

            # answer 约定：{"action": "confirm"} 用猜测；{"action":"edit","column":"xxx"} 用户改列
            picked = _resolve_answer(answer, guessed)
            if picked in available:
                chosen = picked
                break
            chosen = picked  # 记下无效值，下一轮提示里回显
        else:
            # 超上限仍无效：放弃确认，沿用洞察猜测继续（不阻塞）
            logger.warning(f"confirm_target: {_MAX_CONFIRM_ROUNDS} 轮仍无有效列，沿用猜测 {guessed}")
            writer({"type": "progress",
                    "message": t('mining.mining_insight.no_valid_target_column_was_provided_continuing', v1=guessed)})
            chosen = guessed

        writer({"type": "progress", "message": t('mining.mining_insight.confirmed_prediction_target_column', v1=chosen)})
        logger.info(f"confirm_target: 最终标签列 = {chosen}（猜测={guessed}）")

        out: dict = {"target_column": chosen, "target_confirmed": True}
        # 用户改了列（与洞察猜测不同）→ 按新标签重算一份完整 insight（特征划分 + 泄露防护）。
        # 用确定性规则重算而非回边重跑 LLM：自包含、不引入路由死循环，且对新标签重跑泄露检测。
        # 代价：改列这一边缘操作的特征划分用规则版（非 LLM），可接受。
        if chosen != guessed:
            new_insight = _recompute_insight_for_target(profile, chosen)
            out["mining_insight"] = new_insight
            out["can_model"] = new_insight["can_model"]
            out["task_type"] = new_insight["task_type"]
            out["block_reason"] = new_insight["block_reason"]
            writer({"type": "progress",
                    "message": t('mining.mining_insight.recomputed_features_for_the_new_target_features', v1=chosen, v2=new_insight['n_features'])})
            logger.info(f"confirm_target: 用户改列 {guessed}→{chosen}，规则重算特征 "
                        f"{new_insight['n_features']} 个")
        return out

    return confirm_target_node


def _recompute_insight_for_target(profile: dict, target: str) -> dict:
    """用户改列后，按新标签确定性重算 MiningInsight（复用规则洞察 + 泄露防护）。

    复用 _rule_based_insight 得到基于新标签的特征划分，再套用与 mining_insight_node
    相同的泄露列剔除，保证新标签下不把泄露列/旧标签误当特征。
    """
    insight = _rule_based_insight(profile, target)
    suspects = _detect_leakage_columns(profile, target)
    stripped = [c for c in suspects
                if c in insight.get("numeric_features", [])
                or c in insight.get("categorical_features", [])]
    if stripped:
        insight["numeric_features"] = [c for c in insight["numeric_features"] if c not in stripped]
        insight["categorical_features"] = [c for c in insight["categorical_features"] if c not in stripped]
        insight["feature_columns"] = insight["numeric_features"] + insight["categorical_features"]
        insight["n_features"] = len(insight["feature_columns"])
        insight["notes"] = (insight.get("notes", "") +
                            t('mining.mining_insight.leakage_protection_removed_suspected_leakage_columns_for', v1=stripped)).strip()
    return insight


def _resolve_answer(answer, guessed: str) -> str:
    """把 resume 注入的 answer 归一成"用户选定的列名"。

    兼容多种前端回传形态：
      - {"action": "confirm"} / "confirm" / "" / None → 采用猜测列
      - {"action": "edit", "column": "xxx"} → 用户编辑列 xxx
      - 直接传列名字符串 "xxx" → 视为编辑该列
    """
    if answer is None:
        return guessed
    if isinstance(answer, str):
        s = answer.strip()
        if s == "" or s.lower() == "confirm":
            return guessed
        return s
    if isinstance(answer, dict):
        action = (answer.get("action") or "").lower()
        if action == "confirm":
            return guessed
        col = (answer.get("column") or answer.get("target_column") or "").strip()
        return col or guessed
    return guessed
