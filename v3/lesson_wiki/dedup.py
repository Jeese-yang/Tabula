"""近似判定（T09）：向量预筛 + 并查集 + LLM 判定 + 判定记忆。

签名不同但说的是同一件事的模式 → 挂变体 / 合并。治签名分档切不干净留下的同质化。

    run_dedup(pattern_ids=None, *, db_path=None, embedder=None, judge=None) -> dict
        pattern_ids=None → 全量；否则只以这些模式为"源"找近邻（编译 / refine 之后）
    apply_judgments(conn) -> dict
        把判定记忆重放成边 / 状态（确定性、幂等、不调 LLM）。compile_events 末尾与 rebuild 末尾都调

【流程】（对照 llm_wiki dedup_embedding.ts / dedup-runner.ts）
  1. 嵌入文本 = title + rule + why（比的是规则之间像不像，不是 user_raw）
  2. 只在同 intent + 同 decision_point + 同 kind 内找近邻：每个源取 top_k 个、余弦 ≥ 阈值、对称去重
     嵌入成功率 < 0.8 → 整轮跳过并告警（不静默漏）
  3. 已有有效判定的对先滤掉（对应 notDuplicates），剩下的并查集聚组，每组交 LLM 判
     merge / variant / conflict / new + high / medium / low
  4. 判定写进 judged_pairs，再由 apply_judgments 重放：
       merge + high          → 组内 instances 最多者留下，其余 status=retired + supersedes 边
       其余 merge / variant  → variant_of 边（src=实例少的，dst=实例多的）
       conflict              → conflicts_with 边
       new                   → 只记判定记忆
【判定记忆】judged_pairs 不随 rebuild 清空（与 pattern_vectors 一样是"贵的派生物"）。
  一条判定有效 ⇔ config_hash（阈值 + top_k + prompt 版本）一致 **且** 两条模式的文字哈希没变。
  我们没有人工白名单，是系统自动记的，所以 L3 配置变了 / 文字被 T08 改写了都要自动失效重判。
【向量不可用】整段跳过、日志说明；不退回"全量交给 LLM"（没有用户触发场景，全扫成本不可控）。

★ 不搬 instances：L1 才是事实源，搬了也会被重建还原。retired 模式照常编译新实例，
  只是检索不返回（retrieval.HIDDEN_STATUS）；它的读数要在图谱里经 supersedes 边看到（T11）。
★ 区分两种 conflicts_with：编译器只在"同签名、kind 相反"之间建；本模块只在"同 kind"之间建。
  apply_judgments 只删同 kind 的那种，不碰编译器的。
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from typing import Any, Callable, Literal

from loguru import logger
from pydantic import BaseModel, field_validator

from . import store as S

PROMPT_VERSION = "dedup-v1"
MIN_SUCCESS_RATIO = 0.8
MAX_PAIRS_PER_CALL = 12
DECISIONS = ("merge", "variant", "conflict", "new")
CONFIDENCES = ("high", "medium", "low")

Judge = Callable[[list], tuple[Any, dict, str]]


# ============================================================
# 配置 / 哈希
# ============================================================

def _cfg() -> tuple[float, int]:
    from ..config import lesson_config
    return lesson_config.dedup_threshold, lesson_config.dedup_top_k


def config_hash(threshold: float | None = None, top_k: int | None = None) -> str:
    th, k = _cfg()
    th = th if threshold is None else threshold
    k = k if top_k is None else top_k
    raw = json.dumps({"threshold": round(float(th), 4), "top_k": int(k), "prompt": PROMPT_VERSION},
                     sort_keys=True)
    return hashlib.md5(raw.encode()).hexdigest()[:12]


def embed_text(p: dict) -> str:
    return "\n".join(str(p.get(k) or "").strip() for k in ("title", "rule", "why") if p.get(k))


def text_hash(p: dict) -> str:
    raw = "\x1f".join(str(p.get(k) or "") for k in ("title", "rule", "why", "instead"))
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def pair_key(a: str, b: str) -> str:
    x, y = sorted((a, b))
    return f"{x}|{y}"


def _pair_text_hash(pa: dict, pb: dict) -> str:
    x, y = sorted((pa, pb), key=lambda p: p["id"])
    return text_hash(x) + text_hash(y)


# ============================================================
# 向量 / 候选 / 并查集
# ============================================================

def cosine(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if na == 0 or nb == 0 else dot / (na * nb)


def _bucket(p: dict) -> tuple:
    return (p["intent"], p["decision_point"], p["kind"])


def candidate_pairs(patterns: list[dict], vectors: dict[str, list[float]], *, sources=None,
                    threshold: float, top_k: int) -> list[tuple[str, str, float]]:
    """每个源取同桶内 top_k 个 ≥ 阈值的近邻，对称去重。返回 [(a, b, sim)]，a < b。"""
    by_bucket: dict[tuple, list[dict]] = {}
    for p in patterns:
        by_bucket.setdefault(_bucket(p), []).append(p)
    src_ids = None if sources is None else set(sources)
    seen, out = set(), []
    for p in patterns:
        if src_ids is not None and p["id"] not in src_ids:
            continue
        vi = vectors.get(p["id"])
        if not vi:
            continue
        scored = []
        for q in by_bucket[_bucket(p)]:
            if q["id"] == p["id"]:
                continue
            sim = cosine(vi, vectors.get(q["id"]))
            if sim >= threshold:
                scored.append((sim, q["id"]))
        scored.sort(key=lambda t: (-t[0], t[1]))
        for sim, qid in scored[:top_k]:
            k = pair_key(p["id"], qid)
            if k not in seen:
                seen.add(k)
                a, b = sorted((p["id"], qid))
                out.append((a, b, round(sim, 4)))
    return out


def cluster_by_pairs(ids, pairs) -> list[list[str]]:
    """并查集（迭代 find + 路径压缩）。只返回 ≥2 个成员的组，组内与组间都按 id 排序。"""
    parent = {i: i for i in ids}
    for a, b, *_ in pairs:
        parent.setdefault(a, a)
        parent.setdefault(b, b)

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for a, b, *_ in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[str, list[str]] = {}
    for i in parent:
        groups.setdefault(find(i), []).append(i)
    return sorted((sorted(g) for g in groups.values() if len(g) > 1), key=lambda g: g[0])


def _ensure_vectors(db_path, patterns: list[dict], embedder, model: str) -> tuple[dict, int]:
    """取 / 补嵌入（按 pattern_id + 模型 + 文字哈希缓存：文字被 T08 改写后哈希变 → 自动重嵌入）。

    返回 ({id: vec}, 失败数)。★ embedding 调用在写锁之外，只有落库那一下持锁。
    """
    vecs, todo = {}, []
    with S.open_db(db_path) as conn:
        for p in patterns:
            th = text_hash(p)
            r = conn.execute("SELECT vec FROM pattern_vectors WHERE pattern_id=? AND model=? AND text_hash=?",
                             (p["id"], model, th)).fetchone()
            if r:
                vecs[p["id"]] = json.loads(r["vec"])
            else:
                todo.append((p, th))
    if not todo:
        return vecs, 0
    try:
        got = list(embedder.embed_documents([embed_text(p) for p, _ in todo]) or [])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.dedup: 嵌入失败 {len(todo)} 条：{type(e).__name__}: {e}")
        got = []
    got += [None] * (len(todo) - len(got))
    failed, fresh = 0, []
    for (p, th), v in zip(todo, got):
        if not v:
            failed += 1
            continue
        v = [float(x) for x in v]
        vecs[p["id"]] = v
        fresh.append((p["id"], th, v))
    if fresh:
        with S.open_db(db_path, write=True) as conn:
            for pid, th, v in fresh:
                conn.execute("DELETE FROM pattern_vectors WHERE pattern_id=? AND model=?", (pid, model))
                conn.execute("INSERT INTO pattern_vectors(pattern_id, model, text_hash, vec) VALUES (?,?,?,?)",
                             (pid, model, th, json.dumps(v)))
    return vecs, failed


# ============================================================
# LLM 判定
# ============================================================

class PairJudgment(BaseModel):
    a: str = ""
    b: str = ""
    decision: str = ""
    confidence: str = "low"
    reason: str = ""

    @field_validator("a", "b", "decision", "confidence", "reason", mode="before")
    @classmethod
    def _s(cls, v):
        if v is None:
            return ""
        if isinstance(v, (list, tuple)):
            return "；".join(str(x) for x in v if x is not None)
        return str(v).strip()


class JudgmentModel(BaseModel):
    judgments: list[PairJudgment] = []

    @field_validator("judgments", mode="before")
    @classmethod
    def _l(cls, v):
        if v is None:
            return []
        if isinstance(v, dict):
            return [v]
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                return []
            return v if isinstance(v, list) else [v] if isinstance(v, dict) else []
        return [x for x in v if isinstance(x, (dict, PairJudgment))]


_SYSTEM = """你在维护一个"经验知识库"。下面给出同一决策点、同一类型的若干条经验（标号 P1、P2…），
以及其中需要判定的经验对。逐对判断两条经验的关系：

