"""A3: Whole-task trajectory snapshot eligibility, parameter transfer, and baseline_source reporting.

Responsibilities (aligned with 00_开发计划与验收.md and 02_Astra_轮次与经验接入.md):
- Validate snapshot plan completeness & eligibility for all 4 model families.
- Validate & transfer allowed hyperparameters onto first-round planning without
  overwriting task-owned fields (model_kind, task_type, target/features, splits,
  primary_metric, random_seed).
- Handle ANN non-LLM-schema field backfilling after _sanitize_plan and direct
  overlay on build_baseline_plan fallback.
- Format localized prompt references and report configuration lines for baseline_source.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from loguru import logger

from v3.infra.i18n import t

from .models import LOSS_FUNCTIONS, LR_SCHEDULERS, MINING_TASK_TYPES

# Non-LLM-schema ANN fields that _sanitize_plan resets to defaults and must be
# restored from a matched trajectory snapshot after sanitization.
ANN_NON_SCHEMA_FIELDS = frozenset({
    "weight_decay",
    "grad_clip",
    "lr_scheduler",
    "lr_scheduler_params",
    "use_class_weight",
    "loss_function",
    "use_early_stopping",
    "early_stop_patience",
})

_LEAKAGE_MARKERS = (
    "疑似标签泄露",
    "疑似泄露",
    "好得可疑",
    "target leakage",
    "label leakage",
    "suspiciously good",
)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_num(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _is_valid_hidden_layers(value: Any) -> bool:
    return (isinstance(value, list) and bool(value)
            and all(_is_int(h) and 1 <= h <= 1024 for h in value))


def _is_valid_max_features(value: Any) -> bool:
    if value in ("sqrt", "log2", None):
        return True
    if _is_int(value):
        return value >= 1
    if isinstance(value, float) and math.isfinite(value):
        return 0.0 < value <= 1.0
    return False


def is_complete_plan(model_kind: str | None, task_type: str | None, plan: dict | None) -> bool:
    """Return True iff `plan` contains a complete, valid hyperparameter set for `(model_kind, task_type)`."""
    if not isinstance(plan, dict) or not plan:
        return False
    kind = str(model_kind or "ann")
    task = str(task_type or "")
    if task not in MINING_TASK_TYPES:
        return False
    if plan.get("task_type") and plan.get("task_type") != task:
        return False
    if plan.get("model_kind") and plan.get("model_kind") != kind:
        return False

    if kind == "ann":
        return (
            _is_valid_hidden_layers(plan.get("hidden_layers"))
            and plan.get("activation") in ("relu", "tanh")
            and plan.get("optimizer") in ("adam", "sgd", "rmsprop")
            and _is_finite_num(plan.get("learning_rate")) and float(plan["learning_rate"]) > 0
            and _is_int(plan.get("batch_size")) and plan["batch_size"] > 0
            and _is_int(plan.get("num_epochs")) and plan["num_epochs"] > 0
        )
    if kind == "linear":
        if not (_is_int(plan.get("max_iter")) and plan["max_iter"] > 0):
            return False
        if task == "regression":
            return _is_finite_num(plan.get("alpha")) and float(plan["alpha"]) >= 0
        return _is_finite_num(plan.get("C")) and float(plan["C"]) > 0
    if kind == "random_forest":
        max_depth = plan.get("max_depth")
        return (
            _is_int(plan.get("n_estimators")) and plan["n_estimators"] > 0
            and _is_int(plan.get("min_samples_leaf")) and plan["min_samples_leaf"] >= 1
            and (max_depth is None or (_is_int(max_depth) and max_depth >= 1))
            and _is_valid_max_features(plan.get("max_features", "sqrt"))
        )
    if kind == "catboost":
        return (
            _is_int(plan.get("iterations")) and plan["iterations"] > 0
            and _is_finite_num(plan.get("learning_rate")) and 0 < float(plan["learning_rate"]) <= 1.0
            and _is_int(plan.get("depth")) and 1 <= plan["depth"] <= 16
            and _is_finite_num(plan.get("l2_leaf_reg")) and float(plan["l2_leaf_reg"]) > 0
        )
    return False


def has_leakage_warning(
    verdict: dict | None,
    trajectory: dict | None = None,
    state: dict | None = None,
) -> bool:
    """Detect outer-review leakage warnings across structured flags and zh/en verdict text."""
    for container in (verdict, trajectory, state):
        if isinstance(container, dict) and (
            container.get("leakage_warning") is True or container.get("suspicious") is True
        ):
            return True
    if isinstance(verdict, dict):
        haystack = " ".join(
            str(verdict.get(k) or "") for k in ("reason", "diagnosis_evidence")
        ).lower()
        if any(marker in haystack for marker in _LEAKAGE_MARKERS):
            return True
    return False


def evaluate_snapshot_eligibility(
    trajectory: dict | None,
    *,
    usability: str = "",
    verdict: dict | None = None,
    state: dict | None = None,
) -> tuple[bool, list[str], dict]:
    """Evaluate A3 recommendation eligibility and return `(eligible, reasons, delivered_plan)`."""
    reasons: list[str] = []
    if not isinstance(trajectory, dict):
        return False, ["missing_trajectory"], {}

    rounds = trajectory.get("rounds") or []
    delivered_round = trajectory.get("delivered_round")
    selected = (
        next(
            (r for r in rounds if isinstance(r, dict)
             and r.get("round") == delivered_round and r.get("status") == "succeeded"),
            None,
        )
        if _is_int(delivered_round)
        else None
    )
    if not _is_int(delivered_round) or selected is None:
        reasons.append("missing_delivered_round")

    if not bool(trajectory.get("delivery_verified")):
        reasons.append("delivery_unverified")

    delivered_plan = dict((selected or {}).get("training_plan") or {})
    model_kind = trajectory.get("model_kind") or (state or {}).get("model_kind") or "ann"
    task_type = trajectory.get("task_type") or (state or {}).get("task_type")
    if not is_complete_plan(model_kind, task_type, delivered_plan):
        reasons.append("incomplete_config")

    if str(usability or "").strip().lower() == "unusable":
        reasons.append("unusable_delivery")

    if has_leakage_warning(verdict, trajectory=trajectory, state=state):
        reasons.append("leakage_warning")

    return (len(reasons) == 0), reasons, delivered_plan


def _validate_catboost_transform(transform: Any, insight: dict) -> tuple[dict | None, str | None]:
    """Check column existence and dtype compatibility (numeric vs categorical) for CatBoost transform."""
    if transform is None:
        return None, None
    if not isinstance(transform, dict):
        return None, "invalid_value"
    op = transform.get("operation")
    left = transform.get("left")
    right = transform.get("right")
    output = transform.get("output")
    if (op not in ("ratio", "category_pair")
            or not all(isinstance(x, str) and x for x in (left, right, output))
            or left == right):
        return None, "invalid_value"

    numeric = {str(c) for c in (insight.get("numeric_features") or []) if c}
    categorical = {str(c) for c in (insight.get("categorical_features") or []) if c}
    all_features = numeric | categorical
    target = str(insight.get("target_column") or "")
    occupied = all_features | ({target} if target else set())
    if output in occupied:
        return None, "output_column_conflict"

    if op == "ratio":
        if left not in numeric or right not in numeric:
            if left not in all_features or right not in all_features:
                return None, "missing_column"
            return None, "incompatible_column_type"
    elif op == "category_pair":
        if left not in categorical or right not in categorical:
            if left not in all_features or right not in all_features:
                return None, "missing_column"
            return None, "incompatible_column_type"

    return {"operation": op, "left": left, "right": right, "output": output}, None


def extract_reusable_params(
    model_kind: str | None,
    task_type: str | None,
    snapshot_plan: dict | None,
    insight: dict | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate reusable parameters from a matched snapshot against current family/task/schema.

    Returns `(suggested_params, unadopted_reasons)`.
    Task-owned fields (model_kind, task_type, target/features, val_split, test_split,
    primary_metric, random_seed) are never returned in `suggested_params`.
    """
    kind = str(model_kind or "ann")
    task = str(task_type or "")
    plan = snapshot_plan if isinstance(snapshot_plan, dict) else {}
    ins = insight if isinstance(insight, dict) else {}
    is_cls = task != "regression"
    suggested: dict[str, Any] = {}
    unadopted: dict[str, str] = {}

    if kind == "ann":
        if "hidden_layers" in plan:
            if _is_valid_hidden_layers(plan["hidden_layers"]):
                suggested["hidden_layers"] = list(plan["hidden_layers"])
            else:
                unadopted["hidden_layers"] = "invalid_value"
        if "activation" in plan:
            if plan["activation"] in ("relu", "tanh"):
                suggested["activation"] = plan["activation"]
            else:
                unadopted["activation"] = "invalid_value"
        if "optimizer" in plan:
            if plan["optimizer"] in ("adam", "sgd", "rmsprop"):
                suggested["optimizer"] = plan["optimizer"]
            else:
                unadopted["optimizer"] = "invalid_value"
        if "learning_rate" in plan:
            if _is_finite_num(plan["learning_rate"]) and 0 < float(plan["learning_rate"]) <= 1.0:
                suggested["learning_rate"] = float(plan["learning_rate"])
            else:
                unadopted["learning_rate"] = "invalid_value"
        if "batch_size" in plan:
            if _is_int(plan["batch_size"]) and 1 <= plan["batch_size"] <= 4096:
                suggested["batch_size"] = int(plan["batch_size"])
            else:
                unadopted["batch_size"] = "invalid_value"
        if "num_epochs" in plan:
            if _is_int(plan["num_epochs"]) and 1 <= plan["num_epochs"] <= 1000:
                suggested["num_epochs"] = int(plan["num_epochs"])
            else:
                unadopted["num_epochs"] = "invalid_value"
        if "use_dropout" in plan:
            if isinstance(plan["use_dropout"], bool):
                suggested["use_dropout"] = plan["use_dropout"]
            else:
                unadopted["use_dropout"] = "invalid_value"
        if "dropout_p" in plan:
            if _is_finite_num(plan["dropout_p"]) and 0.0 <= float(plan["dropout_p"]) < 1.0:
                suggested["dropout_p"] = float(plan["dropout_p"]) if suggested.get("use_dropout", True) else 0.0
            else:
                unadopted["dropout_p"] = "invalid_value"
        if "use_batchnorm" in plan:
            if isinstance(plan["use_batchnorm"], bool):
                suggested["use_batchnorm"] = plan["use_batchnorm"]
            else:
                unadopted["use_batchnorm"] = "invalid_value"
        if "weight_decay" in plan:
            if _is_finite_num(plan["weight_decay"]) and 0.0 <= float(plan["weight_decay"]) <= 1.0:
                suggested["weight_decay"] = float(plan["weight_decay"])
            else:
                unadopted["weight_decay"] = "invalid_value"
        if "grad_clip" in plan:
            gc = plan["grad_clip"]
            if gc is None:
                suggested["grad_clip"] = None
            elif _is_finite_num(gc) and float(gc) > 0:
                suggested["grad_clip"] = float(gc)
            else:
                unadopted["grad_clip"] = "invalid_value"
        if "lr_scheduler" in plan:
            sched = plan["lr_scheduler"]
            if sched is None:
                suggested["lr_scheduler"] = None
            elif sched in LR_SCHEDULERS:
                suggested["lr_scheduler"] = sched
                params = plan.get("lr_scheduler_params")
                if isinstance(params, dict) and params:
                    suggested["lr_scheduler_params"] = dict(params)
            else:
                unadopted["lr_scheduler"] = "invalid_value"
        if "use_class_weight" in plan:
            val = plan["use_class_weight"]
            if not is_cls:
                if val:
                    unadopted["use_class_weight"] = "classification_only"
            elif isinstance(val, bool):
                suggested["use_class_weight"] = val
            else:
                unadopted["use_class_weight"] = "invalid_value"
        if "loss_function" in plan and not is_cls:
            lf = plan["loss_function"]
            if lf in (LOSS_FUNCTIONS - {"cross_entropy"}):
                suggested["loss_function"] = lf
            elif lf is not None:
                unadopted["loss_function"] = "invalid_value"
        if "use_early_stopping" in plan:
            if isinstance(plan["use_early_stopping"], bool):
                suggested["use_early_stopping"] = plan["use_early_stopping"]
            else:
                unadopted["use_early_stopping"] = "invalid_value"
        if "early_stop_patience" in plan:
            if _is_int(plan["early_stop_patience"]) and 1 <= plan["early_stop_patience"] <= 500:
                suggested["early_stop_patience"] = int(plan["early_stop_patience"])
            else:
                unadopted["early_stop_patience"] = "invalid_value"
        return suggested, unadopted

    if kind == "linear":
        if is_cls and "C" in plan:
            if _is_finite_num(plan["C"]) and float(plan["C"]) > 0:
                suggested["C"] = float(plan["C"])
            else:
                unadopted["C"] = "invalid_value"
        if not is_cls and "alpha" in plan:
            if _is_finite_num(plan["alpha"]) and float(plan["alpha"]) >= 0:
                suggested["alpha"] = float(plan["alpha"])
            else:
                unadopted["alpha"] = "invalid_value"
        if "max_iter" in plan:
            if _is_int(plan["max_iter"]) and 1 <= plan["max_iter"] <= 100000:
                suggested["max_iter"] = int(plan["max_iter"])
            else:
                unadopted["max_iter"] = "invalid_value"
        if "class_weight" in plan:
            cw = plan["class_weight"]
            if not is_cls:
                if cw is not None:
                    unadopted["class_weight"] = "classification_only"
            elif cw in (None, "balanced"):
                suggested["class_weight"] = cw
            else:
                unadopted["class_weight"] = "invalid_value"
        return suggested, unadopted

    if kind == "random_forest":
        if "n_estimators" in plan:
            if _is_int(plan["n_estimators"]) and 1 <= plan["n_estimators"] <= 5000:
                suggested["n_estimators"] = int(plan["n_estimators"])
            else:
                unadopted["n_estimators"] = "invalid_value"
        if "max_depth" in plan:
            md = plan["max_depth"]
            if md is None or (_is_int(md) and 1 <= md <= 200):
                suggested["max_depth"] = md
            else:
                unadopted["max_depth"] = "invalid_value"
        if "min_samples_leaf" in plan:
            if _is_int(plan["min_samples_leaf"]) and 1 <= plan["min_samples_leaf"] <= 1000:
                suggested["min_samples_leaf"] = int(plan["min_samples_leaf"])
            else:
                unadopted["min_samples_leaf"] = "invalid_value"
        if "max_features" in plan:
            if _is_valid_max_features(plan["max_features"]):
                suggested["max_features"] = plan["max_features"]
            else:
                unadopted["max_features"] = "invalid_value"
        if "class_weight" in plan:
            cw = plan["class_weight"]
            if not is_cls:
                if cw is not None:
                    unadopted["class_weight"] = "classification_only"
            elif cw in (None, "balanced", "balanced_subsample"):
                suggested["class_weight"] = cw
            else:
                unadopted["class_weight"] = "invalid_value"
        return suggested, unadopted

    if kind == "catboost":
        if "iterations" in plan:
            if _is_int(plan["iterations"]) and 1 <= plan["iterations"] <= 10000:
                suggested["iterations"] = int(plan["iterations"])
            else:
                unadopted["iterations"] = "invalid_value"
        if "learning_rate" in plan:
            if _is_finite_num(plan["learning_rate"]) and 0 < float(plan["learning_rate"]) <= 1.0:
                suggested["learning_rate"] = float(plan["learning_rate"])
            else:
                unadopted["learning_rate"] = "invalid_value"
        if "depth" in plan:
            if _is_int(plan["depth"]) and 1 <= plan["depth"] <= 16:
                suggested["depth"] = int(plan["depth"])
            else:
                unadopted["depth"] = "invalid_value"
        if "l2_leaf_reg" in plan:
            if _is_finite_num(plan["l2_leaf_reg"]) and float(plan["l2_leaf_reg"]) > 0:
                suggested["l2_leaf_reg"] = float(plan["l2_leaf_reg"])
            else:
                unadopted["l2_leaf_reg"] = "invalid_value"
        if "class_weight" in plan:
            cw = plan["class_weight"]
            if not is_cls:
                if cw is not None:
                    unadopted["class_weight"] = "classification_only"
            elif cw in (None, "balanced", "sqrt_balanced"):
                suggested["class_weight"] = cw
            else:
                unadopted["class_weight"] = "invalid_value"
        if "transform" in plan and plan["transform"] is not None:
            valid_tr, err = _validate_catboost_transform(plan["transform"], ins)
            if err:
                unadopted["transform"] = err
            elif valid_tr is not None:
                suggested["transform"] = valid_tr
        return suggested, unadopted

    return suggested, unadopted


