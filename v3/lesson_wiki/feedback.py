"""任务结束后的反馈 + 编译（T07）。

    after_task(state, intent=...)   在 memory 节点之后调用：
      1. 读本任务（thread_id）在 JSONL 里新落的事件（JSONL 是唯一事实源，不信内存里的副本）
      2. 被注入过的模式 → 一条 hit 反馈事件（同一任务同一模式只记一次）
      3. 本任务事件里，若与某个被注入的 anti_pattern **同签名且仍是 anti_pattern** → relapse
         （注入"别这么做"之后又这么做、而且又失败了；同签名但这次有效 → 是反证，不算复发，
          它作为 practice 实例自然进入另一个模式并形成 conflicts_with）
      4. 反馈事件也写进 JSONL（stage=wiki_feedback），然后 compile_events(本任务全部事件)
      5. （T08）被触及的模式交给 refine.schedule：后台线程调 LLM 归纳文字，不阻塞交付

【为什么反馈要落 L1】hit / relapse 若只在 SQLite 里 +1，删库重建就清零（T05 完成记录的坑）。
写成事件后，模式的计数 = 反馈表里的行数，增量与重建一致。

全部失败只告警，不影响 memory 节点返回。
"""
from __future__ import annotations

import time
from pathlib import Path

from loguru import logger

from ..tools.lesson_meta import (WIKI_ONLY_STAGES, build_lesson_meta, derive_event_fields,
                                 iter_lesson_records, write_lesson)
from .adapter import get_adapter
from .consult import INJECTED_KEY

FEEDBACK_STAGE = "wiki_feedback"
assert FEEDBACK_STAGE in WIKI_ONLY_STAGES


def _lessons_dir() -> Path:
    from ..agents.memory_agent import LESSONS_DIR
    return Path(LESSONS_DIR)


def task_events(intent: str, thread_id: str, lesson_dir: Path) -> list[dict]:
    if not thread_id:
        return []
    return [r for r in iter_lesson_records(lesson_dir, intent=intent)
            if str(r.get("thread_id") or "") == thread_id]


def build_feedback_events(state: dict, intent: str, events: list[dict]) -> list[dict]:
    injected = [x for x in (state.get(INJECTED_KEY) or []) if isinstance(x, dict) and x.get("pattern_id")]
    if not injected:
        return []
    tid = str(state.get("thread_id") or "")
    adapter = get_adapter(intent)
    # 本任务"真正的业务事件"的 (签名, kind)，反馈事件本身不算
    done = set()
    for ev in events:
        if ev.get("stage") == FEEDBACK_STAGE:
            continue
        d = derive_event_fields(ev)
        if adapter is not None and d.get("kind"):
            done.add((adapter.signature(d), d["kind"]))

    out, seen = [], set()
    for inj in injected:
        pid = str(inj["pattern_id"])
        types = ["hit"]
        if inj.get("kind") == "anti_pattern" and (inj.get("signature"), "anti_pattern") in done:
            types.append("relapse")
        for t in types:
            if (pid, t) in seen:
                continue
            seen.add((pid, t))
            out.append({
                "skill": f"wiki_{intent}",
                "lesson": f"[feedback] {t} {pid}",           # 正文含 pid+类型 → 判重键唯一
                "thread_id": tid,
                "feedback_type": t,
                "pattern_id": pid,
                "pattern_signature": str(inj.get("signature") or ""),
                "pattern_kind": str(inj.get("kind") or ""),
                "injected_at": str(inj.get("node") or ""),
                **build_lesson_meta(intent=intent, profile=state.get("data_profile") or {},
                                    user_intent=state.get("user_raw", "") or "",
                                    stage=FEEDBACK_STAGE,
                                    evidence={"source": "wiki_feedback", "thread_id": tid}),
            })
    return out


def after_task(state: dict, *, intent: str, lesson_dir: Path | None = None,
               db_path: Path | None = None) -> dict:
    """返回统计（供日志 / 测试）。不抛异常。"""
    stat = {"events": 0, "feedback": 0, "compiled": None, "ms": None, "refine_thread": None}
    t0 = time.perf_counter()
    try:
        d = Path(lesson_dir) if lesson_dir is not None else _lessons_dir()
        tid = str(state.get("thread_id") or "")
        events = task_events(intent, tid, d)
        fb = build_feedback_events(state, intent, events)
        for ev in fb:
            write_lesson(d, f"wiki_fb_{tid[:8]}", ev)
        if fb:
            events = task_events(intent, tid, d)        # 重读：拿到 write_lesson 补的 event_id
        stat["events"], stat["feedback"] = len(events), len(fb)
        from .compiler import compile_events
        from .store import DB_NAME
        dbp = db_path or (d.parent / DB_NAME)
        stat["compiled"] = compile_events(events, db_path=dbp)
        # T08：被触及的模式交给 LLM 文字层（后台线程；classic / 没配 API_KEY 时不启动）
        from .refine import schedule
        stat["refine_thread"] = schedule(stat["compiled"].get("touched_ids") or [], db_path=dbp)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.feedback: 任务后反馈/编译失败（主流程照常）: {type(e).__name__}: {e}")
    stat["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    c = stat["compiled"] or {}
    logger.info(f"lesson_wiki.feedback: {intent} 任务 {str(state.get('thread_id') or '')[:12]} "
                f"事件 {stat['events']} 条、反馈 {stat['feedback']} 条；编译 "
                f"{c.get('compiled', '?')} 条 → 触及模式 {c.get('patterns_touched', '?')} 个，"
                f"耗时 {stat['ms']} ms")
    return stat


def wrap_memory_node(core, *, intent: str):
    """包 memory 节点（同步）：core 返回后跑 after_task。"""
    def memory_node(state: dict) -> dict:
        out = core(state)
        after_task(state, intent=intent)
        return out
    return memory_node
