"""Pure Markdown formatter for mining optimization trajectories.

Shared by:
- ``mining_memory._write_report`` (renders the trajectory section in ``report.md``).
- ``lesson_wiki.http`` (A3: renders ``trajectory_markdown`` on demand for
  ``GET /lessons/pattern/{id}`` so the Knowledge Graph detail panel can display
  the same 4-column GFM table without storing Markdown inside L1/L2).
"""
from __future__ import annotations

from decimal import Decimal
import math
import re
from typing import Any

from v3.infra.i18n import t

_UNEXECUTED_STATUSES = frozenset({
    "planned", "pending", "skipped", "unexecuted", "not_executed",
})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _executed_rounds(trajectory: dict | None) -> list[dict]:
    """Return executed rounds sorted by round number, keeping the final attempt per round."""
    if not isinstance(trajectory, dict):
        return []
    raw = trajectory.get("rounds")
    if not isinstance(raw, list) or not raw:
        return []
    by_number: dict[int, dict] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        number = row.get("round")
        if not _is_int(number) or number < 0:
            continue
        status = str(row.get("status") or "").strip().lower()
        if status in _UNEXECUTED_STATUSES:
            continue
        by_number[number] = row
    return [by_number[n] for n in sorted(by_number)]


def actual_optimization_rounds(trajectory: dict | None) -> int | None:
    """Count executed optimization rounds (round > 0). Returns None when no trajectory rounds exist."""
    rounds = _executed_rounds(trajectory)
    if not rounds:
        return None
    return sum(1 for row in rounds if row["round"] > 0)


