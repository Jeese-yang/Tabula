"""T01 验收：L1 事件 schema 扩字段 + 旧记录派生。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T01

覆盖（对应 教训wiki任务/T01_L1事件schema.md 的验收清单）：
  [1] 旧 14 条形态的记录 → derive_event_fields 映射正确，原对象未被修改
  [2] 新字段走 write_lesson 落盘并读回；判重命中 event_id 不变、count+1
  [3] 三处写侧不传新参数时，build_lesson_meta 输出与 T01 前逐键一致
  [4] retrieve_lessons 对同一批记录：带不带新字段，返回值逐条一致（约定 2）
  [5] outcome / 枚举校验：非法值置 None/unknown，不抛
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

# ★ 离线：关掉向量检索，且不让任何 load_dotenv 把真凭证带进来（约定 6）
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


# 与生产 14 条同形态的旧记录（字段照抄真实落盘，正文取真实模板句）
_PROFILE = {"row_count": 500, "column_count": 3, "columns": [
    {"name": "地区", "dtype": "object"}, {"name": "销售额", "dtype": "float64"},
    {"name": "订单编号", "dtype": "object"}]}


def _legacy_records() -> list[dict]:
    from v3.tools.lesson_meta import build_lesson_meta

    def meta(intent, stage, digest=""):
        m = build_lesson_meta(intent=intent, profile=_PROFILE, user_intent="看看各地区销售",
                              stage=stage, error_digest=digest)
        return m

    return [
        {"skill": "viz_category", "chart_type": "bar", "x_column": "订单编号",
         "y_column": "销售额", "lesson": "当生成 bar 图表时，不要选择 x_column='订单编号'",
         "thread_id": "t-a1", **meta("analysis", "chart_unrealizable")},
        {"skill": "ann_classification", "thread_id": "t-m1", "at": "2026-09-15 22:37:08",
         "lesson": "[binary_cls] 样本~500 特征~9 经 6 轮优化仍建模失败（f1_macro=0.490，不优于基线）。",
         **meta("mining", "train_verdict", "[unusable] imbalance")},
        {"skill": "ann_classification", "thread_id": "t-m2",
         "lesson": "[binary_cls] 样本~500 经 6 轮优化仍未达标，最终诊断 overfit；下次可优先尝试更强正则。",
         **meta("mining", "train_verdict", "[marginal] overfit")},
        {"skill": "ann_regression", "thread_id": "t-m3",
         "lesson": "[regression] 样本~2800 特征~10 用 [128, 256, 128]+adam+lr0.001 达标（r2=0.812）。",
         **meta("mining", "train_verdict", "")},
        {"skill": "script_codegen", "thread_id": "t-s1", "task": "按地区拆表",
         "lesson": "业务逻辑必须放在 main() 内部",
         **meta("script", "static_review")},
        {"skill": "script_codegen", "thread_id": "t-s2", "task": "去重",
         "lesson": "空表那遍要以非 0 退出", **meta("script", "sandbox_verify")},
        {"skill": "viz_trend", "lesson": "某种没见过的 stage", "thread_id": "t-x",
         **meta("analysis", "some_future_stage")},
    ]


def main() -> int:  # noqa: C901
    from v3.tools import lesson_meta as LM
    from v3.agents import memory_agent as MA
    from v3.tools.lesson_retrieval import retrieve_lessons

    print("=" * 60)
    print("T01：L1 事件 schema 扩字段 + 旧记录派生")
    print("=" * 60)

    tmp = Path(tempfile.mkdtemp(prefix="lw_t01_"))
    old_lessons_dir = MA.LESSONS_DIR
    try:
        # ========================================================
        print("\n[0] 常量与枚举")
        check("EVENT_FIELDS 字段名与任务文档一致",
              LM.EVENT_FIELDS == ("event_id", "decision_point", "kind", "scene",
                                  "action", "outcome", "evidence"))
        check("DECISION_POINTS 三个子系统齐全且与文档一致",
              LM.DECISION_POINTS == {
                  "analysis": ("planning", "ui_design", "codegen", "review"),
                  "mining": ("model_select", "planning", "train_codegen", "optimize", "review"),
                  "script": ("intake", "codegen", "review"),
    "general": ("tool_use",)})  # T13 加 general
        check("kind 枚举", LM.LESSON_KINDS == ("anti_pattern", "practice", "pitfall"))
        check("★ 新字段与 META_FIELDS 无交集（不改旧字段语义）",
              not set(LM.EVENT_FIELDS) & set(LM.META_FIELDS))

        # ========================================================
        print("\n[1] 旧记录派生")
        recs = _legacy_records()
        snapshot = copy.deepcopy(recs)
        derived = [LM.derive_event_fields(r) for r in recs]
        check("★ 原记录对象未被修改（返回副本、不写回）", recs == snapshot)
        exp = [("codegen", "anti_pattern"), ("planning", "anti_pattern"),
               ("planning", "anti_pattern"), ("planning", "practice"),
               ("codegen", "anti_pattern"), ("codegen", "anti_pattern"),
               ("unknown", None)]
        got = [(d["decision_point"], d["kind"]) for d in derived]
        check("★ decision_point / kind 映射与文档一致", got == exp, f"{got}")
        check("★★ mining『仍未达标』不被误判成 practice（'未达标'里含'达标'二字）",
              derived[2]["kind"] == "anti_pattern")
        check("mining 派生 outcome 留 None（无 before/after，只算弱证据）",
              all(d["outcome"] is None for d in derived[1:4]))
        check("派生后 EVENT_FIELDS 全齐", all(set(LM.EVENT_FIELDS) <= set(d) for d in derived))
        check("evidence 带 thread_id 与 legacy 来源",
              derived[0]["evidence"] == {"source": "legacy:chart_unrealizable",
                                         "thread_id": "t-a1"})
        again = [LM.derive_event_fields(r)["event_id"] for r in recs]
        check("★ 旧记录派生的 event_id 稳定（两次读得同一个值，可溯源）",
              again == [d["event_id"] for d in derived])
        check("旧记录派生的 event_id 互不相同",
              len({d["event_id"] for d in derived}) == len(derived))
        newer = {**recs[0], "decision_point": "review", "kind": "pitfall",
                 "event_id": "abc"}
        dn = LM.derive_event_fields(newer)
        check("新记录自带的字段优先，不被派生覆盖",
              (dn["decision_point"], dn["kind"], dn["event_id"]) == ("review", "pitfall", "abc"))

        # ========================================================
        print("\n[2] write_lesson 落盘 / 读回 / 判重")
        d2 = tmp / "w"
        ev_meta = LM.build_lesson_meta(
            intent="mining", profile=_PROFILE, user_intent="预测销售额", stage="optimize_round",
            decision_point="optimize", kind="practice",
            scene={"task_type": "regression", "n_samples": "1k-5k"},
            action={"category": "tier1_hparam", "detail": {"lr": 0.001}},
            outcome={"metric": "val_r2", "before": 0.42, "after": 0.61,
                     "direction": "higher", "effective": True},
            evidence={"source": "optimize_history", "thread_id": "t-w1"})
        rec = {"skill": "ann_regression", "lesson": "调低 lr 后 r2 提升", "thread_id": "t-w1",
               **ev_meta}
        p = LM.write_lesson(d2, "t01", rec)
        rows = list(LM.iter_lesson_records(d2))
        check("落盘 1 行", len(rows) == 1)
        r0 = rows[0]
        check("★ 新字段原样读回",
              r0["decision_point"] == "optimize" and r0["kind"] == "practice"
              and r0["scene"] == {"task_type": "regression", "n_samples": "1k-5k"}
              and r0["action"] == {"category": "tier1_hparam", "detail": {"lr": 0.001}}
              and r0["outcome"] == {"metric": "val_r2", "before": 0.42, "after": 0.61,
                                    "direction": "higher", "effective": True}
              and r0["evidence"] == {"source": "optimize_history", "thread_id": "t-w1"})
        eid = r0.get("event_id", "")
        check("event_id 是 32 位 hex（uuid4）", len(eid) == 32 and all(c in "0123456789abcdef" for c in eid))
        LM.write_lesson(d2, "t01", {**rec, "event_id": ""})   # 同一条再写
        rows = list(LM.iter_lesson_records(d2))
        check("★ 判重命中：仍 1 行、count=2、event_id 不变",
              len(rows) == 1 and rows[0]["count"] == 2 and rows[0]["event_id"] == eid,
              f"{[(r.get('count'), r.get('event_id')) for r in rows]}")
        LM.write_lesson(d2, "t01", {**rec, "lesson": "另一条教训"})
        rows = list(LM.iter_lesson_records(d2))
        check("不同教训追加新行、拿到新的 event_id",
              len(rows) == 2 and rows[1]["event_id"] != eid and len(rows[1]["event_id"]) == 32)
        LM.write_lesson(d2, "t01", {**rec, "lesson": "第三条", "event_id": "replay_1"})
        rows = list(LM.iter_lesson_records(d2))
        check("调用方自带 event_id（重放场景）时被尊重", rows[-1]["event_id"] == "replay_1")
        check("落盘路径仍是 <intent>/<schema_fp>.jsonl",
              p.parent.name == "mining" and p.name == f"{LM.schema_fingerprint(_PROFILE)}.jsonl")

        # ========================================================
        print("\n[3] 写侧不传新参数 → 输出与 T01 前逐键一致")
        legacy_keys = {"file_fingerprint", "schema_fingerprint", "table_shape",
                       "user_intent", "stage", "error_digest", "intent", "created_at"}
        m_plain = LM.build_lesson_meta(intent="script", profile=_PROFILE,
                                       user_intent="x", stage="static_review")
        check("★ 不传新参数时键集合与改动前完全一致", set(m_plain) == legacy_keys,
              f"多出 {set(m_plain) - legacy_keys}")
        d3 = tmp / "plain"
        LM.write_lesson(d3, "t01", {"skill": "script_codegen", "lesson": "x",
                                    "thread_id": "t", **m_plain})
        r3 = next(LM.iter_lesson_records(d3))
        r3.pop("_source", None)
        check("★ 落盘键 = 旧键 + event_id（除 event_id 外无新增）",
              set(r3) == legacy_keys | {"skill", "lesson", "thread_id", "dedupe_key",
                                        "count", "first_seen", "last_seen", "event_id"},
              f"{sorted(set(r3))}")
        # 三处真实写侧确实没传新参数（AST 看调用，不搜源码字符串）
        import ast
        import inspect
        from v3.ann_agents.agents import mining_memory
        from v3.script_agents.agents import script_memory
        from v3.analysis_agents.graph import analysis_gen_code_subagent
        bad = []
        for mod in (mining_memory, script_memory, analysis_gen_code_subagent):
            tree = ast.parse(inspect.getsource(mod))
            for n in ast.walk(tree):
                if (isinstance(n, ast.Call) and getattr(n.func, "id", "") == "build_lesson_meta"):
                    kws = {k.arg for k in n.keywords}
                    if kws & set(LM.EVENT_FIELDS):
                        bad.append((mod.__name__, kws & set(LM.EVENT_FIELDS)))
        check("三处现有写侧调用未传新参数（T01 不动写侧）", not bad, f"{bad}")

        # ========================================================
        print("\n[4] retrieve_lessons：新字段不改变检索结果（约定 2）")
        d4a, d4b = tmp / "ra", tmp / "rb"
        for r in _legacy_records():
            LM.write_lesson(d4a, "t01", r)
            # 同一批记录，但带上派生出的全部事件字段（模拟 T02 后的新记录）
            ev = LM.derive_event_fields(r)
            ev.pop("event_id")
            LM.write_lesson(d4b, "t01", ev)
        queries = [("viz_category", "analysis"), ("ann_classification", "mining"),
                   ("ann_regression", "mining"), ("script_codegen", "script"),
                   ("viz_trend", None), ("ann_classification", None)]
        diffs = []
        for stage, intent in queries:
            for prof in (None, _PROFILE):
                a = retrieve_lessons(stage, limit=5, profile=prof, intent=intent,
                                     user_intent="看看各地区销售", lesson_dir=d4a)
                b = retrieve_lessons(stage, limit=5, profile=prof, intent=intent,
                                     user_intent="看看各地区销售", lesson_dir=d4b)
                if a != b:
                    diffs.append((stage, intent, a, b))
        check("★★ 12 组查询：带/不带事件字段返回值逐条一致", not diffs, f"{diffs[:1]}")
        hit = retrieve_lessons("ann_classification", limit=5, intent="mining", lesson_dir=d4a)
        check("检索确实返回了内容（防两边都空的假绿）", len(hit) == 2, f"{hit}")
        # get_lessons_for_stage 走生产入口也一致（打桩 LESSONS_DIR 到临时目录）
        MA.LESSONS_DIR = d4a
        ga = MA.get_lessons_for_stage("ann_classification", limit=5, intent="mining")
        MA.LESSONS_DIR = d4b
        gb = MA.get_lessons_for_stage("ann_classification", limit=5, intent="mining")
        check("get_lessons_for_stage 两边一致", ga == gb and len(ga) >= 2, f"{ga} vs {gb}")

        # ========================================================
        print("\n[5] 校验：非法值置 None/unknown，不抛")
        o = LM.normalize_outcome({"metric": "f1", "before": "85%", "after": True,
                                  "direction": "up", "effective": "yes"})
        check("★ '85%' / bool 不当数值、direction/effective 非法置 None",
              o == {"metric": "f1", "before": None, "after": None,
                    "direction": None, "effective": None}, f"{o}")
        o2 = LM.normalize_outcome({"metric": "r2", "before": float("nan"), "after": 3,
                                   "direction": "lower", "effective": False})
        check("nan 置 None、int 转 float、合法值保留",
              o2 == {"metric": "r2", "before": None, "after": 3.0,
                     "direction": "lower", "effective": False}, f"{o2}")
        check("outcome 非 dict → None", LM.normalize_outcome("bad") is None)
        m_bad = LM.build_lesson_meta(intent="script", decision_point="optimize",
                                     kind="lesson", scene=[1], action="x", evidence=3)
        check("★ 跨子系统的 decision_point 记为 unknown（optimize 不属于 script）",
              m_bad["decision_point"] == "unknown")
        check("非法 kind / scene / action / evidence 全部置 None",
              m_bad["kind"] is None and m_bad["scene"] is None
              and m_bad["action"] is None and m_bad["evidence"] is None)
        m_act = LM.build_lesson_meta(intent="analysis", action={"category": "c", "detail": "x"})
        check("action.detail 非 dict 时置 {}", m_act["action"] == {"category": "c", "detail": {}})

    finally:
        MA.LESSONS_DIR = old_lessons_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
