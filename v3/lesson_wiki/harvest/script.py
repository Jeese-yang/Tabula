"""script L1 事件提取（T04）：需求修正 / 打回后修好 / 现有失败教训的事件字段。

挂法（同 T03）：图装配处把 confirm_spec、script_review 各包一层，往两个新 state 字段里
**累积**原始信号；script_memory 收尾时调 `harvest_events` 统一写。节点文件本身不改业务逻辑。

★ 为什么要累积而不能直接读 `revise_feedback`：script_intake 用完会把它清空
  （否则下一轮以为还在修正模式），走到 script_memory 时早没了。
"""
from __future__ import annotations

from typing import Any, Callable

from loguru import logger

from ...tools.lesson_meta import build_lesson_meta
from ..scenes.script import scene_of

REVISE_LOG_KEY = "lesson_revise_log"       # [{round, feedback, spec}]
REJECTS_KEY = "lesson_review_rejects"      # [{round, issues}]

# 需求修正意见的类别：(类别, 关键词, 模板句)。按顺序匹配，先命中先得。
# ★ 模板句是"下次该先确认什么"，不含用户原文；判不出类别就不写（宁缺毋滥）。
REVISE_CATEGORIES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("split_key", ("拆", "分成", "每个", "按部门", "按地区", "按月", "分组"),
     "拆表类需求先确认按哪一列拆、每组输出到哪里（sheet 还是文件）"),
    ("aggregation", ("汇总", "求和", "合计", "平均", "计数", "统计", "总计"),
     "汇总类需求先确认分组维度和要算的指标（求和/平均/计数）"),
    ("filter_rule", ("筛选", "过滤", "去掉", "删除", "保留", "排除", "只要", "去重", "条件"),
     "过滤/去重类需求先确认保留条件和判重依据的列"),
    ("columns", ("列", "字段"),
     "需求里涉及的列要逐个对上真实列名，别按语义猜"),
    ("output_format", ("格式", "排序", "顺序", "表头", "命名", "文件名", "sheet"),
     "先确认输出表的列顺序、排序和命名，再写脚本"),
)


def revise_category(text: str) -> tuple[str, str] | None:
    s = str(text or "")
    for cat, kws, tpl in REVISE_CATEGORIES:
        if any(k in s for k in kws):
            return cat, tpl
    return None


def _spec_brief(spec: dict) -> dict:
    return {"task_summary": str(spec.get("task_summary") or "")[:200],
            "required_columns": list(spec.get("required_columns") or [])[:20],
            "output_shape": spec.get("output_shape", ""),
            "steps": [str(s)[:100] for s in (spec.get("steps") or [])[:6]]}


def _meta(state: dict, **kw) -> dict:
    return build_lesson_meta(intent="script", profile=state.get("data_profile") or {},
                             user_intent=state.get("user_raw", "") or "", **kw)


def _head(scene: dict) -> str:
    return f"[{scene.get('output_shape')}|id:{scene.get('has_id')}|date:{scene.get('has_date')}]"


def codegen_event_kwargs(state: dict) -> dict:
    """现有失败教训要补的事件参数。"""
    tid = str(state.get("thread_id") or "")
    return {"decision_point": "codegen", "kind": "anti_pattern", "scene": scene_of(state),
            "evidence": {"source": "script_failure", "thread_id": tid}}


def harvest_revise_event(state: dict) -> dict | None:
    """confirm_rounds >= 2 且修正意见能归类 → 一条 intake / anti_pattern。"""
    rounds = int(state.get("confirm_rounds", 0) or 0)
    log = [x for x in (state.get(REVISE_LOG_KEY) or []) if isinstance(x, dict)]
    if rounds < 2 or not log:
        return None
    feedbacks = [str(x.get("feedback") or "") for x in log]
    cat = None
    for fb in feedbacks:                 # 第一条能归类的意见定类别（最早的偏差最说明问题）
        cat = revise_category(fb)
        if cat:
            break
    if not cat:
        logger.info("lesson_wiki.script: 修正意见归不了类，不写需求修正事件")
        return None
    scene = scene_of(state)
    tid = str(state.get("thread_id") or "")
    return {
        "skill": "script_intake",
        "lesson": f"{_head(scene)} {cat[1]}（本次确认了 {rounds} 轮）",
        "thread_id": tid,
        **_meta(state, stage="intake_revise", decision_point="intake", kind="anti_pattern",
                scene=scene,
                action={"category": f"revise:{cat[0]}",
                        "detail": {"first_spec": log[0].get("spec") or {},
                                   "feedbacks": [f[:500] for f in feedbacks]}},
                outcome={"metric": "confirm_rounds", "before": None, "after": rounds,
                         "direction": "lower", "effective": None},
                evidence={"source": "user_feedback", "thread_id": tid}),
    }


