"""analysis L1 事件提取（T03）：评审分派 / 评审清单 / 用户选择。

挂法：在图装配处把 review_expert、review_choice 两个节点各包一层
（`wrap_review_expert` / `wrap_review_choice`），**节点本身一行不改**。
包装层失败只告警，返回值与原节点一致（只多一个 `lesson_review_pending` 键）。

【分派事件为什么要跨轮】
"按评审建议重做有没有用"只能拿**重做后**的读数回答。第 k 轮评审判不合格时
把这一轮的 digest 存进 `lesson_review_pending`；第 k+1 轮评审进门时
state 里的 `supervisor_directive` 正是驱动这次重做的那条（已含用户在
review_choice 里改的 target），拿它配"上一轮 digest → 本轮 digest"写一条事件。
最后一轮之后没有读数 → 不写。

★ 本轮 digest 在包装层**自己算**（chart_evidence 是确定性的）：评审超限那条
  早退分支不返回 chart_metrics，但重做确实发生了、读数也在 chart_results 里。
"""
from __future__ import annotations

import inspect
from typing import Any, Callable

from loguru import logger

from ...tools.lesson_meta import build_lesson_meta, write_lesson
from ..scenes.analysis import scene_of

PENDING_KEY = "lesson_review_pending"

# 评审 target → 决策点
TARGET_DECISION_POINT = {
    "analysis": "planning",
    "planning": "planning",
    "ui_design": "ui_design",
    "skill": "codegen",
}
# 读数完全没变时用哪项当 outcome.metric（与该 target 最相关的那项）
_TARGET_PRIMARY_METRIC = {
    "analysis": "coverage_ratio",
    "planning": "coverage_ratio",
    "ui_design": "duplicate_pairs",
    "skill": "unrealizable_count",
}

# 评审清单：issue 文字的类别关键词 + 必须被 digest 佐证的条件。
# ★ 两个都满足才记：只看关键词等于收 LLM 的说法当事实（评审证据不足、凭空扣分这类坑踩过），
#   只看读数又不知道评审是否关注到了。正文用类别模板句，不收 LLM 原文。
PITFALL_CATEGORIES: tuple[tuple[str, tuple[str, ...], Callable[[dict], bool], str], ...] = (
    ("duplicate_view", ("重复", "雷同", "相同的列", "视角单一", "同一组列"),
     lambda d: d.get("duplicate_pairs", 0) > 0,
     "多张图用了同一组列（重复视角），评审时核查各图的列组合是否互不相同"),
    ("column_reuse", ("复用", "反复使用", "过度使用", "集中在", "同一列"),
     lambda d: d.get("max_column_reuse", 0) >= 3,
     "单列被 3 张以上的图反复使用，评审时核查列复用是否挤掉了其他列"),
    ("monotone_types", ("图型单一", "图表类型单一", "类型单一", "都是柱状", "全是柱状", "缺少多样"),
     lambda d: d.get("distinct_chart_types", 0) <= 1 and d.get("ok_charts", 0) >= 2,
     "成功渲染的图只有一种图型，评审时核查图型是否与诉求匹配"),
    ("unrealizable", ("不可实现", "无法实现", "未能生成", "没有生成", "缺图", "失败"),
     lambda d: d.get("unrealizable_count", 0) > 0,
     "有图被判不可实现或执行失败，评审时核查失败图是否该换列或换图型"),
)


def _lessons_dir():
    from ...agents.memory_agent import LESSONS_DIR   # 每次取属性：测试打桩生效
    return LESSONS_DIR


def current_digest(state: dict) -> dict | None:
    """本轮读数（与 review_expert / skill_trials 同口径）。没有图 → None。"""
    charts = state.get("chart_results") or []
    if not charts:
        return None
    from ...tools.chart_evidence import build_chart_evidence, compute_chart_metrics
    from ...tools.skill_trials import metrics_digest
    profile = state.get("data_profile")
    return metrics_digest(compute_chart_metrics(build_chart_evidence(charts, profile), profile))


