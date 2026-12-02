"""T07 验收：mining 决策点接入 + hit / relapse 回写 + 编译挂图。离线（假 LLM），不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T07

  [1] classic：planning / outer_review 发给 LLM 的 prompt 与改动前逐字节一致；四节点不发 lessons_consulted
  [2] wiki + 有匹配：planning / outer_review prompt 带经验块，返回 lesson_injected；
      无 prompt 的 model_select / optimize_dispatch / sklearn 只查阅不注入
  [3] wiki + 无匹配：注入为空，lessons_consulted 仍发 0 条
  [4] 注入 anti_pattern → 本轮又犯 → relapse+1；注入后没犯 → 只 hit+1；重建后计数不变
  [5] 编译异常不影响 memory 节点返回；生产图的 memory 节点已包装
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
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
_INSIGHT = {"task_type": "binary_cls", "n_samples": 800, "n_features": 12, "n_classes": 2,
            "is_imbalanced": False, "notes": "无", "class_balance": {"0": 0.8, "1": 0.2},
            "needs_preprocessing": False}
_SCENE = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
          "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}


def _state(**kw):
    st = {"thread_id": "t07-task-0001", "task_type": "binary_cls", "model_kind": "ann",
          "user_raw": "预测退货", "data_profile": _PROFILE, "mining_insight": _INSIGHT}
    st.update(kw)
    return st


def _event(tid, *, dp, kind, cat, scene=None, before=None, after=None, lesson=None,
           stage="train_verdict", when="2026-11-01 09:00:00"):
    from v3.tools.lesson_meta import build_lesson_meta
    if dp == "optimize":
        from v3.ann_agents.agents.optimize_dispatch import apply_optimize_directive
        from v3.tests.ann_agents.verify_round_experience import completed_round
        from v3.lesson_wiki.harvest.mining import harvest_optimize_events

        action = cat.removeprefix("hparam:")
        state = _state(thread_id=tid, training_plan=_full_plan())
        completed_round(state, 0, before)
        state["training_plan"] = apply_optimize_directive(
            state["training_plan"], {"recommended_actions": [action]})
        completed_round(state, 1, after, parent=0, actions=[action])
        event, = harvest_optimize_events(state, skill="ann_classification")
        assert event["kind"] == kind
        return {**event, "created_at": when, **({"lesson": lesson} if lesson else {})}
    outcome = None
    if before is not None:
        outcome = {"metric": "f1_macro", "before": before, "after": after,
                   "direction": "higher", "effective": after > before}
    m = build_lesson_meta(intent="mining", profile=_PROFILE, user_intent="预测退货", stage=stage,
                          decision_point=dp, kind=kind, scene=scene or _SCENE,
                          action={"category": cat, "detail": {}}, outcome=outcome,
                          evidence={"source": "t07", "thread_id": tid})
    m["created_at"] = when
    return {"skill": "ann_classification", "thread_id": tid,
            "lesson": lesson or f"{dp}/{cat}/{kind} @{tid}", **m}


class _Capture:
    def __init__(self):
        self.events: list[dict] = []

    def __call__(self, ev):
        self.events.append(ev)

    def consulted(self):
        return [e for e in self.events if e.get("type") == "lessons_consulted"]


class _FakeLLM:
    """替身：记下发给 LLM 的 messages，返回固定结构化结果。"""
    def __init__(self, result):
        self.result, self.calls = result, []

    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        return self.result


def _patch_planning(mod, fake, cap):
    mod.ChatOpenAI = lambda *a, **k: fake
    mod.get_stream_writer = lambda: cap


def _full_plan():
    from v3.ann_agents.agents.mining_planning_agent import build_baseline_plan
    return build_baseline_plan(_INSIGHT)


def _plan_result():
    from v3.ann_agents.agents.mining_planning_agent import TrainingPlanModel, build_baseline_plan
    p = build_baseline_plan(_INSIGHT)
    return TrainingPlanModel.model_validate({k: p[k] for k in TrainingPlanModel.model_fields if k in p})


def _run_planning(state, cap):
    from v3.ann_agents.agents import mining_planning_agent as MP
    fake = _FakeLLM(_plan_result())
    orig = (MP.ChatOpenAI, MP.get_stream_writer)
    _patch_planning(MP, fake, cap)
    try:
        out = MP.create_mining_planning_node("http://x", "k")(state)
    finally:
        MP.ChatOpenAI, MP.get_stream_writer = orig
    return out, (fake.calls[0][1].content if fake.calls else None)


def _run_outer(state, cap):
    from v3.ann_agents.agents import outer_review as OR
    from v3.ann_agents.agents.outer_review import VisionDiagnosisModel
    fake = _FakeLLM(VisionDiagnosisModel(diagnosis="overfit", diagnosis_evidence="train 高 val 低",
                                         recommended_actions=["add_regularization"]))
    orig = (OR.ChatOpenAI, OR.get_stream_writer)
    OR.ChatOpenAI = lambda *a, **k: fake
    OR.get_stream_writer = lambda: cap
    try:
        node = OR.create_outer_review_node("http://x", "k", vision_base_url="http://v",
                                           vision_api_key="vk", vision_model="vm")
        out = asyncio.run(node(state))
    finally:
        OR.ChatOpenAI, OR.get_stream_writer = orig
    text = fake.calls[0][1].content[0]["text"] if fake.calls else None
    return out, text


_OUTER_STATE = dict(train_metrics={"task_type": "binary_cls", "f1_macro": 0.55,
                                   "val_metric_final": 0.55, "train_metric_final": 0.9},
                    diagnostic_charts={"loss_curve": "aGVsbG8="}, review_retry=0)


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import feedback as FB
    from v3.lesson_wiki import store as S
    from v3.lesson_wiki.consult import INJECTED_KEY
    from v3.tools.lesson_meta import iter_lesson_records, write_lesson

    print("=" * 60)
    print("T07：mining 决策点接入 + hit/relapse + 编译挂图")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t07_"))
    old_dir = MA.LESSONS_DIR
    try:
        lessons = tmp / "memory" / "lessons"
        MA.LESSONS_DIR = lessons
        db = lessons.parent / S.DB_NAME

        # ====================================================
        print("\n[1] classic：prompt 逐字节不变")
        from v3.ann_agents.agents.mining_planning_agent import _USER_TEMPLATE
        expect_plan = _USER_TEMPLATE.format(task_type="binary_cls", n_samples=800, n_features=12,
                                            n_classes=2, is_imbalanced=False, notes="无")
        cap = _Capture()
        out_c, prompt_c = _run_planning(_state(), cap)
        check("★★ planning 用户 prompt 与改动前模板逐字节一致", prompt_c == expect_plan)
        check("classic：planning 不返回 lesson_injected、不发 lessons_consulted",
              INJECTED_KEY not in out_c and not cap.consulted())
        cap = _Capture()
        out_o, text_o = _run_outer(_state(**_OUTER_STATE), cap)
        check("★★ outer_review 视觉 prompt 与改动前逐字节一致（首轮无轨迹）",
              text_o == "请诊断以下训练诊断图，给出结论和优化建议。", repr(text_o))
        check("classic：outer_review 不返回 lesson_injected、不发 lessons_consulted",
              INJECTED_KEY not in out_o and not cap.consulted() and out_o["diagnosis"] == "overfit")
        from v3.ann_agents.agents import model_select as MS, optimize_dispatch as OD
        cap = _Capture()
        orig_ms, orig_od = MS.safe_stream_writer, OD.safe_stream_writer
        MS.safe_stream_writer = lambda: cap
        OD.safe_stream_writer = lambda: cap
        try:
            asyncio.run(MS.create_model_select_node()(_state()))
            OD.create_optimize_dispatch_node()(_state(train_metrics={"val_metric_final": 0.5},
                                                      optimize_directive={"recommended_actions": ["tune_lr"]},
                                                      training_plan=_full_plan()))
        finally:
            MS.safe_stream_writer, OD.safe_stream_writer = orig_ms, orig_od
        check("classic：model_select / optimize_dispatch 不发 lessons_consulted", not cap.consulted())
        check("classic 不建库", not db.exists())

        # ====================================================
        print("\n[2] wiki + 有匹配")
        os.environ["LESSON_ENGINE"] = "wiki"
        hist = [
            _event("h1", dp="planning", kind="practice", cat="config:ann", stage="train_verdict",
                   lesson="[binary_cls] 样本~800 用 [64,32]+adam 达标", before=0.5, after=0.8),
            _event("h2", dp="review", kind="pitfall", cat="pitfall:overfit_gap",
                   lesson="train 与 val 差距大时先判过拟合，别加容量"),
            _event("h3", dp="optimize", kind="anti_pattern", cat="hparam:add_capacity",
                   lesson="过拟合时加容量变差", before=0.7, after=0.65),
            _event("h4", dp="model_select", kind="practice", cat="config:ann",
                   lesson="800 行 ann 也能达标"),
        ]
        for r in hist:
            write_lesson(lessons, "hist", r)
        C.rebuild(lesson_dir=lessons, db_path=db)
        cap = _Capture()
        out_w, prompt_w = _run_planning(_state(), cap)
        check("★ planning prompt = 原模板 + 经验块（原文一字不改，只在末尾追加）",
              prompt_w.startswith(expect_plan + "\n\n## 历史经验（经验知识库")
              and "[64,32]+adam 达标" in prompt_w, prompt_w[-200:] if prompt_w else None)
        inj = out_w.get(INJECTED_KEY) or []
        check("planning 返回 lesson_injected（带 pattern_id / signature / kind / node）",
              len(inj) == 1 and inj[0]["node"] == "mining_planning" and inj[0]["kind"] == "practice"
              and inj[0]["signature"].startswith("mining|planning|"), f"{inj}")
        ev = cap.consulted()
        check("planning 发 lessons_consulted（decision_point=planning、total=1、injected=True）",
              ev and ev[0]["decision_point"] == "planning" and ev[0]["total"] == 1 and ev[0]["injected"])
        cap = _Capture()
        out_ow, text_ow = _run_outer(_state(**_OUTER_STATE), cap)
        check("★ outer_review prompt 带核查清单（review 只给 pitfall + 前缀）",
              text_ow.startswith("请诊断以下训练诊断图，给出结论和优化建议。\n\n## 核查清单")
              and "仅作核查清单" in text_ow and "别加容量" in text_ow, repr(text_ow))
        check("outer_review 返回 lesson_injected（合并旧列表）",
              [x["node"] for x in out_ow.get(INJECTED_KEY, [])] == ["outer_review"])
        out_ow2, _ = _run_outer(_state(**_OUTER_STATE, lesson_injected=inj), _Capture())
        check("lesson_injected 是追加不是覆盖",
              [x["node"] for x in out_ow2.get(INJECTED_KEY, [])] == ["mining_planning", "outer_review"])
        cap = _Capture()
        MS.safe_stream_writer = lambda: cap
        OD.safe_stream_writer = lambda: cap
        try:
            o_ms = asyncio.run(MS.create_model_select_node()(_state()))
            o_od = OD.create_optimize_dispatch_node()(_state(train_metrics={"val_metric_final": 0.5},
                                                             optimize_directive={"recommended_actions": ["tune_lr"]},
                                                             training_plan=_full_plan()))
        finally:
            MS.safe_stream_writer, OD.safe_stream_writer = orig_ms, orig_od
        evs = {e["decision_point"]: e for e in cap.consulted()}
        check("model_select / optimize_dispatch 发 lessons_consulted，injected=False（无 prompt）",
              evs.get("model_select", {}).get("total") == 1 and evs["model_select"]["injected"] is False
              and evs.get("optimize", {}).get("total") == 0 and evs["optimize"]["injected"] is False,
              f"{list(evs.values())}")
        check("★ 只查阅的节点不写 lesson_injected（没进 prompt 不计 hit）",
              INJECTED_KEY not in o_ms and INJECTED_KEY not in o_od)
        cap = _Capture()
        o_sk, _ = _run_planning(_state(model_kind="random_forest"), cap)
        check("sklearn 规划（确定性基线）只查阅不注入",
              INJECTED_KEY not in o_sk and cap.consulted() and cap.consulted()[0]["injected"] is False)

        # ====================================================
        print("\n[3] wiki + 无匹配")
        cap = _Capture()
        reg = {**_INSIGHT, "task_type": "regression", "n_samples": 50000, "n_features": 80}
        out_n, prompt_n = _run_planning(_state(task_type="regression", mining_insight=reg), cap)
        # 有库、同决策点有模式时仍会按结构排序返回（只是匹配段少）→ 换一个空决策点验证"0 条也发"
        os.environ["LESSON_ENGINE"] = "wiki"
        S2 = tmp / "empty" / "memory" / "lessons"
        MA.LESSONS_DIR = S2
        cap = _Capture()
        out_e, prompt_e = _run_planning(_state(), cap)
        check("★ 空库：注入为空，prompt 与模板一致", prompt_e == expect_plan and INJECTED_KEY not in out_e)
        check("★ 空库：lessons_consulted 仍发 0 条", cap.consulted() and cap.consulted()[0]["total"] == 0
              and "暂时没有" in cap.consulted()[0]["message"])
        check("读路径不建库", not (S2.parent / S.DB_NAME).exists())
        MA.LESSONS_DIR = lessons

        # ====================================================
        print("\n[4] hit / relapse")
        with S.open_db(db) as conn:
            anti = next(p for p in S.list_patterns(conn, intent="mining", decision_point="optimize"))
        inj_anti = [{"pattern_id": anti["id"], "signature": anti["signature"], "kind": "anti_pattern",
                     "decision_point": "optimize", "node": "x"}]
        # 任务 A：注入"过拟合时别加容量"，本轮又加容量且又变差 → relapse
        tA = "t07-relapse"
        write_lesson(lessons, "a", _event(tA, dp="optimize", kind="anti_pattern", cat="hparam:add_capacity",
                                          before=0.72, after=0.69, when="2026-11-01 10:00:00"))
        stA = FB.after_task(_state(thread_id=tA, lesson_injected=inj_anti), intent="mining")
        # 任务 B：注入后没犯（换了动作）→ 只 hit
        tB = "t07-hit-only"
        write_lesson(lessons, "b", _event(tB, dp="optimize", kind="practice", cat="hparam:add_regularization",
                                          before=0.72, after=0.78, when="2026-11-01 11:00:00"))
        stB = FB.after_task(_state(thread_id=tB, lesson_injected=inj_anti + inj_anti), intent="mining")
        with S.open_db(db) as conn:
            p_after = S.get_pattern(conn, anti["id"])
        check("任务 A 写 2 条反馈（hit + relapse）、任务 B 写 1 条（hit，重复注入只记一次）",
              stA["feedback"] == 2 and stB["feedback"] == 1, f"{stA} / {stB}")
        check("★ 注入 anti_pattern 后又犯 → relapse_count=1；两次任务 hit_count=2",
              p_after["stats"]["relapse_count"] == 1 and p_after["stats"]["hit_count"] == 2,
              f"{p_after['stats']}")
        check("又犯的那次也作为新实例进了同一模式（instances 3→... ）",
              p_after["stats"]["instances"] == 2, f"{p_after['stats']}")
        tC = "t07-counter"
        write_lesson(lessons, "c", _event(tC, dp="optimize", kind="practice", cat="hparam:add_capacity",
                                          before=0.70, after=0.80, when="2026-11-01 12:00:00"))
        FB.after_task(_state(thread_id=tC, lesson_injected=inj_anti), intent="mining")
        with S.open_db(db) as conn:
            p_c = S.get_pattern(conn, anti["id"])
        check("同动作但这次有效 → 不算 relapse（是反证，进 practice 模式）",
              p_c["stats"]["relapse_count"] == 1 and p_c["stats"]["hit_count"] == 3, f"{p_c['stats']}")
        rb = tmp / "rb.db"
        C.rebuild(lesson_dir=lessons, db_path=rb)
        with S.open_db(rb) as conn:
            p_rb = S.get_pattern(conn, anti["id"])
        check("★★ 删库重建后 hit/relapse 计数不变（反馈事件落在 JSONL）",
              (p_rb["stats"]["hit_count"], p_rb["stats"]["relapse_count"]) == (3, 1), f"{p_rb['stats']}")
        again = FB.after_task(_state(thread_id=tA, lesson_injected=inj_anti), intent="mining")
        with S.open_db(db) as conn:
            p_again = S.get_pattern(conn, anti["id"])
        check("同一任务重跑 after_task：反馈判重，计数不翻倍",
              (p_again["stats"]["hit_count"], p_again["stats"]["relapse_count"]) == (3, 1), f"{again}")
        fb_rows = [r for r in iter_lesson_records(lessons) if r.get("stage") == "wiki_feedback"]
        check("反馈事件 stage=wiki_feedback、登记在 WIKI_ONLY_STAGES（classic 看不到）",
              len(fb_rows) == 4 and all(r["feedback_type"] in ("hit", "relapse") for r in fb_rows))
        from v3.tools.lesson_retrieval import retrieve_lessons
        check("classic 检索看不到反馈事件",
              not any("[feedback]" in s for s in retrieve_lessons("wiki_mining", limit=10, lesson_dir=lessons)))
        check("after_task 记了耗时", isinstance(stA["ms"], float) and stA["compiled"]["compiled"] >= 1)

        # ====================================================
        print("\n[5] 编译异常 / 挂图")
        orig_ce = C.compile_events

        def boom(*a, **k):
            raise RuntimeError("模拟编译失败")
        C.compile_events = boom
        try:
            wrapped = FB.wrap_memory_node(lambda s: {"memory_entry": {"ok": 1}}, intent="mining")
            out5 = wrapped(_state(thread_id=tA, lesson_injected=inj_anti))
        finally:
            C.compile_events = orig_ce
        check("★ 编译异常 → memory 节点照常返回原结果", out5 == {"memory_entry": {"ok": 1}})
        from v3.ann_agents.graph import trainer_graph as TG
        g = TG.create_ann_trainer_agent("http://x", "k", "dk")
        r = g.builder.nodes["memory"].runnable
        fn = getattr(r, "func", None) or getattr(r, "afunc", None)
        check("生产图的 memory 节点已被 wrap_memory_node 包装",
              "wrap_memory_node" in getattr(fn, "__qualname__", ""), getattr(fn, "__qualname__", ""))
        from v3.ann_agents.state import MiningState
        check("MiningState 声明 lesson_injected", INJECTED_KEY in MiningState.__annotations__)

    finally:
        MA.LESSONS_DIR = old_dir
        os.environ["LESSON_ENGINE"] = "classic"
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
