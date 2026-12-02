"""model_select 节点 —— 一次任务选一种模型（10-21，见 docs_开发日志/10.21多模型训练设计.md 第六节）。

位置：confirm_target 之后、mining_planning 之前（task_type、行数都已确定）。
确定性，不调 LLM、不打断用户：
  1. 用户点名了 → 用点名的；
  2. 没点名 → 按规则推荐（行数 / "可解释"类说法）；
  3. 点名不合理 → **照用户的来**，只在开始前说明理由和推荐（不做成闸，10-21 用户定）；
     点名的模型还没上线 / 认不出 → 说明后用推荐的。
只从已有 skills/ml/<kind>/model.yaml 的模型里选；推荐的模型没上线就退回 ANN（原有行为）。
"""
from __future__ import annotations

from v3.infra.i18n import t

import os
import re

from loguru import logger

from .._util import safe_stream_writer
from ..ml_models import DEFAULT_KIND, get_model_meta, model_kinds

# 点名识别：(kind, 正则)。顺序有意义 —— 先认具体的再认宽泛的。
# 英文缩写/词用 ASCII 边界（允许紧邻汉字，避免命中 perf/bridge/ann_xxx 等词内子串）。
_NAMED = [
    ("catboost", re.compile(r"(?<![a-z0-9_])catboost(?![a-z0-9_])", re.I)),
    ("linear", re.compile(r"逻辑回归|线性回归|线性模型|岭回归|(?<![a-z0-9_])(?:logistic|ridge|lasso|linear)(?![a-z0-9_])", re.I)),
    ("random_forest", re.compile(r"随机森林|(?<![a-z0-9_])(?:random\s*forest|rf)(?![a-z0-9_])", re.I)),
    ("ann", re.compile(r"神经网络|深度学习|多层感知|(?<![a-z0-9_])(?:ann|mlp|neural\s*network|deep\s*learning|multi[- ]?layer\s*perceptron)(?![a-z0-9_])", re.I)),
]
# 英文名称用 ASCII 边界，允许紧邻汉字，避免命中 xgboost_score 等列名。
_UNSUPPORTED = re.compile(
    r"(?<![a-z0-9_])(?:xgboost|xgb|lightgbm|lgbm|catboost|gbdt|svm|knn|"
    r"support\s+vector\s+machine|decision\s+tree|naive\s+bayes)(?![a-z0-9_])"
    r"|梯度提升|支持向量机|决策树|近邻|朴素贝叶斯|贝叶斯",
    re.I,
)
_EXPLAIN = re.compile(r"可解释|解释性|看系数|系数|哪些因素|影响多大|影响程度|权重是多少")

_TASK_CN = {"binary_cls": t('mining.model_select.binary_classification'), "multi_cls": t('mining.model_select.multiclass_classification'), "regression": t('mining.model_select.regression')}


def ann_min_rows() -> int:
    """没点名时，行数达到它才推荐 ANN，否则推荐随机森林（.env MODEL_ANN_MIN_ROWS，默认 5000）。"""
    try:
        return max(0, int(os.getenv("MODEL_ANN_MIN_ROWS", "5000")))
    except ValueError:
        return 5000


def _label(kind: str) -> str:
    return str(get_model_meta(kind).get("label") or kind)


def _available_models_note(available: list[str]) -> str:
    if not available:
        return ""
    labels = t('mining.model_select.model_list_separator').join(_label(kind) for kind in available)
    return t('mining.model_select.currently_trainable_models', v1=labels)


def _named(text: str) -> tuple[str | None, str]:
    """返回 (点名的 kind, 原话里命中的词)；没点名返回 (None, "")。"""
    for kind, rx in _NAMED:
        m = rx.search(text or "")
        if m:
            return kind, m.group(0)
    return None, ""


def recommend(rows: int, user_raw: str, available: list[str]) -> tuple[str, str]:
    """规则推荐 (kind, 理由)。可用时优先遵循 ANN 和随机森林的样本量规则。"""
    if _EXPLAIN.search(user_raw or "") and "linear" in available:
        return "linear", t('mining.model_select.you_want_to_understand_each_factor_s')
    if rows < ann_min_rows() and "random_forest" in available:
        return "random_forest", t('mining.model_select.the_dataset_has_rows_a_relatively_small', v1=rows)
    if available and DEFAULT_KIND not in available:
        return available[0], t('mining.model_select.recommended_from_the_available_models')
    if rows >= ann_min_rows():
        return DEFAULT_KIND, t('mining.model_select.the_dataset_has_rows_enough_for_a', v1=rows)
    return DEFAULT_KIND, t('mining.model_select.using_the_default_neural_network')


