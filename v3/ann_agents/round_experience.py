"""Select among Ming's executable plans using comparable historical action groups."""
from collections import defaultdict
from itertools import combinations

from loguru import logger

from ..config import lesson_config
from ..lesson_wiki.round_evidence import plan_changes
from .config import mining_config
from .ml_models import train_skill_for


def _find_hits(state, candidates):
    from ..lesson_wiki.adapters.mining import matching_round
    from ..lesson_wiki.retrieval import search_patterns
    from ..tools.lesson_retrieval import search_lessons

    kind, task = state.get("model_kind") or "ann", state.get("task_type")
    metric = ((state.get("outer_review") or {}).get("primary_metric_name")
              or (state.get("train_metrics") or {}).get("primary_metric_name")
              or ("r2" if task == "regression" else mining_config.mining_pass_metric))
    threshold = mining_config.optimize_min_delta
    skill = train_skill_for(kind, task)
    query = {**state, "optimize_candidates": candidates, "optimize_metric": metric,
             "optimize_min_delta": threshold}
    if lesson_config.engine == "wiki":
        hits = search_patterns("mining", "optimize", state=query, skill=skill, limit=2**31-1)
        return [(frozenset(h["actions"]), h["pattern"]["id"], h["pattern"]["kind"] == "practice",
                 set(h["tasks"])) for h in hits]
    # CatBoost already supports the classic store. Match its structured records to the
    # same candidate transitions before assigning an independent-task vote.
    scope = {"model_kind": kind, "task_type": task, "diagnosis": state.get("diagnosis"),
             "target": (state.get("mining_insight") or {}).get("target_column")}
    hits = search_lessons(skill, intent="mining", profile=state.get("data_profile"), limit=2**31-1,
                          user_intent=state.get("user_raw", ""), optimize_scene=scope)
    result = []
    for hit in hits:
        event = hit["record"]
        if hit["tier"] in ("other", "unknown") or not matching_round(event, query):
            continue
        source = event["evidence"]["thread_id"]
        detail = event["action"]["detail"]
        result.append((frozenset(detail["actions"]), event["event_id"], event["outcome"]["effective"], {source}))
    return result


def select_actions(state, actions, build_plan, *, single=False, matched=None):
    """Return actions, matched pattern IDs, and IDs that changed the executable plan."""
    default = actions[:1] if single else actions
    if not actions or (lesson_config.engine != "wiki" and state.get("model_kind") != "catboost"):
        return default, [], []
    old = state.get("training_plan") or {}
    groups, candidates = [], []
    # The diagnosis is bounded by the family's action whitelist. Prefer retaining the
    # largest part of that diagnosis when only a harmful combination must be avoided.
    sizes = [1] if single else range(len(actions), 0, -1)
    for size in sizes:
        for group in combinations(actions, size):
            changes = plan_changes(old, build_plan(list(group)))
            if changes:
                groups.append(list(group))
                candidates.append({"actions": list(group), "parameter_changes": changes})
    try:
        hits = _find_hits(state, candidates) if candidates else []
    except Exception as error:
        logger.warning(f"Ming optimize lesson lookup failed: {error}")
        return default, [], []
    if matched is not None:
        matched.extend(hits)
    retrieved = list(dict.fromkeys(key for _, key, _, _ in hits))
    if not hits:
        return default, [], []
    support = defaultdict(lambda: (set(), set()))
    for group, _, positive, tasks in hits:
        support[group][int(positive)].update(tasks - {state.get("thread_id")})
    scores = {group: len(pos) - len(neg) for group, (neg, pos) in support.items()}
    harmful = [group for group, score in scores.items() if score < 0]
    safe = [group for group in groups if not any(bad <= set(group) for bad in harmful)]
    chosen = max(safe, key=lambda g: scores.get(frozenset(g), 0)) if safe else []
    if not harmful and not any(score > 0 for score in scores.values()):
        return default, retrieved, []
    if chosen and plan_changes(old, build_plan(chosen)) == plan_changes(old, build_plan(default)):
        return default, retrieved, []
    applied = [key for group, key, positive, _ in hits
               if (positive and scores[group] > 0 and group == set(chosen))
               or (not positive and scores[group] < 0 and group <= set(default)
                   and not group <= set(chosen))]
    return chosen, retrieved, list(dict.fromkeys(applied))
