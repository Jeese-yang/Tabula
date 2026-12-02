"""T04 验收：script 写入点（需求修正 + 打回后修好 + 失败教训补字段）。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T04

  [1] scene：output_shape / sheet 数档 / ID 列 / 日期列
  [2] 需求修正：confirm_rounds=1 不写；=3 且能归类写一条；归不了类不写；原文不进 lesson
  [3] 打回一次后通过 → pitfall；打回后仍失败 → 只写原有失败教训
  [4] 现有失败教训补 decision_point=codegen + scene，正文/skill 不变
  [5] 真实子图：生产图里取出的 confirm_spec（已包装）经 interrupt/resume，
      新字段传到真实 script_memory 节点并写出事件
  [6] classic 检索看不到新事件；失败不拖垮
"""
from __future__ import annotations

import asyncio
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


_PROFILE = {"row_count": 50, "column_count": 4, "columns": [
    {"name": "订单编号", "dtype": "object", "unique_count": 50},
    {"name": "部门", "dtype": "object", "unique_count": 4},
    {"name": "下单日期", "dtype": "object", "unique_count": 30},
    {"name": "金额", "dtype": "float64", "unique_count": 48},
]}
_SPEC = {"task_summary": "按部门拆成多个 sheet", "required_columns": ["部门", "金额"],
         "steps": ["读表", "按部门分组", "写 sheet"], "output_shape": "split_sheets",
         "script_name": "split_by_dept"}
_FEEDBACK = "不对，应该按下单日期的月份拆，每个月一个sheet，客户张三那行要保留"


def _state(**kw):
    st = {"thread_id": "t04-thread-0001", "data_profile": _PROFILE, "user_raw": "帮我拆表",
          "script_spec": _SPEC, "sheet_candidates": [{"name": "Sheet1"}],
          "confirm_rounds": 1, "review_passed": True}
    st.update(kw)
    return st


def _rows(d: Path):
    from v3.tools.lesson_meta import iter_lesson_records
    return list(iter_lesson_records(d))