def _biggest_change(before: dict, after: dict, target: str) -> str:
    from ...tools.skill_trials import _METRIC_DIRECTION
    best_key, best_mag = "", 0.0
    for key in _METRIC_DIRECTION:
        if key == "parse_failed_count":
            continue
        b, a = float(before.get(key, 0) or 0), float(after.get(key, 0) or 0)
        mag = abs(a - b) / max(abs(b), 1.0)          # 相对变化：覆盖率 0.3→0.5 与计数 3→0 可比
        if mag > best_mag:
            best_key, best_mag = key, mag
    return best_key or _TARGET_PRIMARY_METRIC.get(target, "ok_charts")


def _meta(state: dict, **kw) -> dict:
    return build_lesson_meta(intent="analysis", profile=state.get("data_profile") or {},
                             user_intent=state.get("user_raw", "") or "", **kw)


def _scene_head(scene: dict) -> str:
    return f"[{scene.get('intent_cat')}|time:{scene.get('has_time')}|num:{scene.get('num_bucket')}]"


def harvest_dispatch_event(state: dict, cur: dict | None) -> dict | None:
    """上一轮打回 → 本轮读数，配成一条事件。条件不全返回 None。"""
    pending = state.get(PENDING_KEY) or {}
    before = pending.get("digest")
    directive = state.get("supervisor_directive") or {}
    target = str(directive.get("target") or "")
    dp = TARGET_DECISION_POINT.get(target)
    if not (isinstance(before, dict) and cur and dp):
        return None
    from ...tools.skill_trials import _METRIC_DIRECTION, compare_digests
    not_worse, better, details = compare_digests(before, cur)
    if int(before.get("parse_failed_count") or 0) != int(cur.get("parse_failed_count") or 0):
        logger.info(f"lesson_wiki.analysis: 两轮证据缺口不同，读数不可比，不写分派事件（{details}）")
        return None
    effective = bool(better and not_worse)
    metric = _biggest_change(before, cur, target)
    b, a = before.get(metric, 0), cur.get(metric, 0)
    scene = scene_of(state)
    tid = str(state.get("thread_id") or "")
    lesson = (f"{_scene_head(scene)} 评审打回后按「{target}」重做，{metric} {b}→{a}"
              f"（第{pending.get('round', '?')}轮→下一轮，{'变好' if effective else '未变好'}）")
    return {
        "skill": f"analysis_{dp}",
        "lesson": lesson,
        "thread_id": tid,
        **_meta(state, stage="review_dispatch", decision_point=dp,
                kind="practice" if effective else "anti_pattern",
                scene=scene,
                action={"category": f"redo:{target}",
                        "detail": {"target": target,
                                   "reason": str(directive.get("reason") or "")[:300],
                                   "suggestion": str(directive.get("suggestion") or "")[:300],
                                   "user_feedback": bool(state.get("review_choice_feedback")),
                                   "digest_changes": details}},
                outcome={"metric": metric, "before": b, "after": a,
                         "direction": _METRIC_DIRECTION.get(metric), "effective": effective},
                evidence={"source": "review_expert", "thread_id": tid}),
    }


def harvest_pitfalls(state: dict, out: dict, cur: dict | None) -> list[dict]:
    cmp_ = out.get("review_comparison") or {}
    if out.get("visual_review_passed", True) or not cmp_ or not cur:
        return []
    issues = " ".join(str(i) for i in (cmp_.get("issues") or []))
    scene = scene_of(state)
    tid = str(state.get("thread_id") or "")
    events = []
    for cat, kws, confirmed, text in PITFALL_CATEGORIES:
        if not any(k in issues for k in kws) or not confirmed(cur):
            continue
        events.append({
            "skill": "analysis_review",
            "lesson": f"{_scene_head(scene)} {text}",
            "thread_id": tid,
            **_meta(state, stage="review_pitfall", decision_point="review", kind="pitfall",
                    scene=scene,
                    action={"category": f"pitfall:{cat}",
                            "detail": {"target": cmp_.get("target", ""),
                                       "score": cmp_.get("score")}},
                    evidence={"source": "review_expert", "thread_id": tid}),
        })
    return events


