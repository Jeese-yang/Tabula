"""编译观测（T12）：每次编译 / 文字层一行 INFO，进程内累计，供实验结束汇总。

    record_compile(stat)                  compile_events 末尾调：事件数、新建 / 合并、变体 / 冲突增量、耗时
    record_llm(what, usage, ms, ok)       llm._call / dedup 每次调 LLM 后调：调用数与 token
    record_text_layer(refine, dedup, ms)  后台文字层（refine + dedup）一轮结束调
    snapshot() / reset()                  实验脚本读累计值 / 每臂开跑前清零

★ 只做观测：任何异常吞掉（约定 3：观测失败不能拖垮编译），但不改变被观测函数的返回值。
★ 累计值只在本进程内，不落盘（实验脚本自己把 snapshot 写进结果文件）。
"""
from __future__ import annotations

import threading
from copy import deepcopy

from loguru import logger

_LOCK = threading.Lock()


def _empty() -> dict:
    return {"compiles": 0, "events": 0, "compiled": 0, "new": 0, "merged": 0,
            "variant_of": 0, "conflicts_with": 0, "supersedes": 0, "feedback": 0,
            "status_events": 0, "compile_ms": 0.0,
            "text_layers": 0, "text_ms": 0.0, "refine": {}, "dedup_llm_calls": 0,
            "llm_calls": 0, "llm_failed": 0, "tokens_in": 0, "tokens_out": 0, "tokens_total": 0,
            "llm_by_what": {}}


_ACC = _empty()


def reset() -> None:
    global _ACC
    with _LOCK:
        _ACC = _empty()


def snapshot() -> dict:
    with _LOCK:
        return deepcopy(_ACC)


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def record_compile(stat: dict) -> None:
    try:
        d = stat.get("edge_delta") or {}
        with _LOCK:
            _ACC["compiles"] += 1
            for k in ("seen", "compiled", "new", "merged", "feedback", "status_events"):
                _ACC["events" if k == "seen" else k] += _int(stat.get(k))
            for k in ("variant_of", "conflicts_with", "supersedes"):
                _ACC[k] += _int(d.get(k))
            _ACC["compile_ms"] += float(stat.get("ms") or 0)
        logger.info(
            f"lesson_wiki.observe: 编译 事件 {stat.get('seen', 0)} 条（编译 {stat.get('compiled', 0)}、"
            f"未变 {stat.get('unchanged', 0)}、反馈 {stat.get('feedback', 0)}）→ 新建 {stat.get('new', 0)} / "
            f"合并 {stat.get('merged', 0)} / 变体边 {d.get('variant_of', 0):+d} / 冲突边 "
            f"{d.get('conflicts_with', 0):+d}；LLM 0 次（确定性编译，文字层另计）；耗时 {stat.get('ms', 0)} ms")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.observe: 记录编译读数失败（编译本身不受影响）: {e}")


def record_llm(what: str, usage: dict | None, ms: float, *, ok: bool) -> None:
    try:
        u = usage or {}
        with _LOCK:
            _ACC["llm_calls"] += 1
            _ACC["llm_failed"] += 0 if ok else 1
            _ACC["tokens_in"] += _int(u.get("input_tokens"))
            _ACC["tokens_out"] += _int(u.get("output_tokens"))
            _ACC["tokens_total"] += _int(u.get("total_tokens"))
            _ACC["llm_by_what"][what] = _ACC["llm_by_what"].get(what, 0) + 1
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.observe: 记录 LLM 读数失败: {e}")


def record_text_layer(refine: dict, dedup: dict, ms: float, *, before: dict) -> None:
    """before = 本轮开始时的 snapshot()，用来算本轮 LLM 增量（后台线程可能与别的轮并发，增量是近似）。"""
    try:
        now = snapshot()
        calls = now["llm_calls"] - before.get("llm_calls", 0)
        tok = now["tokens_total"] - before.get("tokens_total", 0)
        ap = (dedup or {}).get("applied") or {}
        with _LOCK:
            _ACC["text_layers"] += 1
            _ACC["text_ms"] += float(ms or 0)
            for k, v in (refine or {}).items():
                _ACC["refine"][k] = _ACC["refine"].get(k, 0) + _int(v)
            _ACC["dedup_llm_calls"] += _int((dedup or {}).get("llm_calls"))
        logger.info(
            f"lesson_wiki.observe: 文字层 归纳 {refine or {}}；近似判定 "
            f"{(dedup or {}).get('skipped') or '已跑'}（候选 {(dedup or {}).get('pairs', 0)} 对、"
            f"判定 {(dedup or {}).get('judged', 0)}、变体 {ap.get('variant_of', 0)}、冲突 "
            f"{ap.get('conflicts_with', 0)}、取代 {ap.get('retired', 0)}）；LLM {calls} 次 / {tok} token；"
            f"耗时 {round(ms, 1)} ms")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.observe: 记录文字层读数失败: {e}")


def format_summary(s: dict | None = None) -> str:
    s = s or snapshot()
    return (f"编译 {s['compiles']} 次：事件 {s['events']}、编译 {s['compiled']}、新建 {s['new']}、"
            f"合并 {s['merged']}、变体边 {s['variant_of']:+d}、冲突边 {s['conflicts_with']:+d}、"
            f"反馈 {s['feedback']}，编译耗时 {round(s['compile_ms'])} ms；"
            f"文字层 {s['text_layers']} 轮（{round(s['text_ms'])} ms）归纳 {s['refine']}；"
            f"LLM {s['llm_calls']} 次（失败 {s['llm_failed']}，{s['llm_by_what']}），"
            f"token in={s['tokens_in']} out={s['tokens_out']} total={s['tokens_total']}")
