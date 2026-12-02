"""sklearn 基线对比 —— 回答"这个神经网络到底有没有存在意义"。

设计依据：README.md §六、设计文档 0.4(d)。

为什么需要：现有 _assess_usability 是"与随机基线比"，说服力不足 ——
r2=0.35 听着还行，但若 LinearRegression 能到 0.34，这个 ANN 就没有存在意义
（多花几分钟沙箱训练、几十 MB 模型文件，换来 0.01 提升）。

两个基线：
  dummy   常数预测（分类=众数，回归=均值）。跑不赢它 = 模型完全没学到东西。
  linear  线性模型（分类=LogisticRegression，回归=LinearRegression）。
          跑不赢它 = 非线性建模没带来价值，用户不如直接上线性模型（更快、可解释）。

数据源是 split_data.npz（训练时落盘、已标准化、模型实际吃进去的形态），
与 ANN 用【完全相同的切分与预处理】，所以对比是公平的。

纯本地 sklearn，几毫秒开销，不进沙箱、不调 LLM。
"""
from __future__ import annotations

from v3.infra.i18n import t

import os

import numpy as np
from loguru import logger


def run_baseline(artifacts_dir: str, task_type: str,
                 ann_metric: float | None = None, model_kind: str = "ann",
                 model_label: str = "ANN") -> dict:
    """跑基线对比。返回 BaselineResult。

    Args:
        artifacts_dir: 模型产物目录（需含 split_data.npz）
        task_type: MINING_TASK_TYPES 之一
        ann_metric: ANN 的 val 主指标（用于对比结论）；None 则只报基线值

    任何异常都返回 note 说明、不抛 —— 它是交付流程的一个附加信息，
    不该让它的失败阻断交付。
    """
    is_reg = task_type == "regression"
    metric_name = "r2" if is_reg else "f1_macro"
    base = {"metric_name": metric_name, "ann": ann_metric,
            "dummy": None, "linear": None,
            "ann_beats_linear": False, "ann_beats_dummy": False, "note": ""}

    npz_path = os.path.join(artifacts_dir, "split_data.npz")
    if not os.path.isfile(npz_path):
        return {**base, "note": t('predict.baseline.missing_split_data_npz_baseline_comparison_was')}

    try:
        data = np.load(npz_path, allow_pickle=False)
        for key in ("X_train", "y_train", "X_val", "y_val"):
            if key not in data:
                return {**base, "note": t('predict.baseline.split_data_npz_is_missing_baseline_comparison', v1=key)}
        X_tr = np.asarray(data["X_train"], dtype=np.float64)
        y_tr = np.asarray(data["y_train"])
        X_va = np.asarray(data["X_val"], dtype=np.float64)
        y_va = np.asarray(data["y_val"])

        if X_tr.shape[0] == 0 or X_va.shape[0] == 0:
            return {**base, "note": t('predict.baseline.training_or_validation_set_is_empty_baseline')}

        if is_reg:
            dummy, linear = _regression_baselines(X_tr, y_tr, X_va, y_va,
                                                 _target_scaler(artifacts_dir))
        else:
            dummy, linear = _classification_baselines(X_tr, y_tr, X_va, y_va)

        base["dummy"] = None if dummy is None else round(float(dummy), 4)
        base["linear"] = None if linear is None else round(float(linear), 4)
        if model_kind == "linear":
            # 10-21：本模型就是线性模型 —— 跟线性基线比是自己跟自己比，只保留常数基线
            linear = None
            base["linear"] = None
        base["note"] = _conclude(metric_name, ann_metric, dummy, linear,
                                 model_label=model_label, is_ann=(model_kind == "ann"))
        logger.info(f"baseline: {metric_name} {model_kind}={ann_metric} "
                    f"dummy={base['dummy']} linear={base['linear']}")

        if ann_metric is not None:
            if dummy is not None:
                base["ann_beats_dummy"] = float(ann_metric) > float(dummy)
            if linear is not None:
                base["ann_beats_linear"] = float(ann_metric) > float(linear)
        return base
    except Exception as e:  # noqa: BLE001
        logger.warning(f"baseline: 执行异常: {e}")
        return {**base, "note": t('predict.baseline.baseline_comparison_failed', v1=type(e).__name__, v2=e)}


