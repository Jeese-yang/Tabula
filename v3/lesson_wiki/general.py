"""通用助手 ↔ 经验知识库（T13）：任务开始注入工具经验，任务结束写事件 + 反馈 + 编译。

    prompt_section(servers)             -> (段落文字, injected)    classic / 空库 / 出错 → ("", [])
    after_task(record, injected, servers) -> 统计                   不抛异常

· 只接工具经验（harvest/general.py），不接任务策略；用户偏好仍在 general_agents/memory.py。
· 检索：本次可用的每个服务（+ builtin）各查一次，只要 srv 段命中的模式（结构匹配会把别的服务的
  模式排在后面但不剔除，这里剔除），轮流合并，总条数 ≤ LESSON_PER_DECISION_LIMIT。
· hit / relapse（与 mining 不同）：general **只记 relapse**（2026-11-12 真机后改，见 build_feedback）。
"""
from __future__ import annotations

import time
from pathlib import Path

from loguru import logger
from ..infra.i18n import t
from .output_language import adapt_texts

from ..tools.lesson_meta import build_lesson_meta, write_lesson
from .feedback import FEEDBACK_STAGE, _lessons_dir, task_events
from .harvest.general import (BUILTIN, GENERAL_INTENT, TOOL_DP, harvest_tool_events)

HEADER = t("wiki.header.general")


def _scene_of_sig(sig: str) -> dict:
    out = {}
    for part in str(sig or "").split("|"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k] = v
    return {"server": out.get("srv", ""), "tool": out.get("tool", ""), "err": out.get("err", "")}


def search_tool_patterns(servers: list[str], *, limit: int, db_path=None) -> list[dict]:
    from .retrieval import search_patterns
    per: list[list[dict]] = []
    for srv in [*dict.fromkeys([*(servers or []), BUILTIN])]:
        hits = search_patterns(GENERAL_INTENT, TOOL_DP, state={"server": srv}, limit=limit,
                               db_path=db_path)
        per.append([h for h in hits if h["match"] >= 1 and h["mismatch"] == 0])
    out, seen, i = [], set(), 0
    while len(out) < limit and any(i < len(p) for p in per):
        for p in per:
            if i < len(p) and len(out) < limit and p[i]["pattern"]["id"] not in seen:
                seen.add(p[i]["pattern"]["id"])
                out.append(p[i])
        i += 1
    return out


FIXED_MARK = "；成功时的参数："     # harvest/general.py 写正文时的固定标记


def pick_rule_text(p: dict) -> str:
    """注入用哪句话。★ p["rule"] 是**首个实例**的正文且永不更新（general 不走 LLM 文字层），
    首次只失败没修好时会永远停在"当时没有换成功"，后来任务学到的成功参数传不到 prompt。
    优先级：最新的已修复实例（examples 最新在前） → rule 本身已修复 → 最新实例 → rule。"""
    rule = str(p.get("rule") or "").strip()
    examples = [str(x).strip() for x in (p.get("examples") or []) if str(x or "").strip()]
    for t in examples:
        if FIXED_MARK in t:
            return t
    if FIXED_MARK in rule:
        return rule
    return examples[0] if examples else rule


def prompt_section(servers: list[str], *, db_path=None) -> tuple[str, list[dict]]:
    from ..config import lesson_config
    if lesson_config.engine != "wiki":
        return "", []
    try:
        hits = search_tool_patterns(servers, limit=lesson_config.per_decision_limit, db_path=db_path)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.general: 查阅工具经验失败（不注入，任务照常）: {type(e).__name__}: {e}")
        return "", []
    rules = adapt_texts([pick_rule_text(h["pattern"]) for h in hits],
                        protected={i: [*h.get("protected_terms", ()),
                                       *_scene_of_sig(h["pattern"]["signature"]).values()]
                                   for i, h in enumerate(hits)})
    lines, injected = [], []
    for h, rule in zip(hits, rules):
        p = h["pattern"]
        if not rule:
            continue
        lines.append(f"- {rule}")
        injected.append({"pattern_id": p["id"], "signature": p["signature"], "kind": p["kind"],
                         **_scene_of_sig(p["signature"])})
    logger.info(f"lesson_wiki.general: 查阅工具经验（服务 {servers or []} + builtin）→ {len(lines)} 条")
    if not lines:
        return "", []
    return HEADER + "\n".join(lines), injected


def build_feedback(record: dict, injected: list[dict], events: list[dict]) -> list[dict]:
    """注入过的模式 → 只记 relapse（又犯了），不记 hit。

    ★ 2026-11-12 真机：hit 在这里判不准。判据只能看到"调过这个工具且没出这类错"，
    但 read_file 成功读别的文件、git 换到真仓库都会被算成 hit（两次真机都是虚的），
    而真正的进步是"根本不再调这个工具"，按"没调用不计"又漏掉。
    relapse 能逐条判准（注入过、又出了同类错），只记它。mining / analysis / script 的 hit 不在这里，不受影响。
    """
    if not injected:
        return []
    tid = str(record.get("thread_id") or "")
    erred = {(sc.get("server"), sc.get("tool"), sc.get("err"))
             for sc in (ev.get("scene") or {} for ev in events)}
    out, seen = [], set()
    for inj in injected:
        pid = str(inj.get("pattern_id") or "")
        key = (inj.get("server"), inj.get("tool"), inj.get("err"))
        if not pid or pid in seen or key not in erred:
            continue
        seen.add(pid)
        out.append({
            "skill": f"wiki_{GENERAL_INTENT}", "lesson": f"[feedback] relapse {pid}", "thread_id": tid,
            "feedback_type": "relapse", "pattern_id": pid,
            "pattern_signature": str(inj.get("signature") or ""), "pattern_kind": str(inj.get("kind") or ""),
            "injected_at": "general_prompt",
            **build_lesson_meta(intent=GENERAL_INTENT, profile=None, stage=FEEDBACK_STAGE,
                                evidence={"source": "wiki_feedback", "thread_id": tid}),
        })
    return out


def after_task(record: dict, injected: list[dict] | None, servers: list[str], *,
               lesson_dir: Path | None = None, db_path: Path | None = None,
               home: str | None = None) -> dict:
    stat = {"events": 0, "feedback": 0, "compiled": None, "ms": None}
    t0 = time.perf_counter()
    step = "提取事件"
    try:
        d = Path(lesson_dir) if lesson_dir is not None else _lessons_dir()
        tid = str(record.get("thread_id") or "")
        evs = harvest_tool_events(record, servers=servers, home=home)
        step = "写反馈"
        fb = build_feedback(record, injected or [], evs)
        step = "写 L1"
        for ev in [*evs, *fb]:
            write_lesson(d, f"general_{tid[:8]}", ev)
        stat["events"], stat["feedback"] = len(evs), len(fb)
        if evs or fb:
            step = "编译"
            from .compiler import compile_events
            from .store import DB_NAME
            dbp = db_path or (d.parent / DB_NAME)
            # ★ 不交给 LLM 文字层（refine）：模板规则里带着"成功时的参数"，改写可能把它丢掉
            stat["compiled"] = compile_events(task_events(GENERAL_INTENT, tid, d), db_path=dbp)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.general: 任务后{step}失败（任务照常）: {type(e).__name__}: {e}")
    stat["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    logger.info(f"lesson_wiki.general: 任务 {str(record.get('thread_id') or '')[:12]} 工具经验事件 "
                f"{stat['events']} 条、反馈 {stat['feedback']} 条，耗时 {stat['ms']} ms")
    return stat
