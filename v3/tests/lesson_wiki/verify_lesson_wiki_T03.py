"""T03 验收：analysis 写入点（评审分派 + 评审清单 + 用户选择）。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T03

  [1] scene：列角色构成 / 诉求类别 / 深度
  [2] 两轮假评审（ui_design 打回，duplicate_pairs 1→0）→ 一条 ui_design / practice
  [3] 只跑一轮就交付 → 不写分派事件；证据缺口不同 → 不写
  [4] 新 state 字段跨节点传递：用 SupervisorState 建最小 StateGraph 真跑（不只测函数）
  [5] 用户选择事件：原文不进 lesson，只在 action.detail
  [6] 评审清单：关键词 + 读数双重佐证才记；正文是模板句
  [7] classic 检索看不到这些事件；包装层失败不拖垮节点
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


_PROFILE = {"row_count": 300, "column_count": 5, "columns": [
    {"name": "订单日期", "dtype": "datetime64[ns]", "unique_count": 200},
    {"name": "地区", "dtype": "object", "unique_count": 5},
    {"name": "销售额", "dtype": "float64", "unique_count": 280},
    {"name": "利润", "dtype": "float64", "unique_count": 270},
    {"name": "订单编号", "dtype": "object", "unique_count": 300},
]}


def _chart(cid, cols, ctype="bar", ok=True):
    return {"chart_id": cid, "chart_type": ctype, "skill_hint": "viz_category",
            "success": ok, "unrealizable": False,
            "code": f"# 选定列: 主分类={cols[0]}, 数值列={cols[1]}\nst.plotly_chart(fig)"}


# 第一轮：两张图同一组列（duplicate_pairs=1）；第二轮：换开了（0）
_R1 = [_chart("c1", ["地区", "销售额"]), _chart("c2", ["地区", "销售额"], "line"),
       _chart("c3", ["地区", "利润"])]
_R2 = [_chart("c1", ["地区", "销售额"]), _chart("c2", ["订单日期", "利润"], "line"),
       _chart("c3", ["地区", "利润"])]


def _base_state(**kw):
    st = {"thread_id": "t03-thread-01", "data_profile": _PROFILE,
          "user_raw": "看看各地区销售额对比", "user_intent": "（重写句）",
          "layout_plan": {}, "review_retry": 0}
    st.update(kw)
    return st


def _fail_out(target="ui_design", issues=("c1 与 c2 重复视角，用了同一组列",), retry=0):
    return {"visual_review_passed": False,
            "review_comparison": {"passed": False, "score": 6, "pass_score": 9,
                                  "issues": list(issues), "target": target},
            "supervisor_directive": {"target": target, "reason": "排版重复",
                                     "suggestion": "换开列组合"},
            "review_retry": retry + 1}


def _pass_out():
    return {"visual_review_passed": True,
            "review_comparison": {"passed": True, "score": 9, "issues": []}}


def _rows(d: Path):
    from v3.tools.lesson_meta import iter_lesson_records
    return list(iter_lesson_records(d))


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki.scenes import analysis as SC
    from v3.lesson_wiki.harvest import analysis as HV

    print("=" * 60)
    print("T03：analysis 写入点（评审分派 + 评审清单 + 用户选择）")
    print("=" * 60)

    tmp = Path(tempfile.mkdtemp(prefix="lw_t03_"))
    old_dir = MA.LESSONS_DIR
    try:
        # ====================================================
        print("\n[1] scene")
        mix = SC.column_mix(_PROFILE)
        check("列角色：有时间列 / 1 个低基数类别 / 2 个度量 / 1 个标识符",
              mix == {"has_time": "yes", "cat_bucket": "1", "num_bucket": "2-3",
                      "id_bucket": "1"}, f"{mix}")
        check("计数档 0/1/2/3/4/9", [SC.count_bucket(n) for n in (0, 1, 2, 3, 4, 9)]
              == ["0", "1", "2-3", "2-3", "4+", "4+"])
        check("诉求类别：对比/趋势/构成/关系/分布/其他/空",
              [SC.intent_category(s) for s in ("各地区销售对比", "看看月度趋势", "渠道占比",
                                                "价格和销量的关系", "金额分布", "随便看看", "")]
              == ["comparison", "trend", "composition", "relation", "distribution",
                  "other", "_"])
        check("★ 空画像 → 列角色全 _（不猜）",
              set(SC.column_mix({}).values()) == {"_"})
        sc = SC.scene_of(_base_state())
        check("scene_of 带 intent_cat 与 depth",
              sc["intent_cat"] == "comparison" and sc["depth"] in ("none", "some", "many"), f"{sc}")
        check("depth：布局里写了 richer_eligible 就用它",
              SC.depth_label(_PROFILE, {"richer_eligible": []}) == "none"
              and SC.depth_label(_PROFILE, {"richer_eligible": ["a", "b", "c"]}) == "many")

        # ====================================================
        print("\n[2] 两轮评审 → ui_design / practice")
        d2 = tmp / "l2"
        MA.LESSONS_DIR = d2
        outs = iter([_fail_out("ui_design"), _pass_out()])

        async def fake_review(state):
            return next(outs)
        node = HV.wrap_review_expert(fake_review)
        s1 = _base_state(chart_results=_R1)
        o1 = asyncio.run(node(s1))
        check("第一轮：存下 pending（digest + round）",
              o1.get(HV.PENDING_KEY, {}).get("digest", {}).get("duplicate_pairs") == 1
              and o1[HV.PENDING_KEY]["round"] == 0, f"{o1.get(HV.PENDING_KEY)}")
        check("第一轮：还没有分派事件（没有重做后的读数）",
              not [r for r in _rows(d2) if r.get("stage") == "review_dispatch"])
        # 第二轮：state = 第一轮输出合并 + 新的 chart_results
        s2 = {**s1, **o1, "chart_results": _R2}
        o2 = asyncio.run(node(s2))
        disp = [r for r in _rows(d2) if r.get("stage") == "review_dispatch"]
        check("★ 写出 1 条分派事件", len(disp) == 1, f"{len(disp)}")
        e = disp[0] if disp else {}
        check("★ decision_point=ui_design / kind=practice",
              (e.get("decision_point"), e.get("kind")) == ("ui_design", "practice"))
        check("★ outcome：metric=duplicate_pairs 1→0 direction=lower effective=True",
              e.get("outcome") == {"metric": "duplicate_pairs", "before": 1.0, "after": 0.0,
                                   "direction": "lower", "effective": True}, f"{e.get('outcome')}")
        check("action：redo:ui_design，带 suggestion",
              (e.get("action") or {}).get("category") == "redo:ui_design"
              and e["action"]["detail"]["suggestion"] == "换开列组合")
        check("lesson 正文 / user_intent 落原话",
              "1→0" in e.get("lesson", "") and e.get("user_intent") == "看看各地区销售额对比")
        check("通过后 pending 清空", o2.get(HV.PENDING_KEY) == {})
        check("返回值保留原节点全部键",
              all(k in o2 for k in _pass_out()))

        # 变差 → anti_pattern；skill → codegen
        d2b = tmp / "l2b"
        MA.LESSONS_DIR = d2b
        outs_b = iter([_fail_out("skill", issues=["c3 画得不好"]), _pass_out()])

        async def fake_b(state):
            return next(outs_b)
        nb = HV.wrap_review_expert(fake_b)
        sb1 = _base_state(chart_results=_R2)
        ob1 = asyncio.run(nb(sb1))
        asyncio.run(nb({**sb1, **ob1, "chart_results": _R1}))
        eb = [r for r in _rows(d2b) if r.get("stage") == "review_dispatch"]
        check("变差 → codegen / anti_pattern",
              eb and (eb[0]["decision_point"], eb[0]["kind"]) == ("codegen", "anti_pattern"),
              f"{[(r['decision_point'], r['kind']) for r in eb]}")

        # ====================================================
        print("\n[3] 不该写的情况")
        d3 = tmp / "l3"
        MA.LESSONS_DIR = d3

        async def only_pass(state):
            return _pass_out()
        o3 = asyncio.run(HV.wrap_review_expert(only_pass)(_base_state(chart_results=_R1)))
        check("★ 一轮就通过 → 不写分派事件、pending 为空",
              not [r for r in _rows(d3) if r.get("stage") == "review_dispatch"]
              and o3.get(HV.PENDING_KEY) == {})
        o3b = asyncio.run(HV.wrap_review_expert(
            lambda s: _fail_out("accept"))(_base_state(chart_results=_R1)))
        check("target=accept（放弃修复）→ 不留 pending", o3b.get(HV.PENDING_KEY) == {})
        gap = [dict(c) for c in _R2]
        gap[2]["code"] = "st.plotly_chart(fig)"        # 第三张图解析不出列
        ev_gap = HV.harvest_dispatch_event(
            {**_base_state(), HV.PENDING_KEY: o1[HV.PENDING_KEY],
             "supervisor_directive": {"target": "ui_design"}, "chart_results": gap},
            HV.current_digest({**_base_state(), "chart_results": gap}))
        check("★ 两轮证据缺口不同 → 不写（读数不可比）", ev_gap is None)

        # ====================================================
        print("\n[4] 新 state 字段跨节点传递（真 StateGraph）")
        from langgraph.graph import END, START, StateGraph
        from v3.analysis_agents.state import SupervisorState
        d4 = tmp / "l4"
        MA.LESSONS_DIR = d4
        rounds = iter([_fail_out("ui_design"), _pass_out()])

        async def g_review(state):
            return next(rounds)

        def redo(state):            # 模拟 ui_design 重做：换一批图
            return {"chart_results": _R2}

        g = StateGraph(SupervisorState)
        g.add_node("review_expert", HV.wrap_review_expert(g_review))
        g.add_node("redo", redo)
        g.add_edge(START, "review_expert")
        g.add_conditional_edges("review_expert",
                                lambda s: "end" if s.get("visual_review_passed") else "redo",
                                {"end": END, "redo": "redo"})
        g.add_edge("redo", "review_expert")
        final = asyncio.run(g.compile().ainvoke(_base_state(chart_results=_R1)))
        disp4 = [r for r in _rows(d4) if r.get("stage") == "review_dispatch"]
        check("★★ 跨节点后分派事件写出（字段没被 LangGraph 丢掉）",
              len(disp4) == 1 and disp4[0]["outcome"]["after"] == 0.0, f"{len(disp4)}")
        check("最终 state 里 pending 已清空", final.get(HV.PENDING_KEY) == {})
        check("SupervisorState 声明了 lesson_review_pending",
              HV.PENDING_KEY in SupervisorState.__annotations__)
        # 生产图真的挂上了包装层（构图，不调 LLM）
        from v3.analysis_agents.graph import analysis_subagent as AS
        import inspect
        import ast
        fn = next(n for n in ast.walk(ast.parse(inspect.getsource(AS)))
                  if isinstance(n, ast.FunctionDef) and n.name == "create_analysis_agent")
        calls = {n.func.id for n in ast.walk(fn)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        check("生产图装配处调用了两个包装函数",
              {"wrap_review_expert", "wrap_review_choice"} <= calls)

        # ====================================================
        print("\n[5] 用户选择事件")
        d5 = tmp / "l5"
        MA.LESSONS_DIR = d5
        secret = "我觉得地区那张图应该按利润排序而不是销售额"

        def fake_choice(state):
            return {"supervisor_directive": {**state["supervisor_directive"], "target": "skill"},
                    "review_choice_feedback": secret, "review_choice_round": 1}
        cs = _base_state(supervisor_directive={"target": "ui_design"}, review_retry=1)
        HV.wrap_review_choice(fake_choice)(cs)
        ch = [r for r in _rows(d5) if r.get("stage") == "review_choice"]
        check("写出 1 条用户选择事件", len(ch) == 1)
        c = ch[0] if ch else {}
        check("★★ 用户原文不在 lesson 正文里", secret not in c.get("lesson", "")
              and "按利润" not in c.get("lesson", ""), c.get("lesson"))
        check("原文只在 action.detail.feedback", (c.get("action") or {}).get("detail", {})
              .get("feedback") == secret)
        check("evidence.source=user_feedback / decision_point=review / 改选=anti_pattern",
              c.get("evidence", {}).get("source") == "user_feedback"
              and c.get("decision_point") == "review" and c.get("kind") == "anti_pattern")

        def no_ask(state):
            return {}
        HV.wrap_review_choice(no_ask)(cs)
        check("没问用户（节点返回 {}）→ 不写", len(_rows(d5)) == 1)

        class _Interrupt(Exception):
            pass

        def interrupting(state):
            raise _Interrupt()
        try:
            HV.wrap_review_choice(interrupting)(cs)
            raised = False
        except _Interrupt:
            raised = True
        check("★ interrupt 抛出时原样上抛、不写事件（resume 重跑时才写）",
              raised and len(_rows(d5)) == 1)

        # ====================================================
        print("\n[6] 评审清单 pitfall")
        cur1 = HV.current_digest(_base_state(chart_results=_R1))
        p = HV.harvest_pitfalls(_base_state(), _fail_out("ui_design"), cur1)
        check("★ 关键词『重复』+ duplicate_pairs>0 → 记 duplicate_view",
              [x["action"]["category"] for x in p] == ["pitfall:duplicate_view"], f"{p}")
        check("pitfall 正文是模板句，不含 LLM 原文",
              p and "c1 与 c2" not in p[0]["lesson"] and p[0]["kind"] == "pitfall"
              and p[0]["decision_point"] == "review")
        cur2 = HV.current_digest(_base_state(chart_results=_R2))
        check("★ 评审说『重复』但读数 duplicate_pairs=0 → 不记（不收 LLM 的说法当事实）",
              HV.harvest_pitfalls(_base_state(), _fail_out("ui_design"), cur2) == [])
        check("通过时不记",
              HV.harvest_pitfalls(_base_state(), _pass_out(), cur1) == [])

        # ====================================================
        print("\n[7] classic 隔离 + 失败不拖垮")
        from v3.tools.lesson_retrieval import retrieve_lessons
        from v3.tools.lesson_meta import WIKI_ONLY_STAGES
        check("三个 stage 都登记在 WIKI_ONLY_STAGES",
              {"review_dispatch", "review_pitfall", "review_choice"} <= WIKI_ONLY_STAGES)
        hits = []
        for sk in ("analysis_ui_design", "analysis_review", "analysis_codegen", "viz_category"):
            for dd in (d2, d2b, d4, d5):
                hits += retrieve_lessons(sk, limit=5, intent="analysis", profile=_PROFILE,
                                         user_intent="看看各地区销售额对比", lesson_dir=dd)
        check("★ classic 检索一条都看不到", hits == [], f"{hits[:2]}")
        MA.LESSONS_DIR = tmp / "blocker"
        (tmp / "blocker").write_text("x")
        o7 = asyncio.run(HV.wrap_review_expert(
            lambda s: _fail_out("ui_design"))(_base_state(chart_results=_R1)))
        check("目录不可写：节点照常返回原结果",
              o7.get("supervisor_directive", {}).get("target") == "ui_design")
        bad = asyncio.run(HV.wrap_review_expert(lambda s: _pass_out())(
            _base_state(chart_results=[{"chart_id": None, "code": 123}])))
        check("脏 chart_results 也不炸", bad.get("visual_review_passed") is True)

    finally:
        MA.LESSONS_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
