"""Ming lesson events derived from recorded training and review facts."""
from __future__ import annotations

import re
from typing import Any

from loguru import logger

from ...tools.lesson_meta import build_lesson_meta
from ..scenes.mining import MISSING, scene_of

# plan 动作的类别（分级优化：plan 覆写一级 vs 特征工程一级；skill 重写已退出常规循环）。
# 类别 = "<tier>:<动作键>"，动作键是排序后的动作名用 + 连接 —— 保留"具体哪个动作"，
# 否则 T05 按 act 段合并时会把 tune_lr 与 add_regularization 的效果混成一个均值。
_FEATURE_MARK = "escalate→feature"
_REWRITE_ACTIONS = {"skill_rewrite", "skill_fix"}

_SCENE_SHORT = {"<500": "<500", "500-2k": "500-2k", "2k-10k": "2k-10k", ">10k": ">10k"}


def action_category(actions: list | None) -> str:
    acts = [str(a) for a in (actions or []) if a]
    if not acts:
        return MISSING
    if _FEATURE_MARK in acts:
        return "feature:escalate"
    tier = "skill_rewrite" if set(acts) & _REWRITE_ACTIONS else "hparam"
    return f"{tier}:{'+'.join(sorted(set(acts)))}"


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def metric_name_of(state: dict, verdict: dict | None = None) -> str:
    name = str((verdict or {}).get("primary_metric_name") or "")
    if name:
        return name
    return "r2" if state.get("task_type") == "regression" else "f1_macro"


def _fmt(v: float | None) -> str:
    return "?" if v is None else f"{v:.3f}"


def _optimize_lesson(scene: dict, prev: dict, cat: str, metric: str,
                     before: float, after: float, effective: bool, round_no: Any) -> str:
    acts = [a for a in (prev.get("actions") or []) if a]
    hp = prev.get("hp_changes") or {}
    hp_s = "，".join(f"{k} {v}" for k, v in hp.items()) if hp else ""
    act_s = "特征工程" if cat == "feature:escalate" else "/".join(acts)
    diag = scene.get("diagnosis") or MISSING
    if scene.get("model_kind") == "catboost":
        from ...infra.i18n import get_lang
        if get_lang() == "en":
            return (f"[{scene['task_type']}] {diag}, {'/'.join(acts)} {hp}, {metric} "
                    f"{_fmt(before)} → {_fmt(after)} (round {round_no}, "
                    f"{'improved' if effective else 'no improvement'})")
    head = f"[{scene.get('task_type')}|{_SCENE_SHORT.get(scene.get('n_bucket'), scene.get('n_bucket'))}]"
    when = f"诊断 {diag} 时 " if diag != MISSING else ""
    return (f"{head} {when}{act_s}"
            + (f"（{hp_s}）" if hp_s else "")
            + f"，{metric} {_fmt(before)}→{_fmt(after)}"
            + f"（第{round_no}轮，{'有效' if effective else '无效'}）")


def _meta(state: dict, **kw) -> dict:
    return build_lesson_meta(
        intent="mining",
        profile=state.get("data_profile") or {},
        user_intent=state.get("user_raw", "") or "",      # 约定 8：原话
        **kw)