def apply_snapshot_to_plan(
    model_kind: str | None,
    base_plan: dict,
    suggested: dict[str, Any],
    *,
    only_non_schema: bool = False,
) -> dict:
    """Apply validated snapshot parameters onto `base_plan`, preserving family invariants."""
    plan = dict(base_plan)
    kind = str(model_kind or "ann")
    for key, value in suggested.items():
        if only_non_schema and key not in ANN_NON_SCHEMA_FIELDS:
            continue
        plan[key] = list(value) if isinstance(value, list) else dict(value) if isinstance(value, dict) else value
    if kind == "ann":
        plan["weight_init"] = "xavier" if plan.get("activation") == "tanh" else "kaiming"
        if not plan.get("use_dropout"):
            plan["dropout_p"] = 0.0
        if plan.get("lr_scheduler") is None:
            plan["lr_scheduler_params"] = {}
    return plan


def build_baseline_source(
    match: dict,
    suggested: dict[str, Any],
    initial_unadopted: dict[str, str],
    final_plan: dict,
) -> dict[str, Any]:
    """Build the structured `baseline_source` record for state, trajectory, and report."""
    ev = match["event"]
    detail = match["detail"]
    adopted_fields: list[str] = []
    adopted_values: dict[str, Any] = {}
    unadopted: dict[str, str] = dict(initial_unadopted)
    for key in sorted(suggested):
        val = suggested[key]
        if final_plan.get(key) == val:
            adopted_fields.append(key)
            adopted_values[key] = val
        else:
            unadopted[key] = "overridden_by_planner"
    return {
        "source_thread_id": str(ev.get("thread_id") or (ev.get("evidence") or {}).get("thread_id") or ""),
        "source_round": detail.get("delivered_round"),
        "source_event_id": str(ev.get("event_id") or ""),
        "source_pattern_id": match.get("pattern_id"),
        "match_tier": str(match.get("tier") or ""),
        "engine": str(match.get("engine") or ""),
        "suggested": dict(suggested),
        "adopted_fields": adopted_fields,
        "adopted_values": adopted_values,
        "unadopted_fields": unadopted,
    }