def main() -> int:  # noqa: C901
    from v3.lesson_wiki.scenes import script as SC
    from v3.lesson_wiki.harvest import script as HV
    from v3.script_agents.agents import script_memory as SM

    print("=" * 60)
    print("T04：script 写入点（需求修正 + 打回后修好）")
    print("=" * 60)

    tmp = Path(tempfile.mkdtemp(prefix="lw_t04_"))
    old_cwd, old_dir = os.getcwd(), SM.LESSONS_DIR
    try:
        os.chdir(tmp)       # script_memory 往 cwd 写 memory/entries

        # ====================================================
        print("\n[1] scene")
        sc = SC.scene_of(_state())
        check("split_sheets / 1 个 sheet / 涉及列无 ID / 无日期",
              sc == {"output_shape": "split_sheets", "sheet_bucket": "1",
                     "has_id": "no", "has_date": "no"}, f"{sc}")
        sc2 = SC.scene_of(_state(script_spec={**_SPEC, "required_columns": ["订单编号", "下单日期"]},
                                 sheet_candidates=[{}, {}, {}, {}]))
        check("涉及 订单编号 → has_id=yes；下单日期（object 但名字以日期结尾）→ has_date=yes；4 sheet → 4+",
              (sc2["has_id"], sc2["has_date"], sc2["sheet_bucket"]) == ("yes", "yes", "4+"), f"{sc2}")
        check("required_columns 为空 → 退回整张表的列",
              SC.scene_of(_state(script_spec={**_SPEC, "required_columns": []}))["has_id"] == "yes")
        check("无 spec 无画像 → 全 _",
              set(SC.scene_of({}).values()) == {"_"})

        # ====================================================
        print("\n[2] 需求修正事件")
        log = [{"round": 1, "feedback": _FEEDBACK, "spec": HV._spec_brief(_SPEC)},
               {"round": 2, "feedback": "再加一列合计", "spec": {}}]
        check("confirm_rounds=1 → 不写",
              HV.harvest_revise_event(_state(confirm_rounds=1, lesson_revise_log=log[:1])) is None)
        ev = HV.harvest_revise_event(_state(confirm_rounds=3, lesson_revise_log=log))
        check("★ confirm_rounds=3 且能归类 → 写一条 intake / anti_pattern",
              ev and (ev["decision_point"], ev["kind"], ev["stage"]) ==
              ("intake", "anti_pattern", "intake_revise"), f"{ev and ev.get('decision_point')}")
        check("类别 = split_key（'拆'）、outcome.after=3",
              ev and ev["action"]["category"] == "revise:split_key"
              and ev["outcome"]["after"] == 3.0 and ev["outcome"]["metric"] == "confirm_rounds")
        check("★★ 用户原文不进 lesson（'张三'/'按下单日期的月份' 都不出现）",
              ev and "张三" not in ev["lesson"] and "月份" not in ev["lesson"], ev and ev["lesson"])
        check("原文与第一版 spec 只在 action.detail",
              ev and ev["action"]["detail"]["feedbacks"][0] == _FEEDBACK
              and ev["action"]["detail"]["first_spec"]["output_shape"] == "split_sheets")
        check("evidence.source=user_feedback / user_intent 落原话",
              ev and ev["evidence"]["source"] == "user_feedback" and ev["user_intent"] == "帮我拆表")
        check("★ 意见归不了类 → 不写",
              HV.harvest_revise_event(_state(confirm_rounds=3, lesson_revise_log=[
                  {"round": 1, "feedback": "不太对啊", "spec": {}}])) is None)
        check("confirm_rounds≥2 但没有累积记录 → 不写",
              HV.harvest_revise_event(_state(confirm_rounds=2)) is None)

        # ====================================================
        print("\n[3] 打回后修好")
        good = "异常输入（缺列/空表）必须非零退出，不能吞掉异常后正常结束"
        specific = "当前脚本在第 3 行少了一个括号"
        rej = [{"round": 1, "issues": [good, specific]}]
        p = HV.harvest_review_fixed(_state(lesson_review_rejects=rej, review_passed=True))
        check("★ 打回一次后通过 → 写 pitfall（只收可迁移的那条）",
              [(e["lesson"], e["kind"], e["decision_point"]) for e in p]
              == [(good, "pitfall", "review")], f"{[e['lesson'] for e in p]}")
        check("pitfall outcome：review_passed 0→1 effective=True",
              p and p[0]["outcome"] == {"metric": "review_passed", "before": 0.0, "after": 1.0,
                                        "direction": "higher", "effective": True})
        check("★ 打回后仍失败 → 不写 pitfall",
              HV.harvest_review_fixed(_state(lesson_review_rejects=rej, review_passed=False)) == [])
        d3 = tmp / "l3"
        SM.LESSONS_DIR = d3
        fail_state = _state(lesson_review_rejects=rej, review_passed=False,
                            script_review={"passed": False, "issues": [good]})
        SM.create_script_memory_node()(fail_state)
        rows = _rows(d3)
        check("仍失败时：只有原有失败教训（stage=script_review），无 wiki 事件",
              [r["stage"] for r in rows] == ["script_review"], f"{[r['stage'] for r in rows]}")

        # 包装层：打回时累积
        async def fake_review(state):
            return {"script_review": {"passed": False, "issues": [good]},
                    "review_passed": False, "review_retry": state.get("review_retry", 0) + 1}
        o = asyncio.run(HV.wrap_script_review(fake_review)(_state(review_retry=0)))
        o2 = asyncio.run(HV.wrap_script_review(fake_review)({**_state(), **o}))
        check("wrap_script_review 每次打回追加一条",
              [x["round"] for x in o2[HV.REJECTS_KEY]] == [1, 2])

        async def pass_review(state):
            return {"script_review": {"passed": True, "issues": []}, "review_passed": True}
        o3 = asyncio.run(HV.wrap_script_review(pass_review)({**_state(), **o2}))
        check("通过时不改累积列表（返回里不带该键）", HV.REJECTS_KEY not in o3)

        # ====================================================
        print("\n[4] 现有失败教训补字段")
        d4 = tmp / "l4"
        SM.LESSONS_DIR = d4
        st4 = _state(static_result={"issues": [{"kind": "argparse", "message": "缺 argparse"}]},
                     review_passed=False)
        SM.create_script_memory_node()(st4)
        r4 = _rows(d4)
        check("失败教训照写 1 条，skill/stage/lesson 与原逻辑一致",
              len(r4) == 1 and r4[0]["skill"] == "script_codegen"
              and r4[0]["stage"] == "static_review"
              and r4[0]["lesson"] == SM._STATIC_LESSON["argparse"])
        check("★ 补了 decision_point=codegen / kind=anti_pattern / scene",
              r4 and (r4[0].get("decision_point"), r4[0].get("kind")) == ("codegen", "anti_pattern")
              and r4[0].get("scene", {}).get("output_shape") == "split_sheets")
        from v3.tools.lesson_retrieval import retrieve_lessons
        got = retrieve_lessons("script_codegen", limit=5, intent="script", lesson_dir=d4)
        check("classic 照样读得到这条失败教训", got == [SM._STATIC_LESSON["argparse"]], f"{got}")

        # ====================================================
        print("\n[5] 真实子图：confirm_spec(包装) → interrupt/resume → script_memory")
        from langgraph.checkpoint.memory import MemorySaver
        from langgraph.graph import END, START, StateGraph
        from langgraph.types import Command
        from v3.script_agents.graph import script_graph as sg
        from v3.script_agents.state import ScriptState

        agent = sg.create_script_agent("http://x", "k", "dk")
        nodes = agent.builder.nodes

        def _fn(name):
            r = nodes[name].runnable
            return getattr(r, "func", None) or getattr(r, "afunc", None)
        confirm_fn, memory_fn = _fn("confirm_spec"), _fn("script_memory")
        review_r = nodes["script_review"].runnable
        review_fn = getattr(review_r, "afunc", None) or getattr(review_r, "func", None)
        check("生产图的 confirm_spec / script_review 已被包装",
              "wrap_confirm_spec" in getattr(confirm_fn, "__qualname__", "")
              and "wrap_script_review" in getattr(review_fn, "__qualname__", ""),
              f"{getattr(confirm_fn, '__qualname__', '')} / {getattr(review_fn, '__qualname__', '')}")

        d5 = tmp / "l5"
        SM.LESSONS_DIR = d5

        def fake_intake(state):      # 模拟 script_intake：用完清空 revise_feedback
            return {"script_spec": _SPEC, "revise_feedback": ""}

        async def fake_review_core(state):     # 第一次打回、第二次通过
            n = state.get("review_retry", 0)
            if n == 0:
                return {"script_review": {"passed": False, "issues": [good]},
                        "review_passed": False, "review_retry": 1}
            return {"script_review": {"passed": True, "issues": []}, "review_passed": True}

        g = StateGraph(ScriptState)
        g.add_node("script_intake", fake_intake)
        g.add_node("confirm_spec", confirm_fn)
        g.add_node("script_review", HV.wrap_script_review(fake_review_core))
        g.add_node("script_memory", memory_fn)
        g.add_edge(START, "script_intake")
        g.add_edge("script_intake", "confirm_spec")
        g.add_conditional_edges("confirm_spec",
                                lambda s: "review" if s.get("spec_confirmed") else "intake",
                                {"review": "script_review", "intake": "script_intake"})
        g.add_conditional_edges("script_review",
                                lambda s: "mem" if s.get("review_passed") else "again",
                                {"mem": "script_memory", "again": "script_review"})
        g.add_edge("script_memory", END)
        mini = g.compile(checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": "t04-graph"}}
        init = {"thread_id": "t04-graph-thread", "data_profile": _PROFILE,
                "user_raw": "帮我拆表", "sheet_candidates": [{"name": "Sheet1"}]}

        async def _drive():
            answers = iter([{"action": "revise", "feedback": _FEEDBACK},
                            {"action": "revise", "feedback": "还有，要按金额排序"},
                            {"action": "confirm"}])
            n_int = 0
            cur = init
            while True:
                intr = False
                async for ch in mini.astream(cur, config=cfg, stream_mode="updates"):
                    if "__interrupt__" in ch:
                        intr = True
                if not intr:
                    return n_int
                n_int += 1
                cur = Command(resume=next(answers))
        n_int = asyncio.run(_drive())
        final = mini.get_state(cfg).values
        check("走完三次中断", n_int == 3, f"{n_int}")
        check("★ intake 清空了 revise_feedback，但累积列表仍有 2 条",
              final.get("revise_feedback") == "" and len(final.get(HV.REVISE_LOG_KEY) or []) == 2,
              f"{final.get(HV.REVISE_LOG_KEY)}")
        check("confirm_rounds=3", final.get("confirm_rounds") == 3)
        rows5 = _rows(d5)
        stages = sorted(r["stage"] for r in rows5)
        check("★★ 真实 script_memory 写出 intake_revise + review_fixed",
              stages == ["intake_revise", "review_fixed"], f"{stages}")

        # ====================================================
        print("\n[6] classic 隔离 + 失败不拖垮")
        from v3.tools.lesson_meta import WIKI_ONLY_STAGES
        check("两个 stage 登记在 WIKI_ONLY_STAGES",
              {"intake_revise", "review_fixed"} <= WIKI_ONLY_STAGES)
        hits = []
        for sk in ("script_codegen", "script_intake", "script_review"):
            hits += retrieve_lessons(sk, limit=5, intent="script", lesson_dir=d5,
                                     profile=_PROFILE, user_intent="帮我拆表")
        check("★ classic 检索看不到这些事件", hits == [], f"{hits}")
        blocker = tmp / "blk"
        blocker.write_text("x")
        SM.LESSONS_DIR = blocker
        out6 = SM.create_script_memory_node()(_state(
            confirm_rounds=3, lesson_revise_log=log, lesson_review_rejects=rej))
        check("目录不可写：节点照常返回", isinstance(out6, dict) and "memory_entry" in out6)
        check("脏累积数据不炸", HV.harvest_events(_state(
            confirm_rounds=3, lesson_revise_log=["x", 1, None],
            lesson_review_rejects=[{"issues": None}, 5])) == [])

    finally:
        os.chdir(old_cwd)
        SM.LESSONS_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
