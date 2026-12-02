"""线性 / 随机森林端到端自测（10-21）—— 用【真实 skill 模板代码】走完 训练→交付→注册→预测。

和 _e2e_selftest.py（ANN）同一思路：直接 exec ml_preprocessing.md + 各模型训练 skill 的参考代码，
配置头用真实的 build_sklearn_config_header（不手写），再走真实的 deliver_check → registry → predict。
另外验证 optimize 的 plan 覆写配置头真的改了模型参数、"空动作直接升级特征工程"。

跑法（仓库根）：
    PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.ann_predict._sk_e2e_selftest
不进沙箱，本地 sklearn，几秒。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

_PASS, _FAIL = [], []

_CLS_DATA = os.path.join("v3", "docs_开发日志", "test_classification.xlsx")
_REG_DATA = os.path.join("v3", "docs_开发日志", "test_regression.xlsx")
_NUM = ["数量", "单价", "客户年龄", "会员年限"]
_CAT = ["地区", "产品类别", "销售渠道"]


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _skill_code(name: str) -> str:
    from v3.agents.skill_loader import load_skill_from_md
    m = re.search(r"```python\n(.*?)\n```", load_skill_from_md(name), re.S)
    if not m:
        raise RuntimeError(f"{name}.md 里找不到 python 代码块")
    return m.group(1).replace("pd.read_csv(DATA_PATH)", "pd.read_excel(DATA_PATH)")


def _insight(task: str) -> dict:
    return {"task_type": task, "target_column": "销售额" if task == "regression" else "是否高价值订单",
            "numeric_features": _NUM, "categorical_features": _CAT, "n_samples": 400,
            "needs_preprocessing": True}


def _train(out: str, kind: str, task: str, plan: dict | None = None) -> tuple[str, dict]:
    from v3.ann_agents.sk_models import build_sklearn_plan, build_sklearn_config_header
    from v3.ann_agents.ml_models import train_skill_for
    ins = _insight(task)
    plan = plan or build_sklearn_plan(kind, ins)
    data = _REG_DATA if task == "regression" else _CLS_DATA
    os.makedirs(out, exist_ok=True)
    header = build_sklearn_config_header(plan, ins, data, out)
    ns: dict = {}
    exec(compile(header + "\n" + _skill_code("ml_preprocessing"), "prep", "exec"), ns)
    exec(compile(header + "\n" + _skill_code(train_skill_for(kind, task)), "train", "exec"), ns)
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        return out, json.load(f)


def _state(tid, kind, task, d, metrics, plan) -> dict:
    from v3.ann_agents.ml_models import train_skill_for
    metric_name = "r2" if task == "regression" else "f1_macro"
    return {
        "thread_id": tid, "task_type": task, "model_kind": kind,
        "train_metrics": metrics, "best_metrics": metrics,
        "model_artifacts": {"model_path": os.path.join(d, "model.joblib")},
        "outer_review": {"passed": True, "primary_metric_name": metric_name,
                         "primary_metric_value": metrics.get("val_metric_final", 0.0),
                         "threshold": 0.5, "diagnosis": "ok", "diagnosis_evidence": "自测"},
        "global_best": {}, "mining_insight": _insight(task), "training_plan": plan,
        "selected_skills": ["ml_preprocessing", train_skill_for(kind, task)],
        "optimize_iteration": 0, "diagnostic_charts": {},
    }


def test_chain(tmp: str, kind: str, task: str, idx: int) -> None:
    import pandas as pd
    from v3.ann_agents.sk_models import build_sklearn_plan
    label = f"{kind} / {task}"
    print(f"\n[{idx}] {label}")
    plan = build_sklearn_plan(kind, _insight(task))
    try:
        d, metrics = _train(os.path.join(tmp, f"m_{kind}_{task}"), kind, task, plan)
    except Exception as e:  # noqa: BLE001
        _check(f"真实 skill 训练可执行（{label}）", False, f"{type(e).__name__}: {e}")
        return
    files = set(os.listdir(d))
    _check("落盘 model.joblib / metrics.json / split_data.npz",
           {"model.joblib", "metrics.json", "split_data.npz"} <= files, str(sorted(files)))
    _check("没有 model.pth（不该走 torch）", "model.pth" not in files)
    _check("metrics 含 val_metric_final / train_metric_final / model_kind",
           all(k in metrics for k in ("val_metric_final", "train_metric_final"))
           and metrics.get("model_kind") == kind, str(list(metrics)))
    _check("诊断图 feature_importance.png", "feature_importance.png" in files)
    _check("产物文件名都在 sandbox_train 取回清单里",
           _all_fetched(files), str(sorted(files)))

    # 静态内评审：真实 skill 代码应当一次通过
    from v3.ann_agents.sk_models import check_sklearn_training
    from v3.ann_agents.ml_models import train_skill_for
    issues = check_sklearn_training(_skill_code(train_skill_for(kind, task)), plan)
    _check("真实 skill 代码过 sklearn 内评审", not issues, str(issues))

    # 交付前检查（真实 deliver_check：冒烟走真实推理路径）
    from v3.ann_agents.agents.deliver_check import run_delivery_checks
    st = _state(f"sk{idx}", kind, task, d, metrics, plan)
    checks = run_delivery_checks(st["model_artifacts"], st, metrics, st["outer_review"], "usable")
    smoke = checks.get("smoke") or {}
    _check("冒烟通过（本地重算指标 == 训练记录）", smoke.get("passed") is True,
           f"{smoke.get('reason')} 重算={smoke.get('recomputed')} 记录={smoke.get('reported')}")
    _check("指标吻合到 1e-4", smoke.get("diff") is not None and smoke["diff"] < 1e-4, f"diff={smoke.get('diff')}")
    base = checks.get("baseline") or {}
    if kind == "linear":
        _check("线性模型不和线性基线比", base.get("linear") is None and base.get("dummy") is not None, str(base))
    else:
        _check("随机森林有线性基线对比", base.get("linear") is not None, str(base))
    _check("基线结论用本模型的名字（不写 ANN）", "ANN" not in (base.get("note") or ""), base.get("note", ""))
    rec = checks.get("registered")
    _check("已登记进注册表", rec is not None)
    if not rec:
        return
    _check("注册表记 model_kind", rec.get("model_kind") == kind, str(rec.get("model_kind")))
    from v3.ann_predict.registry import list_models
    _check("list_models 认 model.joblib 为存活", any(m["model_id"] == rec["model_id"] for m in list_models()))

    # 预测（真实 validate + load_bundle + predict）
    from v3.ann_predict.inference import load_bundle, predict
    from v3.ann_predict.validate import validate_input
    src = _REG_DATA if task == "regression" else _CLS_DATA
    target = _insight(task)["target_column"]
    new_df = pd.read_excel(src).drop(columns=[target]).head(30)
    v = validate_input(new_df, rec)
    _check("新数据校验通过", v["ok"], str([i["message"] for i in v["issues"] if i["level"] == "hard"]))
    bundle = load_bundle(d, task_type=task)
    _check("load_bundle 走 sklearn 分支", bundle["arch"].get("format") == "sklearn", str(bundle["arch"]))
    res = predict(new_df, bundle, rec)
    _check("预测行数正确", len(res["values"]) == 30, str(len(res["values"])))
    if task == "regression":
        vals = np.asarray(res["values"], dtype=float)
        truth = pd.read_excel(src)[target].head(30).to_numpy(dtype=float)
        ratio = float(vals.mean() / truth.mean()) if truth.mean() else 0.0
        _check("回归预测已反标准化（与真实同量级 0.2~5 倍）", 0.2 < ratio < 5.0,
               f"预测均值={vals.mean():.1f} 真实均值={truth.mean():.1f}")
    else:
        _check("分类标签已反映射为原始标签名",
               res["labels"] is not None and all(str(l) in ("0", "1") for l in res["labels"]),
               str(res.get("labels", [])[:5]))
        _c = res.get("confidence")
        conf = np.asarray([] if _c is None else _c, dtype=float)
        _check("置信度来自 predict_proba（在 (0,1]、不被二次 softmax 压平）",
               conf.size == 30 and conf.min() > 0 and conf.max() <= 1 and conf.max() > 0.55,
               f"min={conf.min() if conf.size else None} max={conf.max() if conf.size else None}")

    # 优化：plan 覆写 → 配置头 → 真实重训，参数真的变了
    from v3.ann_agents.sk_models import apply_sklearn_directive
    act = "add_regularization"
    p2 = apply_sklearn_directive(plan, [act])
    _check(f"{act} 改了参数", p2 != plan and p2["planner_reasoning"] != plan["planner_reasoning"],
           f"{plan} → {p2}")
    try:
        d2, m2 = _train(os.path.join(tmp, f"m_{kind}_{task}_opt"), kind, task, p2)
        import joblib
        est = joblib.load(os.path.join(d2, "model.joblib"))
        params = est.get_params()
        if kind == "linear" and task == "regression":
            ok = type(est).__name__ == "Ridge" and params["alpha"] == p2["alpha"]
        elif kind == "linear":
            ok = params["C"] == p2["C"]
        else:
            ok = params["min_samples_leaf"] == p2["min_samples_leaf"] and params["max_features"] == p2["max_features"]
        _check("覆写后的参数真进了模型（配置头 → skill）", ok, str({k: params.get(k) for k in
                                                         ("alpha", "C", "min_samples_leaf", "max_features")}))
    except Exception as e:  # noqa: BLE001
        _check("覆写后重训可执行", False, f"{type(e).__name__}: {e}")


def _all_fetched(files: set) -> bool:
    from v3.ann_agents.agents.sandbox_train import _ARTIFACT_FILES, _CHART_FILES
    wanted = {f for f in files if f.endswith((".joblib", ".json", ".npz", ".pkl", ".png"))}
    return wanted <= set(_ARTIFACT_FILES) | set(_CHART_FILES)


def test_dispatch_escalation() -> None:
    """线性模型欠拟合：诊断给 add_capacity（不在白名单）→ 不白训，直接升级特征工程。"""
    print("\n[dispatch] 空动作直接升级特征工程")
    from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node
    import v3.ann_agents.agents.optimize_dispatch as OD
    OD.get_stream_writer = lambda: (lambda *_a, **_k: None)
    node = create_optimize_dispatch_node()
    base = {"model_kind": "linear", "task_type": "regression",
            "training_plan": {"task_type": "regression", "model_kind": "linear", "alpha": 0.0},
            "train_metrics": {"task_type": "regression", "r2": 0.2, "val_metric_final": 0.2,
                              "train_metric_final": 0.22},
            "model_artifacts": {}, "optimize_directive": {"recommended_actions": ["add_capacity"],
                                                           "reason": "欠拟合"},
            "diagnosis": "underfit", "optimize_iteration": 0, "global_iteration": 0,
            "no_improve": 0, "feature_attempts": 0, "optimize_history": []}
    out = node(dict(base))
    _check("线性欠拟合 → 直接去特征工程（不等 patience 轮）",
           out.get("retrain_target") == "preprocessing_codegen" and out.get("in_feature_stage") is True,
           str({k: out.get(k) for k in ("retrain_target", "in_feature_stage", "should_retrain")}))
    out2 = node({**base, "feature_attempts": 99})
    _check("特征工程也用尽 → 交付", out2.get("should_retrain") is False, str(out2.get("should_retrain")))
    # 线性过拟合：add_regularization 在白名单 → 正常 plan 覆写
    out3 = node({**base, "optimize_directive": {"recommended_actions": ["add_regularization", "reduce_capacity"],
                                                "reason": "过拟合"}})
    _check("线性过拟合 → plan 覆写（加正则）", out3.get("retrain_target") == "train_codegen"
           and out3["training_plan"].get("alpha", 0) > 0, str(out3.get("training_plan")))
    # ANN 不受影响：同样诊断给不在白名单的动作 → 仍走 tune_lr 兜底
    out4 = node({**base, "model_kind": None, "training_plan": {"task_type": "regression", "learning_rate": 0.001,
                                                               "hidden_layers": [64], "activation": "relu",
                                                               "batch_size": 32, "num_epochs": 10},
                 "optimize_directive": {"recommended_actions": ["reduce_regularization"], "reason": "x"}})
    _check("ANN 行为不变（无可用动作 → tune_lr 兜底重训）", out4.get("retrain_target") == "train_codegen",
           str(out4.get("retrain_target")))


def main() -> int:
    for p in (_CLS_DATA, _REG_DATA):
        if not os.path.isfile(p):
            print(f"缺测试数据 {p}")
            return 1
    tmp = tempfile.mkdtemp(prefix="sk_e2e_")
    import v3.ann_predict.registry as reg
    saved = (reg.MODELS_DIR, reg.REGISTRY_FILE)
    reg.MODELS_DIR = Path(tmp) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        i = 0
        for kind in ("linear", "random_forest"):
            for task in ("regression", "binary_cls"):
                i += 1
                test_chain(tmp, kind, task, i)
        test_dispatch_escalation()
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = saved
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + "=" * 66)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    for f in _FAIL:
        print("  -", f)
    print("=" * 66)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
