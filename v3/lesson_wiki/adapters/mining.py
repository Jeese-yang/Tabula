"""mining 适配器（T05）。

签名：`mining|<decision_point>|<task_type>|n:<n_bucket>|f:<f_bucket>|imb:<imbalance>|diag:<diagnosis>|act:<action.category>`

【旧记录（T02 之前写的 train_verdict）没有 scene】
那些记录的正文是**我们自己的模板句**（mining_memory 写的），结构固定：
    "[binary_cls] 样本~500 特征~9 经 6 轮优化仍建模失败（…）"
    "[regression] 样本~500 经 2 轮优化仍未达标，最终诊断 underfit；…"
error_digest 是 "[unusable] imbalance" / "[marginal] overfit" 这种形态。
从模板里按正则取 task_type / 样本 / 特征 / 诊断是**确定性**的（解析的是代码写出的格式，
不是 LLM 的话），比全记 `_` 让 9 条旧记录挤进一个签名有用得多。取不到的仍记 `_`。
action 按新 verdict 事件的口径补 `config:<model_kind>`，让新旧 verdict 能落到同一签名。
"""
from __future__ import annotations

import hashlib
import json
import re

from ..adapter import MISSING, register, seg
from ..scenes import mining as SC

_TASK_RE = re.compile(r"^\s*\[(binary_cls|multi_cls|regression)\]")
_N_RE = re.compile(r"样本~(\d+)")
_F_RE = re.compile(r"特征~(\d+)")
_DIAG_RE = re.compile(r"^\s*\[[a-z_]+\]\s*([a-z_]+)")


def legacy_scene(event: dict) -> dict:
    lesson = str(event.get("lesson") or "")
    task = _TASK_RE.search(lesson)
    n = _N_RE.search(lesson)
    f = _F_RE.search(lesson)
    diag = _DIAG_RE.search(str(event.get("error_digest") or ""))
    task_type = task.group(1) if task else MISSING
    return {
        "task_type": task_type,
        "n_bucket": SC.n_bucket(int(n.group(1))) if n else MISSING,
        "f_bucket": SC.f_bucket(int(f.group(1))) if f else MISSING,
        # 旧记录没存类别占比：回归恒 na，分类记 _（不猜）
        "imbalance": "na" if task_type == "regression" else MISSING,
        "model_kind": str(event.get("model_kind") or "ann"),
        "diagnosis": diag.group(1) if diag else MISSING,
    }


def scene_for_event(event: dict) -> dict:
    sc = event.get("scene")
    return sc if isinstance(sc, dict) and sc else legacy_scene(event)


def action_category(event: dict) -> str:
    act = event.get("action")
    if isinstance(act, dict) and act.get("category"):
        return str(act["category"])
    if event.get("stage") == "train_verdict":
        return f"config:{event.get('model_kind') or 'ann'}"
    return MISSING


def is_round_decision(event: dict) -> bool:
    return event.get("intent") == "mining" and event.get("decision_point") == "optimize"


def is_trajectory_snapshot(event: dict) -> bool:
    evidence = event.get("evidence") if isinstance(event.get("evidence"), dict) else {}
    return (event.get("intent") == "mining"
            and (event.get("stage") == "trajectory_snapshot"
                 or evidence.get("source") == "trajectory_snapshot"))


def is_snapshot_signature(signature: str) -> bool:
    return any(part.startswith("act:snapshot:") for part in str(signature or "").split("|"))


_SNAPSHOT_TIER_RANK = {"same_file": 0, "same_schema": 1, "similar_intent": 2}
_SIMILAR_INTENT_MIN_JACCARD = 0.3