def _escape_md_cell(text: Any) -> str:
    """Keep every GFM table cell strictly single-line with escaped literal pipes."""
    raw = "" if text is None else str(text)
    single_line = re.sub(r"\s+", " ", raw.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")).strip()
    if not single_line:
        return "-"
    # In GFM tables, a backslash immediately before '|' escapes the pipe, while
    # an even number of backslashes before '|' would leave the pipe unescaped.
    return re.sub(r"(\\*)\|", lambda m: m.group(1) * 2 + r"\|", single_line)


_NON_ANN_MODELS = frozenset({"random_forest", "linear", "catboost"})


def _action_label(action: str, model_kind: str | None = None) -> str:
    """Localize known optimization action codes dynamically using the current APP_LANG."""
    non_ann = str(model_kind or "").strip().lower() in _NON_ANN_MODELS
    if action == "tune_lr":
        return t("mining.optimize_dispatch.adjust_learning_rate")
    if action == "tune_batch_size":
        return t("mining.optimize_dispatch.adjust_batch_size")
    if action == "more_epochs":
        return t("mining.optimize_dispatch.increase_training_epochs")
    if action == "change_loss":
        return t("mining.optimize_dispatch.change_loss_function")
    if action == "balance_data":
        return t("mining.optimize_dispatch.address_class_imbalance_add_class_weights")
    if action == "add_capacity":
        return (t("mining.trajectory.action_add_capacity_non_ann") if non_ann
                else t("mining.optimize_dispatch.increase_network_capacity_deeper_wider"))
    if action == "reduce_capacity":
        return (t("mining.trajectory.action_reduce_capacity_non_ann") if non_ann
                else t("mining.optimize_dispatch.reduce_network_capacity_prevent_overfitting"))
    if action == "add_regularization":
        return (t("mining.trajectory.action_add_regularization_non_ann") if non_ann
                else t("mining.optimize_dispatch.increase_regularization_dropout_batchnorm_weight_decay"))
    if action == "change_optimizer":
        return t("mining.optimize_dispatch.change_optimizer")
    if action == "fix_init":
        return t("mining.optimize_dispatch.adjust_weight_initialization")
    if action == "reduce_regularization":
        return t("mining.optimize_dispatch.reduce_regularization")
    if action == "moderate_class_weight":
        return t("mining.trajectory.action_moderate_class_weight")
    if action in ("escalate→feature", "feature_engineering"):
        return t("mining.trajectory.action_escalate_feature")
    return action


def _diagnosis_label(diagnosis: str) -> str:
    if diagnosis == "underfit":
        return t("mining.optimize_dispatch.underfitting_insufficient_learning_capacity")
    if diagnosis == "overfit":
        return t("mining.optimize_dispatch.overfitting_good_training_performance_poor_generalization")
    if diagnosis == "imbalance":
        return t("mining.optimize_dispatch.class_imbalance")
    if diagnosis == "unstable":
        return t("mining.optimize_dispatch.unstable_training_gradient_issues")
    if diagnosis == "ok":
        return t("mining.optimize_dispatch.metrics_met_the_threshold")
    return diagnosis


def _format_metric(row: dict) -> str:
    status = str(row.get("status") or "").strip().lower()
    value = row.get("metric_value")
    if status == "failed" or not _is_finite_number(value):
        return t("mining.trajectory.failed")
    metric_name = str(row.get("metric_name") or "").strip()
    if metric_name:
        return f"{metric_name} = {float(value):.4f}"
    return f"{float(value):.4f}"


def _format_actions(raw_actions: Any, *, model_kind: str | None = None) -> str:
    if isinstance(raw_actions, str):
        items = [raw_actions.strip()] if raw_actions.strip() else []
    elif isinstance(raw_actions, (list, tuple)):
        items = [str(item).strip() for item in raw_actions if str(item).strip()]
    else:
        items = []
    if not items:
        return "-"
    sep = t("analysis.text.list_separator")
    return sep.join(_action_label(item, model_kind=model_kind) for item in items)


def _format_rationale(row: dict) -> str:
    reason = str(row.get("reason") or "").strip()
    if reason:
        return reason
    evidence = str(row.get("diagnosis_evidence") or "").strip()
    if evidence:
        return evidence
    diagnosis = str(row.get("diagnosis") or "").strip()
    if diagnosis:
        return _diagnosis_label(diagnosis)
    status = str(row.get("status") or "").strip().lower()
    if status == "failed":
        error = str(row.get("error") or "").strip()
        if error:
            return error
    return "-"


def render_trajectory_markdown(trajectory: dict | None, *, include_heading: bool = False) -> str:
    """Render a structured trajectory into localized Markdown (baseline + optional 4-column table).

    Returns an empty string when ``trajectory`` has no executed rounds (legacy state).
    """
    rounds = _executed_rounds(trajectory)
    if not rounds:
        return ""

    assert isinstance(trajectory, dict)
    round_map = {row["round"]: row for row in rounds}
    baseline = round_map.get(0)
    opt_rounds = [row for row in rounds if row["round"] > 0]

    raw_delivered = trajectory.get("delivered_round")
    delivered = raw_delivered if _is_int(raw_delivered) and raw_delivered in round_map else None
    selection_reason = str(trajectory.get("selection_reason") or "").strip().lower()
    unconfirmed = delivered is None and (selection_reason == "unconfirmed" or not selection_reason)

    best_badge = t("mining.trajectory.best_delivered_round")
    lines: list[str] = []
    if include_heading:
        lines.append(t("mining.trajectory.heading"))

    if baseline is not None:
        metric_text = _format_metric(baseline)
        if delivered == 0:
            lines.append(t("mining.trajectory.baseline_delivered", v1=metric_text, v2=best_badge))
        else:
            lines.append(t("mining.trajectory.baseline", v1=metric_text))

    if unconfirmed:
        lines.append(t("mining.trajectory.delivery_unconfirmed"))

    if opt_rounds:
        if lines:
            lines.append("")
        header = (
            f"| {_escape_md_cell(t('mining.trajectory.col_round'))} "
            f"| {_escape_md_cell(t('mining.trajectory.col_metric'))} "
            f"| {_escape_md_cell(t('mining.trajectory.col_action'))} "
            f"| {_escape_md_cell(t('mining.trajectory.col_rationale'))} |"
        )
        lines.append(header)
        lines.append("| --- | --- | --- | --- |")
        model_kind = trajectory.get("model_kind")
        for row in opt_rounds:
            number = row["round"]
            if delivered == number:
                round_text = t("mining.trajectory.round_delivered", v1=number, v2=best_badge)
            else:
                round_text = t("mining.trajectory.round_label", v1=number)
            metric_text = _format_metric(row)
            action_text = _format_actions(row.get("actions"), model_kind=model_kind)
            rationale_text = _format_rationale(row)
            lines.append(
                f"| {_escape_md_cell(round_text)} "
                f"| {_escape_md_cell(metric_text)} "
                f"| {_escape_md_cell(action_text)} "
                f"| {_escape_md_cell(rationale_text)} |"
            )

    return "\n".join(lines)


def _round_skip_reason(row: dict, rows: dict[int, dict], min_delta: float) -> tuple[str, float | None]:
    """Deterministically explain why an executed optimization round was not admitted as optimize_round."""
    from ..lesson_wiki.round_evidence import plan_changes

    status_str = str(row.get("status") or "").strip().lower()
    if status_str == "failed":
        return "failed_round", None
    actions = [str(a) for a in (row.get("actions") or []) if a]
    if any(a in ("escalate→feature", "feature_engineering") for a in actions):
        return "feature_engineering", None
    parent_no = row.get("parent_round")
    parent = rows.get(parent_no) if _is_int(parent_no) else None
    if not parent or str(parent.get("status") or "").strip().lower() != "succeeded":
        return "missing_parent", None
    val_id = row.get("validation_id")
    if not val_id or val_id != parent.get("validation_id"):
        return "validation_changed", None
    old_plan = parent.get("training_plan") or {}
    new_plan = row.get("training_plan") or {}
    if not old_plan or not new_plan or not plan_changes(old_plan, new_plan):
        return "no_param_change", None
    before = parent.get("metric_value")
    after = row.get("metric_value")
    if _is_finite_number(before) and _is_finite_number(after):
        delta_dec = Decimal(str(after)) - Decimal(str(before))
        delta_val = float(after) - float(before)
        if abs(delta_dec) <= Decimal(str(min_delta)):
            return "delta_below_threshold", delta_val
        return "uncomparable", delta_val
    return "uncomparable", None


def build_consolidation_summary(
    state: dict,
    *,
    verdict_written: bool,
    train_skill: str,
    optimize_events: list[dict] | None,
    codegen_events: list[dict] | None,
    snapshot_event: dict | None,
    min_delta: float | None = None,
) -> dict[str, Any]:
    """Build the ground-truth experience consolidation summary after lesson persistence."""
    if min_delta is None:
        from .config import mining_config
        min_delta = mining_config.optimize_min_delta
    opt_list = [e for e in (optimize_events or []) if isinstance(e, dict)]
    code_list = [e for e in (codegen_events or []) if isinstance(e, dict)]
    snap_ev = snapshot_event if isinstance(snapshot_event, dict) else None

    trajectory = state.get("training_trajectory")
    if not isinstance(trajectory, dict):
        trajectory = {"rounds": state.get("training_rounds") or []}
    executed = _executed_rounds(trajectory)
    row_map = {row["round"]: row for row in executed}

    admitted_by_round: dict[int, dict] = {}
    for ev in opt_list:
        rnd = (ev.get("evidence") or {}).get("round")
        if _is_int(rnd):
            admitted_by_round[rnd] = ev

    round_decisions: list[dict[str, Any]] = []
    for row in executed:
        number = row["round"]
        if number <= 0:
            continue
        if number in admitted_by_round:
            ev = admitted_by_round[number]
            outcome = ev.get("outcome") or {}
            before, after = outcome.get("before"), outcome.get("after")
            delta_val = (float(after) - float(before)
                         if _is_finite_number(before) and _is_finite_number(after)
                         else (float(row["delta"]) if _is_finite_number(row.get("delta")) else None))
            effective = bool(outcome.get("effective"))
            round_decisions.append({
                "round": number,
                "admitted": True,
                "effective": effective,
                "delta": delta_val,
                "reason": "admitted_effective" if effective else "admitted_ineffective",
            })
        else:
            reason_code, delta_val = _round_skip_reason(row, row_map, float(min_delta))
            round_decisions.append({
                "round": number,
                "admitted": False,
                "effective": None,
                "delta": delta_val,
                "reason": reason_code,
            })

    if snap_ev is not None:
        detail = (snap_ev.get("action") or {}).get("detail") or {}
        snap_info = {
            "written": True,
            "eligible": bool(detail.get("eligible")),
            "delivered_round": detail.get("delivered_round"),
            "ineligible_reasons": list(detail.get("ineligible_reasons") or []),
            "opt_rounds": int(detail.get("optimize_rounds") or len(round_decisions)),
        }
    else:
        snap_info = {
            "written": False,
            "eligible": False,
            "delivered_round": None,
            "ineligible_reasons": [],
            "opt_rounds": len(round_decisions),
        }

    return {
        "verdict": {"written": bool(verdict_written), "skill": str(train_skill or "")},
        "optimize_rounds": round_decisions,
        "snapshot": snap_info,
        "codegen": {
            "count": len(code_list),
            "skills": sorted({str(ev.get("skill") or "") for ev in code_list if ev.get("skill")}),
        },
        "min_delta": float(min_delta),
    }


def _ineligible_reason_label(code: str) -> str:
    if code == "missing_delivered_round":
        return t("mining.consolidation.ineligible_missing_delivered_round")
    if code == "delivery_unverified":
        return t("mining.consolidation.ineligible_delivery_unverified")
    if code == "incomplete_config":
        return t("mining.consolidation.ineligible_incomplete_config")
    if code == "unusable_delivery":
        return t("mining.consolidation.ineligible_unusable_delivery")
    if code == "leakage_warning":
        return t("mining.consolidation.ineligible_leakage_warning")
    return code


def _round_skip_label(item: dict, min_delta: float) -> str:
    code = str(item.get("reason") or "uncomparable")
    if code == "delta_below_threshold":
        delta = item.get("delta")
        if _is_finite_number(delta):
            return t("mining.consolidation.skip_delta_with_val", v1=f"{float(delta):+.4f}", v2=f"{min_delta:g}")
        return t("mining.consolidation.skip_delta", v1=f"{min_delta:g}")
    if code == "failed_round":
        return t("mining.consolidation.skip_failed")
    if code == "feature_engineering":
        return t("mining.consolidation.skip_feature")
    if code == "validation_changed":
        return t("mining.consolidation.skip_validation_changed")
    if code == "no_param_change":
        return t("mining.consolidation.skip_no_param_change")
    if code == "missing_parent":
        return t("mining.consolidation.skip_missing_parent")
    return t("mining.consolidation.skip_uncomparable")


def render_consolidation_markdown(consolidation: dict | None) -> str:
    """Render localized Markdown describing what experiences were consolidated (or skipped)."""
    if not isinstance(consolidation, dict):
        return ""
    lines = [t("mining.consolidation.heading")]
    verdict = consolidation.get("verdict") or {}
    if verdict.get("written"):
        skill = str(verdict.get("skill") or "")
        if skill:
            lines.append(t("mining.consolidation.verdict_written", v1=skill))
        else:
            lines.append(t("mining.consolidation.verdict_written_no_skill"))
    else:
        lines.append(t("mining.consolidation.verdict_skipped"))

    opt_rounds = list(consolidation.get("optimize_rounds") or [])
    min_delta = float(consolidation.get("min_delta") or 0.0)
    if not opt_rounds:
        lines.append(t("mining.consolidation.rounds_not_triggered"))
    else:
        admitted_cnt = sum(1 for r in opt_rounds if r.get("admitted"))
        lines.append(t("mining.consolidation.rounds_summary",
                       v1=admitted_cnt, v2=len(opt_rounds), v3=f"{min_delta:g}"))
        for item in opt_rounds:
            rnd = item["round"]
            if item.get("admitted"):
                delta = item.get("delta")
                delta_str = f"{float(delta):+.4f}" if _is_finite_number(delta) else "-"
                if item.get("effective"):
                    lines.append(t("mining.consolidation.round_admitted_effective", v1=rnd, v2=delta_str))
                else:
                    lines.append(t("mining.consolidation.round_admitted_ineffective", v1=rnd, v2=delta_str))
            else:
                lines.append(t("mining.consolidation.round_skipped",
                               v1=rnd, v2=_round_skip_label(item, min_delta)))

    snap = consolidation.get("snapshot") or {}
    if not snap.get("written"):
        lines.append(t("mining.consolidation.snapshot_not_written"))
    elif snap.get("eligible"):
        lines.append(t("mining.consolidation.snapshot_eligible", v1=snap.get("delivered_round")))
    else:
        sep = t("mining.text.comma")
        reasons = sep.join(_ineligible_reason_label(str(r)) for r in (snap.get("ineligible_reasons") or []))
        if reasons:
            lines.append(t("mining.consolidation.snapshot_trace_only_reason", v1=reasons))
        else:
            lines.append(t("mining.consolidation.snapshot_trace_only"))

    codegen = consolidation.get("codegen") or {}
    if int(codegen.get("count") or 0) > 0:
        sep = t("mining.text.comma")
        skills = sep.join(str(s) for s in (codegen.get("skills") or []))
        lines.append(t("mining.consolidation.codegen_written", v1=int(codegen["count"]), v2=skills or "-"))

    return "\n".join(lines)


def format_consolidation_progress(consolidation: dict | None) -> str:
    """Format a concise localized UI progress message summarizing consolidated experiences."""
    if not isinstance(consolidation, dict):
        return ""
    parts: list[str] = []
    verdict = consolidation.get("verdict") or {}
    if verdict.get("written"):
        skill = str(verdict.get("skill") or "")
        parts.append(
            t("mining.consolidation.progress_verdict_skill", v1=skill)
            if skill else t("mining.consolidation.progress_verdict")
        )

    opt_rounds = list(consolidation.get("optimize_rounds") or [])
    snap = consolidation.get("snapshot") or {}
    if not opt_rounds:
        parts.append(t("mining.consolidation.progress_no_opt_rounds"))
    else:
        admitted = [item["round"] for item in opt_rounds if item.get("admitted")]
        if admitted:
            sep = t("analysis.text.list_separator")
            nums = sep.join(str(r) for r in admitted)
            parts.append(t("mining.consolidation.progress_rounds_admitted",
                           v1=len(admitted), v2=len(opt_rounds), v3=nums))
        else:
            parts.append(t("mining.consolidation.progress_rounds_none", v1=len(opt_rounds)))
        if snap.get("written"):
            if snap.get("eligible"):
                parts.append(t("mining.consolidation.progress_snapshot_eligible",
                               v1=snap.get("delivered_round")))
            else:
                parts.append(t("mining.consolidation.progress_snapshot_trace_only"))

    codegen = consolidation.get("codegen") or {}
    if int(codegen.get("count") or 0) > 0:
        parts.append(t("mining.consolidation.progress_codegen", v1=int(codegen["count"])))

    if not parts:
        return t("mining.consolidation.progress_empty")
    return t("mining.consolidation.progress_prefix", v1=t("analysis.text.semicolon").join(parts))
