"""Evidence contract for a measured change between two completed training rounds."""
from decimal import Decimal
from math import isfinite


def plan_changes(before: dict, after: dict) -> dict:
    """Keep the whole parameter transition, excluding the planner's narrative."""
    return {key: {"before": before.get(key), "after": after.get(key)}
            for key in sorted(before.keys() | after.keys())
            if key != "planner_reasoning" and before.get(key) != after.get(key)}


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def valid_event(event: dict, min_delta=None) -> bool:
    """Use the same strict admission test for harvesting, compilation and lookup."""
    evidence = event.get("evidence") or {}
    outcome = event.get("outcome") or {}
    action = event.get("action")
    if not isinstance(action, dict):
        return False
    detail = action.get("detail") or {}
    scene = event.get("scene") or {}
    if not all(isinstance(item, dict) for item in (evidence, outcome, detail, scene)):
        return False
    parent, child = evidence.get("parent_round"), evidence.get("round")
    changes = detail.get("parameter_changes")
    actions = detail.get("actions")
    if not (event.get("stage") == "optimize_round" and event.get("decision_point") == "optimize"
            and evidence.get("source") == "training_round" and evidence.get("thread_id")
            and evidence["thread_id"] == event.get("thread_id")
            and type(parent) is int and type(child) is int and 0 <= parent < child
            and evidence.get("status") == evidence.get("parent_status") == "succeeded"
            and evidence.get("validation_id") and evidence["validation_id"] == evidence.get("parent_validation_id")
            and outcome.get("metric") and outcome["metric"] == evidence.get("parent_metric")
            and outcome.get("direction") in ("higher", "lower")
            and outcome["direction"] == evidence.get("parent_direction")
            and all(scene.get(k) not in (None, "", "_") for k in ("model_kind", "task_type", "diagnosis"))
            and isinstance(actions, list) and actions and all(isinstance(a, str) and a for a in actions)
            and isinstance(changes, dict) and changes and isinstance(detail.get("dependencies", {}), dict)
            and all(isinstance(pair, dict) and {"before", "after"} <= pair.keys()
                    and pair["before"] != pair["after"] for pair in changes.values())):
        return False
    before, after = outcome.get("before"), outcome.get("after")
    threshold = evidence.get("min_delta")
    if min_delta is None:
        min_delta = threshold
    if not all(_number(n) for n in (before, after, threshold, min_delta)) or min(threshold, min_delta) < 0:
        return False
    # Decimal representations keep .60 -> .61 exactly on a .01 boundary.
    delta = Decimal(str(after)) - Decimal(str(before))
    improved = delta > 0 if outcome["direction"] == "higher" else delta < 0
    return (abs(delta) > Decimal(str(max(threshold, min_delta)))
            and outcome.get("effective") is improved
            and event.get("kind") == ("practice" if improved else "anti_pattern"))