def harvest_optimize_events(state: dict, *, skill: str, verdict: dict | None = None,
                            min_delta: float | None = None) -> list[dict]:
    """Admit only measured parent/child transitions. Older histories lack split identity."""
    from ..round_evidence import plan_changes, valid_event
    if min_delta is None:
        from ...ann_agents.config import mining_config
        min_delta = mining_config.optimize_min_delta
    rows = {row["round"]: row for row in state.get("training_rounds") or []
            if isinstance(row, dict) and type(row.get("round")) is int}
    thread_id = str(state.get("thread_id") or "")
    events = []
    for number, row in sorted(rows.items()):
        parent = rows.get(row.get("parent_round"))
        if not parent:
            continue
        old, new = parent.get("training_plan") or {}, row.get("training_plan") or {}
        if not old or not new:
            continue
        changes = plan_changes(old, new)
        actions = row.get("actions") or []
        scene = scene_of(state, diagnosis=row.get("diagnosis"))
        before, after = _num(parent.get("metric_value")), _num(row.get("metric_value"))
        if before is None or after is None:
            continue
        metric, direction = row.get("metric_name"), row.get("direction")
        improved = after > before if direction == "higher" else after < before
        category = action_category(actions)
        # Parameters whose meaning depends on the unchanged training configuration.
        dependencies = {k: old.get(k) for k in ("transform", "optimizer", "activation",
                        "loss_function", "class_weight", "use_class_weight")
                        if k not in changes}
        event = {"skill": skill, "thread_id": thread_id, "model_kind": scene["model_kind"],
                 **_meta(state, stage="optimize_round", decision_point="optimize",
                         kind="practice" if improved else "anti_pattern", scene=scene,
                         action={"category": category, "detail": {"actions": actions,
                                 "parameter_changes": changes, "dependencies": dependencies}},
                         outcome={"metric": metric, "before": before, "after": after,
                                  "direction": direction, "effective": improved},
                         evidence={"source": "training_round", "thread_id": thread_id,
                                   "round": number, "parent_round": row["parent_round"],
                                   "validation_id": row.get("validation_id"),
                                   "parent_validation_id": parent.get("validation_id"),
                                   "parent_metric": parent.get("metric_name"),
                                   "parent_direction": parent.get("direction"),
                                   "status": row.get("status"), "parent_status": parent.get("status"),
                                   "min_delta": min_delta,
                                   "retrieved_lessons": row.get("retrieved_lessons", []),
                                   "applied_lessons": row.get("applied_lessons", [])})}
        if valid_event(event, min_delta):
            event["lesson"] = _optimize_lesson(scene, {"actions": actions, "hp_changes": changes},
                                               category, metric, before, after, improved, number)
            events.append(event)
    return events


def verdict_event_fields(state: dict, *, verdict: dict, metrics: dict,
                         plan: dict, delivery_checks: dict | None) -> dict:
    """train_verdict 记录要补的 L1 事件参数（传给 build_lesson_meta 的关键字参数）。

    outcome：有常数基线（deliver_check 的 dummy）时 before=dummy、after=最终主指标；
    没有就 outcome=None（不伪造基线）。kind 按 passed 判（与旧记录派生口径一致）。
    """
    from ...ann_agents.agents.optimize_dispatch import _val_metric
    thread_id = str(state.get("thread_id") or "")
    metric = metric_name_of(state, verdict)
    final = _val_metric(metrics or {})
    final = final if final > -1e8 else None
    base = ((delivery_checks or {}).get("baseline") or {})
    dummy = _num(base.get("dummy"))
    outcome = None
    if dummy is not None and final is not None:
        outcome = {"metric": metric, "before": dummy, "after": final,
                   "direction": "higher", "effective": final > dummy}
    kind = state.get("model_kind") or "ann"
    cfg_keys = ("hidden_layers", "optimizer", "learning_rate", "loss_function",
                "use_dropout", "use_batchnorm", "batch_size", "num_epochs")
    detail = {k: plan.get(k) for k in cfg_keys if plan.get(k) is not None}
    detail["optimize_rounds"] = int(state.get("optimize_iteration", 0) or 0)
    return {
        "decision_point": "planning",
        "kind": "practice" if verdict.get("passed") else "anti_pattern",
        "scene": scene_of(state, diagnosis=verdict.get("diagnosis")),
        "action": {"category": f"config:{kind}", "detail": detail},
        "outcome": outcome,
        "evidence": {"source": "train_verdict", "thread_id": thread_id},
    }