def decide(user_raw: str, rows: int, task_type: str, available: list[str] | None = None) -> dict:
    """纯函数：选模型 + 写给用户的说明。返回 model_kind_selected 事件的字段。"""
    available = list(dict.fromkeys(available if available is not None else model_kinds()))
    rec_kind, rec_reason = recommend(rows, user_raw, available)
    named, word = _named(user_raw)
    out = {"model_kind": rec_kind, "named_by_user": bool(named), "named_word": word,
           "recommended_kind": rec_kind, "reason": rec_reason, "note": ""}

    if named is None:
        unsup = _UNSUPPORTED.search(user_raw or "")
        if unsup:
            out["note"] = t('mining.model_select.is_not_currently_supported_using_for_now', v1=unsup.group(0), v2=_label(rec_kind), v3=rec_reason)
            out["note"] += _available_models_note(available)
        else:
            out["note"] = t('mining.model_select.using_for_this_run', v1=_label(rec_kind), v2=rec_reason)
        return out

    if named not in available:
        out["note"] = t('mining.model_select.is_not_available_yet_using_for_now', v1=word, v2=_label(rec_kind), v3=rec_reason)
        out["note"] += _available_models_note(available)
        return out

    # 照用户点名的来
    out["model_kind"] = named
    out["reason"] = t('mining.model_select.using_as_requested', v1=_label(named))
    notes = [out["reason"] + t('analysis.text.full_stop')]
    # 同一家族里按任务类型自动对上（线性回归做分类 → 逻辑回归），说明一句
    if named == "linear":
        is_reg = task_type == "regression"
        said_reg = bool(re.search(r"线性回归|岭回归|ridge|lasso", word, re.I))
        said_cls = bool(re.search(r"逻辑回归|logistic", word, re.I))
        if said_reg and not is_reg:
            notes.append(t('mining.model_select.however_the_prediction_target_is_for_linear', v1=_TASK_CN.get(task_type, t('mining.model_select.classification'))))
        elif said_cls and is_reg:
            notes.append(t('mining.model_select.however_the_prediction_target_is_continuous_logistic'))
    if named != rec_kind:
        notes.append(t('mining.model_select.i_also_recommend_this_run_will_follow', v1=_label(rec_kind), v2=rec_reason))
    out["note"] = "".join(notes)
    return out


def create_model_select_node():
    """节点签名：(state) -> {"model_kind"}。读 user_raw / data_profile / task_type。"""

    async def model_select_node(state: dict) -> dict:
        writer = safe_stream_writer()
        profile = state.get("data_profile") or {}
        insight = state.get("mining_insight") or {}
        task_type = insight.get("task_type") or state.get("task_type") or "multi_cls"
        rows = int(profile.get("row_count") or 0)
        d = decide(state.get("user_raw", "") or "", rows, task_type)
        logger.info(f"model_select: {d}")
        # 教训 wiki T07：确定性规则节点无 prompt → 只查阅不注入（classic 下什么都不做）
        from ...lesson_wiki.consult import consult
        consult("mining", "model_select", {**state, "model_kind": d["model_kind"]},
                node="model_select", writer=writer, inject=False)
        from ...infra.streaming import stream_think
        await stream_think(writer, d["note"], stage="model_select")
        # ★ 不叫 model_selected：那是预测子系统"选中哪个已训练模型"的事件（字段完全不同）
        writer({"type": "model_kind_selected", "model_kind": d["model_kind"], "label": _label(d["model_kind"]),
                "named_by_user": d["named_by_user"], "recommended_kind": d["recommended_kind"],
                "reason": d["reason"], "message": d["note"]})
        # sandbox_dead 每次训练开始清掉：同一会话再训练时，上一次留下的标记不能让这次直接交付
        return {"model_kind": d["model_kind"], "sandbox_dead": False}

    return model_select_node
