"""ann_predict 自测 —— 端到端验证反演/重建/推理/冒烟测试/基线/校验/注册表。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_predict._selftest

为什么需要这个：本子系统的核心风险是"本地重建的网络与 skill 模板训出来的权重对不上"。
所以自测的关键设计是 —— 用【与 skill 模板完全相同的写法】搭网络、训几步、落盘，
再走一遍真实的 load_bundle/smoke_test 路径。这样才能真的验证 arch 契约，
而不是自己造一个 arch 再用自己的 builder 加载（那是自证）。

覆盖 4 种结构组合（BN×Dropout）+ 分类/回归 + 键名不匹配兜底 + 激活错配检出。
"""
from __future__ import annotations

import json
import os
import pickle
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


# ============================================================
# 造一个"与 skill 模板同构"的模型并落盘（模拟沙箱训练的产出）
# ============================================================

def _build_like_skill(in_dim: int, hidden: list[int], out_dim: int,
                      use_bn: bool, p_drop: float, act: str = "relu"):
    """★ 完全照抄 skills/ann_classification.md 的 ANNClassifier 写法。

    这是自测的价值所在：如果 skill 模板的堆叠顺序与 build_model 不一致，
    这里就会暴露（strict 加载失败或指标不符）。
    """
    import torch.nn as nn

    class ANNClassifier(nn.Module):
        def __init__(self, in_d, hid, out_d, pd_, ubn):
            super().__init__()
            layers, prev = [], in_d
            for h in hid:
                layers.append(nn.Linear(prev, h))
                if ubn:
                    layers.append(nn.BatchNorm1d(h))
                layers.append(nn.ReLU() if act == "relu" else nn.Tanh())
                if pd_ > 0:
                    layers.append(nn.Dropout(pd_))
                prev = h
            layers.append(nn.Linear(prev, out_d))
            self.net = nn.Sequential(*layers)

        def forward(self, x):
            return self.net(x)

    return ANNClassifier(in_dim, hidden, out_dim, p_drop, use_bn)