def harvest_trajectory_snapshot(state: dict, *, skill: str, verdict: dict | None = None,
                                usability: str = "") -> dict | None:
    """A3: Harvest one structured whole-task trajectory snapshot upon delivery.

    Admitted whenever at least one optimization round (round > 0) actually executed,
    regardless of whether later rounds improved or regressed. Stores pure structured
    JSON only (no Markdown tables, no PNGs, no preprocessing code, no model weights).
    Ineligible snapshots are still stored for traceability with eligible=False.
    """
    from ...ann_agents.trajectory_report import _executed_rounds
    from ...ann_agents.trajectory_snapshot import (
        evaluate_snapshot_eligibility,
        has_leakage_warning,
    )

    trajectory = state.get("training_trajectory")
    if not isinstance(trajectory, dict):
        trajectory = {"rounds": state.get("training_rounds") or []}
    rounds = _executed_rounds(trajectory)
    opt_rounds = sum(1 for row in rounds if row["round"] > 0)
    if opt_rounds <= 0:
        return None

    thread_id = str(trajectory.get("thread_id") or state.get("thread_id") or "")
    model_kind = str(trajectory.get("model_kind") or state.get("model_kind") or "ann")
    insight = state.get("mining_insight") or {}
    task_type = str(trajectory.get("task_type") or state.get("task_type") or insight.get("task_type") or "")
    target_column = str(trajectory.get("target_column") or insight.get("target_column") or "")
    numeric_features = list(trajectory.get("numeric_features") or insight.get("numeric_features") or [])
    categorical_features = list(trajectory.get("categorical_features") or insight.get("categorical_features") or [])

    eligible, ineligible_reasons, delivered_plan = evaluate_snapshot_eligibility(
        trajectory, usability=usability, verdict=verdict, state=state,
    )
    delivered_round = trajectory.get("delivered_round")
    highest_scoring_round = trajectory.get("highest_scoring_round")
    selection_reason = str(trajectory.get("selection_reason") or "unconfirmed")
    delivery_verified = bool(trajectory.get("delivery_verified"))
    leakage_warning = has_leakage_warning(verdict, trajectory=trajectory, state=state)
    content_sha256 = trajectory.get("content_sha256") or state.get("training_data_sha256")

    compact_rounds = []
    for row in rounds:
        is_failed = str(row.get("status") or "").strip().lower() == "failed"
        item = {
            "round": row["round"],
            "parent_round": row.get("parent_round"),
            "status": row.get("status"),
            "actions": list(row.get("actions") or []),
            "reason": str(row.get("reason") or ""),
            "metric_name": row.get("metric_name"),
            "metric_value": None if is_failed else _num(row.get("metric_value")),
            "delta": None if is_failed else _num(row.get("delta")),
        }
        for opt_key in ("diagnosis", "diagnosis_evidence", "error"):
            val = str(row.get(opt_key) or "").strip()
            if val:
                item[opt_key] = val
        compact_rounds.append(item)

    selected_row = next(
        (r for r in compact_rounds if r["round"] == delivered_round and r.get("status") == "succeeded"),
        None,
    )
    baseline_row = next(
        (r for r in compact_rounds if r["round"] == 0 and r.get("status") == "succeeded"),
        None,
    )
    metric_name = str(
        (selected_row or baseline_row or {}).get("metric_name")
        or metric_name_of(state, verdict)
    )
    metric_value = _num((selected_row or {}).get("metric_value"))
    baseline_value = _num((baseline_row or {}).get("metric_value"))

    outcome = None
    if baseline_value is not None and metric_value is not None:
        outcome = {
            "metric": metric_name,
            "before": baseline_value,
            "after": metric_value,
            "direction": "higher",
            "effective": metric_value >= baseline_value,
        }

    if isinstance(delivered_round, int) and not isinstance(delivered_round, bool):
        status_note = "" if eligible else "（仅追溯，不作建议）"
        summary = (
            f"[{task_type}|{model_kind}] 轨迹快照：{opt_rounds} 轮优化，"
            f"交付第 {delivered_round} 轮（{metric_name}={_fmt(metric_value)}）{status_note}"
        )
    else:
        summary = (
            f"[{task_type}|{model_kind}] 轨迹快照：{opt_rounds} 轮优化，"
            "未确认交付轮（仅追溯，不作建议）"
        )

    detail = {
        "model_kind": model_kind,
        "task_type": task_type,
        "target_column": target_column,
        "numeric_features": numeric_features,
        "categorical_features": categorical_features,
        "training_plan": delivered_plan,
        "metric_name": metric_name,
        "metric_value": metric_value,
        "baseline_metric_value": baseline_value,
        "optimize_rounds": opt_rounds,
        "delivered_round": delivered_round,
        "highest_scoring_round": highest_scoring_round,
        "selection_reason": selection_reason,
        "delivery_verified": delivery_verified,
        "usability": usability,
        "leakage_warning": leakage_warning,
        "eligible": eligible,
        "ineligible_reasons": ineligible_reasons,
        "content_sha256": content_sha256,
        "rounds": compact_rounds,
    }
    scene = scene_of(state, diagnosis=(verdict or {}).get("diagnosis"))
    return {
        "skill": skill,
        "lesson": summary,
        "thread_id": thread_id,
        "model_kind": model_kind,
        **_meta(
            state,
            stage="trajectory_snapshot",
            decision_point="planning",
            kind="practice" if eligible else "anti_pattern",
            scene=scene,
            action={"category": f"snapshot:{model_kind}", "detail": detail},
            outcome=outcome,
            evidence={
                "source": "trajectory_snapshot",
                "thread_id": thread_id,
                "delivered_round": delivered_round,
                "highest_scoring_round": highest_scoring_round,
                "selection_reason": selection_reason,
                "optimize_rounds": opt_rounds,
                "delivery_verified": delivery_verified,
                "usability": usability,
                "leakage_warning": leakage_warning,
                "eligible": eligible,
                "ineligible_reasons": ineligible_reasons,
            },
        ),
    }