def _tier_label(tier: str) -> str:
    if tier == "same_file":
        return t("mining.snapshot.tier_same_file")
    if tier == "same_schema":
        return t("mining.snapshot.tier_same_schema")
    if tier == "similar_intent":
        return t("mining.snapshot.tier_similar_intent")
    return tier


def _fmt_param_pairs(values: dict[str, Any]) -> str:
    if not values:
        return ""
    sep = t("mining.text.comma")
    parts = []
    for key in sorted(values):
        val = values[key]
        rendered = json.dumps(val, ensure_ascii=False, sort_keys=True) if isinstance(val, (dict, list)) else str(val)
        parts.append(f"{key}={rendered}")
    return sep.join(parts)


def format_snapshot_prompt(match: dict, suggested: dict[str, Any]) -> str:
    """Format a localized historical snapshot reference block for the ANN planning prompt."""
    if not suggested:
        return ""
    ev = match["event"]
    detail = match["detail"]
    src_tid = str(ev.get("thread_id") or "")
    src_round = detail.get("delivered_round")
    tier_text = _tier_label(str(match.get("tier") or ""))
    return "\n".join([
        t("mining.snapshot.prompt_heading"),
        t("mining.snapshot.prompt_intro", v1=src_tid, v2=src_round, v3=tier_text),
        t("mining.snapshot.prompt_params", v1=_fmt_param_pairs(suggested)),
    ])


