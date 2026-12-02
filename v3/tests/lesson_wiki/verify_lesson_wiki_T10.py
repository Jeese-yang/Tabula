"""T10 验收：analysis / script 适配器 + 决策点接入（含评审清单开关）。离线（假 LLM），不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T10

  [1] 适配器：签名格式、旧记录派生（unrealizable / script 失败）、新旧同口径落同一签名
  [2] classic：planning / review prompt 逐字节不变，不发事件、不返回 lesson_injected；
      8 处调用加了 decision_point 等参数后 classic 结果不变
  [3] wiki：planning 注入 practice、codegen 只 anti_pattern 且限本 skill、review 只 pitfall
  [4] 评审清单开关：关（默认）→ review prompt 不变、不查阅；开 → 带固定前缀
  [5] 任务后反馈：analysis / script 注入后 hit 回写；生产图节点已包装；State 已声明
  [6] unrealizable 新写的记录带事件字段 + thread_id
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"
for _k in ("LESSON_ENGINE", "LESSON_REVIEW_CHECKLIST"):
    os.environ.pop(_k, None)
os.environ["LESSON_ENGINE"] = "classic"   # 2026-11-08 起默认 wiki；这里守的是 classic，要显式设

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


_PROFILE = {"row_count": 500, "column_count": 3, "file_name": "s.xlsx", "columns": [
    {"name": "日期", "dtype": "datetime64"}, {"name": "地区", "dtype": "object", "unique_count": 5},
    {"name": "销售额", "dtype": "float64"}]}
_INSIGHT = {"data_type": "销售", "key_dimensions": ["地区"], "key_metrics": ["销售额"],
            "time_column": "日期", "has_null_issue": False, "has_outlier_hint": False,
            "has_anomaly": False, "recommended_analyses": ["分类对比"],
            "requires_custom_layout": False}
_ASCENE = {"has_time": "yes", "cat_bucket": "1", "num_bucket": "1", "id_bucket": "0",
           "intent_cat": "comparison", "depth": "some"}


def _astate(**kw):
    st = {"thread_id": "t10-analysis-0001", "user_raw": "看各地区销售额对比",
          "user_intent": "各地区销售额对比", "data_profile": _PROFILE, "insight_report": _INSIGHT}
    st.update(kw)
    return st


def _sstate(**kw):
    st = {"thread_id": "t10-script-0001", "user_raw": "按地区汇总销售额",
          "data_profile": _PROFILE, "sheet_candidates": ["Sheet1"],
          "script_spec": {"output_shape": "summary", "required_columns": ["地区", "销售额"]}}
    st.update(kw)
    return st


def _aev(tid, *, dp, kind, cat, lesson, skill="analysis_x", scene=None, stage="t10"):
    from v3.tools.lesson_meta import build_lesson_meta
    m = build_lesson_meta(intent="analysis", profile=_PROFILE, user_intent="看各地区销售额对比",
                          stage=stage, decision_point=dp, kind=kind, scene=scene or _ASCENE,
                          action={"category": cat, "detail": {}},
                          evidence={"source": "t10", "thread_id": tid})
    return {"skill": skill, "thread_id": tid, "lesson": lesson, "chart_type": cat, **m}


def _sev(tid, *, dp, kind, cat, lesson):
    from v3.lesson_wiki.scenes.script import scene_of
    from v3.tools.lesson_meta import build_lesson_meta
    m = build_lesson_meta(intent="script", profile=_PROFILE, user_intent="按地区汇总销售额",
                          stage="t10", decision_point=dp, kind=kind, scene=scene_of(_sstate()),
                          action={"category": cat, "detail": {}},
                          evidence={"source": "t10", "thread_id": tid})
    return {"skill": "script_codegen", "thread_id": tid, "lesson": lesson, **m}


class _Capture:
    def __init__(self):
        self.events = []

    def __call__(self, ev):
        self.events.append(ev)

    def consulted(self):
        return [e for e in self.events if e.get("type") == "lessons_consulted"]


class _FakeLLM:
    def __init__(self, result):
        self.result, self.calls = result, []

    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        return self.result

    async def ainvoke(self, messages):
        self.calls.append(messages)
        return self.result


def _run_planning(state, cap):
    """跑 with_lessons(planning)；返回 (out, 发给 LLM 的用户 prompt)。"""
    from v3.analysis_agents.agents import planning_agent as PA
    from v3.lesson_wiki import consult as CO
    fake = _FakeLLM(PA.ExecutionPlanModel(need_cleaning=False, complexity="simple",
                                          stages=["analysis", "report"], planner_reasoning="r"))
    orig = (PA.ChatOpenAI, PA.get_stream_writer, CO._writer)
    PA.ChatOpenAI = lambda *a, **k: fake
    PA.get_stream_writer = lambda: cap
    CO._writer = lambda: cap
    try:
        node = CO.with_lessons(PA.create_planning_node("http://x", "k"), intent="analysis",
                               decision_point="planning", node="analysis_planning")
        out = node(state)
    finally:
        PA.ChatOpenAI, PA.get_stream_writer, CO._writer = orig
    return out, (fake.calls[0][1].content if fake.calls else None)


def _run_script_review(state, cap, *, gate_on: bool | None = None):
    from v3.lesson_wiki import consult as CO
    from v3.script_agents.agents import script_review as SR
    from v3.config import lesson_config
    fake = _FakeLLM(SR.ScriptReviewModel(passed=True, correctness="ok", fulfillment="ok", robustness="ok",
                                         issues=[], suggestion="", reasoning="ok"))
    orig = (SR.ChatOpenAI, SR.safe_stream_writer, CO._writer, SR.stream_think)

    async def _no_think(*a, **k):
        return None
    SR.ChatOpenAI = lambda *a, **k: fake
    SR.safe_stream_writer = lambda: cap
    SR.stream_think = _no_think
    CO._writer = lambda: cap
    try:
        node = CO.with_lessons(SR.create_script_review_node("http://x", "k"), intent="script",
                               decision_point="review", node="script_review",
                               gate=lambda s: lesson_config.review_checklist)
        out = asyncio.run(node(state))
    finally:
        SR.ChatOpenAI, SR.safe_stream_writer, CO._writer, SR.stream_think = orig
    return out, (fake.calls[0][1].content if fake.calls else None)


def _node_fn(graph, name):
    r = graph.builder.nodes[name].runnable
    return getattr(r, "func", None) or getattr(r, "afunc", None)


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import feedback as FB
    from v3.lesson_wiki import store as S
    from v3.lesson_wiki.adapter import get_adapter, registered_intents
    from v3.lesson_wiki.consult import BLOCK_KEY, INJECTED_KEY
    from v3.lesson_wiki.retrieval import REVIEW_PREFIX
    from v3.tools.lesson_meta import derive_event_fields, iter_lesson_records, write_lesson

    print("=" * 60)
    print("T10：analysis / script 适配器 + 决策点接入")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t10_"))
    old_dir = MA.LESSONS_DIR
    try:
        lessons = tmp / "memory" / "lessons"
        MA.LESSONS_DIR = lessons
        db = lessons.parent / S.DB_NAME

        # ====================================================
        print("\n[1] 适配器")
        check("三个子系统都注册了", registered_intents() == ("analysis", "general", "mining", "script"))
        aa, sa = get_adapter("analysis"), get_adapter("script")
        sig = aa.signature(_aev("x", dp="planning", kind="practice", cat="redo:planning", lesson="l"))
        check("★ analysis 签名格式与文档一致", sig ==
              "analysis|planning|comparison|time:yes|cat:1|mea:1|id:0|act:redo:planning", sig)
        legacy = derive_event_fields({"intent": "analysis", "stage": "chart_unrealizable",
                                      "skill": "viz_category", "chart_type": "bar",
                                      "user_intent": "看各地区销售额对比", "lesson": "x"})
        lsig = aa.signature(legacy)
        check("★ 旧 unrealizable：列段记 _、诉求照算、动作补 chart:<type>",
              lsig == "analysis|codegen|comparison|time:_|cat:_|mea:_|id:_|act:chart:bar", lsig)
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _unrealizable_event_kwargs
        new_kw = _unrealizable_event_kwargs("bar", _PROFILE, "看各地区销售额对比", "t")
        nsig = aa.signature({"intent": "analysis", **new_kw})
        check("新写的 unrealizable 与旧记录动作同口径（act 段一致）",
              nsig.rsplit("|", 1)[-1] == lsig.rsplit("|", 1)[-1] and nsig.startswith("analysis|codegen|"),
              nsig)
        ssig = sa.signature(_sev("x", dp="intake", kind="anti_pattern", cat="revise:split_key", lesson="l"))
        check("★ script 签名格式与文档一致",
              ssig == "script|intake|summary|sheets:1|id:no|date:no|act:revise:split_key", ssig)
        slegacy = sa.signature(derive_event_fields({"intent": "script", "stage": "static_review",
                                                    "skill": "script_codegen", "lesson": "x"}))
        check("旧 script 失败教训：场景记 _、动作 fail:<stage>",
              slegacy == "script|codegen|_|sheets:_|id:_|date:_|act:fail:static_review", slegacy)

        # ====================================================
        print("\n[2] classic：逐字节不变")
        from v3.analysis_agents.agents.planning_agent import _USER_TEMPLATE
        st = _astate()
        expect = _USER_TEMPLATE.format(
            file_name="s.xlsx", row_count=500, column_count=3, data_type="销售",
            key_dimensions=["地区"], key_metrics=["销售额"], time_column="日期",
            has_null_issue=False, has_outlier_hint=False, has_anomaly=False,
            recommended_analyses=["分类对比"], requires_custom_layout=False,
            user_intent="各地区销售额对比")
        cap = _Capture()
        out_c, prompt_c = _run_planning(st, cap)
        check("★★ planning prompt 与模板逐字节一致", prompt_c == expect)
        check("classic：不返回 lesson_injected、不发 lessons_consulted",
              INJECTED_KEY not in out_c and not cap.consulted() and BLOCK_KEY not in out_c)
        cap = _Capture()
        _, rprompt_c = _run_script_review(_sstate(), cap)
        os.environ["LESSON_REVIEW_CHECKLIST"] = "true"
        cap2 = _Capture()
        _, rprompt_c2 = _run_script_review(_sstate(), cap2)
        os.environ.pop("LESSON_REVIEW_CHECKLIST")
        check("★ classic 下即使清单开关开着，script_review prompt 也不变",
              rprompt_c == rprompt_c2 and "核查清单" not in (rprompt_c or "") and not cap2.consulted())

        # 8 处调用在 classic 下：加了 decision_point / scope_skill 后结果与不加时一致
        for r in (_aev("c1", dp="codegen", kind="anti_pattern", cat="chart:bar",
                       lesson="别用订单号做柱图分类轴", skill="viz_category", stage="chart_unrealizable"),
                  _sev("c2", dp="codegen", kind="anti_pattern", cat="fail:static_review",
                       lesson="脚本不要调用 os.system")):
            write_lesson(lessons, "c", r)
        base = [MA.get_lessons_for_stage("viz_category", limit=3, profile=_PROFILE, intent="analysis",
                                         user_intent="看各地区销售额对比"),
                MA.get_lessons_for_stage("script_codegen", limit=10, profile=_PROFILE, intent="script")]
        inj: list = []
        new = [MA.get_lessons_for_stage("viz_category", limit=3, profile=_PROFILE, intent="analysis",
                                        user_intent="看各地区销售额对比", decision_point="codegen",
                                        state=st, scope_skill=True, injected_out=inj),
               MA.get_lessons_for_stage("script_codegen", limit=10, profile=_PROFILE, intent="script",
                                        decision_point="codegen", state=_sstate(), injected_out=inj)]
        check("★★ classic：新参数不改变返回值", new == base and all(base), f"{base} / {new}")
        check("classic：injected_out 不被写", inj == [])
        check("classic 不建库", not db.exists())

        # ====================================================
        print("\n[3] wiki：各决策点注入正确子集")
        os.environ["LESSON_ENGINE"] = "wiki"
        hist = [
            _aev("h1", dp="planning", kind="practice", cat="redo:planning",
                 lesson="对比诉求先排对比视角再补趋势"),
            _aev("h2", dp="planning", kind="anti_pattern", cat="redo:ui_design",
                 lesson="对比诉求下只改排版没用"),
            _aev("h3", dp="codegen", kind="practice", cat="chart:line",
                 lesson="折线图按日期升序", skill="viz_trend"),
            _aev("h4", dp="codegen", kind="anti_pattern", cat="chart:pie",
                 lesson="饼图别超过八块", skill="viz_proportion"),
            _aev("h5", dp="review", kind="pitfall", cat="pitfall:duplicate_view",
                 lesson="核查各图列组合是否重复"),
            _aev("h6", dp="review", kind="anti_pattern", cat="x", lesson="评审里不该出现的反面经验"),
            _sev("h7", dp="intake", kind="anti_pattern", cat="revise:aggregation",
                 lesson="汇总类需求先确认分组维度"),
            _sev("h8", dp="review", kind="pitfall", cat="review_reject",
                 lesson="核查输出表是否保留了分组列"),
        ]
        for r in hist:
            write_lesson(lessons, "hist", r)
        C.rebuild(lesson_dir=lessons, db_path=db)

        cap = _Capture()
        out_w, prompt_w = _run_planning(_astate(), cap)
        check("★ planning prompt = 原模板 + 经验块（原文不改，只在末尾追加）",
              prompt_w.startswith(expect + "\n\n## 历史经验（经验知识库")
              and "对比诉求先排对比视角" in prompt_w, (prompt_w or "")[-300:])
        injw = out_w.get(INJECTED_KEY) or []
        check("planning 返回 lesson_injected（node=analysis_planning）",
              injw and all(x["node"] == "analysis_planning" for x in injw)
              and {x["kind"] for x in injw} <= {"practice", "anti_pattern"}, f"{injw}")
        ev = cap.consulted()
        check("planning 发 lessons_consulted（decision_point=planning）",
              ev and ev[0]["decision_point"] == "planning" and ev[0]["injected"])
        check("经验块不泄漏进节点返回值（不进 LangGraph state）", BLOCK_KEY not in out_w)

        inj = []
        cg = MA.get_lessons_for_stage("viz_proportion", limit=3, profile=_PROFILE, intent="analysis",
                                      decision_point="codegen", state=_astate(), scope_skill=True,
                                      injected_out=inj)
        check("★ codegen：只给 anti_pattern、只给本 skill 的模式",
              cg == ["避免：饼图别超过八块"], f"{cg}")
        check("codegen 注入记账（pattern_id + kind=anti_pattern）",
              len(inj) == 1 and inj[0]["kind"] == "anti_pattern", f"{inj}")
        cg2 = MA.get_lessons_for_stage("viz_trend_v2", limit=3, profile=_PROFILE, intent="analysis",
                                       decision_point="codegen", state=_astate(), scope_skill=True)
        # wiki 侧对 viz_trend 无 anti_pattern → 退回 classic（classic 按 skill 名读原文，那是设计行为）；
        # 要守的是"wiki 没把 practice 塞进写代码的 prompt"：wiki 出的条目都带 可优先：/避免： 前缀
        check("变体名按根名限 skill；本 skill 只有 practice → wiki 不给（退回 classic，无『可优先：』条目）",
              not any(x.startswith("可优先：") for x in cg2), f"{cg2}")
        cg3 = MA.get_lessons_for_stage("viz_category", limit=3, profile=_PROFILE, intent="analysis",
                                       decision_point="codegen", state=_astate(), scope_skill=True)
        check("限 skill：viz_category 只拿到自己的模式，读不到 viz_proportion 的",
              cg3 == ["避免：别用订单号做柱图分类轴"], f"{cg3}")

        from v3.lesson_wiki.consult import consult
        txt, inj_r = consult("analysis", "review", _astate(), node="review_expert", writer=None)
        check("★ review：只给 pitfall，带固定前缀『不能据此扣分』",
              "核查各图列组合是否重复" in txt and "评审里不该出现" not in txt
              and "不能据此扣分" in txt and REVIEW_PREFIX in txt, txt)
        check("review 注入记账只算 pitfall", [x["kind"] for x in inj_r] == ["pitfall"], f"{inj_r}")
        txt_i, _ = consult("script", "intake", _sstate(), node="script_intake", writer=None)
        check("script intake 注入", "汇总类需求先确认分组维度" in txt_i, txt_i)

        # ====================================================
        print("\n[4] 评审清单开关")
        cap = _Capture()
        out_off, rp_off = _run_script_review(_sstate(), cap)
        check("★★ 开关关闭（默认）：wiki 下 script_review prompt 与 classic 一致、不查阅",
              rp_off == rprompt_c and not cap.consulted() and INJECTED_KEY not in out_off)
        os.environ["LESSON_REVIEW_CHECKLIST"] = "1"
        cap = _Capture()
        out_on, rp_on = _run_script_review(_sstate(), cap)
        check("★ 开关打开：prompt = 原文 + 核查清单块（带前缀）",
              rp_on.startswith(rprompt_c + "\n\n## 核查清单") and "不能据此扣分" in rp_on
              and "核查输出表是否保留了分组列" in rp_on, (rp_on or "")[-300:])
        check("开关打开：返回 lesson_injected（pitfall）",
              [x["kind"] for x in out_on.get(INJECTED_KEY) or []] == ["pitfall"])
        os.environ.pop("LESSON_REVIEW_CHECKLIST")
        from v3.config import lesson_config
        check("默认关闭", lesson_config.review_checklist is False)
        os.environ["LESSON_REVIEW_CHECKLIST"] = "false"
        check("显式 false 为关闭", lesson_config.review_checklist is False)
        os.environ.pop("LESSON_REVIEW_CHECKLIST")

        # ====================================================
        print("\n[5] 任务后反馈 + 生产图挂接")
        tid = "t10-analysis-0001"
        st_end = _astate(thread_id=tid, **{INJECTED_KEY: injw})
        stat = FB.after_task(st_end, intent="analysis", lesson_dir=lessons, db_path=db)
        fbs = [r for r in iter_lesson_records(lessons, intent="analysis")
               if r.get("stage") == FB.FEEDBACK_STAGE and r.get("thread_id") == tid]
        check("analysis 任务后写 hit 反馈事件", stat["feedback"] == len(injw) and len(fbs) == len(injw),
              f"{stat}")
        with S.open_db(db) as conn:
            hits = [S.get_pattern(conn, x["pattern_id"])["stats"].get("hit_count", 0) for x in injw]
        check("被注入的模式 hit_count=1", hits and all(h == 1 for h in hits), f"{hits}")

        from v3.analysis_agents.graph import analysis_subagent as AS
        from v3.analysis_agents.state import SupervisorState
        from v3.script_agents.graph import script_graph as SG
        from v3.script_agents.state import ScriptState
        ga = AS.create_analysis_agent("http://x", "k", daytona_api_key="dk")
        q = {n: getattr(_node_fn(ga, n), "__qualname__", "") for n in ("planning", "review_expert", "memory")}
        check("analysis 生产图：planning / review_expert 经 with_lessons，memory 经 wrap_memory_node",
              "with_lessons" in q["planning"] and "with_lessons" in q["review_expert"]
              and "wrap_memory_node" in q["memory"], f"{q}")
        gs = SG.create_script_agent("http://x", "k", "dk")
        qs = {n: getattr(_node_fn(gs, n), "__qualname__", "")
              for n in ("script_intake", "script_review", "script_memory")}
        check("script 生产图：intake 经 with_lessons，review 外层仍是 T04 包装，memory 已包装",
              "with_lessons" in qs["script_intake"] and "wrap_script_review" in qs["script_review"]
              and "wrap_memory_node" in qs["script_memory"], f"{qs}")
        from v3.analysis_agents.agents.ui_design_agent import UIDesignState
        check("State 声明：SupervisorState / ScriptState 的 lesson_injected，UIDesignState 的 lesson_block",
              INJECTED_KEY in SupervisorState.__annotations__ and INJECTED_KEY in ScriptState.__annotations__
              and "lesson_block" in UIDesignState.__annotations__)

        # ====================================================
        print("\n[6] unrealizable 写侧")
        from v3.analysis_agents.graph import analysis_gen_code_subagent as GC
        os.environ["LESSON_ENGINE"] = "classic"
        GC_dir = tmp / "gc" / "lessons"
        orig_ld = MA.LESSONS_DIR
        MA.LESSONS_DIR = GC_dir
        try:
            GC._record_unrealizable_lesson({"chart_id": "c1", "chart_type": "bar", "x_column": "订单号",
                                            "y_column": "销售额", "skill_hint": "viz_category"},
                                           "订单号是标识符", _PROFILE, "看各地区销售额对比",
                                           thread_id="t10-gc")
            recs = list(iter_lesson_records(GC_dir, intent="analysis"))
        finally:
            MA.LESSONS_DIR = orig_ld
        r0 = recs[0] if recs else {}
        check("新记录带 decision_point / kind / scene / action / thread_id",
              r0.get("decision_point") == "codegen" and r0.get("kind") == "anti_pattern"
              and isinstance(r0.get("scene"), dict) and r0.get("thread_id") == "t10-gc"
              and r0.get("action", {}).get("category") == "chart:bar", f"{r0}")
        check("原有字段不变（lesson / skill / stage）",
              r0.get("stage") == "chart_unrealizable" and r0.get("skill") == "viz_category"
              and "订单号" in r0.get("lesson", ""))
    finally:
        MA.LESSONS_DIR = old_dir
        for k in ("LESSON_ENGINE", "LESSON_REVIEW_CHECKLIST"):
            os.environ.pop(k, None)
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {_passed} PASS / {_failed} FAIL")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