def harvest_review_fixed(state: dict) -> list[dict]:
    """被打回过、最终评审通过 → 打回意见里可迁移的那些各记一条 review / pitfall。

    最终没通过（降级交付 / 终止）→ 不写：没修好就不知道那条意见是否说中了问题，
    原有失败教训照常由 script_memory 写。
    """
    rejects = [x for x in (state.get(REJECTS_KEY) or []) if isinstance(x, dict)]
    if not rejects or not state.get("review_passed"):
        return []
    from ...script_agents.agents.script_memory import _is_transferable
    scene = scene_of(state)
    tid = str(state.get("thread_id") or "")
    seen, events = set(), []
    for rj in rejects:
        for issue in (rj.get("issues") or [])[:5]:
            text = str(issue).strip()
            if not text or text in seen or not _is_transferable(text):
                continue
            seen.add(text)
            events.append({
                "skill": "script_review",
                "lesson": text,
                "thread_id": tid,
                **_meta(state, stage="review_fixed", decision_point="review", kind="pitfall",
                        scene=scene,
                        action={"category": "review_reject",
                                "detail": {"round": rj.get("round"),
                                           "review_retry": state.get("review_retry", 0)}},
                        outcome={"metric": "review_passed", "before": 0, "after": 1,
                                 "direction": "higher", "effective": True},
                        evidence={"source": "script_review", "thread_id": tid}),
            })
    return events


def harvest_events(state: dict) -> list[dict]:
    out: list[dict] = []
    for fn in (harvest_revise_event, harvest_review_fixed):
        try:
            r = fn(state)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.script: {fn.__name__} 失败（跳过）: "
                           f"{type(e).__name__}: {e}")
            continue
        if isinstance(r, dict):
            out.append(r)
        elif r:
            out.extend(r)
    return out


# ============================================================
# 包装层：累积原始信号
# ============================================================

def wrap_confirm_spec(core: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """含 interrupt：只在 core 返回后追加；interrupt 抛出时原样上抛。"""
    def confirm_spec_node(state: dict) -> dict:
        out = core(state)
        try:
            fb = str((out or {}).get("revise_feedback") or "").strip()
            if fb:
                log = list(state.get(REVISE_LOG_KEY) or [])
                log.append({"round": (out or {}).get("confirm_rounds"),
                            "feedback": fb,
                            "spec": _spec_brief(state.get("script_spec") or {})})
                out = {**out, REVISE_LOG_KEY: log}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.script: 记录修正意见失败（主流程照常）: {e}")
        return out
    return confirm_spec_node


def wrap_script_review(core: Callable[[dict], Any]) -> Callable[[dict], Any]:
    """script_review 是 async。打回时把 issues 追加进 REJECTS_KEY。"""
    import inspect

    async def script_review_node(state: dict) -> dict:
        out = core(state)
        if inspect.isawaitable(out):
            out = await out
        out = dict(out or {})
        try:
            rv = out.get("script_review") or {}
            if rv and not rv.get("passed", True):
                rej = list(state.get(REJECTS_KEY) or [])
                rej.append({"round": out.get("review_retry"),
                            "issues": [str(i)[:300] for i in (rv.get("issues") or [])[:5]]})
                out[REJECTS_KEY] = rej
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.script: 记录评审打回失败（主流程照常）: {e}")
        return out
    return script_review_node
