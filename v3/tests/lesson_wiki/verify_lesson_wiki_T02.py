"""T02 验收：mining 写入点（optimize 每轮 + verdict）。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T02

  [1] scene 分档边界（499/500/2000/10000、10/50、不平衡占比）
  [2] 动作↔读数配对：事件 k = history[k-1] 的动作 → history[k] 的读数
  [3] 真跑 mining_memory 节点：3 轮（有效/无效/无基线）→ 1 verdict + 2 optimize，无基线不写
  [4] sklearn 模型：action.detail 是参数变更
  [5] 末条带动作（达标直连 memory）由 train_metrics 补出
  [6] classic 检索不受新事件影响（约定 2）
  [7] 目录不可写：节点照常返回，有 warning
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from v3.tests.ann_agents.verify_round_experience import completed_round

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


_PROFILE = {"row_count": 800, "column_count": 3, "columns": [
    {"name": "地区", "dtype": "object"}, {"name": "销售额", "dtype": "float64"},
    {"name": "是否退货", "dtype": "int64"}]}


def _hist(it, val, base, eff, actions, hp=None, diag="overfit", stage="plan"):
    return {"iteration": it, "stage": stage, "val_metric": val, "baseline_metric": base,
            "delta": (val - base) if base is not None else None, "effective": eff,
            "actions": actions, "hp_changes": hp or {}, "diagnosis": diag}


def _state(**over):
    """3 条 history：
       h0 首轮（无基线）→ 选 add_regularization
       h1 读数 0.71→0.76 有效 → 选 tune_lr
       h2 读数 0.76→0.74 无效 → 交付（无动作）
    期望事件：add_regularization 有效、tune_lr 无效；h0 本身无基线不写。"""
    st = {
        "thread_id": "t02-thread-0001", "task_type": "binary_cls", "model_kind": "ann",
        "user_raw": "帮我预测会不会退货", "user_intent": "（重写句，不该落盘）",
        "data_profile": _PROFILE,
        "mining_insight": {"n_samples": 800, "n_features": 12,
                           "class_balance": {"0": 0.8, "1": 0.2}, "target_column": "是否退货"},
        "selected_skills": ["ml_preprocessing", "ann_classification", "ml_optimization"],
        "training_plan": {"hidden_layers": [64, 32], "optimizer": "adam",
                          "learning_rate": 0.001, "model_kind": "ann"},
        "train_metrics": {"task_type": "binary_cls", "val_metric_final": 0.74},
        "best_metrics": {"task_type": "binary_cls", "val_metric_final": 0.76},
        "global_best": {"metric": 0.76, "verdict": {"passed": False, "diagnosis": "overfit",
                                                     "primary_metric_name": "f1_macro",
                                                     "primary_metric_value": 0.76}},
        "outer_review": {"passed": False, "diagnosis": "overfit",
                         "primary_metric_name": "f1_macro", "primary_metric_value": 0.74},
        "optimize_iteration": 2,
        "optimize_history": [
            _hist(0, 0.71, None, None, ["add_regularization"],
                  {"use_dropout": "False→True"}, diag="overfit"),
            _hist(1, 0.76, 0.71, True, ["tune_lr"], {"learning_rate": "0.001→0.0005"},
                  diag="overfit"),
            _hist(2, 0.74, 0.76, False, [], diag="overfit"),
        ],
    }
    st.update(over)
    if "training_rounds" not in over:
        plan = st["training_plan"]
        if st["model_kind"] == "random_forest":
            st["training_plan"] = {**plan, "max_depth": None}
            completed_round(st, 0, .6)
            st["training_plan"] = {**plan, "max_depth": 8}
            completed_round(st, 1, .66, parent=0, actions=["reduce_capacity"])
        else:
            st["training_plan"] = {**plan, "use_dropout": False}
            completed_round(st, 0, .71)
            st["training_plan"] = {**plan, "use_dropout": True}
            completed_round(st, 1, .76, parent=0, actions=["add_regularization"])
            st["training_plan"] = {**st["training_plan"], "learning_rate": .0005}
            completed_round(st, 2, .74, parent=1, actions=["tune_lr"])
        st["training_plan"] = plan
    return st


def _rows(d: Path):
    from v3.tools.lesson_meta import iter_lesson_records
    return list(iter_lesson_records(d))


def main() -> int:  # noqa: C901
    from v3.lesson_wiki.scenes import mining as SC
    from v3.lesson_wiki.harvest import mining as HV
    from v3.ann_agents.agents import mining_memory as MM
    from v3.agents import memory_agent as MA
    from v3.tools.lesson_retrieval import retrieve_lessons

    print("=" * 60)
    print("T02：mining 写入点（optimize 每轮 + verdict）")
    print("=" * 60)

    tmp = Path(tempfile.mkdtemp(prefix="lw_t02_"))
    old_cwd = os.getcwd()
    old_mm_dir, old_ma_dir = MM.LESSONS_DIR, MA.LESSONS_DIR
    try:
        # 节点会往 cwd 下写 output/<tid>/model 与 memory/entries —— 整个挪进临时目录
        os.chdir(tmp)

        # ====================================================
        print("\n[1] scene 分档边界")
        check("n: 499→<500 / 500→500-2k / 1999→500-2k / 2000→2k-10k / 10000→>10k",
              [SC.n_bucket(x) for x in (499, 500, 1999, 2000, 9999, 10000)]
              == ["<500", "500-2k", "500-2k", "2k-10k", "2k-10k", ">10k"])
        check("n: 0 / None / '800' / True → _（缺失不猜）",
              [SC.n_bucket(x) for x in (0, None, "800", True)] == ["_"] * 4)
        check("f: 9→<10 / 10→10-50 / 50→10-50 / 51→>50",
              [SC.f_bucket(x) for x in (9, 10, 50, 51)] == ["<10", "10-50", "10-50", ">50"])
        check("imbalance: 回归 na / 0.05 high / 0.1 mid / 0.29 mid / 0.3 balanced",
              [SC.imbalance_bucket("regression", None),
               SC.imbalance_bucket("binary_cls", {"0": 0.95, "1": 0.05}),
               SC.imbalance_bucket("binary_cls", {"0": 0.9, "1": 0.1}),
               SC.imbalance_bucket("binary_cls", {"0": 0.71, "1": 0.29}),
               SC.imbalance_bucket("binary_cls", {"0": 0.7, "1": 0.3})]
              == ["na", "high", "mid", "mid", "balanced"])
        check("imbalance: 计数形式也认（482:18 → high）",
              SC.imbalance_bucket("binary_cls", {"0": 482, "1": 18}) == "high")
        check("imbalance: 分类但缺占比 → _",
              SC.imbalance_bucket("multi_cls", None) == "_")
        sc = SC.scene_of(_state(), diagnosis="overfit")
        check("scene_of 字段齐全", sc == {"task_type": "binary_cls", "n_bucket": "500-2k",
                                       "f_bucket": "10-50", "imbalance": "mid",
                                       "model_kind": "ann", "diagnosis": "overfit"}, f"{sc}")

        # ====================================================
        print("\n[2] 动作↔读数配对")
        evs = HV.harvest_optimize_events(_state(), skill="ann_classification", min_delta=0.005)
        cats = [(e["action"]["category"], e["outcome"]["before"], e["outcome"]["after"],
                 e["kind"]) for e in evs]
        check("★★ add_regularization 配 0.71→0.76（有效），tune_lr 配 0.76→0.74（无效）",
              cats == [("hparam:add_regularization", 0.71, 0.76, "practice"),
                       ("hparam:tune_lr", 0.76, 0.74, "anti_pattern")], f"{cats}")
        check("★ 不是同条目配对（那会把 0.71 记到 add_regularization 头上）",
              all(e["outcome"]["after"] != 0.71 for e in evs))
        check("参数变更跟着动作走",
              evs[0]["action"]["detail"]["parameter_changes"] == {
                  "use_dropout": {"before": False, "after": True}})
        check("lesson 模板句带数值（不同轮次正文不同 → 判重不互吞）",
              len({e["lesson"] for e in evs}) == 2 and "0.710→0.760" in evs[0]["lesson"],
              f"{[e['lesson'] for e in evs]}")
        check("user_intent 落的是原话 user_raw（约定 8）",
              all(e["user_intent"] == "帮我预测会不会退货" for e in evs))
        check("decision_point=optimize / stage=optimize_round / intent=mining",
              all((e["decision_point"], e["stage"], e["intent"]) ==
                  ("optimize", "optimize_round", "mining") for e in evs))
        feat = HV.harvest_optimize_events(_state(training_rounds=[], optimize_history=[
            _hist(0, 0.7, None, None, ["tune_lr"]),
            _hist(1, 0.7, 0.7, False, ["escalate→feature"], stage="plan"),
            _hist(2, 0.78, 0.7, True, [], stage="feature")]),
            skill="ann_classification", min_delta=0.005)
        check("旧 history 缺执行证据，不写优化事件", feat == [])
        check("没有执行记录 → 0 条",
              HV.harvest_optimize_events(_state(training_rounds=[]), skill="x") == [])

        # ====================================================
        print("\n[3] 真跑 mining_memory 节点")
        d3 = tmp / "lessons3"
        MM.LESSONS_DIR = d3
        node = MM.create_mining_memory_node()
        out = node(_state())
        check("节点正常返回 memory_entry", isinstance(out, dict) and "memory_entry" in out)
        rows = _rows(d3)
        by_stage = {}
        for r in rows:
            by_stage.setdefault(r.get("stage"), []).append(r)
        check("★ 1 条 verdict + 2 条 optimize，无基线那轮不写",
              len(by_stage.get("train_verdict", [])) == 1
              and len(by_stage.get("optimize_round", [])) == 2, f"{ {k: len(v) for k, v in by_stage.items()} }")
        v = by_stage["train_verdict"][0]
        check("verdict 补上 decision_point=planning / kind=anti_pattern（未达标）",
              v.get("decision_point") == "planning" and v.get("kind") == "anti_pattern")
        check("verdict scene 带最终诊断", (v.get("scene") or {}).get("diagnosis") == "overfit")
        check("verdict action.category=config:ann 且带结构参数",
              (v.get("action") or {}).get("category") == "config:ann"
              and v["action"]["detail"].get("hidden_layers") == [64, 32])
        check("无常数基线（交付检查没跑出 dummy）→ verdict outcome=None，不伪造",
              v.get("outcome") is None)
        check("verdict 旧字段与原写法一致（skill/lesson/stage/error_digest）",
              v["skill"] == "ann_classification" and v["stage"] == "train_verdict"
              and v["error_digest"].startswith("[") and "未达标" in v["lesson"])
        check("所有新行都有 event_id", all(len(r.get("event_id", "")) == 32 for r in rows))
        node(_state())   # 同一任务再沉淀一次
        rows2 = _rows(d3)
        check("同一任务重复沉淀：判重命中，行数不变",
              len(rows2) == len(rows) and all(
                  r.get("count") == (1 if r["stage"] in ("optimize_round", "trajectory_snapshot") else 2)
                  for r in rows2))

        # verdict 有基线时的 outcome
        f = HV.verdict_event_fields(_state(), verdict={"passed": True, "diagnosis": "ok",
                                                       "primary_metric_name": "f1_macro"},
                                    metrics={"task_type": "binary_cls", "val_metric_final": 0.8},
                                    plan={"hidden_layers": [8]},
                                    delivery_checks={"baseline": {"dummy": 0.45}})
        check("有 dummy 基线 → outcome before=dummy after=最终指标 effective=True",
              f["outcome"] == {"metric": "f1_macro", "before": 0.45, "after": 0.8,
                               "direction": "higher", "effective": True}
              and f["kind"] == "practice", f"{f['outcome']}")

        # ====================================================
        print("\n[4] sklearn 模型")
        sk = _state(model_kind="random_forest",
                    selected_skills=["ml_preprocessing", "rf_classification"],
                    training_plan={"model_kind": "random_forest", "n_estimators": 200},
                    optimize_history=[
                        _hist(0, 0.6, None, None, ["add_regularization"],
                              {"max_depth": "None→8"}),
                        _hist(1, 0.66, 0.6, True, [])])
        d4 = tmp / "lessons4"
        MM.LESSONS_DIR = d4
        MM.create_mining_memory_node()(sk)
        opt = [r for r in _rows(d4) if r.get("stage") == "optimize_round"]
        check("sklearn 写出 1 条 optimize 事件", len(opt) == 1, f"{len(opt)}")
        check("★ action.detail.parameter_changes 包含 max_depth 起止值",
              opt and opt[0]["action"]["detail"]["parameter_changes"] == {
                  "max_depth": {"before": None, "after": 8}})
        check("sklearn 事件挂 rf 根 skill、scene.model_kind=random_forest",
              opt and opt[0]["skill"] == "rf_classification"
              and opt[0]["scene"]["model_kind"] == "random_forest")
        vk = [r for r in _rows(d4) if r.get("stage") == "train_verdict"]
        check("sklearn verdict action.category=config:random_forest",
              vk and vk[0]["action"]["category"] == "config:random_forest")

        # ====================================================
        print("\n[5] 末轮达标直连 memory 时使用执行记录")
        st5 = _state()
        st5["training_plan"] = st5["training_rounds"][-1]["training_plan"]
        completed_round(st5, 2, .83, parent=1, actions=["tune_lr"])
        e5 = HV.harvest_optimize_events(st5, skill="ann_classification", min_delta=0.005)
        check("★ 已执行末轮无须再次分派即可记录收益",
              [(e["action"]["category"], e["outcome"]["after"], e["kind"]) for e in e5]
              == [("hparam:add_regularization", 0.76, "practice"),
                  ("hparam:tune_lr", 0.83, "practice")], f"{[(e['action']['category'], e['outcome']) for e in e5]}")
        completed_round(st5, 2, .762, parent=1, actions=["tune_lr"])
        e5b = HV.harvest_optimize_events(st5, skill="ann_classification", min_delta=0.005)
        check("末轮微小提升不写成做法或陷阱",
              [e["action"]["category"] for e in e5b] == ["hparam:add_regularization"])

        # ====================================================
        print("\n[6] classic 检索不受新事件影响（约定 2）")
        d6a, d6b = tmp / "c_a", tmp / "c_b"
        MM.LESSONS_DIR = d6a
        MM.create_mining_memory_node()(_state(training_rounds=[]))   # 只有 verdict
        MM.LESSONS_DIR = d6b
        MM.create_mining_memory_node()(_state())                        # verdict + 2 事件
        q = dict(limit=5, intent="mining", profile=_PROFILE, user_intent="帮我预测会不会退货")
        ra = retrieve_lessons("ann_classification", lesson_dir=d6a, **q)
        rb = retrieve_lessons("ann_classification", lesson_dir=d6b, **q)
        check("★★ 带 optimize 事件的库，classic 检索结果与只有 verdict 时一致",
              ra == rb and len(ra) == 1, f"{ra} vs {rb}")
        MA.LESSONS_DIR = d6b
        check("get_lessons_for_stage 也看不到 optimize 事件",
              not any("第" in s and "轮，" in s
                      for s in MA.get_lessons_for_stage("ann_classification", limit=5,
                                                        intent="mining")))
        from v3.tools.lesson_meta import WIKI_ONLY_STAGES
        check("optimize_round 登记在 WIKI_ONLY_STAGES", "optimize_round" in WIKI_ONLY_STAGES)

        # ====================================================
        print("\n[7] 目录不可写")
        blocker = tmp / "not_a_dir"
        blocker.write_text("x")          # 同名文件占位 → mkdir 必失败
        MM.LESSONS_DIR = blocker
        from loguru import logger
        msgs: list[str] = []
        sink = logger.add(lambda m: msgs.append(str(m)), level="WARNING")
        try:
            out7 = MM.create_mining_memory_node()(_state())
        finally:
            logger.remove(sink)
        check("节点照常返回", isinstance(out7, dict) and "memory_entry" in out7)
        check("verdict 与 optimize 两处都有 warning",
              any("沉淀教训失败" in m for m in msgs)
              and any("optimize 事件沉淀失败" in m for m in msgs), f"{msgs[-3:]}")

    finally:
        os.chdir(old_cwd)
        MM.LESSONS_DIR, MA.LESSONS_DIR = old_mm_dir, old_ma_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