- merge：说的是同一条规则，只是措辞不同（适用场景、做法、结论都一样）
- variant：做法和结论相同，但适用场景 / 条件不同，或一条是另一条的特例
- conflict：做法相同或高度相近，适用场景重叠，结论相反
- new：说的是不同的事

confidence 只能是 high / medium / low。拿不准就用 medium 或 low，不要为了合并而合并。
只能判定给出的经验对，a / b 只能填输入里出现的标号，不要编造。"""

_USER = """决策点：{dp}
经验类型：{kind}

经验：
{items}

需要判定的经验对：
{pairs}"""


def build_judge_messages(group: list[dict], pairs: list[tuple[str, str]], labels: dict[str, str]) -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    from .llm import _DP_LABELS, _KIND_LABELS, describe_scene
    items = []
    for p in group:
        bits = [f"{labels[p['id']]}. 场景：{describe_scene(p['signature']) or '（未知）'}",
                f"   标题：{p.get('title', '')}", f"   规则：{p.get('rule', '')}"]
        if p.get("why"):
            bits.append(f"   原因：{p['why']}")
        if p.get("instead"):
            bits.append(f"   改为：{p['instead']}")
        items.append("\n".join(bits))
    p0 = group[0]
    return [SystemMessage(content=_SYSTEM), HumanMessage(content=_USER.format(
        dp=_DP_LABELS.get(p0["decision_point"], p0["decision_point"]),
        kind=_KIND_LABELS.get(p0["kind"], p0["kind"]),
        items="\n".join(items),
        pairs="\n".join(f"- {labels[a]} 与 {labels[b]}" for a, b in pairs)))]


def default_judge() -> Judge | None:
    import os
    api_key = os.getenv("API_KEY", "")
    if not api_key:
        return None
    from langchain_openai import ChatOpenAI
    model = os.getenv("MODEL_NAME", "") or "gpt-4.1"
    llm = ChatOpenAI(base_url=os.getenv("BASE_URL", "") or None, api_key=api_key, model=model,
                     temperature=0, timeout=60, max_retries=1).with_structured_output(
        JudgmentModel, method="function_calling", tool_choice="auto", include_raw=True)

    def call(messages):
        res = llm.invoke(messages)
        parsed = res.get("parsed") if isinstance(res, dict) else None
        raw = res.get("raw") if isinstance(res, dict) else None
        if parsed is None and isinstance(res, dict):
            logger.warning(f"lesson_wiki.dedup: 结构化输出为空（parsing_error={res.get('parsing_error')}）")
        return parsed, dict(getattr(raw, "usage_metadata", None) or {}), model

    return call


def parse_judgments(parsed, pairs: list[tuple[str, str]], labels: dict[str, str]) -> list[dict]:
    """宽容解析 + 过滤：标号必须在输入里、对必须是被问到的、decision 必须合法；confidence 非法 → low。"""
    if parsed is None:
        return []
    if isinstance(parsed, BaseModel):
        parsed = parsed.model_dump()
    try:
        m = JudgmentModel.model_validate(parsed if isinstance(parsed, dict) else {"judgments": parsed})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.dedup: 判定输出不合 schema：{e}")
        return []
    back = {v.upper(): k for k, v in labels.items()}
    asked = {pair_key(a, b) for a, b in pairs}
    out, seen = [], set()
    for j in m.judgments:
        a, b = back.get(j.a.upper()), back.get(j.b.upper())
        dec, conf = j.decision.lower(), j.confidence.lower()
        if not a or not b or a == b or dec not in DECISIONS:
            continue
        k = pair_key(a, b)
        if k not in asked or k in seen:
            continue
        seen.add(k)
        out.append({"a": min(a, b), "b": max(a, b), "decision": dec,
                    "confidence": conf if conf in CONFIDENCES else "low", "reason": j.reason[:200]})
    return out


# ============================================================
# 判定记忆 → 边 / 状态
# ============================================================

def _valid_judgments(conn, pats: dict[str, dict], chash: str) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM judged_pairs WHERE config_hash=? ORDER BY pair_key", (chash,)):
        pa, pb = pats.get(r["a"]), pats.get(r["b"])
        if pa and pb and r["text_hash"] == _pair_text_hash(pa, pb):
            out.append(dict(r))
    return out


def _optimize_transition_key(p: dict) -> tuple[str, str, str, str] | None:
    """Executable transition identity for mining/optimize patterns.

    Patterns with distinct (model, metric, parameters, act) transitions (or a
    structured A2 pattern vs. a legacy pre-A2 pattern without parameters) must
    never retire one another via hard merge, or round-level lookup loses the
    retired transition's evidence.
    """
    if p.get("intent") != "mining" or p.get("decision_point") != "optimize":
        return None
    parts = str(p.get("signature") or "").split("|")
    model = next((s for s in parts if s.startswith("model:")), "")
    metric = next((s for s in parts if s.startswith("metric:")), "")
    params = next((s for s in parts if s.startswith("parameters:")), "")
    act = next((s for s in parts if s.startswith("act:")), "")
    return (model, metric, params, act)


def _can_hard_merge(pa: dict, pb: dict) -> bool:
    ka, kb = _optimize_transition_key(pa), _optimize_transition_key(pb)
    if ka is None and kb is None:
        return True
    return ka == kb


def apply_judgments(conn, *, chash: str | None = None) -> dict:
    """把有效判定重放成 supersedes / variant_of / conflicts_with 边 + retired 状态。幂等。"""
    chash = chash or config_hash()
    # 1. 撤掉上一次重放的结果
    for r in conn.execute("SELECT DISTINCT dst FROM edges WHERE type='supersedes'").fetchall():
        conn.execute("UPDATE patterns SET status='active' WHERE id=? AND status='retired'", (r["dst"],))
    conn.execute("DELETE FROM edges WHERE type IN ('supersedes','variant_of')")
    conn.execute("DELETE FROM edges WHERE type='conflicts_with' AND EXISTS("
                 " SELECT 1 FROM patterns a, patterns b WHERE a.id=edges.src AND b.id=edges.dst"
                 " AND a.kind=b.kind)")
    pats = {r["id"]: {**dict(r), "instances": json.loads(r["stats"] or "{}").get("instances", 0)}
            for r in conn.execute("SELECT * FROM patterns")}
    pats = {k: v for k, v in pats.items() if v["status"] != "absorbed"}
    valid = _valid_judgments(conn, pats, chash)
    stat = {"valid": len(valid), "retired": 0, "variant_of": 0, "conflicts_with": 0}

    def rank(pid):                      # 实例多者为主；平手按 id
        return (-int(pats[pid]["instances"] or 0), pid)

    hard = [(j["a"], j["b"]) for j in valid
            if j["decision"] == "merge" and j["confidence"] == "high"
            and _can_hard_merge(pats[j["a"]], pats[j["b"]])]
    for g in cluster_by_pairs([], hard):
        win = min(g, key=rank)
        for loser in g:
            if loser == win:
                continue
            conn.execute("UPDATE patterns SET status='retired' WHERE id=?", (loser,))
            conn.execute("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,'supersedes')", (win, loser))
            stat["retired"] += 1
    for j in valid:
        a, b = j["a"], j["b"]
        if j["decision"] == "merge" and j["confidence"] == "high" and _can_hard_merge(pats[a], pats[b]):
            continue
        if j["decision"] in ("merge", "variant"):
            main, sub = sorted((a, b), key=rank)
            conn.execute("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,'variant_of')", (sub, main))
            stat["variant_of"] += 1
        elif j["decision"] == "conflict":
            conn.execute("INSERT OR IGNORE INTO edges(src,dst,type) VALUES (?,?,'conflicts_with')", (a, b))
            stat["conflicts_with"] += 1
    return stat


# ============================================================
# 主流程
# ============================================================

def _default_embedder():
    from ..config import embedding_config
    from ..tools.lesson_vectorstore import _get_embeddings, disabled_reason
    emb = _get_embeddings()
    if emb is None:
        return None, "", disabled_reason() or "未知原因"
    return emb, embedding_config.model_name, ""


def run_dedup(pattern_ids=None, *, db_path=None, embedder=None, embed_model: str = "",
              judge: Judge | None = None) -> dict:
    """pattern_ids=None → 全量；[] → 什么都不做。返回统计。不抛异常。"""
    t0 = time.perf_counter()
    stat: dict[str, Any] = {"skipped": "", "patterns": 0, "embedded_failed": 0, "pairs": 0,
                            "already_judged": 0, "groups": 0, "llm_calls": 0, "judged": 0}
    if pattern_ids is not None and not list(pattern_ids):
        stat["skipped"] = "no_sources"
        return stat
    try:
        if embedder is None:
            embedder, embed_model, why = _default_embedder()
            if embedder is None:
                stat["skipped"] = "no_vector"
                logger.info(f"lesson_wiki.dedup: 向量不可用，近似判定整段跳过（{why}）；"
                            f"不退回全量 LLM 判定")
                return stat
        embed_model = embed_model or "default"
        judge = judge or default_judge()
        if judge is None:
            stat["skipped"] = "no_llm"
            logger.info("lesson_wiki.dedup: 没配 API_KEY，近似判定跳过")
            return stat
        threshold, top_k = _cfg()
        chash = config_hash(threshold, top_k)

        from .adapters.mining import is_snapshot_signature
        with S.open_db(db_path) as conn:
            # ★ retired 也要进候选：它本身就是判定记忆推出来的，排除掉的话配置 / 文字变了也翻不了案
            allp = [p for p in S.list_patterns(conn)
                    if p.get("status") != "absorbed" and not is_snapshot_signature(p.get("signature", ""))]
        sources = None if pattern_ids is None else set(pattern_ids)
        buckets = {_bucket(p) for p in allp if sources is None or p["id"] in sources}
        scope = [p for p in allp if _bucket(p) in buckets]
        stat["patterns"] = len(scope)
        if len(scope) < 2:
            stat["skipped"] = "too_few"
            return stat
        vecs, failed = _ensure_vectors(db_path, scope, embedder, embed_model)
        stat["embedded_failed"] = failed
        if scope and len(vecs) / len(scope) < MIN_SUCCESS_RATIO:
            stat["skipped"] = "embed_ratio"
            logger.warning(f"lesson_wiki.dedup: 只嵌入成功 {len(vecs)}/{len(scope)} 条（< {MIN_SUCCESS_RATIO}），"
                           f"本轮近似判定跳过，避免静默漏判")
            return stat

        by_id = {p["id"]: p for p in scope}
        pairs = candidate_pairs(scope, vecs, sources=sources, threshold=threshold, top_k=top_k)
        stat["pairs"] = len(pairs)
        with S.open_db(db_path) as conn:
            valid = {j["pair_key"] for j in _valid_judgments(conn, by_id, chash)}
        todo = [(a, b) for a, b, _ in pairs if pair_key(a, b) not in valid]
        stat["already_judged"] = len(pairs) - len(todo)

        groups = cluster_by_pairs([], todo)
        stat["groups"] = len(groups)
        records = []
        for g in groups:
            gset = set(g)
            gp = [(a, b) for a, b in todo if a in gset]
            labels = {pid: f"P{i}" for i, pid in enumerate(g, 1)}
            members = [by_id[i] for i in g]
            for i in range(0, len(gp), MAX_PAIRS_PER_CALL):
                chunk = gp[i:i + MAX_PAIRS_PER_CALL]
                stat["llm_calls"] += 1
                t1 = time.perf_counter()
                from .observe import record_llm      # T12：调用数 / token 累计
                try:
                    parsed, usage, model = judge(build_judge_messages(members, chunk, labels))
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"lesson_wiki.dedup: 判定调用失败（这几对下次再判）：{type(e).__name__}: {e}")
                    record_llm("judge", None, (time.perf_counter() - t1) * 1000, ok=False)
                    continue
                record_llm("judge", usage, (time.perf_counter() - t1) * 1000, ok=parsed is not None)
                logger.info(f"lesson_wiki.dedup: 判定 {len(chunk)} 对 模型={model} "
                            f"耗时={round((time.perf_counter() - t1) * 1000, 1)}ms "
                            f"tokens={usage.get('total_tokens', '?')}")
                got = parse_judgments(parsed, chunk, labels)
                if len(got) < len(chunk):
                    logger.warning(f"lesson_wiki.dedup: {len(chunk) - len(got)} 对没有合法判定，下次再判")
                for j in got:
                    j["model"] = model
                records += got
        stat["judged"] = len(records)
        with S.open_db(db_path, write=True) as conn:
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            for j in records:
                th = _pair_text_hash(by_id[j["a"]], by_id[j["b"]])
                conn.execute("INSERT OR REPLACE INTO judged_pairs(pair_key, a, b, decision, confidence, reason,"
                             " config_hash, text_hash, model, judged_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (pair_key(j["a"], j["b"]), j["a"], j["b"], j["decision"], j["confidence"],
                              j["reason"], chash, th, j.get("model", ""), now))
            stat["applied"] = apply_judgments(conn, chash=chash)
            # T11：手工状态优先于近似判定（判定重放会把 retired 撤回 active，这里再盖回去）
            from .compiler import apply_overrides
            stat["applied"]["overrides"] = apply_overrides(conn)
    except Exception as e:  # noqa: BLE001
        stat["skipped"] = "error"
        logger.warning(f"lesson_wiki.dedup: 近似判定异常（模式库保持原样）：{type(e).__name__}: {e}")
    stat["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    logger.info(f"lesson_wiki.dedup: {stat}")
    return stat


def main(argv=None) -> int:
    """CLI 全量跑：python -m v3.lesson_wiki.dedup [--db 路径]（会调 embedding 与 LLM）。"""
    import argparse
    ap = argparse.ArgumentParser(description="教训模式库近似判定（全量）")
    ap.add_argument("--db", default="")
    args = ap.parse_args(argv)
    from dotenv import load_dotenv
    load_dotenv()
    st = run_dedup(None, db_path=args.db or None)
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0 if st["skipped"] in ("", "no_sources") else 1


if __name__ == "__main__":
    raise SystemExit(main())