def _target_scaler(artifacts_dir: str):
    """回归的 target_scaler（用于把标准化的 y 还原到原始量级再算 r2）。"""
    from .inference import _load_pickle
    return _load_pickle(os.path.join(artifacts_dir, "target_scaler.pkl"))


def _regression_baselines(X_tr, y_tr, X_va, y_va, target_scaler):
    """回归基线：DummyRegressor(mean) 与 LinearRegression，返回两个 r2。

    ★ 与 inference._recompute_metric 同一个坑：npz 里的 y 是标准化后的，而
    metrics.json 的 r2 在原始量级上算。为了与 ANN 指标同口径可比，这里也必须
    先 inverse_transform 再算 r2。
    （r2 对线性变换其实不变，但显式还原更稳妥、也与报告口径一致。）
    """
    from sklearn.dummy import DummyRegressor
    from sklearn.linear_model import LinearRegression
    from sklearn.metrics import r2_score

    y_tr = np.asarray(y_tr, dtype=np.float64).reshape(-1)
    y_va = np.asarray(y_va, dtype=np.float64).reshape(-1)

    def _inv(a):
        if target_scaler is None:
            return a
        return target_scaler.inverse_transform(a.reshape(-1, 1)).reshape(-1)

    true = _inv(y_va)
    scores = []
    for est in (DummyRegressor(strategy="mean"), LinearRegression()):
        try:
            est.fit(X_tr, y_tr)
            scores.append(float(r2_score(true, _inv(est.predict(X_va)))))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"baseline: {type(est).__name__} 失败: {e}")
            scores.append(None)
    return scores[0], scores[1]


def _classification_baselines(X_tr, y_tr, X_va, y_va):
    """分类基线：DummyClassifier(most_frequent) 与 LogisticRegression，返回两个 f1_macro。"""
    from sklearn.dummy import DummyClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import f1_score

    y_tr = np.asarray(y_tr).reshape(-1).astype(np.int64)
    y_va = np.asarray(y_va).reshape(-1).astype(np.int64)

    scores = []
    estimators = (
        DummyClassifier(strategy="most_frequent"),
        # max_iter 给足防不收敛警告；lbfgs 对标准化后的稠密特征够用。
        # class_weight 不设 —— 与 ANN 默认口径一致（ANN 的 class_weight 由 plan 控制，
        # 基线要的是"最朴素的对照"，不替它调优）。
        LogisticRegression(max_iter=1000),
    )
    for est in estimators:
        try:
            est.fit(X_tr, y_tr)
            scores.append(float(f1_score(y_va, est.predict(X_va),
                                        average="macro", zero_division=0)))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"baseline: {type(est).__name__} 失败: {e}")
            scores.append(None)
    return scores[0], scores[1]


def _conclude(metric_name: str, ann: float | None,
              dummy: float | None, linear: float | None,
              model_label: str = "ANN", is_ann: bool = True) -> str:
    """生成可读结论（写进 report.md，给用户看）。model_label：本模型的显示名（10-21）。"""
    parts = []
    if dummy is not None:
        parts.append(t('predict.baseline.constant_baseline', v1=dummy))
    if linear is not None:
        parts.append(t('predict.baseline.linear_model', v1=linear))
    if ann is not None:
        parts.append(t('predict.baseline.this_model', v1=model_label, v2=ann))
    head = t('predict.baseline.comparison', v1=metric_name) + t('mining.text.comma').join(parts) if parts else t('predict.baseline.no_baseline_available')

    if ann is None:
        return head
    verdict = ""
    if dummy is not None and float(ann) <= float(dummy):
        verdict = (t('predict.baseline.this_model_did_not_beat_constant_prediction'))
    elif linear is not None and float(ann) <= float(linear):
        verdict = (t('predict.baseline.this_model_did_not_outperform_a_simple') + (t('predict.baseline.neural_network') if is_ann else model_label)
                   + t('predict.baseline.complexity_brought_no_benefit_consider_a_linear'))
    elif linear is None and dummy is not None:
        verdict = t('predict.baseline.this_model_scores_above_constant_prediction_and', v1=float(ann) - float(dummy))
    elif linear is not None:
        gain = float(ann) - float(linear)
        verdict = t('predict.baseline.this_model_scores_above_the_linear_model', v1=gain)
    return head + verdict
