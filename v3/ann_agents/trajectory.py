"""Mining's execution record. Round zero is the baseline; a retry replaces its logical round."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from .config import mining_config


def file_digest(path: str | None) -> str | None:
    if not path:
        return None
    try:
        with open(path, "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None


def record_round(state: dict, result: dict, validation_id: str | None) -> list[dict]:
    """Consume only fresh outputs of an attempted training run, including failed attempts."""
    number = state.get("optimize_iteration", 0)
    rounds = [row for row in state.get("training_rounds", []) if row["round"] != number]
    history = state.get("optimize_history") or []
    decision = history[-1] if number and history and history[-1].get("iteration") == number - 1 else {}
    parent_number = decision.get("parent_round")
    parent = next((row for row in rounds if row["round"] == parent_number), {})
    metrics = result.get("train_metrics") or {}
    metric = metrics.get("primary_metric_name") or (
        "r2" if state.get("task_type") == "regression" else mining_config.mining_pass_metric)
    value = metrics.get(metric)
    if value is None and metrics.get("primary_metric_name") == metric:
        value = metrics.get("val_metric_final")
    if result.get("train_error") or not isinstance(value, (float, int)) or not math.isfinite(value):
        value = None
    comparable = (value is not None and parent.get("metric_value") is not None
                  and metric == parent.get("metric_name")
                  and validation_id and validation_id == parent.get("validation_id"))
    plan = dict(state.get("training_plan") or {})
    parent_plan = parent.get("training_plan") or {}
    changes = {key: {"before": parent_plan.get(key), "after": plan.get(key)}
               for key in sorted(parent_plan.keys() | plan.keys())
               if parent and parent_plan.get(key) != plan.get(key)}
    feature_columns = None
    feature_file = (result.get("model_artifacts") or {}).get("feature_cols_path")
    if feature_file:
        try:
            columns = json.loads(Path(feature_file).read_bytes())
            if isinstance(columns, list) and all(isinstance(name, str) for name in columns):
                feature_columns = columns
        except (ValueError, OSError):
            pass  # Historical/generated scripts may omit a readable feature contract.
    rounds.append({
        "round": number, "parent_round": parent_number,
        "status": "failed" if result.get("train_error") else "succeeded",
        "error": result.get("train_error"), "actions": list(decision.get("actions") or []),
        "reason": decision.get("reason", ""), "diagnosis": decision.get("diagnosis", ""),
        "diagnosis_evidence": decision.get("diagnosis_evidence", ""),
        "metric_name": metric, "metric_value": value, "direction": "higher",
        "validation_id": validation_id, "delta": value - parent["metric_value"] if comparable else None,
        "training_plan": plan, "parameter_changes": changes,
        "feature_columns": feature_columns,
        "training_code_sha256": hashlib.sha256(state["training_code"].encode()).hexdigest()
        if state.get("training_code") else None,
        "selected_skills": list(state.get("selected_skills") or []),
        "preprocessing_sha256": hashlib.sha256(state["preprocessing_code"].encode()).hexdigest()
        if state.get("preprocessing_code") else None,
        "retrieved_lessons": list(decision.get("retrieved_lessons") or []),
        "applied_lessons": list(decision.get("applied_lessons") or []),
    })
    return sorted(rounds, key=lambda row: row["round"])


def delivery_trajectory(state: dict, number: int | None, artifacts: dict) -> dict:
    """Link the selected assets to their recorded run. Older checkpoints can lack round facts."""
    rounds = state.get("training_rounds") or []
    selected = next((row for row in rounds if row["round"] == number and row["status"] == "succeeded"), None)
    scored = [row for row in rounds if row["status"] == "succeeded" and row.get("metric_value") is not None]
    highest = None
    if scored and len({row["metric_name"] for row in scored}) == 1:
        highest = max(scored, key=lambda row: row["metric_value"])["round"]
    delivered = number if selected and artifacts.get("model_path") else None
    insight = state.get("mining_insight") or {}
    reason = "unconfirmed"
    if delivered is not None:
        reason = "highest_validation_score" if delivered == highest else "selected_by_delivery_policy"
    if delivered is not None and highest is not None and highest != delivered:
        if state.get("global_best", {}).get("round") == delivered:
            reason = "retained_global_best_snapshot"
        top = next(row for row in scored if row["round"] == highest)
        decision = top.get("snapshot_decision") or {}
        previous = decision.get("previous_best_score")
        if previous is not None and not decision["retained_as_best"]:
            if previous < decision["score"] <= previous + decision["min_delta"]:
                reason = "improvement_within_snapshot_tolerance"
    result = {
        "thread_id": state.get("thread_id"), "model_kind": state.get("model_kind", "ann"),
        "task_type": state.get("task_type"), "target_column": insight.get("target_column"),
        "numeric_features": list(insight.get("numeric_features") or []),
        "categorical_features": list(insight.get("categorical_features") or []),
        "content_sha256": state.get("training_data_sha256"), "rounds": rounds,
        "highest_scoring_round": highest, "delivered_round": delivered,
        "selection_reason": reason,
        "delivered_artifacts": {k: v for k, v in artifacts.items() if k.endswith("_path") and k != "report_path"},
    }
    if state.get("baseline_source"):
        result["baseline_source"] = dict(state["baseline_source"])
    return result
