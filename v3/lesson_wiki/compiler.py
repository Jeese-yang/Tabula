"""L1 → L2 确定性编译（T05）。不调 LLM、不做向量（T08 / T09 再加）。

流程（每条事件，按时间顺序逐条处理）：
  1. derive_event_fields 补齐旧记录 → 无适配器 / decision_point=unknown / kind 为空 → 跳过
  2. event_id + 内容哈希没变 → 跳过（增量）
  3. 适配器出签名；模式键 = 签名 + kind
  4. 已有模式 → 旧快照写 pattern_versions、instances 并集、effect / stats / scope 重算、version+1
     新模式   → 模板 title / rule、version=1
  5. 重算该模式的边（about_skill / applies_at / derived_from / conflicts_with）

★ 模式键为什么带 kind：同签名（同场景 + 同动作）既可能"有效"也可能"无效"——
  那正是 conflicts_with 要表达的。签名一样、kind 不同 → 两个模式 + 一条冲突边；
  不带 kind 就只能二选一覆盖，冲突被静默吞掉。kind 是锁定字段，合并时不变。

★ 确定性：所有时间戳取自**事件**（created_at / last_seen），不取 now()；
  版本号按事件顺序递增。所以"按同一顺序增量编译"与"删库重建"逐字节一致。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Iterable

from loguru import logger

from ..tools.lesson_meta import UNKNOWN_DECISION_POINT, derive_event_fields
from . import store as S
from .adapter import get_adapter
from .adapters.mining import is_round_decision, is_snapshot_signature, is_trajectory_snapshot

_MAX_EXAMPLES = 3
_HASH_SKIP = ("_source",)


# ============================================================
# 事件规整
# ============================================================

def event_hash(event: dict) -> str:
    body = {k: v for k, v in event.items() if k not in _HASH_SKIP}
    return hashlib.md5(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                  default=str).encode("utf-8")).hexdigest()


def order_key(event: dict) -> tuple:
    return (str(event.get("created_at") or event.get("first_seen") or ""),
            str(event.get("first_seen") or ""), str(event.get("event_id") or ""))


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _detail_key(ev: dict) -> str:
    act = ev.get("action")
    det = act.get("detail") if isinstance(act, dict) else None
    if not det:
        return ""
    return json.dumps(det, ensure_ascii=False, sort_keys=True, default=str)


def _diag_of_signature(signature: str) -> str:
    """签名里的 diag 段（没有 / `_` → 空）。签名是确定性的，比再解析一遍 scene 省事且一致。"""
    for part in str(signature or "").split("|"):
        if part.startswith("diag:"):
            v = part[5:]
            return "" if v == "_" else v
    return ""


def _instance_payload(ev: dict, signature: str = "") -> dict:
    """重算 effect / scope / stats 需要的字段（只存这些，不存整条记录）。

    T08 加 detail / diagnosis（判"新信息"）与 columns / user_raw（LLM 输出校验的禁用词）。
    """
    shape = ev.get("table_shape") if isinstance(ev.get("table_shape"), dict) else {}
    return {
        "detail": _detail_key(ev),
        **({"round_event": {key: ev.get(key) for key in
                            ("intent", "stage", "decision_point", "kind", "model_kind", "thread_id",
                             "scene", "action", "evidence", "outcome")}} if is_round_decision(ev) else {}),
        **({"snapshot_event": {key: ev.get(key) for key in
                               ("event_id", "intent", "stage", "decision_point", "kind", "model_kind",
                                "thread_id", "skill", "lesson", "file_fingerprint", "schema_fingerprint",
                                "table_shape", "user_intent", "dedupe_key", "created_at", "first_seen",
                                "last_seen", "scene", "action", "evidence", "outcome")}}
           if is_trajectory_snapshot(ev) else {}),
        "diagnosis": _diag_of_signature(signature),
        "columns": [str(c) for c in (shape.get("columns") or [])],
        "user_raw": str(ev.get("user_intent") or ""),
        "lesson": str(ev.get("lesson") or ""),
        "skill": str(ev.get("skill") or ""),
        "outcome": ev.get("outcome"),
        "file_fingerprint": str(ev.get("file_fingerprint") or ""),
        "schema_fingerprint": str(ev.get("schema_fingerprint") or ""),
        "count": int(ev.get("count", 1) or 1),
        "first_seen": str(ev.get("first_seen") or ev.get("created_at") or ""),
        "last_seen": str(ev.get("last_seen") or ev.get("created_at") or ""),
    }


# ============================================================
# 聚合（全部确定性，约定 4）
# ============================================================

def compute_effect(payloads: list[dict]) -> dict:
    """只用有 before/after 的实例。delta 按 direction 折成"正 = 变好"。"""
    deltas, wins, metrics = [], [], Counter()
    for p in payloads:
        o = p.get("outcome") or {}
        b, a = _num(o.get("before")), _num(o.get("after"))
        if b is None or a is None:
            continue
        d = (b - a) if o.get("direction") == "lower" else (a - b)
        deltas.append(d)
        eff = o.get("effective")
        wins.append(bool(eff) if isinstance(eff, bool) else d > 0)
        if o.get("metric"):
            metrics[str(o["metric"])] += 1
    if not deltas:
        return {"n": 0, "mean_delta": None, "win_rate": None, "metric": ""}
    return {"n": len(deltas),
            "mean_delta": round(sum(deltas) / len(deltas), 6),
            "win_rate": round(sum(wins) / len(wins), 6),
            "metric": sorted(metrics.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if metrics else ""}


def compute_scope(payloads: list[dict], *, min_fingerprints: int | None = None) -> str:
    from ..tools.skill_scope import fingerprint_threshold
    th = fingerprint_threshold([p.get("file_fingerprint") for p in payloads],
                               min_fingerprints=min_fingerprints)
    if th["passes"]:
        return "global"
    schemas = sorted({p.get("schema_fingerprint") or "_" for p in payloads})
    return "schema:" + "+".join(schemas)


def compute_stats(payloads: list[dict], prev: dict | None) -> dict:
    prev = prev or {}
    firsts = [p["first_seen"] for p in payloads if p.get("first_seen")]
    lasts = [p["last_seen"] for p in payloads if p.get("last_seen")]
    return {
        "count": sum(int(p.get("count", 1) or 1) for p in payloads),
        "instances": len(payloads),
        "distinct_schemas": len({p.get("schema_fingerprint") for p in payloads
                                 if p.get("schema_fingerprint")}),
        "distinct_files": len({p.get("file_fingerprint") for p in payloads
                               if p.get("file_fingerprint")}),
        # hit / relapse：T07 起由 feedback 表计数覆盖（_refresh 里），这里只是占位默认值
        "hit_count": int(prev.get("hit_count", 0) or 0),
        "relapse_count": int(prev.get("relapse_count", 0) or 0),
        "first_seen": min(firsts) if firsts else "",
        "last_seen": max(lasts) if lasts else "",
    }


def template_text(ev: dict, signature: str) -> tuple[str, str]:
    """T08 之前的 title / rule：模板，不调 LLM。rule 取首个实例的正文。"""
    act = ((ev.get("action") or {}).get("category") if isinstance(ev.get("action"), dict)
           else "") or signature.rsplit("act:", 1)[-1]
    title = f"[{ev.get('intent')}/{ev.get('decision_point')}] {ev.get('kind')} · {act}"
    return title, str(ev.get("lesson") or "")


# ============================================================
# 编译
# ============================================================

def _pattern_id(pattern_key: str) -> str:
    return "pat_" + hashlib.md5(pattern_key.encode("utf-8")).hexdigest()[:12]


def _rebuild_edges(conn, pid: str, pat: dict, payloads: list[dict], event_ids: list[str]) -> None:
    conn.execute("DELETE FROM edges WHERE src=? AND type IN ('about_skill','applies_at','derived_from')",
                 (pid,))
    rows = [(pid, f"dp:{pat['intent']}/{pat['decision_point']}", "applies_at")]
    rows += [(pid, f"skill:{s}", "about_skill") for s in sorted({p["skill"] for p in payloads if p["skill"]})]
    rows += [(pid, f"event:{e}", "derived_from") for e in event_ids]
    conn.executemany("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,?)", rows)

    # conflicts_with：同签名（同场景 + 同动作）、一个 practice 一个 anti_pattern（轨迹快照不参与冲突边）
    conn.execute("DELETE FROM edges WHERE type='conflicts_with' AND (src=? OR dst=?)", (pid, pid))
    opposite = {"practice": "anti_pattern", "anti_pattern": "practice"}.get(pat["kind"])
    if opposite and not is_snapshot_signature(pat["signature"]):
        for r in conn.execute("SELECT id FROM patterns WHERE signature=? AND kind=?",
                              (pat["signature"], opposite)):
            a, b = sorted((pid, r["id"]))
            conn.execute("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,'conflicts_with')",
                         (a, b))


def _apply(conn, ev: dict, *, min_fingerprints: int | None, seq: int) -> str:
    adapter = get_adapter(ev.get("intent"))
    signature = adapter.signature(ev)
    pattern_key = f"{signature}#{ev['kind']}"
    pid = _pattern_id(pattern_key)
    eid = str(ev["event_id"])
    when = str(ev.get("last_seen") or ev.get("created_at") or "")

    # 事件曾属于别的模式（重写后签名变了）→ 先从旧模式里摘掉
    old = conn.execute("SELECT pattern_id, seq FROM instances WHERE event_id=?", (eid,)).fetchone()
    if old and old["pattern_id"] != pid:
        conn.execute("DELETE FROM instances WHERE event_id=?", (eid,))
        _refresh(conn, old["pattern_id"], when=when, min_fingerprints=min_fingerprints)
    keep_seq = old["seq"] if old and old["pattern_id"] == pid else seq
    conn.execute("INSERT OR REPLACE INTO instances(event_id, pattern_id, seq, payload) VALUES (?,?,?,?)",
                 (eid, pid, keep_seq, S.dumps(_instance_payload(ev, signature))))

    prev = S.get_pattern(conn, pid)
    if prev is None:
        title, rule = template_text(ev, signature)
        conn.execute(
            "INSERT INTO patterns(id, pattern_key, signature, intent, decision_point, kind, scope,"
            " title, rule, effect, examples, skills, stats, version, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, pattern_key, signature, ev["intent"], ev["decision_point"], ev["kind"], "",
             title, rule, "{}", "[]", "[]", "{}", 0, when))
    _refresh(conn, pid, when=when, min_fingerprints=min_fingerprints)
    return pid


def _refresh(conn, pid: str, *, when: str, min_fingerprints: int | None) -> None:
    """按 instances 表重算一个模式（旧快照入 pattern_versions，version+1）。"""
    prev = S.get_pattern(conn, pid)
    if prev is None:
        return
    rows = conn.execute("SELECT event_id, payload FROM instances WHERE pattern_id=? ORDER BY seq, event_id",
                        (pid,)).fetchall()
    if not rows:
        conn.execute("DELETE FROM patterns WHERE id=?", (pid,))
        conn.execute("DELETE FROM edges WHERE src=? OR dst=?", (pid, pid))
        return
    payloads = [json.loads(r["payload"]) for r in rows]
    event_ids = [r["event_id"] for r in rows]
    if prev["version"] > 0:
        conn.execute("INSERT OR REPLACE INTO pattern_versions(pattern_id, version, snapshot, created_at)"
                     " VALUES (?,?,?,?)", (pid, prev["version"], S.dumps(prev), when))
    examples = []
    for p in reversed(payloads):                     # 最新的在前，正文去重
        if p["lesson"] and p["lesson"] not in examples:
            examples.append(p["lesson"])
        if len(examples) >= _MAX_EXAMPLES:
            break
    stats = {**compute_stats(payloads, prev.get("stats")), **_feedback_counts(conn, pid)}
    # ★ updated_at 取实例里最晚的 last_seen，而不是"本次处理的那条事件"的时间：
    #   后者依赖处理顺序，增量编译（按到达顺序）与重建（按 created_at 排序）会不一致。
    updated_at = stats["last_seen"] or when or prev["updated_at"]
    # ★ 锁定字段（id / signature / kind / intent / decision_point）不在这里改
    is_snap = any(isinstance(p.get("snapshot_event"), dict) for p in payloads)
    if is_snap:
        latest_rule = str(payloads[-1].get("lesson") or prev["rule"])
        conn.execute(
            "UPDATE patterns SET rule=?, scope=?, effect=?, examples=?, skills=?, stats=?, version=?, updated_at=?"
            " WHERE id=?",
            (latest_rule, compute_scope(payloads, min_fingerprints=min_fingerprints),
             S.dumps(compute_effect(payloads)), S.dumps(examples),
             S.dumps(sorted({p["skill"] for p in payloads if p["skill"]})),
             S.dumps(stats), prev["version"] + 1, updated_at, pid))
    else:
        conn.execute(
            "UPDATE patterns SET scope=?, effect=?, examples=?, skills=?, stats=?, version=?, updated_at=?"
            " WHERE id=?",
            (compute_scope(payloads, min_fingerprints=min_fingerprints),
             S.dumps(compute_effect(payloads)), S.dumps(examples),
             S.dumps(sorted({p["skill"] for p in payloads if p["skill"]})),
             S.dumps(stats), prev["version"] + 1, updated_at, pid))
    _rebuild_edges(conn, pid, {**prev}, payloads, event_ids)


def _apply_feedback(conn, ev: dict) -> str | None:
    """反馈事件（T07）：记进 feedback 表，模式的 hit/relapse = 表里的行数（幂等、可重建）。"""
    pid = str(ev.get("pattern_id") or "")
    t = str(ev.get("feedback_type") or "")
    if not pid or t not in ("hit", "relapse"):
        return None
    conn.execute("INSERT OR REPLACE INTO feedback(event_id, pattern_id, type) VALUES (?,?,?)",
                 (str(ev["event_id"]), pid, t))
    _sync_feedback_counts(conn, pid)
    return pid


def _sync_feedback_counts(conn, pid: str) -> None:
    p = S.get_pattern(conn, pid)
    if p is None:                      # 模式还没编译出来（乱序）→ 编译它时 compute_stats 会补
        return
    st = dict(p.get("stats") or {})
    st.update(_feedback_counts(conn, pid))
    conn.execute("UPDATE patterns SET stats=? WHERE id=?", (S.dumps(st), pid))


def _feedback_counts(conn, pid: str) -> dict:
    rows = dict(conn.execute("SELECT type, COUNT(*) FROM feedback WHERE pattern_id=? GROUP BY type",
                             (pid,)).fetchall())
    return {"hit_count": int(rows.get("hit", 0)), "relapse_count": int(rows.get("relapse", 0))}


STATUS_STAGE = "wiki_status"
MANUAL_STATUSES = ("active", "absorbed", "retired")


def _apply_status_event(conn, ev: dict) -> str | None:
    """手工标状态事件（T11）：记进 status_overrides（同一模式后写的覆盖先写的，按 order_key 处理顺序）。"""
    pid = str(ev.get("pattern_id") or "")
    st = str(ev.get("status") or "")
    if not pid or st not in MANUAL_STATUSES:
        return None
    conn.execute("INSERT OR REPLACE INTO status_overrides(pattern_id, status, absorber, note, at, event_id)"
                 " VALUES (?,?,?,?,?,?)",
                 (pid, st, str(ev.get("absorber") or ""), str(ev.get("note") or "")[:500],
                  str(ev.get("created_at") or ""), str(ev["event_id"])))
    return pid


def apply_overrides(conn) -> int:
    """把手工状态盖到模式上（在 apply_judgments **之后**调：人工判定优先于近似判定）。幂等。

    absorbed 且写了 absorber → 加 absorbed_by 边（pattern → absorber:<名字>）。
    """
    conn.execute("DELETE FROM edges WHERE type='absorbed_by'")
    n = 0
    for r in conn.execute("SELECT * FROM status_overrides").fetchall():
        cur = conn.execute("UPDATE patterns SET status=? WHERE id=?", (r["status"], r["pattern_id"]))
        if not cur.rowcount:
            continue                       # 模式还没编译出来 / 已消失：留着，下次出现时再盖
        n += 1
        if r["status"] == "absorbed" and r["absorber"]:
            conn.execute("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,'absorbed_by')",
                         (r["pattern_id"], f"absorber:{r['absorber']}"))
    return n


def _apply_judgments_and_overrides(conn) -> dict:
    from .dedup import apply_judgments
    stat = apply_judgments(conn)
    stat["overrides"] = apply_overrides(conn)
    return stat


def _mark_compiled(conn) -> None:
    from datetime import datetime
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_compiled_at', ?)",
                 (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))


def compile_events(events: Iterable[dict], *, db_path: str | Path | None = None,
                   min_fingerprints: int | None = None) -> dict:
    """编译一批 L1 事件。返回统计。失败整批回滚并抛出（调用方决定是否吞）。"""
    import time as _time
    from .feedback import FEEDBACK_STAGE
    t0 = _time.perf_counter()
    stat = {"seen": 0, "compiled": 0, "unchanged": 0, "skipped_no_adapter": 0,
            "skipped_unknown": 0, "patterns_touched": 0, "feedback": 0, "status_events": 0,
            "new": 0, "merged": 0}
    prepared, feedback, statuses, rejected_rounds = [], [], [], []
    for raw in events:
        stat["seen"] += 1
        ev = derive_event_fields(raw)
        if ev.get("stage") == FEEDBACK_STAGE:
            feedback.append(ev)
            continue
        if ev.get("stage") == STATUS_STAGE:
            statuses.append(ev)
            continue
        if get_adapter(ev.get("intent")) is None:
            stat["skipped_no_adapter"] += 1
            continue
        if ev.get("decision_point") in (None, "", UNKNOWN_DECISION_POINT) or not ev.get("kind"):
            stat["skipped_unknown"] += 1
            continue
        if is_round_decision(ev):
            from .round_evidence import valid_event
            if not valid_event(ev):
                rejected_rounds.append(ev)
                continue
        prepared.append(ev)
    prepared.sort(key=order_key)

    touched: set[str] = set()
    with S.open_db(db_path, write=True) as conn:
        edges0 = _edge_counts(conn)
        for ev in rejected_rounds:
            # 已编译的旧陷阱或更正后不再合格的轮次，在增量编译时也能退出候选。
            eid = ev["event_id"]
            row = conn.execute("SELECT pattern_id FROM instances WHERE event_id=?", (eid,)).fetchone()
            if row:
                conn.execute("DELETE FROM instances WHERE event_id=?", (eid,))
                conn.execute("DELETE FROM compile_state WHERE event_id=?", (eid,))
                _refresh(conn, row["pattern_id"], when=str(ev.get("created_at") or ""),
                         min_fingerprints=min_fingerprints)
        stat["skipped_rounds"] = len(rejected_rounds)
        seq = (conn.execute("SELECT COALESCE(MAX(seq), 0) FROM instances").fetchone()[0] or 0)
        for ev in prepared:
            h = event_hash(ev)
            row = conn.execute("SELECT hash FROM compile_state WHERE event_id=?",
                               (ev["event_id"],)).fetchone()
            if row and row["hash"] == h:
                stat["unchanged"] += 1
                continue
            seq += 1
            existed = _pattern_exists(conn, ev)
            touched.add(_apply(conn, ev, min_fingerprints=min_fingerprints, seq=seq))
            stat["merged" if existed else "new"] += 1
            conn.execute("INSERT OR REPLACE INTO compile_state(event_id, hash) VALUES (?,?)",
                         (ev["event_id"], h))
            stat["compiled"] += 1
        # 反馈在业务事件之后处理：同批里刚建出来的模式也能对上
        for ev in sorted(feedback, key=order_key):
            h = event_hash(ev)
            row = conn.execute("SELECT hash FROM compile_state WHERE event_id=?",
                               (ev["event_id"],)).fetchone()
            if row and row["hash"] == h:
                stat["unchanged"] += 1
                continue
            pid = _apply_feedback(conn, ev)
            conn.execute("INSERT OR REPLACE INTO compile_state(event_id, hash) VALUES (?,?)",
                         (ev["event_id"], h))
            if pid:
                touched.add(pid)
                stat["feedback"] += 1
        # T11：手工状态事件（不进 touched：状态变化不需要 LLM 改文字）
        n_status = 0
        for ev in sorted(statuses, key=order_key):
            h = event_hash(ev)
            row = conn.execute("SELECT hash FROM compile_state WHERE event_id=?",
                               (ev["event_id"],)).fetchone()
            if row and row["hash"] == h:
                stat["unchanged"] += 1
                continue
            if _apply_status_event(conn, ev):
                n_status += 1
            conn.execute("INSERT OR REPLACE INTO compile_state(event_id, hash) VALUES (?,?)",
                         (ev["event_id"], h))
        stat["status_events"] = n_status
        # T09：_refresh 会删掉被触及模式的 conflicts_with（含近似判定建的），这里从判定记忆重放回来；
        # T11：手工状态盖在判定之后（新模式编出来时也要盖上它的待定覆盖）
        if touched or n_status:
            stat["judgments"] = _apply_judgments_and_overrides(conn)
        _mark_compiled(conn)
        edges1 = _edge_counts(conn)
    stat["patterns_touched"] = len(touched)
    stat["touched_ids"] = sorted(touched)          # T08：交给 refine（LLM 文字层）
    stat["edge_delta"] = {k: edges1.get(k, 0) - edges0.get(k, 0)
                          for k in ("variant_of", "conflicts_with", "supersedes")}
    stat["ms"] = round((_time.perf_counter() - t0) * 1000, 1)
    if stat["skipped_unknown"]:
        logger.info(f"lesson_wiki.compile: {stat['skipped_unknown']} 条事件决策点/类型未知，未编译")
    from .observe import record_compile        # T12：每次编译一行 INFO + 进程内累计
    record_compile(stat)
    return stat


def _edge_counts(conn) -> dict:
    return dict(conn.execute("SELECT type, COUNT(*) FROM edges GROUP BY type").fetchall())


def _pattern_exists(conn, ev: dict) -> bool:
    """事件编译前，它对应的模式是否已在库里（判"新建 / 合并"，只供观测）。"""
    try:
        sig = get_adapter(ev.get("intent")).signature(ev)
        pid = _pattern_id(f"{sig}#{ev['kind']}")
        return conn.execute("SELECT 1 FROM patterns WHERE id=?", (pid,)).fetchone() is not None
    except Exception:  # noqa: BLE001
        return False


def rebuild(*, lesson_dir: str | Path | None = None, db_path: str | Path | None = None,
            min_fingerprints: int | None = None) -> dict:
    """清空 L2，按时间顺序重放全部 L1。改 L3（分档 / 签名 / 门槛）后必跑。"""
    from ..tools.lesson_meta import iter_lesson_records
    if lesson_dir is None:
        from ..agents.memory_agent import LESSONS_DIR
        lesson_dir = LESSONS_DIR
    if db_path is None:
        db_path = Path(lesson_dir).parent / S.DB_NAME
    # ★ T08：LLM 写的文字只在 L2，清库前先取出，重放后按 pattern_id 原样带回（不重新调 LLM）。
    #   带回的是文字 + text_basis；若重放后实例信息变了，下次 refine 会照常判"有新信息"。
    from .refine import carry_text, restore_text
    with S.open_db(db_path, write=True) as conn:
        kept = carry_text(conn)
        S.clear_all(conn)
    events = list(iter_lesson_records(lesson_dir))
    stat = compile_events(events, db_path=db_path, min_fingerprints=min_fingerprints)
    if kept:
        with S.open_db(db_path, write=True) as conn:
            stat["llm_text_restored"] = restore_text(conn, kept)
    # T09：判定记忆不随重建清空；文字带回之后再重放（text_hash 要对得上才算有效）
    # T11：手工状态（来自 L1 wiki_status 事件，compile_events 已灌进 status_overrides）再盖一遍
    with S.open_db(db_path, write=True) as conn:
        stat["judgments"] = _apply_judgments_and_overrides(conn)
    with S.open_db(db_path) as conn:
        n_pat = conn.execute("SELECT COUNT(*) FROM patterns").fetchone()[0]
        by_intent = {r[0]: r[1] for r in conn.execute(
            "SELECT intent, COUNT(*) FROM patterns GROUP BY intent")}
    stat.update({"patterns": n_pat, "patterns_by_intent": by_intent,
                 "dedupe_ratio": round(stat["compiled"] / n_pat, 3) if n_pat else None,
                 "db_path": str(db_path)})
    return stat
