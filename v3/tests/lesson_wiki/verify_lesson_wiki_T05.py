"""T05 验收：引擎骨架（适配器 + mining 适配器 + 模式库 + 确定性合并 + 重建）。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T05

  [1] 适配器：注册表、签名确定、缺失记 _、旧 verdict 从模板句取场景
  [2] 同签名合并 / 不同签名不合并 / effect 正确 / 版本快照 / 锁定字段
  [3] scope：跨 2 个 file_fingerprint 晋升 global（门槛打桩 N）；skill_scope 走同一函数
  [4] 边：applies_at / about_skill / derived_from / conflicts_with
  [5] 幂等；增量编译 == 删库重建（逐字节）；事件更新（count+1）后内容一致
  [6] 生产库副本重建（拷到临时目录），打印去重率
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def _prof(rows, cols=("地区", "销售额", "是否退货")):
    return {"row_count": rows, "column_count": len(cols),
            "columns": [{"name": c, "dtype": "float64"} for c in cols]}


_SCENE = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
          "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}


def _candidate(action):
    field, before, after = {
        "add_regularization": ("weight_decay", 0.0, 0.0001),
        "add_dropout": ("use_dropout", False, True),
        "widen": ("hidden_layers", [32], [48]),
        "add_capacity": ("hidden_layers", [32], [64]),
        "tune_lr": ("learning_rate", 0.001, 0.0005),
        "more_epochs": ("num_epochs", 10, 15),
    }[action]
    return {"actions": [action], "parameter_changes": {field: {"before": before, "after": after}}}


def _opt_event(tid, before, after, *, cat="hparam:add_regularization", rows=800,
               when="2026-11-01 10:00:00", scene=None, eid=None):
    from v3.tools.lesson_meta import build_lesson_meta
    eff = after > before
    m = build_lesson_meta(
        intent="mining", profile=_prof(rows), user_intent="预测退货", stage="optimize_round",
        decision_point="optimize", kind="practice" if eff else "anti_pattern",
        scene=scene or _SCENE, action={"category": cat, "detail": _candidate(cat.split(":")[-1])},
        outcome={"metric": "f1_macro", "before": before, "after": after,
                 "direction": "higher", "effective": eff},
        evidence={"source": "training_round", "thread_id": tid, "round": 1, "parent_round": 0,
                  "validation_id": "validation", "parent_validation_id": "validation",
                  "parent_metric": "f1_macro", "parent_direction": "higher",
                  "status": "succeeded", "parent_status": "succeeded", "min_delta": 0.005})
    m["created_at"] = when
    rec = {"skill": "ann_classification", "thread_id": tid, "model_kind": (scene or _SCENE)["model_kind"],
           "lesson": f"{cat} {before}→{after} @{tid}", **m}
    if eid:
        rec["event_id"] = eid
    return rec


def main() -> int:  # noqa: C901
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import store as S
    from v3.lesson_wiki.adapter import get_adapter, registered_intents
    from v3.lesson_wiki.adapters.mining import legacy_scene
    from v3.tools.lesson_meta import iter_lesson_records, write_lesson

    print("=" * 60)
    print("T05：引擎骨架")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t05_"))
    try:
        # ====================================================
        print("\n[1] 适配器")
        ad = get_adapter("mining")
        check("三个子系统都已注册（T10 起 analysis / script 也有适配器）",
              ad is not None and registered_intents() == ("analysis", "general", "mining", "script"))
        e1 = _opt_event("t1", 0.70, 0.76)
        sig = ad.signature(e1)
        check("★ 签名格式与文档一致",
              sig.startswith("mining|optimize|binary_cls|n:500-2k|f:10-50|imb:mid|diag:overfit"
                             "|model:ann|metric:f1_macro|parameters:")
              and sig.endswith("|act:hparam:add_regularization"), sig)
        check("签名确定（两次相同）", ad.signature(dict(e1)) == sig)
        check("缺字段记 _，不跳过",
              ad.signature({"decision_point": "optimize", "scene": {"task_type": "regression"}})
              == "mining|optimize|regression|n:_|f:_|imb:_|diag:_|model:_|metric:_|parameters:_|act:_")
        check("分隔符 | 被替换，签名不串位",
              ad.signature({"decision_point": "optimize",
                            "scene": {"task_type": "a|b"}}).split("|")[2] == "a/b")
        old = {"intent": "mining", "stage": "train_verdict", "model_kind": "random_forest",
               "lesson": "[binary_cls] 样本~500 特征~9 经 6 轮优化仍建模失败（f1_macro=0.490）。",
               "error_digest": "[unusable] imbalance"}
        ls = legacy_scene(old)
        check("★ 旧 verdict 从模板句取场景（task/n/f/diag），分类缺占比记 _",
              ls == {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "<10",
                     "imbalance": "_", "model_kind": "random_forest", "diagnosis": "imbalance"}, f"{ls}")
        check("旧 verdict 的 act 补成 config:<model_kind>",
              ad.signature({**old, "decision_point": "planning"}).endswith("act:config:random_forest"))

        # ====================================================
        print("\n[2] 合并")
        db = tmp / "a.db"
        evs = [_opt_event("t1", 0.70, 0.76, when="2026-11-01 10:00:00"),
               _opt_event("t2", 0.60, 0.70, when="2026-11-01 11:00:00"),
               _opt_event("t3", 0.70, 0.76, cat="hparam:tune_lr", when="2026-11-01 12:00:00")]
        st = C.compile_events(evs, db_path=db, min_fingerprints=2)
        with S.open_db(db) as conn:
            pats = S.list_patterns(conn)
            versions = conn.execute("SELECT COUNT(*) FROM pattern_versions").fetchone()[0]
        check("3 条事件 → 2 个模式（同签名合并、不同 act 不合并）",
              st["compiled"] == 3 and len(pats) == 2, f"{st} / {len(pats)}")
        reg = next(p for p in pats if p["signature"].endswith("add_regularization"))
        check("★ effect：n=2 / mean_delta=0.08 / win_rate=1.0 / metric=f1_macro",
              reg["effect"] == {"n": 2, "mean_delta": 0.08, "win_rate": 1.0, "metric": "f1_macro"},
              f"{reg['effect']}")
        check("stats：instances=2、count=2、first/last_seen 取事件时间",
              reg["stats"]["instances"] == 2 and reg["stats"]["count"] == 2
              and reg["stats"]["first_seen"] == "2026-11-01 10:00:00"
              and reg["stats"]["last_seen"] == "2026-11-01 11:00:00", f"{reg['stats']}")
        check("version=2，旧版本写进 pattern_versions",
              reg["version"] == 2 and versions == 1, f"{reg['version']} / {versions}")
        check("examples 最新的在前", reg["examples"][0].endswith("@t2"))
        check("title/rule 是模板（未调 LLM）",
              reg["title"].startswith("[mining/optimize] practice") and reg["rule"].endswith("@t1"))
        check("锁定字段：intent/decision_point/kind 与首个事件一致",
              (reg["intent"], reg["decision_point"], reg["kind"]) == ("mining", "optimize", "practice"))
        lower = C.compute_effect([{"outcome": {"before": 3, "after": 1, "direction": "lower",
                                               "effective": True}},
                                  {"outcome": {"before": None, "after": 1}}])
        check("direction=lower 折成正 delta；无 before/after 的实例不计",
              lower == {"n": 1, "mean_delta": 2.0, "win_rate": 1.0, "metric": ""}, f"{lower}")
        check("全部无读数 → n=0 / None",
              C.compute_effect([{"outcome": None}]) == {"n": 0, "mean_delta": None,
                                                       "win_rate": None, "metric": ""})
        st2 = C.compile_events([{"intent": "nosuch", "stage": "x", "lesson": "a"},
                                {"intent": "mining", "stage": "weird", "lesson": "b"}], db_path=db)
        check("无适配器（未知 intent）/ 决策点未知 → 跳过，不入库",
              st2["skipped_no_adapter"] == 1 and st2["skipped_unknown"] == 1 and st2["compiled"] == 0)

        # ====================================================
        print("\n[3] scope")
        same_file = C.compile_events(
            [_opt_event("s1", 0.6, 0.7, rows=800), _opt_event("s2", 0.6, 0.7, rows=800,
                                                             when="2026-11-01 10:00:01")],
            db_path=tmp / "s1.db", min_fingerprints=2)
        with S.open_db(tmp / "s1.db") as conn:
            sc1 = S.list_patterns(conn)[0]["scope"]
        check("同一份数据两次 → 仍是 schema 级", sc1.startswith("schema:"), sc1)
        C.compile_events(
            [_opt_event("s1", 0.6, 0.7, rows=800), _opt_event("s2", 0.6, 0.7, rows=900,
                                                             when="2026-11-01 10:00:01")],
            db_path=tmp / "s2.db", min_fingerprints=2)
        with S.open_db(tmp / "s2.db") as conn:
            sc2 = S.list_patterns(conn)[0]["scope"]
        check("★ 2 个不同 file_fingerprint（行数不同）→ global（N=2）", sc2 == "global", sc2)
        C.compile_events(
            [_opt_event("s1", 0.6, 0.7, rows=800), _opt_event("s2", 0.6, 0.7, rows=900,
                                                             when="2026-11-01 10:00:01")],
            db_path=tmp / "s3.db", min_fingerprints=3)
        with S.open_db(tmp / "s3.db") as conn:
            sc3 = S.list_patterns(conn)[0]["scope"]
        check("门槛打桩 N=3 → 不晋升", sc3.startswith("schema:"), sc3)
        os.environ["MERGE_MIN_FINGERPRINTS"] = "3"
        try:
            C.compile_events(
                [_opt_event("s1", 0.6, 0.7, rows=800), _opt_event("s2", 0.6, 0.7, rows=900,
                                                                 when="2026-11-01 10:00:01")],
                db_path=tmp / "s4.db")
            with S.open_db(tmp / "s4.db") as conn:
                sc4 = S.list_patterns(conn)[0]["scope"]
        finally:
            os.environ.pop("MERGE_MIN_FINGERPRINTS", None)
        check("不传 N 时读配置 MERGE_MIN_FINGERPRINTS", sc4.startswith("schema:"), sc4)
        from v3.tools import skill_scope as SK
        check("fingerprint_threshold：空串不计、去重",
              SK.fingerprint_threshold(["a", "a", "", None, "b"], min_fingerprints=2)
              == {"distinct": 2, "threshold": 2, "passes": True})
        import inspect
        check("skill_scope.classify_scope 改为调用公共函数",
              "fingerprint_threshold(" in inspect.getsource(SK.classify_scope))

        # ====================================================
        print("\n[4] 边")
        dbe = tmp / "e.db"
        C.compile_events([_opt_event("c1", 0.70, 0.76), _opt_event("c2", 0.76, 0.70,
                                                                   when="2026-11-01 10:00:02")],
                         db_path=dbe)
        with S.open_db(dbe) as conn:
            pats_e = S.list_patterns(conn)
            edges = [tuple(r) for r in conn.execute("SELECT src,dst,type FROM edges ORDER BY type,src,dst")]
        types = sorted({t for _, _, t in edges})
        check("同签名一有效一无效 → 2 个模式（kind 不同）",
              sorted(p["kind"] for p in pats_e) == ["anti_pattern", "practice"])
        check("★ 两者之间有一条 conflicts_with（无向，只存一条）",
              sum(1 for e in edges if e[2] == "conflicts_with") == 1)
        check("about_skill / applies_at / derived_from 都生成",
              {"about_skill", "applies_at", "derived_from"} <= set(types), f"{types}")
        check("applies_at 指向 dp:mining/optimize；about_skill 指向 skill:ann_classification",
              any(e[1] == "dp:mining/optimize" and e[2] == "applies_at" for e in edges)
              and any(e[1] == "skill:ann_classification" for e in edges))
        check("derived_from 每个事件一条",
              sum(1 for e in edges if e[2] == "derived_from") == 2)

        # ====================================================
        print("\n[5] 幂等 / 增量 == 重建")
        lessons = tmp / "lessons"
        batch1 = [_opt_event(f"b{i}", 0.6 + i / 100, 0.7, rows=800 + (i % 2) * 100,
                             when=f"2026-11-01 10:00:{i:02d}") for i in range(4)]
        batch2 = [_opt_event(f"b{i}", 0.7, 0.66, cat="hparam:tune_lr",
                             when=f"2026-11-01 11:00:{i:02d}") for i in range(4, 7)]
        for r in batch1:
            write_lesson(lessons, "t05", r)
        inc = tmp / "inc.db"
        C.compile_events(list(iter_lesson_records(lessons)), db_path=inc)
        with S.open_db(inc) as conn:
            snap_a = S.snapshot(conn)
        again = C.compile_events(list(iter_lesson_records(lessons)), db_path=inc)
        with S.open_db(inc) as conn:
            snap_b = S.snapshot(conn)
        check("★ 同一批编译两次：第二次全部 unchanged、库内容不变",
              again["compiled"] == 0 and again["unchanged"] == 4 and snap_a == snap_b, f"{again}")
        for r in batch2:
            write_lesson(lessons, "t05", r)
        C.compile_events(list(iter_lesson_records(lessons)), db_path=inc)
        with S.open_db(inc) as conn:
            snap_inc = S.snapshot(conn)
        reb = C.rebuild(lesson_dir=lessons, db_path=tmp / "reb.db")
        with S.open_db(tmp / "reb.db") as conn:
            snap_reb = S.snapshot(conn)
        check("★★ 两批增量编译 == 删库重建（逐表逐行一致）", snap_inc == snap_reb,
              f"{[t for t in snap_inc if snap_inc[t] != snap_reb[t]]}")
        check("rebuild 返回去重率 = 事件数/模式数",
              reb["compiled"] == 7 and reb["patterns"] == 2 and reb["dedupe_ratio"] == 3.5, f"{reb}")
        # 修正同一轮的读数，保留身份和支持度。
        first = batch1[0]
        write_lesson(lessons, "t05", {**first, "outcome": {**first["outcome"], "after": 0.72}})
        st_up = C.compile_events(list(iter_lesson_records(lessons)), db_path=inc)
        with S.open_db(inc) as conn:
            p_up = next(p for p in S.list_patterns(conn) if p["signature"].endswith("add_regularization"))
        C.rebuild(lesson_dir=lessons, db_path=tmp / "reb2.db")
        with S.open_db(tmp / "reb2.db") as conn:
            p_rb = next(p for p in S.list_patterns(conn) if p["signature"].endswith("add_regularization"))
        check("修正过的事件重新编译（只这一条）", st_up["compiled"] == 1, f"{st_up}")
        strip = lambda p: {k: v for k, v in p.items() if k != "version"}  # noqa: E731
        check("★ 事件更新后：模式内容与重建一致（version 号因多一次合并而不同，属预期）",
              strip(p_up) == strip(p_rb) and p_up["stats"]["count"] == 4,
              f"{p_up['stats']} vs {p_rb['stats']}")
        check("JSONL 未被编译改动（只读）",
              len(list(iter_lesson_records(lessons))) == 7)

        # ====================================================
        print("\n[6] 生产库副本重建")
        repo = Path(__file__).resolve().parents[3]
        prod = repo / "memory" / "lessons"
        if prod.exists():
            cp = tmp / "prod_copy" / "lessons"
            shutil.copytree(prod, cp)
            before = sorted((p.name, p.stat().st_size) for p in prod.rglob("*.jsonl"))
            prod_db = repo / "memory" / S.DB_NAME

            def _db_stat():
                return (prod_db.stat().st_size, prod_db.stat().st_mtime_ns) if prod_db.exists() else None

            db_before = _db_stat()
            r = C.rebuild(lesson_dir=cp)
            after = sorted((p.name, p.stat().st_size) for p in prod.rglob("*.jsonl"))
            print(f"    生产库副本：读到 {r['seen']} 条，编译 {r['compiled']} 条 → "
                  f"模式 {r['patterns']} 个，去重率 {r['dedupe_ratio']}，"
                  f"跳过(无适配器) {r['skipped_no_adapter']}")
            check("生产库副本重建成功，db 落在副本旁边",
                  r["patterns"] >= 1 and Path(r["db_path"]).parent == cp.parent, f"{r}")
            check("生产 memory/lessons 未被改动", before == after)
            # ★ 2026-11-08 改：T07 起每个任务结束都会编译进生产库（classic 也编译），
            #   生产 memory/lessons_wiki.db 存在是正常的。这里要守的是"重建副本不碰生产库"。
            check("重建副本没有新建 / 改动生产 memory/lessons_wiki.db", _db_stat() == db_before,
                  f"{db_before} → {_db_stat()}")
        else:
            print("    （本机无生产库，跳过）")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