def _make_artifacts(d: str, task_type: str, hidden: list[int], use_bn: bool,
                    p_drop: float, act: str = "relu", n: int = 300,
                    in_dim: int = 6, n_classes: int = 3,
                    member_name: str = "net") -> dict:
    """训一个小模型并落盘全套 artifacts，返回 {metric_name, val_metric}。

    刻意跑几步真训练（而非随机权重）：随机权重下 f1 会退化成常数，
    掩盖指标比对的敏感性；训过的模型指标才有区分度。
    """
    import torch
    import torch.nn as nn
    from sklearn.metrics import f1_score, r2_score
    from sklearn.preprocessing import StandardScaler

    os.makedirs(d, exist_ok=True)
    rng = np.random.default_rng(0)
    is_reg = task_type == "regression"

    X = rng.normal(size=(n, in_dim)).astype(np.float32)
    w = rng.normal(size=(in_dim,))
    if is_reg:
        y = (X @ w * 1000 + 50000 + rng.normal(scale=100, size=n)).astype(np.float32)
        out_dim = 1
    else:
        logits = X @ rng.normal(size=(in_dim, n_classes))
        y = logits.argmax(axis=1).astype(np.int64)
        out_dim = n_classes

    # 切分 + 标准化（模拟 ml_preprocessing）
    cut = int(n * 0.8)
    X_tr_raw, X_va_raw = X[:cut], X[cut:]
    y_tr, y_va = y[:cut], y[cut:]
    scaler = StandardScaler()
    X_tr = scaler.fit_transform(X_tr_raw).astype(np.float32)
    X_va = scaler.transform(X_va_raw).astype(np.float32)

    target_scaler = None
    if is_reg:
        target_scaler = StandardScaler()
        y_tr = target_scaler.fit_transform(y_tr.reshape(-1, 1)).ravel().astype(np.float32)
        y_va = target_scaler.transform(y_va.reshape(-1, 1)).ravel().astype(np.float32)

    torch.manual_seed(0)
    model = _build_like_skill(in_dim, hidden, out_dim, use_bn, p_drop, act)

    crit = nn.MSELoss() if is_reg else nn.CrossEntropyLoss()
    opt = torch.optim.Adam(model.parameters(), lr=1e-2)
    xb = torch.from_numpy(X_tr)
    yb = torch.from_numpy(y_tr if is_reg else y_tr).float() if is_reg \
        else torch.from_numpy(y_tr)
    model.train()
    for _ in range(60):
        opt.zero_grad()
        out = model(xb)
        loss = crit(out.reshape(-1), yb) if is_reg else crit(out, yb)
        loss.backward()
        opt.step()

    # 验证集指标（口径与 skill 模板一致：回归先反标准化再算 r2）
    model.eval()
    with torch.no_grad():
        out_va = model(torch.from_numpy(X_va)).numpy()
    if is_reg:
        pred = target_scaler.inverse_transform(out_va.reshape(-1, 1)).ravel()
        true = target_scaler.inverse_transform(y_va.reshape(-1, 1)).ravel()
        metric_name, metric = "r2", float(r2_score(true, pred))
    else:
        metric_name = "f1_macro"
        metric = float(f1_score(y_va, out_va.argmax(1), average="macro", zero_division=0))

    # ---- 落盘（与 sandbox_train._ARTIFACT_FILES 对齐）----
    # 键名改写放在 save 前（不能更早）：state_dict 的键名取决于 save 时刻的成员名，
    # 而 forward 里写死了 self.net，提前改名会让上面的训练直接 AttributeError。
    # 这样就模拟出"LLM 把成员命名成 self.layers"的产物 → 键名 layers.0.weight。
    sd = model.state_dict()
    if member_name != "net":
        sd = {k.replace("net.", f"{member_name}.", 1): v for k, v in sd.items()}
    torch.save(sd, os.path.join(d, "model.pth"))
    with open(os.path.join(d, "scaler.pkl"), "wb") as f:
        pickle.dump(scaler, f)
    if target_scaler is not None:
        with open(os.path.join(d, "target_scaler.pkl"), "wb") as f:
            pickle.dump(target_scaler, f)
    feature_cols = [f"num{i}" for i in range(in_dim)]
    with open(os.path.join(d, "feature_cols.json"), "w", encoding="utf-8") as f:
        json.dump(feature_cols, f)
    if not is_reg:
        with open(os.path.join(d, "label_map.json"), "w", encoding="utf-8") as f:
            json.dump({str(i): f"类别{i}" for i in range(out_dim)}, f, ensure_ascii=False)
    metrics = {"task_type": task_type, "val_metric_final": metric, metric_name: metric}
    with open(os.path.join(d, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f)
    np.savez_compressed(os.path.join(d, "split_data.npz"),
                        X_train=X_tr, y_train=y_tr, X_val=X_va, y_val=y_va)

    return {"metric_name": metric_name, "val_metric": metric,
            "in_dim": in_dim, "out_dim": out_dim, "feature_cols": feature_cols}


# ============================================================
# 测试项
# ============================================================

def test_arch_roundtrip(tmp: str) -> None:
    """4 种结构组合：反演出的 arch 必须与真实结构一致，且能 strict 加载。"""
    from .inference import derive_arch_from_file, load_bundle
    print("\n[1] arch 反演 + strict 加载（4 种 BN×Dropout 组合）")
    cases = [
        ("bn0_do0", False, 0.0), ("bn1_do0", True, 0.0),
        ("bn0_do1", False, 0.3), ("bn1_do1", True, 0.3),
    ]
    hidden = [16, 8]
    for name, use_bn, p in cases:
        d = os.path.join(tmp, f"arch_{name}")
        info = _make_artifacts(d, "multi_cls", hidden, use_bn, p)
        arch = derive_arch_from_file(os.path.join(d, "model.pth"),
                                    activation="relu", task_type="multi_cls")
        ok = (arch["in_dim"] == info["in_dim"]
              and arch["out_dim"] == info["out_dim"]
              and arch["hidden_layers"] == hidden
              and arch["use_batchnorm"] == use_bn
              and arch["has_dropout"] == (p > 0))
        _check(f"反演结构 {name}", ok,
               f"得到 in={arch['in_dim']} hidden={arch['hidden_layers']} "
               f"out={arch['out_dim']} bn={arch['use_batchnorm']} do={arch['has_dropout']}"
               f"，期望 hidden={hidden} bn={use_bn} do={p > 0}")
        bundle = load_bundle(d, activation="relu", task_type="multi_cls")
        _check(f"strict 加载 {name}", not bundle["remapped"], "走了位置重映射")


def test_smoke(tmp: str) -> None:
    """冒烟测试：正常情况必须通过且指标吻合到极小误差。"""
    from .inference import smoke_test
    print("\n[2] 冒烟测试（分类 + 回归）")
    for task, hidden, bn, p in [("multi_cls", [16, 8], True, 0.2),
                                ("regression", [32], False, 0.0)]:
        d = os.path.join(tmp, f"smoke_{task}")
        info = _make_artifacts(d, task, hidden, bn, p)
        r = smoke_test(d, activation="relu", task_type=task)
        _check(f"冒烟通过 {task}", r["passed"], r["reason"])
        diff = r.get("diff")
        _check(f"指标吻合 {task}（diff<1e-4）",
               diff is not None and diff < 1e-4,
               f"diff={diff}, 重算={r['recomputed']}, 记录={r['reported']}")


def test_activation_mismatch(tmp: str) -> None:
    """★ 关键：唯一不可反演项 activation 错配时，冒烟测试必须检出。

    这验证了整个设计的兜底假设 —— arch 里 activation 是唯一可能漂移的字段，
    而它错了指标必然崩、冒烟测试必然抓到。
    """
    from .inference import smoke_test
    print("\n[3] 激活函数错配检出（设计的唯一残留风险点）")
    d = os.path.join(tmp, "act_mismatch")
    _make_artifacts(d, "multi_cls", [24, 16], True, 0.0, act="tanh")
    # 训的是 tanh，故意按 relu 加载
    r = smoke_test(d, activation="relu", task_type="multi_cls")
    _check("激活错配被检出（passed=False）", not r["passed"],
           f"竟然通过了：{r['reason']}（diff={r.get('diff')}）")
    # 用正确激活则应通过
    r2 = smoke_test(d, activation="tanh", task_type="multi_cls")
    _check("正确激活则通过", r2["passed"], r2["reason"])


def test_key_remap(tmp: str) -> None:
    """键名不匹配（self.layers 而非 self.net）时走位置重映射，且结果仍正确。"""
    from .inference import load_bundle, smoke_test
    print("\n[4] 键名不匹配兜底（README §七）")
    d = os.path.join(tmp, "remap")
    _make_artifacts(d, "multi_cls", [16, 8], True, 0.0, member_name="layers")
    bundle = load_bundle(d, activation="relu", task_type="multi_cls")
    _check("检出并走了位置重映射", bundle["remapped"], "未走重映射（键名竟匹配？）")
    r = smoke_test(d, activation="relu", task_type="multi_cls")
    # 注意用 is not None 判空，不能用 `or 1` —— diff 完美为 0.0 时 `0.0 or 1` == 1，
    # 会把最理想的结果误判成失败（写这个自测时真踩了一次）。
    _diff = r.get("diff")
    _check("重映射后指标仍吻合",
           r["passed"] and _diff is not None and _diff < 1e-4,
           f"{r['reason']}, diff={_diff}")
    _check("重映射被如实上报", r["remapped"] and not r["load_strict"], "上报字段不对")


def test_predict(tmp: str) -> None:
    """端到端预测：列对齐 + 后处理（分类标签反映射 / 回归反标准化）。"""
    import pandas as pd
    from .inference import load_bundle, predict
    print("\n[5] 端到端预测（列对齐 + 后处理）")

    # ---- 分类 ----
    d = os.path.join(tmp, "pred_cls")
    info = _make_artifacts(d, "multi_cls", [16, 8], True, 0.0)
    bundle = load_bundle(d, activation="relu", task_type="multi_cls")
    record = {"raw_numeric": info["feature_cols"], "raw_categorical": [],
              "target_column": "y", "feature_cols": info["feature_cols"]}
    df = pd.DataFrame(np.random.default_rng(1).normal(size=(20, info["in_dim"])),
                      columns=info["feature_cols"])
    res = predict(df, bundle, record)
    _check("分类预测行数正确", len(res["values"]) == 20, f"得到 {len(res['values'])}")
    _check("标签反映射成中文名",
           all(str(l).startswith("类别") for l in res["labels"]),
           f"labels 样例={res['labels'][:3]}")
    _check("置信度在 (0,1]",
           res["confidence"] is not None and 0 < res["confidence"].min()
           and res["confidence"].max() <= 1.0 + 1e-6,
           f"conf 范围={res['confidence'].min():.3f}~{res['confidence'].max():.3f}"
           if res["confidence"] is not None else "无置信度")

    # ---- 回归：验证反标准化真的还原到了原始量级（y 约 5 万量级）----
    d2 = os.path.join(tmp, "pred_reg")
    info2 = _make_artifacts(d2, "regression", [32], False, 0.0)
    b2 = load_bundle(d2, activation="relu", task_type="regression")
    rec2 = {"raw_numeric": info2["feature_cols"], "raw_categorical": [],
            "target_column": "y", "feature_cols": info2["feature_cols"]}
    df2 = pd.DataFrame(np.random.default_rng(2).normal(size=(15, info2["in_dim"])),
                       columns=info2["feature_cols"])
    res2 = predict(df2, b2, rec2)
    mean_val = float(np.mean(res2["values"]))
    _check("回归预测已反标准化回原始量级（均值应约 5 万）",
           1e4 < abs(mean_val) < 1e6,
           f"预测均值={mean_val:.1f}（若约 0 则说明漏了 inverse_transform）")


def test_align_edge(tmp: str) -> None:
    """列对齐边界：类别列缺某个取值时补 0；多余列被丢弃；行序不乱。"""
    import pandas as pd
    from .inference import align_features, load_bundle
    print("\n[6] 列对齐边界（未见类别补 0 / 多余列丢弃）")
    d = os.path.join(tmp, "align")
    # 造一个含 one-hot 列的资产包：3 个数值 + 城市_{北京,上海}
    info = _make_artifacts(d, "multi_cls", [8], True, 0.0, in_dim=5)
    feature_cols = ["年龄", "月消费", "注册时长", "城市_北京", "城市_上海"]
    with open(os.path.join(d, "feature_cols.json"), "w", encoding="utf-8") as f:
        json.dump(feature_cols, f, ensure_ascii=False)
    bundle = load_bundle(d, activation="relu", task_type="multi_cls")
    bundle["feature_cols"] = feature_cols
    record = {"raw_numeric": ["年龄", "月消费", "注册时长"],
              "raw_categorical": ["城市"], "feature_cols": feature_cols}
    # 新数据只有"北京"，且多一列无关的"备注"
    df = pd.DataFrame({"年龄": [30, 40], "月消费": [1000, 2000],
                       "注册时长": [12, 24], "城市": ["北京", "北京"],
                       "备注": ["x", "y"]})
    X, rep = align_features(df, bundle, record)
    _check("对齐后维度=len(feature_cols)", X.shape == (2, 5), f"得到 {X.shape}")
    _check("缺失的 城市_上海 被补 0", "城市_上海" in rep["dummy_filled"],
           f"dummy_filled={rep['dummy_filled']}")
    _check("多余列 备注 未进特征", "备注" not in feature_cols and X.shape[1] == 5,
           f"维度 {X.shape[1]}")


def test_baseline(tmp: str) -> None:
    """基线对比：能算出 dummy/linear，并给出可读结论。"""
    from .baseline import run_baseline
    print("\n[7] 基线对比")
    d = os.path.join(tmp, "smoke_multi_cls")   # 复用 [2] 造好的
    if not os.path.isdir(d):
        d = os.path.join(tmp, "base_cls")
        _make_artifacts(d, "multi_cls", [16, 8], True, 0.0)
    r = run_baseline(d, "multi_cls", ann_metric=0.85)
    _check("分类基线算出 dummy 与 linear",
           r["dummy"] is not None and r["linear"] is not None, str(r))
    _check("结论文本非空且含指标名", bool(r["note"]) and "f1_macro" in r["note"],
           r["note"])

    d2 = os.path.join(tmp, "smoke_regression")
    if os.path.isdir(d2):
        r2 = run_baseline(d2, "regression", ann_metric=0.5)
        _check("回归基线算出 r2",
               r2["dummy"] is not None and r2["linear"] is not None, str(r2))


def test_validate(tmp: str) -> None:
    """输入校验：缺列/空表 hard；未见类别/漂移 warn。"""
    import pandas as pd
    from .validate import summarize, validate_input
    print("\n[8] 输入校验")
    record = {"raw_numeric": ["年龄", "月消费"], "raw_categorical": ["城市"],
              "raw_input_columns": ["年龄", "月消费", "城市"],
              "target_column": "等级",
              "feature_cols": ["年龄", "月消费", "城市_北京", "城市_上海"]}

    r = validate_input(pd.DataFrame({"年龄": [30], "城市": ["北京"]}), record)
    _check("缺列 → hard 阻断", not r["ok"] and r["hard_count"] >= 1, str(r["issues"]))
    _check("缺列信息指明了哪一列",
           any("月消费" in str(i["detail"].get("missing", "")) for i in r["issues"]),
           str(r["issues"]))

    r = validate_input(pd.DataFrame({"年龄": [], "月消费": [], "城市": []}), record)
    _check("空表 → hard 阻断", not r["ok"], str(r["issues"]))

    # 未见类别 100% → 超阈值升 hard
    df = pd.DataFrame({"年龄": [30, 40], "月消费": [1, 2], "城市": ["西安", "成都"]})
    r = validate_input(df, record)
    _check("未见类别占比过高 → hard",
           not r["ok"] and any(i["code"] == "unseen_category" for i in r["issues"]),
           str(r["issues"]))

    # 少量未见类别 → warn 放行
    df = pd.DataFrame({"年龄": list(range(10)), "月消费": list(range(10)),
                       "城市": ["北京"] * 9 + ["西安"]})
    r = validate_input(df, record)
    _check("少量未见类别 → warn 放行", r["ok"] and r["warn_count"] >= 1,
           str(r["issues"]))

    # 数值列全是文本 → hard
    df = pd.DataFrame({"年龄": ["暂无", "暂无"], "月消费": [1, 2], "城市": ["北京", "北京"]})
    r = validate_input(df, record)
    _check("数值列不可解析 → hard",
           not r["ok"] and any(i["code"] == "non_numeric" for i in r["issues"]),
           str(r["issues"]))

    # 目标列存在 → warn 提示可回测
    df = pd.DataFrame({"年龄": [30], "月消费": [1], "城市": ["北京"], "等级": ["A"]})
    r = validate_input(df, record)
    _check("目标列存在 → warn 提示",
           r["ok"] and any(i["code"] == "target_present" for i in r["issues"]),
           str(r["issues"]))
    _check("summarize 产出可读文本", bool(summarize(r)), "空文本")

    # 分布漂移（用真实 scaler）
    from .inference import _load_pickle
    d = os.path.join(tmp, "smoke_multi_cls")
    sc = _load_pickle(os.path.join(d, "scaler.pkl")) if os.path.isdir(d) else None
    if sc is not None:
        fc = [f"num{i}" for i in range(getattr(sc, "n_features_in_", 6))]
        rec = {"raw_numeric": fc, "raw_categorical": [], "feature_cols": fc,
               "raw_input_columns": fc, "target_column": "y"}
        # 训练数据是标准正态，这里给均值 100 的数据 → 必然漂移
        df = pd.DataFrame(np.full((10, len(fc)), 100.0), columns=fc)
        r = validate_input(df, rec, scaler=sc)
        _check("数值分布漂移被检出（warn）",
               any(i["code"] == "distribution_drift" for i in r["issues"]),
               str([i["code"] for i in r["issues"]]))


def test_registry(tmp: str) -> None:
    """注册表：准入门槛 / 匹配打分 / pick_best / stale 过滤。"""
    print("\n[9] 注册表与匹配打分")
    import v3.ann_predict.registry as reg
    from pathlib import Path

    # 重定向到临时目录，不碰真实 memory/
    orig_dir, orig_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        art = os.path.join(tmp, "smoke_multi_cls")

        weak = reg.register_model(
            thread_id="bad1", task_type="multi_cls", target_column="等级",
            raw_numeric=["年龄"], raw_categorical=[], artifacts_dir=art,
            metrics={}, baseline_metrics={}, usability="unusable",
            smoke_test_passed=True)
        _check("低分模型可手选", weak and reg.get_model(weak["model_id"]), str(weak))
        _check("低分模型等待用户选择", reg.pick_best(reg.match_models(["年龄"]))[0] is None, "")
        reg.delete_model(weak["model_id"], purge_files=False)

        rejected2 = reg.register_model(
            thread_id="bad2", task_type="multi_cls", target_column="等级",
            raw_numeric=["年龄"], raw_categorical=[], artifacts_dir=art,
            metrics={}, baseline_metrics={}, usability="usable",
            smoke_test_passed=False)
        _check("冒烟未通过被拒绝登记", rejected2 is None, "竟然登记了")

        ok = reg.register_model(
            thread_id="good1", task_type="multi_cls", target_column="客户等级",
            raw_numeric=["年龄", "月消费"], raw_categorical=["城市"],
            artifacts_dir=art, metrics={"f1_macro": 0.84},
            baseline_metrics={"linear": 0.7}, usability="usable",
            smoke_test_passed=True)
        _check("合格模型登记成功", ok is not None and ok["model_id"] == "ann_good1",
               str(ok))
        _check("raw_input_columns = numeric + categorical",
               ok["raw_input_columns"] == ["年龄", "月消费", "城市"],
               str(ok.get("raw_input_columns")))

        cands = reg.match_models(["年龄", "月消费", "城市"], mentioned_target="客户等级")
        _check("完全匹配 → 有候选且分数高",
               len(cands) == 1 and cands[0]["score"] > 0.8, str(cands))
        best, why = reg.pick_best(cands)
        _check("完全匹配 → 自动选定", best is not None, why)

        cands = reg.match_models(["年龄"])
        _check("缺列 → score 归零且列出缺失",
               cands[0]["score"] == 0.0 and "月消费" in cands[0]["missing_columns"],
               str(cands[0]))
        best, why = reg.pick_best(cands)
        _check("缺列 → 不自动选定并说明", best is None and "缺少" in why, why)

        # stale：artifacts_dir 不存在 → 被过滤
        reg.register_model(
            thread_id="stale1", task_type="multi_cls", target_column="别的",
            raw_numeric=["年龄"], raw_categorical=[],
            artifacts_dir=os.path.join(tmp, "__not_exist__"),
            metrics={}, baseline_metrics={}, usability="usable",
            smoke_test_passed=True)
        ids = [m["model_id"] for m in reg.list_models()]
        _check("stale 记录被过滤", "ann_stale1" not in ids, str(ids))
        _check("stale 在 include_stale 时可见",
               "ann_stale1" in [m["model_id"] for m in reg.list_models(True)], "")
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = orig_dir, orig_file


def test_delete_and_orphans(tmp: str) -> None:
    """删除模型 + 孤儿清理（2026-08-02 新增）。

    重点守两条"删多了"的红线 —— 删文件不可逆，删错代价很高：
      1. 删模型只删 output/{tid}/model/，【不动】兄弟目录 predict/（预测结果）
      2. 孤儿清理只删【不在注册表里】的，已登记的模型一个不碰
    另验路径护栏（拒绝删非模型目录）与幂等（重复删不报错）。
    """
    print("\n[10] 删除模型与孤儿清理")
    import v3.ann_predict.registry as reg
    from pathlib import Path

    work = os.path.join(tmp, "delwork")
    os.makedirs(work, exist_ok=True)
    cwd = os.getcwd()
    saved = (reg.MODELS_DIR, reg.REGISTRY_FILE)
    os.chdir(work)
    reg.MODELS_DIR = Path(work) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        def mk(tid: str, kb: int = 40) -> str:
            d = os.path.join("output", tid, "model")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "model.pth"), "wb") as f:
                f.write(b"x" * kb * 1024)
            # 兄弟目录：预测结果。删模型时绝不该动它
            pdir = os.path.join("output", tid, "predict")
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, "result.xlsx"), "wb") as f:
                f.write(b"y" * 512)
            return d

        for tid in ("keep1", "del1"):
            reg.register_model(
                thread_id=tid, task_type="regression", target_column="金额",
                raw_numeric=["a"], raw_categorical=[], artifacts_dir=mk(tid),
                metrics={"r2": 0.7}, baseline_metrics={}, usability="usable",
                smoke_test_passed=True, feature_cols=["a"])
        mk("orph1", 60)
        mk("orph2", 20)

        # ---- 删除 ----
        r = reg.delete_model("ann_del1")
        _check("删除返回 ok", r["ok"] is True, str(r))
        _check("已移出注册表",
               "ann_del1" not in [m["model_id"] for m in reg.list_models()], "")
        _check("模型目录已删", not os.path.isdir("output/del1/model"), "")
        _check("★ 兄弟 predict/ 未被误删（预测结果与模型是两回事）",
               os.path.isdir("output/del1/predict"), "把用户的预测结果一起删了")
        _check("报告了释放空间", r["freed_mb"] > 0, str(r))

        _check("幂等：重复删不报错",
               reg.delete_model("ann_del1")["ok"] is False, "")

        # ---- 孤儿 ----
        orph = {o["thread_id"] for o in reg.find_orphans()}
        _check("孤儿识别出未登记的", {"orph1", "orph2"} <= orph, str(orph))
        _check("已登记的不算孤儿", "keep1" not in orph, str(orph))
        _check("文件已删的不再算孤儿", "del1" not in orph, str(orph))

        sizes = {o["thread_id"]: o["size_mb"] for o in reg.find_orphans()}
        _check("孤儿按占用降序",
               [o["thread_id"] for o in reg.find_orphans()][0] == "orph1",
               str(sizes))

        r2 = reg.purge_orphans(thread_ids=["orph2"])
        _check("按 id 只删指定孤儿", r2["deleted"] == ["orph2"], str(r2))
        _check("未指定的孤儿仍在", os.path.isdir("output/orph1/model"), "")

        r3 = reg.purge_orphans()
        _check("全量清理剩余孤儿", "orph1" in r3["deleted"], str(r3))
        _check("★ 已登记模型不受孤儿清理影响",
               os.path.isdir("output/keep1/model"), "把在用的模型删了")

        # ---- 路径护栏 ----
        for p, want in [("output/x/model", True), ("output/x/predict", False),
                        ("/tmp/model", False)]:
            _check(f"护栏 {p} → safe={want}",
                   reg._is_safe_model_dir(p) is want, "")
    finally:
        os.chdir(cwd)
        reg.MODELS_DIR, reg.REGISTRY_FILE = saved


def main() -> int:
    print("=" * 66)
    print("ann_predict 自测")
    print("=" * 66)
    tmp = tempfile.mkdtemp(prefix="ann_predict_selftest_")
    try:
        test_arch_roundtrip(tmp)
        test_smoke(tmp)
        test_activation_mismatch(tmp)
        test_key_remap(tmp)
        test_predict(tmp)
        test_align_edge(tmp)
        test_baseline(tmp)
        test_validate(tmp)
        test_registry(tmp)
        test_delete_and_orphans(tmp)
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