def format_baseline_source_lines(baseline_source: dict | None) -> list[str]:
    """Render localized baseline_source provenance lines under report Training Configuration."""
    if not isinstance(baseline_source, dict) or not baseline_source.get("source_thread_id"):
        return []
    tier_text = _tier_label(str(baseline_source.get("match_tier") or ""))
    lines = [
        t(
            "mining.snapshot.report_source",
            v1=baseline_source.get("source_thread_id", ""),
            v2=baseline_source.get("source_round", 0),
            v3=tier_text,
        )
    ]
    adopted = baseline_source.get("adopted_values")
    if not isinstance(adopted, dict):
        fields = baseline_source.get("adopted_fields") or []
        suggested = baseline_source.get("suggested") or {}
        adopted = {k: suggested.get(k) for k in fields if k in suggested}
    if adopted:
        lines.append(t("mining.snapshot.report_adopted", v1=_fmt_param_pairs(adopted)))
    unadopted = baseline_source.get("unadopted_fields") or {}
    if isinstance(unadopted, dict) and unadopted:
        sep = t("mining.text.comma")
        skipped = sep.join(f"{k} ({unadopted[k]})" for k in sorted(unadopted))
        lines.append(t("mining.snapshot.report_unadopted", v1=skipped))
    return lines


def format_snapshot_lookup_message(snapshot_match: dict | None) -> str:
    """Format a user-facing bilingual message for round-0 trajectory snapshot lookup."""
    if not isinstance(snapshot_match, dict):
        return t("mining.snapshot.lookup_miss")
    ev = snapshot_match.get("event") or {}
    detail = snapshot_match.get("detail") or {}
    src_tid = str(ev.get("thread_id") or (ev.get("evidence") or {}).get("thread_id") or "")[:12]
    src_round = detail.get("delivered_round")
    tier_text = _tier_label(str(snapshot_match.get("tier") or ""))
    return t("mining.snapshot.lookup_hit", v1=src_tid, v2=src_round, v3=tier_text)


