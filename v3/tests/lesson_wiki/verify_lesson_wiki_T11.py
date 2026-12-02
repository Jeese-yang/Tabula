"""T11 验收：/lessons 图谱 / 详情 / 重建 / 手工标状态。FastAPI TestClient + 临时库，离线，不碰生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T11

  [1] 空库（库文件不存在 / 存在但无模式）→ 200 + 空图，GET 不建库
  [2] 有库：节点 id 唯一、所有边两端都在 nodes、过滤参数生效、默认不给 derived_from、stats 口径
  [3] 详情：规则 / effect / 版本 / 实例（thread_id 回 L1 补）/ 404
  [4] rebuild：202 → 并发第二次 409 → 完成后状态 done
  [5] status：absorbed 后 search_patterns 不再返回；先写 L1 → 重建后仍是 absorbed；
      absorbed_by 边；改回 active 又能检索；非法值 400；classic 检索看不到状态事件
  [6] 来源校验：外部 Origin → 403
※ 不 import v3.main（模块级 load_dotenv 会把真凭证带进离线测试），只挂 lessons_router。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"
os.environ["LESSON_ENGINE"] = "classic"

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
_SC = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
       "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}
from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _candidate

_STATE = {"optimize_metric": "f1_macro", "optimize_candidates": [
          _candidate("add_regularization"), _candidate("add_capacity")], "task_type": "binary_cls", "model_kind": "ann", "diagnosis": "overfit",
          "user_raw": "预测退货", "data_profile": _PROFILE,
          "mining_insight": {"n_samples": 800, "n_features": 12, "class_balance": {"0": 0.8, "1": 0.2}}}


def _mev(tid, cat, before, after, when):
    from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _opt_event
    return _opt_event(tid, before, after, cat=cat, when=when)


def _sev(tid, lesson):
    from v3.lesson_wiki.scenes.script import scene_of
    from v3.tools.lesson_meta import build_lesson_meta
    m = build_lesson_meta(intent="script", profile=_PROFILE, user_intent="按地区汇总",
                          stage="t11", decision_point="intake", kind="anti_pattern",
                          scene=scene_of({"script_spec": {"output_shape": "summary"},
                                          "data_profile": _PROFILE}),
                          action={"category": "revise:aggregation", "detail": {}},
                          evidence={"source": "t11", "thread_id": tid})
    return {"skill": "script_codegen", "thread_id": tid, "lesson": lesson, **m}


def _graph_ok(g: dict) -> tuple[bool, str]:
    ids = [n["id"] for n in g["nodes"]]
    if len(ids) != len(set(ids)):
        return False, "节点 id 重复"
    s = set(ids)
    bad = [e for e in g["edges"] if e["source"] not in s or e["target"] not in s]
    return (not bad), f"悬空边 {bad[:3]}"


def main() -> int:  # noqa: C901
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import http as H
    from v3.lesson_wiki import retrieval as R
    from v3.lesson_wiki import store as S
    from v3.tools.lesson_meta import iter_lesson_records, write_lesson

    print("=" * 60)
    print("T11：/lessons 图谱 / 详情 / 重建 / 手工标状态")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t11_"))
    old_dir = MA.LESSONS_DIR
    app = FastAPI()
    app.include_router(H.lessons_router)
    cli = TestClient(app)
    try:
        lessons = tmp / "memory" / "lessons"
        db = lessons.parent / S.DB_NAME
        MA.LESSONS_DIR = lessons
        H._LESSON_DIR, H._DB_PATH = lessons, db

        # ====================================================
        print("\n[1] 空库")
        r = cli.get("/lessons/graph")
        j = r.json()
        check("库文件不存在 → 200 + 空图", r.status_code == 200 and j["nodes"] == [] and j["edges"] == []
              and j.get("empty_reason") == "no_db", f"{r.status_code} {j}")
        check("GET 不建库（无副作用）", not db.exists())
        with S.open_db(db):
            pass
        r = cli.get("/lessons/graph")
        j = r.json()
        check("库存在但无模式 → 200 + 空图 + stats 全 0",
              r.status_code == 200 and j["nodes"] == [] and j["stats"]["patterns"] == 0
              and j["stats"]["dedupe_ratio"] is None and j.get("empty_reason") == "no_patterns", f"{j}")
        check("空库详情 → 404", cli.get("/lessons/pattern/pat_nope").status_code == 404)

        # ====================================================
        print("\n[2] 图谱")
        evs = [_mev("a1", "hparam:add_regularization", 0.70, 0.76, "2026-11-01 10:00:00"),
               _mev("a2", "hparam:add_regularization", 0.72, 0.78, "2026-11-01 10:00:01"),
               _mev("a3", "hparam:add_regularization", 0.75, 0.71, "2026-11-01 10:00:02"),
               _mev("a4", "hparam:add_capacity", 0.70, 0.66, "2026-11-01 10:00:03"),
               _sev("s1", "汇总类需求先确认分组维度")]
        for e in evs:
            write_lesson(lessons, "t11", e)
        C.rebuild(lesson_dir=lessons, db_path=db)
        g = cli.get("/lessons/graph").json()
        ok, why = _graph_ok(g)
        check("★ 节点 id 唯一、所有边两端都在 nodes", ok, why)
        pats = [n for n in g["nodes"] if n["type"] == "pattern"]
        types = {n["type"] for n in g["nodes"]}
        check("四个模式（mining 3 + script 1），含 decision_point / skill 节点",
              len(pats) == 4 and {"decision_point", "skill"} <= types, f"{len(pats)} {types}")
        etypes = {e["type"] for e in g["edges"]}
        check("边类型有 applies_at / about_skill / conflicts_with（同签名有效↔无效）",
              {"applies_at", "about_skill", "conflicts_with"} <= etypes, f"{etypes}")
        check("默认不返回 derived_from", "derived_from" not in etypes and
              not any(n["id"].startswith("event:") for n in g["nodes"]))
        st = g["stats"]
        check("stats：模式数 / 各 kind / 事件数 / 去重率 / 最近编译时间",
              st["patterns"] == 4 and st["by_kind"]["practice"] == 1 and st["by_kind"]["anti_pattern"] == 3
              and st["events"] == 5 and st["dedupe_ratio"] == 1.25 and st["last_compiled_at"], f"{st}")
        dp_node = next((n for n in g["nodes"] if n["id"] == "dp:mining/optimize"), {})
        check("决策点节点带中文标签", dp_node.get("label") == "模型训练 · 优化调参", f"{dp_node}")
        reg = next(n for n in pats if n["kind"] == "practice")
        check("模式节点 weight=count、effect 来自读数",
              reg["weight"] == 2 and reg["effect"].get("n") == 2 and reg["effect"]["win_rate"] == 1.0, f"{reg}")

        gm = cli.get("/lessons/graph", params={"intent": "script"}).json()
        check("★ intent 过滤：只剩 script 的模式",
              [n["intent"] for n in gm["nodes"] if n["type"] == "pattern"] == ["script"]
              and _graph_ok(gm)[0])
        gd = cli.get("/lessons/graph", params={"intent": "mining", "decision_point": "planning"}).json()
        check("decision_point 过滤：mining/planning 无模式 → 空图（stats 仍是全库）",
              gd["nodes"] == [] and gd["stats"]["patterns"] == 4)
        gk = cli.get("/lessons/graph", params={"limit": 1}).json()
        check("limit=1：只留 1 个模式、stats.truncated=True、边不悬空",
              len([n for n in gk["nodes"] if n["type"] == "pattern"]) == 1
              and gk["stats"]["truncated"] and _graph_ok(gk)[0])
        gs = cli.get("/lessons/graph", params={"status": "retired"}).json()
        check("status 过滤：没有 retired → 空", gs["nodes"] == [])

        # ====================================================
        print("\n[3] 详情")
        pid = reg["id"]
        d = cli.get(f"/lessons/pattern/{pid}").json()
        check("详情含规则全文 / effect / 中文标签",
              d["pattern"]["rule"] and isinstance(d["pattern"]["effect"], dict)
              and d["pattern"]["decision_point_label"] == "优化调参" and "pattern_key" not in d["pattern"])
        check("实例列表 2 条，thread_id 回 L1 补齐、带 created_at / lesson",
              d["instances_total"] == 2 and sorted(i["thread_id"] for i in d["instances"]) == ["a1", "a2"]
              and all(i["created_at"] and i["lesson"] and i["event_id"] for i in d["instances"]),
              f"{d['instances']}")
        check("版本历史：第二个实例触发过一次 version 递增", len(d["versions"]) >= 1
              and d["versions"][0]["version"] >= 1, f"{[v['version'] for v in d['versions']]}")
        check("relations 有 conflicts_with，无 derived_from",
              any(x["type"] == "conflicts_with" for x in d["relations"])
              and not any(x["type"] == "derived_from" for x in d["relations"]))
        check("不存在的 id → 404", cli.get("/lessons/pattern/pat_000000000000").status_code == 404)

        # ====================================================
        print("\n[4] rebuild 单飞")
        gate = threading.Event()
        orig_rebuild = C.rebuild

        def slow_rebuild(**kw):
            gate.wait(10)
            return orig_rebuild(**kw)
        C.rebuild = slow_rebuild
        try:
            r1 = cli.post("/lessons/rebuild")
            r2 = cli.post("/lessons/rebuild")
            r_st = cli.post(f"/lessons/pattern/{pid}/status", json={"status": "retired"})
            check("★ 第一次 202 running，并发第二次 409",
                  r1.status_code == 202 and r1.json()["state"] == "running" and r2.status_code == 409
                  and r2.json()["code"] == "rebuild_running", f"{r1.status_code} {r2.status_code}")
            check("重建中改状态 → 409（不和重建抢写）", r_st.status_code == 409)
            gate.set()
            for _ in range(100):
                if cli.get("/lessons/rebuild").json()["state"] != "running":
                    break
                time.sleep(0.05)
            s = cli.get("/lessons/rebuild").json()
            check("完成后 state=done，带统计", s["state"] == "done" and s["result"]["patterns"] == 4, f"{s}")
            check("完成后能再次重建（锁已释放）", cli.post("/lessons/rebuild").status_code == 202)
            for _ in range(100):
                if cli.get("/lessons/rebuild").json()["state"] != "running":
                    break
                time.sleep(0.05)
        finally:
            gate.set()
            C.rebuild = orig_rebuild

        # ====================================================
        print("\n[5] 手工标状态")
        before = [h["pattern"]["id"] for h in R.search_patterns("mining", "optimize", state=_STATE,
                                                                limit=10, db_path=db)]
        check("标之前 search_patterns 能检索到它", pid in before, f"{before}")
        r = cli.post(f"/lessons/pattern/{pid}/status",
                     json={"status": "absorbed", "absorber": "ann_classification", "note": "已写进基座"})
        check("POST absorbed → 200，返回新状态", r.status_code == 200 and r.json()["status"] == "absorbed",
              f"{r.status_code} {r.text}")
        after = [h["pattern"]["id"] for h in R.search_patterns("mining", "optimize", state=_STATE,
                                                               limit=10, db_path=db)]
        check("★ absorbed 后 search_patterns 不再返回它", pid not in after and after, f"{after}")
        g2 = cli.get("/lessons/graph").json()
        check("图谱出现 absorbed_by 边 + absorber 节点",
              any(e["type"] == "absorbed_by" and e["target"] == "absorber:ann_classification"
                  for e in g2["edges"]) and any(n["type"] == "absorber" for n in g2["nodes"])
              and _graph_ok(g2)[0])
        st_ev = [x for x in iter_lesson_records(lessons, intent="mining") if x.get("stage") == "wiki_status"]
        check("★ 先写 L1：状态事件落盘（JSONL 是事实源）", len(st_ev) == 1 and st_ev[0]["status"] == "absorbed")
        C.rebuild(lesson_dir=lessons, db_path=db)
        with S.open_db(db) as conn:
            st_after = S.get_pattern(conn, pid)["status"]
        check("★ 重建后仍是 absorbed（从 L1 重放）", st_after == "absorbed", st_after)
        n_pat = cli.get("/lessons/graph").json()["stats"]["patterns"]
        check("状态事件不编译成模式（模式数仍 4）", n_pat == 4, f"{n_pat}")
        d2 = cli.get(f"/lessons/pattern/{pid}").json()
        check("详情给出 manual_status", (d2.get("manual_status") or {}).get("absorber") == "ann_classification")

        r = cli.post(f"/lessons/pattern/{pid}/status", json={"status": "active"})
        again = [h["pattern"]["id"] for h in R.search_patterns("mining", "optimize", state=_STATE,
                                                               limit=10, db_path=db)]
        check("改回 active → 又能检索，absorbed_by 边撤掉",
              r.status_code == 200 and pid in again
              and not any(e["type"] == "absorbed_by" for e in cli.get("/lessons/graph").json()["edges"]))
        check("非法 status → 400",
              cli.post(f"/lessons/pattern/{pid}/status", json={"status": "deleted"}).status_code == 400)
        check("不存在的模式 → 404",
              cli.post("/lessons/pattern/pat_000000000000/status", json={"status": "retired"}).status_code == 404)
        cl = MA.get_lessons_for_stage("ann_classification", limit=20, profile=_PROFILE, intent="mining")
        check("classic 检索看不到状态事件（wiki_status 登记在 WIKI_ONLY_STAGES）",
              not any("[status]" in x for x in cl), f"{cl}")

        # ====================================================
        print("\n[6] 来源校验")
        bad = {"Origin": "https://evil.example.com"}
        check("★ 外部 Origin：graph / pattern / rebuild / status 全部 403",
              cli.get("/lessons/graph", headers=bad).status_code == 403
              and cli.get(f"/lessons/pattern/{pid}", headers=bad).status_code == 403
              and cli.post("/lessons/rebuild", headers=bad).status_code == 403
              and cli.post(f"/lessons/pattern/{pid}/status", headers=bad,
                           json={"status": "retired"}).status_code == 403)
        check("本机 Origin 放行", cli.get("/lessons/graph",
                                       headers={"Origin": "http://127.0.0.1:5173"}).status_code == 200)
        src = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
        check("main.py 注册了 lessons_router（不 import main，防 load_dotenv 传染）",
              "app.include_router(lessons_router)" in src)
    finally:
        MA.LESSONS_DIR = old_dir
        H._LESSON_DIR = H._DB_PATH = None
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {_passed} PASS / {_failed} FAIL")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
