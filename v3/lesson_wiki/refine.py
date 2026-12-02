"""模式文字的 LLM 归纳 / 改写调度（T08）。编译（确定性）之后跑，失败只回退文字。

    refine_patterns(pattern_ids, *, db_path=None, writer=None) -> dict    同步，返回统计
    schedule(pattern_ids, *, db_path=None)                                后台线程（任务交付不等它）
    rollback(pattern_id, version, *, db_path=None) -> bool                文字回到某个版本
    carry_text / restore_text                                             重建时保留 LLM 文字

【何时调用 LLM】（全是确定性判据）
  - 模式文字还是模板（text_source=template）→ abstract_pattern（新建归纳）
  - 已是 LLM 文字 → 比"信息键" basis = {动作细节集合, 诊断集合, effect 方向}：
      有旧 basis 没见过的动作细节 / 诊断，或 effect 方向翻转 → rewrite_pattern
      否则（纯重复实例）→ 不调用
【失败】校验不过 / 调用失败 → 保留旧文字（模板或上一版 LLM 文字），llm_attempts+1；
  同一 basis 失败满 MAX_RETRIES=3 次就不再试（参照 llm_wiki MAX_RETRIES），basis 变了重新计。
【版本】文字每变一次：旧整行快照写 pattern_versions（change 列记原因 / 模型），version+1。
【开关】只在 LESSON_ENGINE=wiki 且配了 API_KEY 时由 feedback.after_task 调度；classic 下零 LLM 调用。

★ LLM 文字只存在 L2（不进 JSONL）。rebuild 清库前用 carry_text 取出、重放后 restore_text 带回，
  所以删库重建不会丢文字、也不会重新花 token；但 pattern_versions 里的历史版本不跨重建保留。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from loguru import logger

from . import llm as L
from . import store as S
from .adapters.mining import is_snapshot_signature

MAX_RETRIES = 3
_TEXT_COLS = ("title", "rule", "why", "instead")
_INFLIGHT: set[str] = set()
_INFLIGHT_LOCK = threading.Lock()


# ============================================================
# 信息键
# ============================================================

def _payloads(conn, pid: str) -> list[dict]:
    rows = conn.execute("SELECT payload FROM instances WHERE pattern_id=? ORDER BY seq, event_id",
                        (pid,)).fetchall()
    return [json.loads(r["payload"]) for r in rows]


def _direction(effect: dict) -> str:
    wr = (effect or {}).get("win_rate")
    if wr is None:
        return ""
    return "+" if wr >= 0.5 else "-"


def info_basis(payloads: list[dict], effect: dict) -> dict:
    return {"details": sorted({p.get("detail") or "" for p in payloads} - {""}),
            "diags": sorted({p.get("diagnosis") or "" for p in payloads} - {""}),
            "direction": _direction(effect)}


def _load_basis(s: str) -> dict | None:
    try:
        b = json.loads(s) if s else None
    except json.JSONDecodeError:
        return None
    return b if isinstance(b, dict) else None


def new_information(old: dict | None, new: dict) -> list[str]:
    """返回"新信息"的原因列表；空 = 纯重复。"""
    if old is None:
        return ["无旧依据"]
    why = []
    nd = set(new["details"]) - set(old.get("details") or [])
    if nd:
        why.append(f"新动作细节 {len(nd)} 种")
    ng = set(new["diags"]) - set(old.get("diags") or [])
    if ng:
        why.append("新诊断 " + "/".join(sorted(ng)))
    od, ndir = old.get("direction") or "", new["direction"]
    if od and ndir and od != ndir:
        why.append(f"effect 方向翻转 {od}→{ndir}")
    return why


def _new_instances(payloads: list[dict], old: dict | None) -> list[dict]:
    if old is None:
        return payloads
    od, og = set(old.get("details") or []), set(old.get("diags") or [])
    fresh = [p for p in payloads if (p.get("detail") and p["detail"] not in od)
             or (p.get("diagnosis") and p["diagnosis"] not in og)]
    return fresh or payloads[-3:]          # 只有方向翻转时：给最近几条


# ============================================================
# 单个模式
# ============================================================

def _attempts(conn, pid: str, basis_s: str) -> int:
    r = conn.execute("SELECT basis, attempts FROM llm_attempts WHERE pattern_id=?", (pid,)).fetchone()
    return int(r["attempts"]) if r and r["basis"] == basis_s else 0


def _bump_attempts(db_path, pid: str, basis_s: str) -> None:
    with S.open_db(db_path, write=True) as conn:
        n = _attempts(conn, pid, basis_s) + 1
        conn.execute("INSERT OR REPLACE INTO llm_attempts(pattern_id, basis, attempts) VALUES (?,?,?)",
                     (pid, basis_s, n))


def _write_text(conn, pid: str, text: dict, *, basis_s: str, change: str) -> int:
    """旧行快照入 pattern_versions（带变更原因），写新文字，version+1。返回新 version。"""
    prev = S.get_pattern(conn, pid)
    conn.execute("INSERT OR REPLACE INTO pattern_versions(pattern_id, version, snapshot, created_at, change)"
                 " VALUES (?,?,?,?,?)", (pid, prev["version"], S.dumps(prev), prev["updated_at"], change))
    conn.execute("UPDATE patterns SET title=?, rule=?, why=?, instead=?, text_source=?, text_basis=?, version=?"
                 " WHERE id=?",
                 (text["title"], text["rule"], text.get("why", ""), text.get("instead", ""),
                  text.get("text_source", "llm"), basis_s, prev["version"] + 1, pid))
    conn.execute("DELETE FROM llm_attempts WHERE pattern_id=?", (pid,))
    return prev["version"] + 1


def refine_one(pid: str, *, db_path=None, writer=None) -> str:
    """返回结果：updated | skipped_repeat | skipped_retries | fallback | missing。"""
    with S.open_db(db_path) as conn:
        pat = S.get_pattern(conn, pid)
        if pat is None:
            return "missing"
        payloads = _payloads(conn, pid)
        if is_snapshot_signature(pat.get("signature", "")) or any(
            isinstance(p.get("snapshot_event"), dict) for p in payloads
        ):
            return "skipped_snapshot"
        basis = info_basis(payloads, pat["effect"])
        basis_s = S.dumps(basis)
        is_new = pat.get("text_source", "template") != "llm"
        old_basis = None if is_new else _load_basis(pat.get("text_basis", ""))
        reasons = ["新建归纳"] if is_new else new_information(old_basis, basis)
        if not reasons:
            return "skipped_repeat"
        if _attempts(conn, pid, basis_s) >= MAX_RETRIES:
            return "skipped_retries"
        titles = [r["title"] for r in conn.execute(
            "SELECT title FROM patterns WHERE intent=? AND decision_point=? AND id<>? AND text_source='llm'"
            " ORDER BY id", (pat["intent"], pat["decision_point"], pid))]

    scene = L.describe_scene(pat["signature"])
    action = pat["signature"].rsplit("act:", 1)[-1]
    # ★ LLM 调用在写锁之外（几秒到几十秒），只有落库那一下持锁
    if is_new:
        text = L.abstract_pattern(payloads, scene, titles, writer=writer, kind=pat["kind"], action=action)
        mode = "abstract"
    else:
        text = L.rewrite_pattern(pat, _new_instances(payloads, old_basis), scene=scene, writer=writer)
        mode = "rewrite"
    ok, why = L.validate_text(
        text, old=None if is_new else pat,
        forbidden_columns=[c for p in payloads for c in (p.get("columns") or [])],
        user_raws=[p.get("user_raw") or "" for p in payloads], mode=mode)
    if not ok:
        logger.warning(f"lesson_wiki.refine: {pid} {mode} 未采用（{why}），保留"
                       f"{'模板' if is_new else '上一版'}文字，只更新了确定性字段")
        _bump_attempts(db_path, pid, basis_s)
        return "fallback"
    with S.open_db(db_path, write=True) as conn:
        cur = S.get_pattern(conn, pid)
        if cur is None:
            return "missing"
        ver = _write_text(conn, pid, text, basis_s=basis_s,
                          change=L.dumps_change("；".join(reasons), text.get("_model", ""), mode=mode))
    logger.info(f"lesson_wiki.refine: {pid} {mode} 已更新 → v{ver}（{'；'.join(reasons)}）")
    return "updated"


def refine_patterns(pattern_ids, *, db_path=None, writer=None) -> dict:
    stat: dict[str, int] = {}
    for pid in sorted(set(pattern_ids or [])):
        with _INFLIGHT_LOCK:
            if pid in _INFLIGHT:
                stat["inflight"] = stat.get("inflight", 0) + 1
                continue
            _INFLIGHT.add(pid)
        try:
            r = refine_one(pid, db_path=db_path, writer=writer)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"lesson_wiki.refine: {pid} 异常（文字保持不变）: {type(e).__name__}: {e}")
            r = "error"
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(pid)
        stat[r] = stat.get(r, 0) + 1
    return stat


def enabled() -> bool:
    import os
    from ..config import lesson_config
    return lesson_config.engine == "wiki" and bool(os.getenv("API_KEY", ""))


def schedule(pattern_ids, *, db_path=None) -> threading.Thread | None:
    """后台线程跑 refine（任务交付不等 LLM）。未启用 / 没有待处理模式 → None。"""
    ids = sorted(set(pattern_ids or []))
    if not ids or not enabled():
        return None

    def run():
        run_text_layer(ids, db_path=db_path)

    t = threading.Thread(target=run, name="lesson-wiki-refine", daemon=True)
    with _THREADS_LOCK:
        _THREADS[:] = [x for x in _THREADS if x.is_alive()] + [t]
    t.start()
    return t


_THREADS: list[threading.Thread] = []
_THREADS_LOCK = threading.Lock()


def run_text_layer(ids, *, db_path=None, writer=None, embedder=None, judge=None) -> dict:
    """refine → dedup 一轮（schedule 的后台线程体；拆出来便于测试）。返回 {refine, dedup}。"""
    import time
    from . import observe
    before, t0 = observe.snapshot(), time.perf_counter()
    st = refine_patterns(ids, db_path=db_path, writer=writer)
    logger.info(f"lesson_wiki.refine: 后台归纳 {len(ids)} 个模式 → {st}")
    # T09：文字定稿之后再做近似判定（嵌入的是 LLM 文字；向量不可用时 run_dedup 自己跳过并留日志）
    from .dedup import run_dedup
    dd = run_dedup(ids, db_path=db_path, embedder=embedder, judge=judge)
    observe.record_text_layer(st, dd, (time.perf_counter() - t0) * 1000, before=before)
    return {"refine": st, "dedup": dd}


def wait_background(timeout: float = 300.0) -> bool:
    """等后台文字层线程跑完（实验脚本在两次任务之间调，保证下一个任务读到定稿的模式库）。"""
    import time
    end = time.monotonic() + timeout
    while True:
        with _THREADS_LOCK:
            alive = [t for t in _THREADS if t.is_alive()]
        if not alive:
            return True
        left = end - time.monotonic()
        if left <= 0:
            return False
        alive[0].join(min(left, 5.0))


# ============================================================
# 回滚 / 重建保留
# ============================================================

def rollback(pattern_id: str, version: int, *, db_path=None) -> bool:
    """把文字（title/rule/why/instead + 来源）恢复成某个历史版本；确定性字段保持当前值。

    回滚本身也是一次变更：当前行入 pattern_versions，version+1。
    """
    with S.open_db(db_path, write=True) as conn:
        r = conn.execute("SELECT snapshot FROM pattern_versions WHERE pattern_id=? AND version=?",
                         (pattern_id, int(version))).fetchone()
        if r is None or S.get_pattern(conn, pattern_id) is None:
            logger.warning(f"lesson_wiki.refine: 回滚失败，{pattern_id} 没有版本 v{version}")
            return False
        snap = json.loads(r["snapshot"])
        text = {k: snap.get(k, "") for k in _TEXT_COLS}
        text["text_source"] = snap.get("text_source", "template")
        _write_text(conn, pattern_id, text, basis_s=snap.get("text_basis", ""),
                    change=L.dumps_change(f"回滚到 v{version}", mode="rollback"))
    return True


def carry_text(conn) -> dict:
    return {r["id"]: {k: r[k] for k in (*_TEXT_COLS, "text_source", "text_basis")}
            for r in conn.execute("SELECT * FROM patterns WHERE text_source='llm'")}


def restore_text(conn, kept: dict) -> int:
    n = 0
    for pid, t in kept.items():
        cur = conn.execute(
            "UPDATE patterns SET title=?, rule=?, why=?, instead=?, text_source=?, text_basis=? WHERE id=?",
            (t["title"], t["rule"], t["why"], t["instead"], t["text_source"], t["text_basis"], pid))
        n += cur.rowcount
    return n