# ============================================================
# T12：train_codegen 决策点（写代码被打回的错误类别）
# ============================================================
# 挂法同 script（T04）：图装配处把 inner_review / sandbox_train 各包一层，把这一轮被打回的
# 类别累积进 CODE_ERRORS_KEY；mining_memory 收尾时调 harvest_codegen_events 统一写。
# ★ 只存类别和异常类型，不存原文：issue 原文和 traceback 里有列名 / 用户数据。
# ★ 只收代码问题：沙箱卡死 / 模型取不回（sandbox_dead）、环境安装失败不是代码写错，不收。

CODE_ERRORS_KEY = "lesson_code_errors"
CODEGEN_STAGE = "codegen_fix"

# 类别 → 下次写代码时该怎么做（模板句，不含列名）
CODEGEN_RULES: dict[str, str] = {
    "leakage": "先划分训练/验证集，再只在训练集上 fit 预处理器（scaler / 编码器），验证集只 transform",
    "encoding": "类别特征进模型前必须编码（one-hot 或序号编码），不能直接转 float",
    "header_reassign": "不要重新给配置头常量（DATA_PATH / OUTPUT_DIR / TASK_TYPE 等）赋值，直接引用",
    "syntax": "输出前自查语法；代码里的标点只能用 ASCII 半角",
    "unsafe_call": "不要调用被禁止的系统函数（删文件、执行命令等）",
    "bad_column": "只引用数据里真实存在的列名，别按语义猜列名",
    "model_contract": "按本模型 skill 的契约写：估计器类型、模型落盘、只在训练集上 fit、指标字段齐全",
    "loss_output": "损失函数、输出层和标签类型要配套（分类 CrossEntropy + int64 标签，回归 MSE 类）",
    "train_logic": "训练循环要有 train / eval 切换，保留验证集最优权重并落盘",
    "no_metrics": "训练结束必须把 metrics.json 写到 OUTPUT_DIR",
    "static_other": "生成后先对照代码评审清单自查",
    "runtime": "训练脚本在沙箱运行时报 {exc}，生成时针对这类错误自查（常见：字符串列未编码、NaN 未处理、维度不一致）",
}
_TAG_CATEGORY = {"[泄露]": "leakage", "[编码]": "encoding", "[模型]": "model_contract",
    "[配套]": "loss_output", "[逻辑]": "train_logic",
    "[Leakage]": "leakage", "[Encoding]": "encoding", "[Model]": "model_contract",
    "[Compatibility]": "loss_output", "[Logic]": "train_logic"}
_ENV_PREFIXES = ("沙箱 torch/sklearn 安装失败", "训练环境准备失败", "模型文件取回失败",
    "Sandbox torch/sklearn installation failed", "Failed to prepare the training environment",
    "Failed to retrieve the model file")
_EXC_RE = re.compile(r"([A-Z][A-Za-z]*(?:Error|Exception))(?=:|\s|$)")


def classify_issue(issue: str, *, has_prep: bool) -> tuple[str, str]:
    """内评审一条 issue → (skill_role, category)。skill_role: prep | train。"""
    s = str(issue or "")
    for tag, cat in _TAG_CATEGORY.items():
        if s.startswith(tag):
            # 泄露 / 编码是合并两段代码查的：有独立预处理阶段时几乎都出在预处理里
            role = "prep" if has_prep and cat in ("leakage", "encoding") else "train"
            return role, cat
    role = "prep" if s.startswith(("[预处理代码]", "[Preprocessing code]")) else "train"
    if "语法错误" in s:
        return role, "syntax"
    if "安全检查失败" in s or "禁止调用" in s:
        return role, "unsafe_call"
    if "列名不存在" in s:
        return role, "bad_column"
    if "配置头常量" in s or "Configuration header constants" in s:
        return role, "header_reassign"
    return role, "static_other"


