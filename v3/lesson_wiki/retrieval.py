"""按"子系统 + 决策点"检索模式库（T06）。

    search_patterns(intent, decision_point, *, state, limit=5) -> list[PatternHit]
    format_patterns(hits, *, role) -> list[str]        # role: plan | codegen | review

【排序】两路 RRF（K=60，同 llm_wiki search.rs `apply_rrf_scores`）：
  ① 结构：用适配器把当前 state 拼成"查询签名"（act 段为 `_`），与模式签名逐段比，
     按 (命中段数 desc, 冲突段数 asc) 排名。`_` 段不算命中也不算冲突（不知道 ≠ 不同）。
  ② 语义：复用 `lesson_vectorstore.promote_by_intent`（用户原话相似度），
     一个模式取其实例里的最高分。只排有分的模式 —— 与 classic 一样"只提级"：
     没分的模式不受影响，只是少拿一路 RRF。
  同分按 effect.win_rate、stats.distinct_schemas 排；relapse_count 高的按 1/(1+relapse) 降权；
  status ∈ (absorbed, retired) 不返回。
  conflicts_with 的另一方一并带出，最多占 limit 的一半（`via="conflict"`）。

【只读】db 不存在直接返回 []，**不建库**（读路径在生产 memory/ 下建空库会让人误以为编译过）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loguru import logger

from . import store as S
from .adapter import MISSING, get_adapter
from ..infra.i18n import t
from .output_language import adapt_texts

RRF_K = 60
HIDDEN_STATUS = ("absorbed", "retired")
ROLES = ("plan", "codegen", "review")

# 决策点 → 默认措辞角色
_ROLE_OF_DP = {"review": "review", "codegen": "codegen", "train_codegen": "codegen"}

PatternHit = dict   # {"pattern", "match", "mismatch", "vec", "rrf", "via"}


def role_for(decision_point: str) -> str:
    return _ROLE_OF_DP.get(str(decision_point or ""), "plan")


# ============================================================
# 结构匹配
# ============================================================

def _seg_value(seg: str) -> str:
    return seg.split(":", 1)[1] if ":" in seg else seg


def structural_match(query_sig: str, pattern_sig: str) -> tuple[int, int]:
    """逐段比（跳过 intent / decision_point / act 三段）。返回 (命中, 冲突)。"""
    q, p = query_sig.split("|"), pattern_sig.split("|")
    if len(q) != len(p):
        return 0, 0
    hit = miss = 0
    for a, b in zip(q[2:-1], p[2:-1]):
        va, vb = _seg_value(a), _seg_value(b)
        if va == MISSING or vb == MISSING:
            continue
        if a == b:
            hit += 1
        else:
            miss += 1
    return hit, miss


def query_signature(intent: str, decision_point: str, state: dict) -> str:
    ad = get_adapter(intent)
    scene = ad.scene_query(decision_point, state or {})
    return ad.signature({"intent": intent, "decision_point": decision_point,
                         "scene": scene or {MISSING: MISSING},
                         "action": {"category": MISSING}})


# ============================================================
# 语义（只提级）
# ============================================================

def _vector_scores(conn, patterns: list[dict], *, intent: str, user_raw: str,
                   lesson_dir) -> dict[str, float]:
    """{pattern_id: 实例里最高的原话相似度}。未启用 / 不可用 / 出错 → {}。"""
    if not user_raw or not patterns:
        return {}
    try:
        from ..config import embedding_config
        if not embedding_config.enabled:
            return {}
        from ..tools.lesson_meta import derive_event_fields, iter_lesson_records
        from ..tools.lesson_vectorstore import promote_by_intent, record_uid
        pids = {p["id"] for p in patterns}
        owner = {r["event_id"]: r["pattern_id"] for r in conn.execute(
            "SELECT event_id, pattern_id FROM instances")}
        records, uid_to_pid = [], {}
        for rec in iter_lesson_records(lesson_dir, intent=intent):
            pid = owner.get(derive_event_fields(rec)["event_id"])
            if pid in pids:
                records.append(rec)
                uid_to_pid[record_uid(rec)] = pid
        scores = promote_by_intent(records, user_raw, lesson_dir=lesson_dir, intent=intent)
        out: dict[str, float] = {}
        for uid, sc in scores.items():
            pid = uid_to_pid.get(uid)
            if pid:
                out[pid] = max(out.get(pid, 0.0), float(sc))
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.retrieval: 语义打分不可用，只用结构排序：{type(e).__name__}: {e}")
        return {}


# ============================================================
# 检索
# ============================================================

def _dense_ranks(keys: dict[str, tuple]) -> dict[str, int]:
    """同 key 同名次（1 起）。"""
    ordered = sorted(set(keys.values()))
    pos = {k: i + 1 for i, k in enumerate(ordered)}
    return {pid: pos[k] for pid, k in keys.items()}


def _round_support(conn, patterns: list[dict], state: dict) -> dict[str, dict]:
    """Only source tasks with comparable, executable evidence count towards a vote."""
    from .adapters.mining import matching_round
    from ..tools.lesson_meta import schema_fingerprint
    schema = schema_fingerprint(state.get("data_profile"))
    support = {}
    for pattern in patterns:
        scope = pattern["scope"]
        if (state.get("model_kind") == "catboost" and scope.startswith("schema:")
                and schema not in scope[7:].split("+")):
            continue
        rows = conn.execute("SELECT payload FROM instances WHERE pattern_id=?", (pattern["id"],))
        tasks = set()
        for row in rows:
            event = json.loads(row["payload"]).get("round_event")
            if not event or not matching_round(event, state):
                continue
            tasks.add(event["thread_id"])
            actions = event["action"]["detail"]["actions"]
        if tasks:
            support[pattern["id"]] = {"tasks": sorted(tasks), "actions": actions}
    return support


def search_patterns(intent: str, decision_point: str, *, state: dict | None = None,
                    limit: int = 5, db_path: str | Path | None = None,
                    lesson_dir: str | Path | None = None,
                    skill: str | None = None) -> list[PatternHit]:
    """skill 非空 → 只在"实例里出现过这个 skill（按根名比）"的模式里检索（T10）。"""
    if limit <= 0 or get_adapter(intent) is None:
        return []
    path = Path(db_path) if db_path is not None else S.default_db_path()
    if not path.exists():
        return []
    if lesson_dir is None:
        from ..agents.memory_agent import LESSONS_DIR
        lesson_dir = LESSONS_DIR
    state = state or {}
    qsig = query_signature(intent, decision_point, state)
    round_support = {}

    with S.open_db(path) as conn:
        patterns = [p for p in S.list_patterns(conn, intent=intent, decision_point=decision_point)
                    if p.get("status") not in HIDDEN_STATUS]
        if intent == "mining" and decision_point != "model_select":
            from .adapters.mining import is_snapshot_signature
            if decision_point == "planning":
                patterns = [p for p in patterns if not is_snapshot_signature(p.get("signature", ""))]
            scope = qsig.split("|")
            patterns = [p for p in patterns if ("model:catboost" in p["signature"].split("|")) ==
                        ("model:catboost" in scope)]
            if "model:catboost" in scope:
                required = {scope[2], next(s for s in scope if s.startswith("target:"))}
                if decision_point == "optimize":
                    required.add(next(s for s in scope if s.startswith("diag:")))
                patterns = [p for p in patterns if required.issubset(p["signature"].split("|"))]
        if skill:
            want = _root_skill(skill)
            patterns = [p for p in patterns
                        if want in {_root_skill(s) for s in (p.get("skills") or [])}]
        if intent == "mining" and decision_point == "optimize":
            if not state.get("optimize_candidates"):
                return []
            round_support = _round_support(conn, patterns, state)
            patterns = [p for p in patterns if p["id"] in round_support]
        if not patterns:
            return []
        by_id = {p["id"]: p for p in patterns}
        conflicts: dict[str, list[str]] = {}
        for r in conn.execute("SELECT src, dst FROM edges WHERE type='conflicts_with'"):
            if r["src"] in by_id and r["dst"] in by_id:
                conflicts.setdefault(r["src"], []).append(r["dst"])
                conflicts.setdefault(r["dst"], []).append(r["src"])
        vec = _vector_scores(conn, patterns, intent=intent,
                             user_raw=str(state.get("user_raw") or ""), lesson_dir=lesson_dir)

    match = {pid: structural_match(qsig, p["signature"]) for pid, p in by_id.items()}
    s_rank = _dense_ranks({pid: (-m[0], m[1]) for pid, m in match.items()})
    v_rank = _dense_ranks({pid: (-sc,) for pid, sc in vec.items()})

    hits: dict[str, PatternHit] = {}
    for pid, p in by_id.items():
        rrf = 1.0 / (RRF_K + s_rank[pid])
        if pid in v_rank:
            rrf += 1.0 / (RRF_K + v_rank[pid])
        relapse = int((p.get("stats") or {}).get("relapse_count", 0) or 0)
        rrf /= (1 + max(0, relapse))
        hits[pid] = {"pattern": p, "match": match[pid][0], "mismatch": match[pid][1],
                     "vec": vec.get(pid), "rrf": rrf, "via": "rank", **round_support.get(pid, {})}

    def _key(pid: str):
        h, p = hits[pid], hits[pid]["pattern"]
        wr = (p.get("effect") or {}).get("win_rate")
        return (-h["rrf"], -(wr if isinstance(wr, (int, float)) else -1.0),
                -int((p.get("stats") or {}).get("distinct_schemas", 0) or 0), pid)
    ordered = sorted(hits, key=_key)

    quota = limit // 2
    out: list[PatternHit] = []
    taken: set[str] = set()
    for pid in ordered:
        if len(out) >= limit:
            break
        if pid in taken:
            continue
        out.append(hits[pid])
        taken.add(pid)
        for other in sorted(conflicts.get(pid, []), key=_key):
            if quota <= 0 or len(out) >= limit or other in taken:
                continue
            out.append({**hits[other], "via": "conflict"})
            taken.add(other)
            quota -= 1
    # 仅为最终命中读取原始列名；不改变候选、排序和配额。
    if out:
        ids = [h["pattern"]["id"] for h in out]
        protected = {pid: set() for pid in ids}
        with S.open_db(path) as conn:
            marks = ",".join("?" for _ in ids)
            for row in conn.execute(f"SELECT pattern_id, payload FROM instances WHERE pattern_id IN ({marks})", ids):
                payload = json.loads(row["payload"])
                protected[row["pattern_id"]].update(payload.get("columns") or [])
        for h in out:
            h["protected_terms"] = sorted(protected[h["pattern"]["id"]])
    return out


# ============================================================
# 拼 prompt 文本
# ============================================================

_KIND_PREFIX = {"practice": t("wiki.prefix.practice"), "anti_pattern": t("wiki.prefix.anti_pattern"),
                "pitfall": t("predict.validate.note")}
REVIEW_PREFIX = t("wiki.review_prefix")


def _effect_note(p: dict) -> str:
    eff = p.get("effect") or {}
    n, md, wr = eff.get("n") or 0, eff.get("mean_delta"), eff.get("win_rate")
    if not n or md is None:
        return ""
    metric = eff.get("metric") or t("wiki.metric")
    return t("wiki.effect", metric=metric, md=md, n=n, wr=wr)


def _scope_note(p: dict) -> str:
    return "" if p.get("scope") == "global" else t("wiki.scope")


def format_patterns(hits: list[PatternHit], *, role: str) -> list[str]:
    return _format_with_hits(hits, role=role)[0]


def _format_with_hits(hits, *, role, adapt=True):
    if role not in ROLES:
        raise ValueError(f"role 必须是 {ROLES} 之一，收到 {role!r}")
    selected = [h for h in hits if str(h["pattern"].get("rule") or "").strip()
                and (role != "review" or h["pattern"].get("kind") == "pitfall")]
    rules = [str(h["pattern"]["rule"]).strip() for h in selected]
    if adapt:
        rules = adapt_texts(rules, protected={i: h.get("protected_terms", ())
                                             for i, h in enumerate(selected)})
    out, used = [], []
    for h, rule in zip(selected, rules):
        p = h["pattern"]
        if not rule:
            continue
        kind = p.get("kind")
        if role == "review":
            if kind != "pitfall":
                continue
            text = f"{REVIEW_PREFIX}{rule}"
        elif role == "codegen":
            text = f"{_KIND_PREFIX.get(kind, '')}{rule}"
        else:
            text = f"{_KIND_PREFIX.get(kind, '')}{rule}{_effect_note(p)}{_scope_note(p)}"
        if h.get("via") == "conflict":
            text += t("wiki.conflict")
        if text not in out:
            out.append(text)
            used.append(h)
    return out, used


def wiki_lessons(intent: str, decision_point: str, *, state: dict, limit: int,
                 role: str | None = None, db_path: Any = None) -> list[str]:
    """get_lessons_for_stage 的 wiki 分支用：检索 + 拼字符串。"""
    return wiki_lessons_with_hits(intent, decision_point, state=state, limit=limit,
                                  role=role, db_path=db_path)[0]


def wiki_lessons_with_hits(intent: str, decision_point: str, *, state: dict, limit: int,
                           role: str | None = None, db_path: Any = None,
                           skill: str | None = None, adapt: bool = True) -> tuple[list[str], list[PatternHit]]:
    """同 wiki_lessons，另返回"文字真正进了结果"的那些命中（给 hit / relapse 记账）。

    被 role 过滤掉的命中（如 review 角色下的非 pitfall）不算注入。
    """
    role = role or role_for(decision_point)
    hits = search_patterns(intent, decision_point, state=state, limit=limit, db_path=db_path,
                           skill=skill)
    # 先按原角色规则筛选，再整批适配；失败项不产生反馈身份。
    selected = [h for h in hits if role != "codegen" or h["pattern"].get("kind") == "anti_pattern"]
    texts, used = _format_with_hits(selected, role=role, adapt=adapt)
    return texts[:limit], used[:limit]


def find_trajectory_snapshot(state: dict, *, db_path: str | Path | None = None,
                             lesson_dir: str | Path | None = None) -> dict | None:
    """A3: Read-only lookup of the best eligible mining trajectory snapshot in L2 SQLite."""
    from .adapters.mining import is_snapshot_signature, select_best_snapshot

    path = Path(db_path) if db_path is not None else S.default_db_path()
    if not path.exists():
        return None
    if lesson_dir is None:
        from ..agents.memory_agent import LESSONS_DIR
        lesson_dir = LESSONS_DIR

    candidates: list[dict] = []
    with S.open_db(path) as conn:
        patterns = [
            p for p in S.list_patterns(conn, intent="mining", decision_point="planning")
            if p.get("status") not in HIDDEN_STATUS and is_snapshot_signature(p.get("signature", ""))
        ]
        for pat in patterns:
            row = conn.execute(
                "SELECT seq, payload FROM instances WHERE pattern_id=? ORDER BY seq DESC, event_id DESC LIMIT 1",
                (pat["id"],),
            ).fetchone()
            if not row:
                continue
            payload = json.loads(row["payload"])
            snap_ev = payload.get("snapshot_event")
            if isinstance(snap_ev, dict):
                candidates.append({**snap_ev, "_pattern_id": pat["id"], "_order_seq": int(row["seq"])})

    return select_best_snapshot(candidates, state or {}, lesson_dir=lesson_dir)


def _root_skill(name: str) -> str:
    from ..tools.lesson_retrieval import strip_version_suffix
    return strip_version_suffix(str(name or ""))


def dumps_hits(hits: list[PatternHit]) -> str:
    """调试用：命中摘要。"""
    return json.dumps([{"id": h["pattern"]["id"], "sig": h["pattern"]["signature"],
                        "match": h["match"], "mismatch": h["mismatch"],
                        "vec": h["vec"], "via": h["via"]} for h in hits],
                      ensure_ascii=False)