def emit_snapshot_lookup_event(writer, snapshot_match: dict | None) -> None:
    """Emit a UI-visible retrieval event right where trajectory snapshot lookup occurs."""
    hit = isinstance(snapshot_match, dict)
    if hit:
        ev = snapshot_match.get("event") or {}
        detail = snapshot_match.get("detail") or {}
        logger.info(
            f"mining_planning: 轨迹快照检索命中 source={str(ev.get('thread_id') or '')[:12]} "
            f"round={detail.get('delivered_round')} tier={snapshot_match.get('tier')}"
        )
    else:
        logger.info("mining_planning: 轨迹快照检索未命中（将按默认基线配置起步）")
    if writer is None:
        return
    try:
        from ..config import lesson_config
        msg = format_snapshot_lookup_message(snapshot_match)
        if lesson_config.engine == "wiki":
            payload: dict[str, Any] = {
                "type": "lessons_consulted",
                "decision_point": "trajectory_snapshot",
                "node": "mining_planning",
                "total": 1 if hit else 0,
                "injected": hit,
                "message": msg,
            }
            if hit:
                ev = snapshot_match.get("event") or {}
                detail = snapshot_match.get("detail") or {}
                payload["source_thread_id"] = str(ev.get("thread_id") or "")
                payload["source_round"] = detail.get("delivered_round")
                payload["match_tier"] = str(snapshot_match.get("tier") or "")
            writer(payload)
        else:
            writer({"type": "progress", "message": msg})
    except Exception:  # noqa: BLE001
        pass


