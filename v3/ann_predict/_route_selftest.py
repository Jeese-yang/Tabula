"""路由判据自测 —— predict 与 mining 的区分（"预测"一词的两义消解）。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_predict._route_selftest

只测【确定性规则兜底】那条路（_rule_based_route / _looks_like_predict_data /
_has_usable_model），不调 LLM —— LLM 那条路由 prompt 约束，不适合做断言式单测，
但规则兜底是 LLM 失败时的最后防线，必须可靠且可回归。

核心判据：同样一句"预测客户等级"，数据【带】目标列 → mining（有答案的数据是用来
学习的），【不带】目标列 → predict（没答案的数据是用来求答案的）。
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_PASS, _FAIL = [], []


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _fake_model_dir(tmp: str) -> str:
    """造一个最小可通过 list_models 存活校验的产物目录（只需 model.pth 存在）。"""
    d = os.path.join(tmp, "art")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "model.pth"), "wb") as f:
        f.write(b"placeholder")
    return d


def main() -> int:
    print("=" * 66)
    print("路由判据自测（predict vs mining）")
    print("=" * 66)

    tmp = tempfile.mkdtemp(prefix="route_selftest_")
    import v3.ann_predict.registry as reg
    saved = (reg.MODELS_DIR, reg.REGISTRY_FILE)
    reg.MODELS_DIR = Path(tmp) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"

    try:
        from v3.agents.router_agent import (
            _has_usable_model, _looks_like_predict_data, _rule_based_route,
        )

        with_target = {"columns": [{"name": "年龄"}, {"name": "月消费"},
                                   {"name": "客户等级"}]}
        no_target = {"columns": [{"name": "年龄"}, {"name": "月消费"}]}

        # ---- 无模型阶段 ----
        print("\n[1] 注册表为空时")
        _check("无可用模型", _has_usable_model() is False, "")
        r = _rule_based_route("预测客户等级", True, no_target)
        _check("「预测客户等级」→ mining（没模型只能先训）", r.intent == "mining",
               f"得到 {r.intent}")
        r = _rule_based_route("用之前训好的模型预测", True, no_target)
        _check("predict 强信号但无模型 → 仍 mining", r.intent == "mining",
               f"得到 {r.intent}")

        # ---- 登记一个模型 ----
        d = _fake_model_dir(tmp)
        reg.register_model(
            thread_id="t1", task_type="multi_cls", target_column="客户等级",
            raw_numeric=["年龄", "月消费"], raw_categorical=[], artifacts_dir=d,
            metrics={"f1_macro": 0.9}, baseline_metrics={}, usability="usable",
            smoke_test_passed=True, feature_cols=["年龄", "月消费"])

        print("\n[2] 有可用模型后 —— 目标列在不在决定意图")
        _check("有可用模型", _has_usable_model() is True, "")
        _check("带目标列 → 不像预测数据（是训练数据）",
               _looks_like_predict_data(with_target) is False, "")
        _check("无目标列 → 像预测数据",
               _looks_like_predict_data(no_target) is True, "")

        # ★ 核心：同一句话，仅因数据有无目标列而走向不同意图
        a = _rule_based_route("预测客户等级", True, no_target).intent
        b = _rule_based_route("预测客户等级", True, with_target).intent
        _check("同句「预测客户等级」：无目标列 → predict", a == "predict", f"得到 {a}")
        _check("同句「预测客户等级」：带目标列 → mining", b == "mining", f"得到 {b}")

        print("\n[3] 明确措辞优先于列判据")
        cases = [
            ("用之前训好的模型算一下", no_target, "predict", "predict 强信号"),
            ("套用模型批量打分", no_target, "predict", "predict 强信号"),
            ("重新训练一个模型", with_target, "mining", "明说训练"),
            ("建模", with_target, "mining", "明说建模"),
            ("分析一下这份数据", with_target, "analysis", "分析词"),
            ("看看有什么规律", no_target, "analysis", "分析词"),
        ]
        for msg, prof, want, why in cases:
            got = _rule_based_route(msg, True, prof).intent
            _check(f"「{msg}」→ {want}（{why}）", got == want, f"得到 {got}")

        print("\n[4] 边界：无文件 / 无画像")
        _check("无文件时不会判 predict",
               _rule_based_route("用已有模型预测", False, None).intent != "predict", "")
        _check("无画像时 looks_like_predict 返回 False（保守）",
               _looks_like_predict_data(None) is False, "")
        _check("空画像不崩",
               _looks_like_predict_data({"columns": []}) is True,
               "有模型且列为空 → 目标列不在其中 → True")

        print("\n[5] 「预测」不在 _PREDICT_KWS 里（否则训练需求会被全误判）")
        from v3.agents.router_agent import _PREDICT_KWS
        _check("_PREDICT_KWS 不含裸「预测」",
               not any(k == "预测" for k in _PREDICT_KWS), str(_PREDICT_KWS))
        _check("_PREDICT_KWS 的词都是「用现成模型」语义",
               all(any(s in k for s in ("模型", "训", "打分", "推理", "批量"))
                   for k in _PREDICT_KWS), str(_PREDICT_KWS))
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = saved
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