def _intent_bigrams(text: str | None) -> set[str]:
    compact = re.sub(r"\s+", "", str(text or "")).lower()
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[i:i + 2] for i in range(len(compact) - 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _snapshot_eligible(event: dict, detail: dict) -> bool:
    from ...ann_agents.trajectory_snapshot import is_complete_plan
    evidence = event.get("evidence") if isinstance(event.get("evidence"), dict) else {}
    if detail.get("eligible") is False or evidence.get("eligible") is False:
        return False
    delivered = detail.get("delivered_round")
    if not (isinstance(delivered, int) and not isinstance(delivered, bool)):
        return False
    if not bool(detail.get("delivery_verified")):
        return False
    if str(detail.get("usability") or "").strip().lower() == "unusable":
        return False
    if bool(detail.get("leakage_warning")):
        return False
    kind = str(detail.get("model_kind") or event.get("model_kind") or "")
    task = str(detail.get("task_type") or (event.get("scene") or {}).get("task_type") or "")
    return is_complete_plan(kind, task, detail.get("training_plan"))


def select_best_snapshot(candidates: list[dict], state: dict, *, lesson_dir=None) -> dict | None:
    """Select at most one eligible trajectory snapshot matching `(model_kind, task_type)`.

    Priority: same_file > same_schema > similar_intent; lower tiers are rejected.
    Within the highest matched tier, choose the most recent snapshot. Cross-task
    absolute metric values are never used for ranking.
    """
    from ...ann_agents.trajectory import file_digest
    from ...tools.lesson_meta import fingerprint_profile, schema_fingerprint

    insight = state.get("mining_insight") or {}
    want_kind = str(state.get("model_kind") or "ann")
    want_task = str(state.get("task_type") or insight.get("task_type") or "")
    if not want_kind or not want_task:
        return None
    want_tid = str(state.get("thread_id") or "")
    profile = state.get("data_profile") or {}
    want_file_fp = fingerprint_profile(profile)
    want_schema_fp = schema_fingerprint(profile)
    want_sha = str(state.get("training_data_sha256") or file_digest(state.get("file_path")) or "")
    user_raw = str(state.get("user_raw") or "")
    want_grams = _intent_bigrams(user_raw)

    eligible_items: list[tuple[int, dict, dict]] = []
    for idx, ev in enumerate(candidates or []):
        if not isinstance(ev, dict) or not is_trajectory_snapshot(ev):
            continue
        detail = (ev.get("action") or {}).get("detail")
        if not isinstance(detail, dict):
            continue
        evidence = ev.get("evidence") if isinstance(ev.get("evidence"), dict) else {}
        cand_tid = str(ev.get("thread_id") or evidence.get("thread_id") or "")
        if want_tid and cand_tid == want_tid:
            continue
        cand_kind = str(detail.get("model_kind") or ev.get("model_kind") or (ev.get("scene") or {}).get("model_kind") or "")
        cand_task = str(detail.get("task_type") or (ev.get("scene") or {}).get("task_type") or "")
        if cand_kind != want_kind or cand_task != want_task:
            continue
        if not _snapshot_eligible(ev, detail):
            continue
        order_seq = ev.get("_order_seq")
        seq = int(order_seq) if isinstance(order_seq, int) else idx
        eligible_items.append((seq, ev, detail))

    if not eligible_items:
        return None

    vec_scores: dict[str, float] = {}
    if user_raw:
        try:
            from ...config import embedding_config
            if embedding_config.enabled:
                from ...tools.lesson_vectorstore import promote_by_intent, record_uid
                records = [ev for _, ev, _ in eligible_items]
                promoted = promote_by_intent(records, user_raw, lesson_dir=lesson_dir, intent="mining")
                vec_scores = {uid: float(sc) for uid, sc in (promoted or {}).items()}
        except Exception:  # noqa: BLE001
            vec_scores = {}

    matched: list[dict] = []
    for seq, ev, detail in eligible_items:
        cand_sha = str(detail.get("content_sha256") or "")
        cand_file_fp = str(ev.get("file_fingerprint") or "")
        cand_schema_fp = str(ev.get("schema_fingerprint") or "")

        tier: str | None = None
        if want_sha and cand_sha:
            if want_sha == cand_sha:
                tier = "same_file"
        elif want_file_fp and cand_file_fp and want_file_fp == cand_file_fp:
            tier = "same_file"

        if tier is None and want_schema_fp and cand_schema_fp and want_schema_fp == cand_schema_fp:
            tier = "same_schema"

        if tier is None and want_grams:
            sim = _jaccard(want_grams, _intent_bigrams(ev.get("user_intent")))
            if sim >= _SIMILAR_INTENT_MIN_JACCARD:
                tier = "similar_intent"
            elif vec_scores:
                from ...tools.lesson_vectorstore import record_uid
                if record_uid(ev) in vec_scores:
                    tier = "similar_intent"

        if tier is None:
            continue

        matched.append({
            "event": ev,
            "detail": detail,
            "tier": tier,
            "pattern_id": ev.get("_pattern_id"),
            "timestamp": str(ev.get("last_seen") or ev.get("created_at") or ""),
            "order_seq": seq,
            "event_id": str(ev.get("event_id") or ""),
        })

    if not matched:
        return None
    matched.sort(key=lambda item: (item["timestamp"], item["order_seq"], item["event_id"]), reverse=True)
    matched.sort(key=lambda item: _SNAPSHOT_TIER_RANK[item["tier"]])
    best = matched[0]
    return {
        "event": best["event"],
        "detail": best["detail"],
        "tier": best["tier"],
        "pattern_id": best["pattern_id"],
    }


def matching_round(event: dict, state: dict) -> bool:
    """Verify the source observation against a runnable candidate before ranking."""
    from ..round_evidence import valid_event
    if not valid_event(event, state.get("optimize_min_delta")):
        return False
    scene = event["scene"]
    current = SC.scene_of(state, diagnosis=state.get("diagnosis"))
    keys = ("model_kind", "task_type", "diagnosis")
    if any(current[key] == MISSING or current[key] != scene.get(key) for key in keys):
        return False
    if current["model_kind"] == "catboost" and current.get("target") != scene.get("target"):
        return False
    outcome = event["outcome"]
    if (outcome["metric"] != state.get("optimize_metric")
            or outcome["direction"] != state.get("optimize_direction", "higher")
            or event["thread_id"] == state.get("thread_id")):
        return False
    detail = event["action"]["detail"]
    plan = state.get("training_plan") or {}
    if any(plan.get(k) != v for k, v in (detail.get("dependencies") or {}).items()):
        return False
    return any(sorted(detail["actions"]) == sorted(candidate["actions"])
               and detail["parameter_changes"] == candidate["parameter_changes"]
               for candidate in state.get("optimize_candidates") or [])


class MiningAdapter:
    intent = "mining"
    decision_points = ("model_select", "planning", "train_codegen", "optimize", "review")

    def signature(self, event: dict) -> str:
        sc = scene_for_event(event)
        if is_trajectory_snapshot(event):
            tid = str(event.get("thread_id") or (event.get("evidence") or {}).get("thread_id") or "")
            tid_key = hashlib.sha256(tid.encode("utf-8")).hexdigest()[:16] if tid else MISSING
            kind = seg(sc.get("model_kind"))
            return "|".join([
                "mining",
                "planning",
                seg(sc.get("task_type")),
                f"n:{seg(sc.get('n_bucket'))}",
                f"f:{seg(sc.get('f_bucket'))}",
                f"imb:{seg(sc.get('imbalance'))}",
                f"diag:{seg(sc.get('diagnosis'))}",
                f"model:{kind}",
                f"task:{tid_key}",
                f"act:snapshot:{kind}",
            ])
        scope = []
        if sc.get("model_kind") == "catboost":
            from urllib.parse import quote
            scope = ["model:catboost", "target:" + quote(str(sc.get("target") or ""), safe="")]
        if event.get("decision_point") == "optimize":
            if sc.get("model_kind") != "catboost":
                scope.append(f"model:{seg(sc.get('model_kind'))}")
            outcome = event.get("outcome") or {}
            scope.append(f"metric:{seg(outcome.get('metric'))}")
            # 独立编译不同参数组合，避免共用标题、正负票数和冲突边。
            detail = (event.get("action") or {}).get("detail") or {}
            condition = [detail.get("parameter_changes"), detail.get("dependencies") or {},
                         outcome.get("direction")]
            condition_key = hashlib.sha256(json.dumps(condition, sort_keys=True).encode()).hexdigest()[:20]
            scope.append(f"parameters:{condition_key if detail else MISSING}")
        return "|".join([
            "mining",
            seg(event.get("decision_point")),
            seg(sc.get("task_type")),
            f"n:{seg(sc.get('n_bucket'))}",
            f"f:{seg(sc.get('f_bucket'))}",
            f"imb:{seg(sc.get('imbalance'))}",
            f"diag:{seg(sc.get('diagnosis'))}",
            *scope,
            f"act:{seg(action_category(event))}",
        ])

    def scene_query(self, decision_point: str, state: dict) -> dict:
        return SC.scene_of(state, diagnosis=state.get("diagnosis"))


ADAPTER = register(MiningAdapter())