def harvest_choice_event(state: dict, out: dict) -> dict | None:
    """review_choice 中断收到答复后的一条事件。没问用户（out 无 round）→ None。

    ★ 用户意见原文只进 action.detail，**不进 lesson 正文**（正文会被注入 prompt / 进图谱标题）。
    """
    if not isinstance(out, dict) or "review_choice_round" not in out:
        return None
    recommended = str((state.get("supervisor_directive") or {}).get("target") or "")
    chosen = str((out.get("supervisor_directive") or {}).get("target") or "")
    feedback = str(out.get("review_choice_feedback") or "")
    agreed = chosen == recommended
    scene = scene_of(state)
    tid = str(state.get("thread_id") or "")
    lesson = (f"{_scene_head(scene)} 评审推荐「{recommended}」，用户"
              + ("采纳" if agreed else f"改选「{chosen}」")
              + ("，并补充了意见" if feedback else "")
              + f"（第{out.get('review_choice_round')}轮）")
    return {
        "skill": "analysis_review",
        "lesson": lesson,
        "thread_id": tid,
        **_meta(state, stage="review_choice", decision_point="review",
                # 改选 = 评审推荐的方向被人否了；采纳不算 practice 的读数证据（无 before/after），
                # T05 的 effect 只聚合有 before/after 的实例
                kind="practice" if agreed else "anti_pattern",
                scene=scene,
                action={"category": f"recommend:{recommended}",
                        "detail": {"recommended": recommended, "chosen": chosen,
                                   "feedback": feedback[:500],
                                   "round": out.get("review_choice_round")}},
                outcome={"metric": "user_agreed", "before": None, "after": None,
                         "direction": None, "effective": agreed},
                evidence={"source": "user_feedback", "thread_id": tid}),
    }


def _write_all(events: list[dict], where: str) -> None:
    if not events:
        return
    try:
        d = _lessons_dir()
        tid = str(events[0].get("thread_id") or "")[:8]
        for ev in events:
            write_lesson(d, f"{where}_{tid}", ev)
        logger.info(f"lesson_wiki.analysis: {where} 沉淀事件 {len(events)} 条")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.analysis: {where} 事件写入失败（主流程照常）: "
                       f"{type(e).__name__}: {e}")


def _next_pending(state: dict, out: dict, cur: dict | None) -> dict:
    target = str((out.get("supervisor_directive") or {}).get("target") or "")
    if out.get("visual_review_passed", True) or target not in TARGET_DECISION_POINT or not cur:
        return {}                       # 交付 / 放弃修复 → 后面没有重做，清掉
    return {"digest": cur, "round": int(state.get("review_retry", 0) or 0)}


def wrap_review_expert(core: Callable[[dict], Any]) -> Callable[[dict], Any]:
    """包一层 review_expert（async）。"""
    async def review_expert_node(state: dict) -> dict:
        cur, events = None, []
        try:
            cur = current_digest(state)
            ev = harvest_dispatch_event(state, cur)
            if ev:
                events.append(ev)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.analysis: 分派事件提取失败（主流程照常）: "
                           f"{type(e).__name__}: {e}")
        out = core(state)
        if inspect.isawaitable(out):
            out = await out
        out = dict(out or {})
        try:
            events.extend(harvest_pitfalls(state, out, cur))
            out[PENDING_KEY] = _next_pending(state, out, cur)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.analysis: 评审清单提取失败（主流程照常）: "
                           f"{type(e).__name__}: {e}")
            out[PENDING_KEY] = {}
        _write_all(events, "review")
        return out
    return review_expert_node


def wrap_review_choice(core: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """包一层 review_choice（同步；含 interrupt）。

    ★ 写事件放在 core 返回**之后**：interrupt 抛出时 core 不返回，这里也不会写；
      resume 时 core 从头重跑并返回答复，只写这一次。
    """
    def review_choice_node(state: dict) -> dict:
        out = core(state)
        try:
            ev = harvest_choice_event(state, out)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.analysis: 用户选择事件提取失败（主流程照常）: "
                           f"{type(e).__name__}: {e}")
            ev = None
        _write_all([ev] if ev else [], "choice")
        return out
    return review_choice_node
