"""T09 验收：近似判定（向量预筛 + 并查集 + LLM 判定 + 判定记忆）。向量与 LLM 全部打桩，离线。

运行：PYTHONUTF8=1 EMBEDDING_ENABLED=false .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T09

  [1] 并查集：a-b、b-c → {a,b,c}；候选只在同 intent+dp+kind 内、对称去重、阈值与 top_k
  [2] high merge → 留实例多者 + retired + supersedes；medium merge → 只挂 variant_of；conflict → conflicts_with
  [3] 判定记忆：同一对第二次不调 LLM；改 config_hash（阈值）后重判；文字改写后重判 + 重嵌入
  [4] 重建后判定照常重放（retired 保留、不调 LLM）；编译触及模式后近似边不丢；检索不返回 retired
  [5] 向量降级整段跳过且有日志；嵌入成功率 < 0.8 跳过；LLM 乱填标号 / 非法枚举被过滤
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"
os.environ["LESSON_ENGINE"] = "classic"
os.environ.pop("API_KEY", None)        # ★ 防真调
for k in ("LESSON_DEDUP_THRESHOLD", "LESSON_DEDUP_TOP_K"):
    os.environ.pop(k, None)

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


_PROFILE = {"row_count": 800, "column_count": 3, "columns": [
    {"name": "地区", "dtype": "object"}, {"name": "销售额", "dtype": "float64"},
    {"name": "是否退货", "dtype": "int64"}]}


def _event(tid, *, n_rows=800, dp="optimize", kind="anti_pattern", cat="hparam:add_capacity",
           when="2026-11-01 09:00:00"):
    from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _opt_event
    scene = {"task_type": "binary_cls", "model_kind": "ann", "diagnosis": "overfit",
             "n_bucket": "<500" if n_rows < 500 else "500-2k" if n_rows < 2000 else "2k-10k",
             "f_bucket": "10-50", "imbalance": "mid"}
    event = _opt_event(tid, .7, .65, rows=n_rows, cat=cat, when=when, scene=scene)
    event["decision_point"] = dp
    event["lesson"] = f"事件 {tid}"
    if dp == "planning":
        event["stage"] = "train_verdict"
    return event


class FakeEmb:
    """按文字里的关键字给向量：同关键字 → 同方向。记录被嵌入的文本。"""
    AXES = ["容量", "学习率", "正则", "早停"]

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def embed_documents(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            return [None] * len(texts)
        out = []
        for t in texts:
            v = [1.0 if a in t else 0.0 for a in self.AXES] + [0.05]
            out.append(v)
        return out


class Judge:
    """桩：按 (标号 → 标题) 查表决定判定。plan: {frozenset({title_a, title_b}): (decision, confidence)}"""
    def __init__(self, plan, default=("new", "high"), raw=None):
        self.plan, self.default, self.raw, self.calls = plan, default, raw, []

    def __call__(self, messages):
        self.calls.append(messages)
        if self.raw is not None:
            return self.raw, {"total_tokens": 1}, "stub"
        txt = messages[1].content
        labels = {}
        cur = None
        for line in txt.splitlines():
            s = line.strip()
            if s[:1] == "P" and ". 场景" in s:
                cur = s.split(".")[0]
            elif s.startswith("标题：") and cur:
                labels[cur] = s[3:]
        out = []
        for line in txt.split("需要判定的经验对：")[1].strip().splitlines():
            a, b = line.strip("- ").split(" 与 ")
            dec, conf = self.plan.get(frozenset({labels[a], labels[b]}), self.default)
            out.append({"a": a, "b": b, "decision": dec, "confidence": conf, "reason": "桩"})
        return {"judgments": out}, {"total_tokens": 10}, "stub"


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import dedup as D
    from v3.lesson_wiki import store as S
    from v3.tools.lesson_meta import iter_lesson_records, write_lesson

    print("=" * 60)
    print("T09：近似判定")
    print("=" * 60)

    # ====================================================
    print("\n[1] 并查集 / 候选")
    g = D.cluster_by_pairs(["a", "b", "c", "d", "e"], [("a", "b"), ("b", "c")])
    check("★ a-b、b-c → 一组 {a,b,c}；单点不成组", g == [["a", "b", "c"]], f"{g}")
    g2 = D.cluster_by_pairs([], [("x", "y"), ("c", "a"), ("y", "z"), ("a", "b")])
    check("两组互不相连 → 两组", g2 == [["a", "b", "c"], ["x", "y", "z"]], f"{g2}")
    pats = [{"id": i, "intent": "mining", "decision_point": dp, "kind": k}
            for i, dp, k in [("p1", "optimize", "anti_pattern"), ("p2", "optimize", "anti_pattern"),
                             ("p3", "planning", "anti_pattern"), ("p4", "optimize", "practice"),
                             ("p5", "optimize", "anti_pattern")]]
    vec = {"p1": [1, 0], "p2": [1, 0.01], "p3": [1, 0], "p4": [1, 0], "p5": [0, 1]}
    cp = D.candidate_pairs(pats, vec, threshold=0.68, top_k=8)
    check("★ 跨 decision_point / 跨 kind 不成对；低于阈值不成对；对称去重",
          [(a, b) for a, b, _ in cp] == [("p1", "p2")], f"{cp}")
    pats6 = [{"id": f"q{i}", "intent": "m", "decision_point": "o", "kind": "k"} for i in range(4)]
    v6 = {"q0": [1, 0], "q1": [1, 0.1], "q2": [1, 0.2], "q3": [1, 0.3]}
    cp6 = D.candidate_pairs(pats6, v6, sources=["q0"], threshold=0.5, top_k=2)
    check("top_k + 只以 sources 为源", [(a, b) for a, b, _ in cp6] == [("q0", "q1"), ("q0", "q2")], f"{cp6}")

    tmp = Path(tempfile.mkdtemp(prefix="lw_t09_"))
    old_dir = MA.LESSONS_DIR
    try:
        lessons = tmp / "memory" / "lessons"
        MA.LESSONS_DIR = lessons
        db = lessons.parent / S.DB_NAME

        def get(pid):
            with S.open_db(db) as conn:
                return S.get_pattern(conn, pid)

        def edges(t):
            with S.open_db(db) as conn:
                return sorted((r["src"], r["dst"]) for r in conn.execute(
                    "SELECT src, dst FROM edges WHERE type=?", (t,)))

        def set_text(pid, title, rule):
            with S.open_db(db, write=True) as conn:
                conn.execute("UPDATE patterns SET title=?, rule=?, text_source='llm' WHERE id=?",
                             (title, rule, pid))

        # 4 个签名不同（样本分档不同 / 动作不同）、同 dp 同 kind 的模式 + 1 个跨 dp
        specs = [("A", 300, "hparam:add_capacity", 3), ("B", 800, "hparam:add_capacity", 1),
                 ("C", 5000, "hparam:widen", 1), ("E", 800, "hparam:tune_lr", 1)]
        ids = {}
        n = 0
        for name, rows, cat, cnt in specs:
            for j in range(cnt):
                n += 1
                write_lesson(lessons, f"{name}{j}", _event(f"{name}{j}", n_rows=rows, cat=cat,
                                                            when=f"2026-11-01 09:{n:02d}:00"))
        write_lesson(lessons, "X", _event("X", dp="planning", when="2026-11-01 10:00:00"))
        C.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        with S.open_db(db) as conn:
            for p in S.list_patterns(conn):
                key = next(e for e in ("A", "B", "C", "E", "X")
                           if conn.execute("SELECT 1 FROM instances WHERE pattern_id=? AND payload LIKE ?",
                                           (p["id"], f'%事件 {e}%')).fetchone())
                ids[key] = p["id"]
        check("构造出 5 个模式", len(ids) == 5 and len(set(ids.values())) == 5, f"{ids}")
        set_text(ids["A"], "过拟合别加容量", "过拟合时继续加容量会变差")
        set_text(ids["B"], "过拟合时不要再加容量", "诊断过拟合时加容量验证指标下降")
        set_text(ids["C"], "大样本过拟合加容量也无效", "样本较多时过拟合加容量依然变差")
        set_text(ids["E"], "过拟合别只调学习率", "过拟合时只调学习率没有用")
        set_text(ids["X"], "规划阶段别加容量", "过拟合时规划加容量会变差")

        # ====================================================
        print("\n[2] 判定执行")
        emb = FakeEmb()
        T = {k: get(v)["title"] for k, v in ids.items()}
        judge = Judge({frozenset({T["A"], T["B"]}): ("merge", "high"),
                       frozenset({T["A"], T["C"]}): ("merge", "medium"),
                       frozenset({T["B"], T["C"]}): ("variant", "high")})
        st = D.run_dedup(None, db_path=db, embedder=emb, embed_model="fake", judge=judge)
        check("★ 同桶 A/B/C 三对候选，E（学习率）不近、X（跨 dp）不成对",
              st["pairs"] == 3 and st["groups"] == 1 and st["llm_calls"] == 1 and st["judged"] == 3, f"{st}")
        check("★ high merge → 实例少的 B retired，实例多的 A 留下 + supersedes(A→B)",
              get(ids["B"])["status"] == "retired" and get(ids["A"])["status"] == "active"
              and edges("supersedes") == [(ids["A"], ids["B"])], f"{edges('supersedes')}")
        vo = edges("variant_of")
        check("★ medium merge 只挂 variant_of（C → A），不 retired",
              (ids["C"], ids["A"]) in vo and get(ids["C"])["status"] == "active", f"{vo}")
        check("variant（B/C）也挂 variant_of", len(vo) == 2, f"{vo}")
        prompt = judge.calls[0][1].content
        check("判定 prompt 只用标号 + 场景词 + 文字，不出现 pattern_id",
              "P1" in prompt and "pat_" not in prompt and "样本" in prompt, prompt[:200])

        # ====================================================
        print("\n[3] 判定记忆")
        j2 = Judge({})
        e2 = FakeEmb()
        st2 = D.run_dedup(None, db_path=db, embedder=e2, embed_model="fake", judge=j2)
        check("★ 同一批对第二次：不调 LLM、不重嵌入（缓存命中）",
              not j2.calls and not e2.calls and st2["already_judged"] == st2["pairs"], f"{st2}")
        os.environ["LESSON_DEDUP_THRESHOLD"] = "0.7"
        j3 = Judge({frozenset({T["A"], T["B"]}): ("merge", "medium")})
        st3 = D.run_dedup(None, db_path=db, embedder=FakeEmb(), embed_model="fake", judge=j3)
        check("★ 改阈值（config_hash 变）→ 全部重判", len(j3.calls) == 1 and st3["judged"] == 3, f"{st3}")
        check("重判为 medium → B 不再 retired、改挂 variant", get(ids["B"])["status"] == "active"
              and edges("supersedes") == [], f"{edges('supersedes')}")
        os.environ.pop("LESSON_DEDUP_THRESHOLD")
        j4 = Judge({frozenset({T["A"], T["B"]}): ("merge", "high")})
        D.run_dedup(None, db_path=db, embedder=FakeEmb(), embed_model="fake", judge=j4)
        check("阈值改回 → 旧 config_hash 的判定已被覆盖，再判一次", len(j4.calls) == 1
              and get(ids["B"])["status"] == "retired")
        set_text(ids["C"], "大样本过拟合加容量仍然无效", "样本多时过拟合加容量依旧变差")
        e5, j5 = FakeEmb(), Judge({frozenset({T["A"], "大样本过拟合加容量仍然无效"}): ("conflict", "high")})
        st5 = D.run_dedup([ids["C"]], db_path=db, embedder=e5, embed_model="fake", judge=j5)
        check("★ C 文字改写 → 只重嵌入 C、与 C 有关的两对（A-C、B-C，含 retired 的 B）重判，A-B 不重判",
              e5.calls and len(e5.calls[0]) == 1 and st5["judged"] == 2 and st5["already_judged"] == 0,
              f"{st5} {e5.calls}")
        check("conflict → conflicts_with（同 kind）", (min(ids["A"], ids["C"]), max(ids["A"], ids["C"]))
              in edges("conflicts_with"), f"{edges('conflicts_with')}")

        # ====================================================
        print("\n[4] 重建 / 编译 / 检索")
        cw_before, sup_before = edges("conflicts_with"), edges("supersedes")
        n_add = 50
        write_lesson(lessons, "A9", _event("A9", n_rows=300, when=f"2026-11-01 11:{n_add:02d}:00"))
        stc = C.compile_events([r for r in iter_lesson_records(lessons) if r["thread_id"] == "A9"], db_path=db)
        check("★ 编译触及 A 后，近似判定的 conflicts_with / supersedes 不丢",
              stc["touched_ids"] == [ids["A"]] and edges("conflicts_with") == cw_before
              and edges("supersedes") == sup_before, f"{edges('conflicts_with')}")
        rb = C.rebuild(lesson_dir=lessons, db_path=db)
        check("★ 重建后 retired + 边从判定记忆重放（不调 LLM）",
              get(ids["B"])["status"] == "retired" and edges("supersedes") == sup_before
              and edges("conflicts_with") == cw_before and rb["judgments"]["valid"] == 3, f"{rb.get('judgments')}")
        from v3.lesson_wiki.retrieval import search_patterns
        from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _candidate
        query = {"model_kind": "ann", "task_type": "binary_cls", "diagnosis": "overfit",
                 "optimize_metric": "f1_macro", "optimize_candidates": [_candidate("add_capacity")]}
        hits = search_patterns("mining", "optimize", state=query, db_path=db, lesson_dir=lessons)
        got = {h["pattern"]["id"] for h in hits}
        check("检索不返回 retired 的 B", ids["B"] not in got and ids["A"] in got, f"{got}")
        with S.open_db(db, write=True) as conn:
            conn.execute("DELETE FROM judged_pairs")
            r = D.apply_judgments(conn)
        check("判定记忆清空 → 重放后 retired 恢复 active、近似边清空、编译器的反向冲突边不受影响",
              get(ids["B"])["status"] == "active" and not edges("supersedes") and not edges("variant_of")
              and r["valid"] == 0)

        # ====================================================
        print("\n[5] 降级 / 过滤")
        from loguru import logger
        logs = []
        hid = logger.add(lambda m: logs.append(str(m)), level="INFO")
        try:
            from v3.tools import lesson_vectorstore as LV
            LV._reset_for_test()
            j6 = Judge({})
            st6 = D.run_dedup(None, db_path=db, judge=j6)
            check("★ 向量不可用（EMBEDDING_ENABLED=false）→ 整段跳过、不调 LLM",
                  st6["skipped"] == "no_vector" and not j6.calls, f"{st6}")
            check("★ 跳过有日志说明原因", any("向量不可用" in m and "EMBEDDING_ENABLED" in m for m in logs))
            st7 = D.run_dedup(None, db_path=db, embedder=FakeEmb(fail=True), embed_model="fake2", judge=j6)
            check("嵌入成功率 < 0.8 → 跳过并告警", st7["skipped"] == "embed_ratio" and not j6.calls
                  and any("嵌入成功" in m for m in logs), f"{st7}")
            check("没配 API_KEY 且未注入 judge → 跳过", D.run_dedup(None, db_path=db, embedder=FakeEmb(),
                                                         embed_model="fake")["skipped"] == "no_llm")
        finally:
            logger.remove(hid)
        check("空 sources → 什么都不做", D.run_dedup([], db_path=db)["skipped"] == "no_sources")
        labels = {"pa": "P1", "pb": "P2", "pc": "P3"}
        got = D.parse_judgments({"judgments": [
            {"a": "P1", "b": "P2", "decision": "MERGE", "confidence": "很高"},
            {"a": "P1", "b": "P9", "decision": "merge", "confidence": "high"},
            {"a": "P2", "b": "P3", "decision": "duplicate", "confidence": "high"},
            {"a": "P1", "b": "P3", "decision": "variant", "confidence": "high"},
            {"a": "P2", "b": "P1", "decision": "new", "confidence": "high"}]},
            [("pa", "pb"), ("pb", "pc")], labels)
        check("★ 编造标号 / 非法 decision / 没问到的对 / 重复对 被过滤；非法 confidence → low",
              got == [{"a": "pa", "b": "pb", "decision": "merge", "confidence": "low", "reason": ""}], f"{got}")
        check("judgments 是字符串 / 单个 dict / None 都能兜",
              len(D.parse_judgments({"judgments": '[{"a":"P1","b":"P2","decision":"new"}]'},
                                    [("pa", "pb")], labels)) == 1
              and len(D.parse_judgments({"judgments": {"a": "P1", "b": "P2", "decision": "new"}},
                                        [("pa", "pb")], labels)) == 1
              and D.parse_judgments(None, [("pa", "pb")], labels) == [])
        j8 = Judge({}, raw=None)
        j8.raw = {"judgments": []}
        with S.open_db(db, write=True) as conn:
            conn.execute("DELETE FROM judged_pairs")
        st8 = D.run_dedup(None, db_path=db, embedder=FakeEmb(), embed_model="fake", judge=j8)
        with S.open_db(db) as conn:
            nj = conn.execute("SELECT COUNT(*) FROM judged_pairs").fetchone()[0]
        check("LLM 没给判定 → 不写判定记忆（下次再判）", st8["judged"] == 0 and nj == 0, f"{st8}")
        h1 = D.config_hash()
        os.environ["LESSON_DEDUP_TOP_K"] = "3"
        check("config_hash 随 top_k 变", D.config_hash() != h1)
        os.environ.pop("LESSON_DEDUP_TOP_K")
    finally:
        MA.LESSONS_DIR = old_dir
        for k in ("LESSON_DEDUP_THRESHOLD", "LESSON_DEDUP_TOP_K", "LESSON_ENGINE"):
            os.environ.pop(k, None)
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