def runtime_category(train_error: str) -> tuple[str, str] | None:
    """沙箱运行报错 → (category, 异常类型)；环境 / 传输故障 → None（不是代码问题）。"""
    s = str(train_error or "")
    if not s or s.startswith(_ENV_PREFIXES):
        return None
    if "未找到 metrics.json" in s or "metrics.json was not found" in s:
        return "no_metrics", ""
    m = _EXC_RE.findall(s)
    return "runtime", (m[-1] if m else "")


def _append_errors(state: dict, out: dict, items: list[dict]) -> dict:
    if not items:
        return out
    return {**out, CODE_ERRORS_KEY: list(state.get(CODE_ERRORS_KEY) or []) + items}


def wrap_inner_review(core):
    """包 inner_review（同步）：打回时把本轮 issue 的类别追加进 CODE_ERRORS_KEY。"""
    def inner_review_node(state: dict) -> dict:
        out = core(state)
        try:
            if out and not out.get("inner_review_passed", True):
                has_prep = bool(state.get("preprocessing_code"))
                rnd = int(out.get("code_retry") or 0)
                cats = sorted({classify_issue(i, has_prep=has_prep) for i in (out.get("inner_review_issues") or [])})
                items = [{"src": "static", "round": rnd, "skill_role": r, "category": c, "exc": ""} for r, c in cats]
                out = _append_errors(state, out, items)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.harvest.mining: 记录代码评审打回失败（主流程照常）: {e}")
        return out
    return inner_review_node


def wrap_sandbox_train(core):
    """包 sandbox_train（同步）：运行时代码报错追加进 CODE_ERRORS_KEY；沙箱 / 环境故障不记。"""
    def sandbox_train_node(state: dict) -> dict:
        out = core(state)
        try:
            err = (out or {}).get("train_error")
            rc = runtime_category(err) if err and not out.get("sandbox_dead") else None
            if rc:
                item = {"src": "runtime", "round": int(out.get("code_retry") or 0),
                    "skill_role": "train", "category": rc[0], "exc": rc[1]}
                out = _append_errors(state, out, [item])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.harvest.mining: 记录训练报错失败（主流程照常）: {e}")
        return out
    return sandbox_train_node


def harvest_codegen_events(state: dict, *, train_skill: str) -> list[dict]:
    """本任务写代码被打回的类别 → 每个 (skill, 类别, 异常类型) 一条 train_codegen 事件。

    kind=anti_pattern（这次犯过）；最终是否修好记在 action.detail.fixed。
    outcome=None：没有可比读数，不伪造 before/after。场景 diagnosis 恒 `_`（写代码与诊断无关）。
    skill：预处理问题挂 ml_preprocessing，其余挂训练 skill 根名 —— 检索按根名过滤，
    所以每种模型（rf_* / linear_* / ann_* / 以后新加的）各自只拿到自己的经验，预处理经验共用。
    """
    errs = [e for e in (state.get(CODE_ERRORS_KEY) or []) if isinstance(e, dict) and e.get("category")]
    if not errs:
        return []
    fixed = bool(state.get("train_metrics"))
    thread_id = str(state.get("thread_id") or "")
    scene = scene_of(state, diagnosis=None)
    mk = state.get("model_kind") or "ann"
    groups: dict[tuple, int] = {}
    for e in errs:
        skill = "ml_preprocessing" if e.get("skill_role") == "prep" else train_skill
        k = (skill, str(e["category"]), str(e.get("exc") or ""))
        groups[k] = groups.get(k, 0) + 1
    events = []
    for (skill, cat, exc), n in sorted(groups.items()):
        rule = CODEGEN_RULES.get(cat, CODEGEN_RULES["static_other"]).format(exc=exc or "异常")
        what = "预处理" if skill == "ml_preprocessing" else "训练"
        done = "重试后修好" if fixed else "最终没修好"
        lesson = f"[{scene.get('task_type')}|{mk}] 写{what}代码时：{rule}（本次被打回 {n} 次，{done}）"
        cat_s = f"codefix:{cat}" + (f":{exc}" if exc else "")
        meta = _meta(state, stage=CODEGEN_STAGE, decision_point="train_codegen", kind="anti_pattern",
            scene=scene, outcome=None,
            action={"category": cat_s, "detail": {"times": n, "fixed": fixed, "code": what}},
            evidence={"source": "inner_review/sandbox_train", "thread_id": thread_id})
        events.append({"skill": skill, "lesson": lesson, "thread_id": thread_id, "model_kind": mk, **meta})
    return events