def lookup_baseline_snapshot(
    state: dict,
    *,
    lesson_dir: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict | None:
    """Look up the best eligible historical trajectory snapshot under either wiki or classic engine."""
    try:
        from ..config import lesson_config
        from ..lesson_wiki.adapters.mining import is_trajectory_snapshot, select_best_snapshot
        from ..tools.lesson_meta import derive_event_fields, iter_lesson_records

        if lesson_dir is None:
            from ..agents.memory_agent import LESSONS_DIR
            lesson_dir = LESSONS_DIR
        lesson_path = Path(lesson_dir)

        if lesson_config.engine == "wiki":
            from ..lesson_wiki.retrieval import find_trajectory_snapshot
            match = find_trajectory_snapshot(state, db_path=db_path, lesson_dir=lesson_path)
            if match is not None:
                match["engine"] = "wiki"
            return match

        candidates = []
        for raw in iter_lesson_records(lesson_path, intent="mining"):
            ev = derive_event_fields(raw)
            if is_trajectory_snapshot(ev):
                candidates.append(ev)
        match = select_best_snapshot(candidates, state, lesson_dir=lesson_path)
        if match is not None:
            match["engine"] = "classic"
        return match
    except Exception as e:  # noqa: BLE001
        logger.warning(f"trajectory_snapshot: lookup failed (continuing normal planning): {type(e).__name__}: {e}")
        return None
