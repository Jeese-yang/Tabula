"""交付路径自测 —— 验证 mining_memory 的交付前验证链在真实 state 下端到端可用。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_agents.agents._deliver_selftest

与 ann_predict/_selftest.py 的分工：
- 那个验证【推理内核本身】（反演/重建/冒烟/校验/注册表）。
- 这个验证【训练侧交付链的接线】：.best 恢复顺序、arch 落盘、报告渲染、
  注册表登记、以及"冒烟不通过就不登记"这条准入。

关键测点是【顺序】：先 .best 恢复、再验证、最后写报告。顺序错了会验错对象
（拿最后一轮的权重去验最优轮的指标），且报告里没有验证结论。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile

import numpy as np

_PASS, _FAIL = [], []


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _fake_state(thread_id: str, artifacts: dict, metrics: dict,
                task_type: str = "multi_cls") -> dict:
    """构造一个最小可用的 MiningState（只含交付路径读到的字段）。"""
    return {
        "thread_id": thread_id,
        "task_type": task_type,
        "train_metrics": metrics,
        "best_metrics": metrics,
        "model_artifacts": artifacts,
        "best_artifacts": artifacts,
        "outer_review": {
            "passed": True, "primary_metric_name": "f1_macro",
            "primary_metric_value": metrics.get("val_metric_final", 0.0),
            "threshold": 0.8, "diagnosis": "ok", "diagnosis_evidence": "达标",
        },
        "global_best": {},
        "mining_insight": {
            "target_column": "客户等级",
            "numeric_features": ["年龄", "月消费", "注册时长"],
            "categorical_features": ["城市"],
            "n_samples": 300, "n_features": 6,
        },
        "training_plan": {
            "hidden_layers": [16, 8], "activation": "relu", "optimizer": "adam",
            "learning_rate": 0.001, "loss_function": "cross_entropy",
            "use_dropout": True, "dropout_p": 0.2, "use_batchnorm": True,
            "weight_decay": 0.0,
        },
        "selected_skills": ["ml_preprocessing", "ann_classification"],
        "optimize_iteration": 2,
        "diagnostic_charts": {},
    }


def test_delivery_chain(tmp: str) -> None:
    """完整交付链：.best 恢复 → arch 落盘 → 冒烟 → 基线 → 注册 → 报告。"""
    from v3.ann_predict._selftest import _make_artifacts
    import v3.ann_predict.registry as reg
    from pathlib import Path
    from v3.ann_agents.agents.deliver_check import run_delivery_checks
    from v3.ann_agents.agents.mining_memory import _restore_best_artifacts

    print("\n[1] 完整交付链（含 .best 恢复顺序）")
    tid = "deliver1"
    d = os.path.join(tmp, "output", tid, "model")
    info = _make_artifacts(d, "multi_cls", [16, 8], True, 0.2)

    # ---- 模拟优化循环的真实状况：最优轮冻结了 .best，之后又跑了一轮更差的覆盖正式名 ----
    # 这正是 .best 机制存在的原因（见 optimize_dispatch._backup_best_artifacts）。
    best_metrics = json.load(open(os.path.join(d, "metrics.json"), encoding="utf-8"))
    for fn in ("model.pth", "scaler.pkl", "metrics.json", "feature_cols.json",
               "label_map.json", "split_data.npz"):
        p = os.path.join(d, fn)
        if os.path.exists(p):
            shutil.copy2(p, p + ".best")        # 冻结最优轮
    # 用"更差的一轮"覆盖正式名的 metrics.json（模拟后续非最优轮）
    worse = dict(best_metrics)
    worse["val_metric_final"] = 0.11
    worse["f1_macro"] = 0.11
    with open(os.path.join(d, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(worse, f)

    artifacts = {
        "model_path": os.path.join(d, "model.pth.best"),
        "scaler_path": os.path.join(d, "scaler.pkl.best"),
        "metrics_path": os.path.join(d, "metrics.json.best"),
        "feature_cols_path": os.path.join(d, "feature_cols.json.best"),
        "label_map_path": os.path.join(d, "label_map.json.best"),
        "split_data_path": os.path.join(d, "split_data.npz.best"),
    }

    # ---- 步骤1：恢复 .best（必须在验证之前）----
    artifacts = _restore_best_artifacts(artifacts, d, tid)
    _check("恢复后 artifacts 指向正式名",
           all(not v.endswith(".best") for v in artifacts.values()),
           str(artifacts))
    restored = json.load(open(os.path.join(d, "metrics.json"), encoding="utf-8"))
    _check("正式名的 metrics.json 已被最优轮覆盖回来",
           abs(restored["val_metric_final"] - best_metrics["val_metric_final"]) < 1e-9,
           f"得到 {restored['val_metric_final']}，期望 {best_metrics['val_metric_final']}")

    # ---- 步骤2：交付前验证 ----
    reg_dir, reg_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        state = _fake_state(tid, artifacts, restored)
        checks = run_delivery_checks(artifacts, state, restored,
                                     state["outer_review"], "usable")

        _check("arch 已反演并落盘",
               checks["arch"] is not None
               and os.path.isfile(os.path.join(d, "model_arch.json")),
               str(checks.get("arch")))
        _check("arch 结构与真实一致",
               checks["arch"]["hidden_layers"] == [16, 8]
               and checks["arch"]["in_dim"] == info["in_dim"]
               and checks["arch"]["use_batchnorm"] is True
               and checks["arch"]["has_dropout"] is True,
               str(checks["arch"]))
        _check("model_def_path 不再是空字符串（历史空洞已补）",
               bool(artifacts.get("model_def_path")),
               f"model_def_path={artifacts.get('model_def_path')!r}")

        smoke = checks["smoke"]
        _check("冒烟测试通过", smoke["passed"], smoke.get("reason", ""))
        _check("冒烟比对的是恢复后的最优指标",
               smoke["diff"] is not None and smoke["diff"] < 1e-4,
               f"diff={smoke.get('diff')} 重算={smoke.get('recomputed')} "
               f"记录={smoke.get('reported')}")

        base = checks["baseline"]
        _check("基线对比有结果",
               base is not None and base.get("linear") is not None, str(base))

        r = checks["registered"]
        _check("已登记进注册表", r is not None and r["model_id"] == "ann_deliver1", str(r))
        _check("注册表记了原始列（非 one-hot 列）",
               r["raw_input_columns"] == ["年龄", "月消费", "注册时长", "城市"],
               str(r.get("raw_input_columns")))
        _check("注册表带上了 feature_cols（校验/漂移检测依赖）",
               bool(r.get("feature_cols")), str(r.get("feature_cols")))

        # ---- 步骤3：报告含验证结论 ----
        from v3.ann_agents.agents.mining_memory import _write_report
        path = _write_report(d, state, restored, state["outer_review"], checks)
        text = open(path, encoding="utf-8").read()
        _check("报告含交付前验证段落", "交付前验证" in text, text[:200])
        _check("报告含基线对比段落", "基线对比" in text, "")
        _check("报告写明已登记为可预测模型", "ann_deliver1" in text, "")
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = reg_dir, reg_file


def test_smoke_fail_blocks_registry(tmp: str) -> None:
    """★ 关键准入：冒烟不通过 → 不登记 + 报告标红。

    这是"宁可不推荐，也不推荐坏模型"的落地点。用激活错配制造一个
    "指标达标但模型实际不可推理"的场景 —— 正是过去会静默交付的情形。
    """
    from v3.ann_predict._selftest import _make_artifacts
    import v3.ann_predict.registry as reg
    from pathlib import Path
    from v3.ann_agents.agents.deliver_check import format_for_report, run_delivery_checks

    print("\n[2] 冒烟不通过 → 拒绝登记（宁可不推荐也不推荐坏模型）")
    tid = "badmodel"
    d = os.path.join(tmp, "output", tid, "model")
    _make_artifacts(d, "multi_cls", [24, 16], True, 0.0, act="tanh")
    metrics = json.load(open(os.path.join(d, "metrics.json"), encoding="utf-8"))
    artifacts = {"model_path": os.path.join(d, "model.pth")}

    reg_dir, reg_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "models2"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        state = _fake_state(tid, artifacts, metrics)
        state["training_plan"]["activation"] = "relu"   # 训的是 tanh → 错配
        checks = run_delivery_checks(artifacts, state, metrics,
                                     state["outer_review"], "usable")
        _check("激活错配 → 冒烟不通过", not checks["smoke"]["passed"],
               checks["smoke"].get("reason", ""))
        _check("冒烟不通过 → 拒绝登记", checks["registered"] is None,
               str(checks.get("registered")))
        _check("注册表里查不到这个模型",
               all(m["model_id"] != "ann_badmodel" for m in reg.list_models()), "")
        lines = "\n".join(format_for_report(checks))
        _check("报告明确标注推理复核未通过", "推理复核未通过" in lines, lines[:300])
        _check("报告提示不会登记为可预测模型", "不会将它登记" in lines, lines[:300])
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = reg_dir, reg_file


def test_missing_npz_graceful(tmp: str) -> None:
    """缺 split_data.npz（老模型/预处理跳过）时应优雅降级，不崩、不误登记。"""
    from v3.ann_predict._selftest import _make_artifacts
    import v3.ann_predict.registry as reg
    from pathlib import Path
    from v3.ann_agents.agents.deliver_check import run_delivery_checks

    print("\n[3] 缺 split_data.npz → 优雅降级")
    tid = "nonpz"
    d = os.path.join(tmp, "output", tid, "model")
    _make_artifacts(d, "multi_cls", [16], False, 0.0)
    os.remove(os.path.join(d, "split_data.npz"))
    metrics = json.load(open(os.path.join(d, "metrics.json"), encoding="utf-8"))
    artifacts = {"model_path": os.path.join(d, "model.pth")}

    reg_dir, reg_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "models3"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        state = _fake_state(tid, artifacts, metrics)
        checks = run_delivery_checks(artifacts, state, metrics,
                                     state["outer_review"], "usable")
        _check("arch 仍能反演（不依赖 npz）", checks["arch"] is not None, "")
        _check("冒烟未通过但不抛异常", checks["smoke"]["passed"] is False
               and "split_data" in checks["smoke"]["reason"],
               checks["smoke"].get("reason", ""))
        _check("缺 npz → 不登记（无法验证就不推荐）",
               checks["registered"] is None, str(checks.get("registered")))
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = reg_dir, reg_file


def test_backup_keys_invariant() -> None:
    """★ 不变量：备份链引用的每个 key 都必须真的被 sandbox_train 产出。

    这条测的是【历史 bug 的成因本身】：_BACKUP_KEYS 里原本写着 target_scaler_path，
    但 sandbox_train 的 key 映射表从没产出过它 —— 备份/恢复一直空转，且不报任何错。
    key 名对不上造成的静默失效比报错难发现得多，所以固化成不变量守住。
    """
    from v3.ann_agents.agents.optimize_dispatch import _BACKUP_KEYS
    from v3.ann_agents.agents.sandbox_train import _ARTIFACT_FILES, _ARTIFACT_KEYS

    print("\n[5] 不变量：备份链 key 必须真实产出")
    produced = set(_ARTIFACT_KEYS.values())
    orphan = [k for k in _BACKUP_KEYS if k not in produced]
    _check("_BACKUP_KEYS 无孤儿 key（否则备份静默空转）", not orphan,
           f"这些 key 从不被产出: {orphan}")

    unmapped = [f for f in _ARTIFACT_FILES if f not in _ARTIFACT_KEYS]
    _check("每个下载的产物文件都有 key 映射（否则下游拿不到句柄）", not unmapped,
           f"这些文件下载了但没 key: {unmapped}")

    # split_data.npz 必须在备份链里：交付的最优模型可能来自 plan 轮，而特征工程轮
    # 会重跑预处理换掉 npz（切分/维度都变），冒烟测试拿新数据测老模型必然失败。
    _check("split_data_path 在备份链中（防特征工程轮换掉切分）",
           "split_data_path" in _BACKUP_KEYS, str(_BACKUP_KEYS))


def test_no_model_graceful(tmp: str) -> None:
    """完全没有 model.pth（训练崩了）时不应抛异常。"""
    from v3.ann_agents.agents.deliver_check import run_delivery_checks
    print("\n[4] 无 model.pth → 不崩")
    checks = run_delivery_checks({}, _fake_state("none", {}, {}), {}, {}, "unusable")
    _check("无权重时优雅返回", checks["smoke"] is not None
           and not checks["smoke"]["passed"], str(checks))
    _check("无权重时不登记", checks["registered"] is None, str(checks))


def main() -> int:
    print("=" * 66)
    print("交付路径自测（训练侧 → 预测侧接线）")
    print("=" * 66)
    tmp = tempfile.mkdtemp(prefix="deliver_selftest_")
    try:
        test_delivery_chain(tmp)
        test_smoke_fail_blocks_registry(tmp)
        test_missing_npz_graceful(tmp)
        test_no_model_graceful(tmp)
        test_backup_keys_invariant()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 66)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 66)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
