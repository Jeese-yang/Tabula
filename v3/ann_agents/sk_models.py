"""sklearn 模型（线性 / 随机森林）的确定性部分 —— 规划、配置头、优化动作覆写、静态检查。

10-21：一次任务一种模型（docs_开发日志/10.21多模型训练设计.md）。
★ ANN 的规划 / 配置头 / 动作 / 内评审一行不动 —— 这里只在 model_kind != ann 时被调用，
  各节点按 is_sklearn(kind) 分路。

和 ANN 的共同点（沿用正向训练的核心思想）：
  - 超参不由 LLM 选：配置头由 plan 确定性生成，codegen 只按 skill 写逻辑；
  - 优化 = plan 覆写 + 原 skill 重训，不重写代码；
  - 动作白名单来自 model.yaml，越界动作过滤；白名单过滤后为空 → 直接升级特征工程。
不同点：sklearn 模型的初始规划是确定性的（参数少、经验默认值稳），不调 LLM。
"""
from __future__ import annotations

from v3.infra.i18n import t

import re

from .config import mining_config
from .ml_models import get_model_meta

SKLEARN_KINDS = ("linear", "random_forest")

# 沙箱 CPU 限流（与 ANN 配置头的 torch.set_num_threads(1) 同理）
_RUNTIME = "import os as _os0; _os0.environ.setdefault('OMP_NUM_THREADS', '1')  # 沙箱 CPU 限流"

# 线性：C（分类，越小正则越强）/ ALPHA（回归，越大正则越强）的阶梯
_C_STEPS = [10.0, 3.0, 1.0, 0.3, 0.1, 0.03, 0.01]
_ALPHA_STEPS = [0.0, 0.1, 1.0, 10.0, 100.0]
# 随机森林 min_samples_leaf 阶梯、max_depth 阶梯（None = 不限）
_LEAF_STEPS = [1, 2, 3, 5, 10, 20]
_DEPTH_STEPS = [6, 10, 16, 24, None]
_MAX_FEATURES_STEPS = [0.3, "sqrt", 0.6, 1.0]


def is_sklearn(kind: str | None) -> bool:
    return kind in SKLEARN_KINDS


def model_label(kind: str | None, task_type: str | None = None) -> str:
    meta = get_model_meta(kind)
    return str((meta.get("labels_by_task") or {}).get(task_type or "") or meta.get("label") or kind)


# ============================================================
# 初始规划（确定性）
# ============================================================

def build_sklearn_plan(kind: str, insight: dict) -> dict:
    """保守基线 plan。字段名都是小写，配置头里转成 UPPER_CASE 常量。"""
    task_type = insight.get("task_type", "multi_cls")
    is_cls = task_type != "regression"
    n = int(insight.get("n_samples") or 0)
    balanced = bool(insight.get("is_imbalanced") and is_cls)
    plan: dict = {
        "task_type": task_type, "model_kind": kind, "val_split": 0.2,
        "class_weight": "balanced" if balanced else None,
    }
    if kind == "linear":
        plan.update({"C": 1.0, "alpha": 0.0 if n >= 200 else 1.0, "max_iter": 2000})
        why = (t('mining.sk_models.logistic_regression_c') if is_cls else
               t('mining.sk_models.linear_regression_alpha', v1=plan['alpha'], v2=t('mining.sk_models.few_samples_add_some_l_regularization') if plan['alpha'] else t('mining.sk_models.ordinary_least_squares')))
    else:
        plan.update({"n_estimators": 200, "max_depth": None,
                     "min_samples_leaf": 1 if n >= 500 else 2,
                     "max_features": "sqrt" if is_cls else 1.0})
        why = (t('mining.sk_models.random_forest_with_trees_unlimited_depth_at', v1=plan['min_samples_leaf'], v2=plan['max_features']))
    if balanced:
        why += t('mining.sk_models.class_imbalance_class_weight_balanced')
    plan["planner_reasoning"] = t('mining.sk_models.deterministic_baseline_sample_size', v1=why, v2=n)
    return plan


# ============================================================
# 配置头（与 ANN 的 build_config_header 同一思路：常量来自 plan，codegen 只引用）
# ============================================================

def build_sklearn_config_header(plan: dict, insight: dict, data_path: str, output_dir: str) -> str:
    kind = plan.get("model_kind") or "random_forest"
    lines = [
        "# ===== 沙箱运行时优化 =====",
        _RUNTIME,
        "# ===== 训练配置（由规划确定性生成，请直接引用这些常量，不要重新定义）=====",
        f"DATA_PATH = {data_path!r}",
        f"OUTPUT_DIR = {output_dir!r}",
        f"TASK_TYPE = {plan['task_type']!r}",
        f"MODEL_KIND = {kind!r}",
        f"TARGET_COLUMN = {insight.get('target_column', '')!r}",
        f"NUMERIC_FEATURES = {list(insight.get('numeric_features', []))!r}",
        f"CATEGORICAL_FEATURES = {list(insight.get('categorical_features', []))!r}",
        f"VAL_SPLIT = {plan.get('val_split', 0.2)!r}",
        f"TEST_SPLIT = {mining_config.test_split!r}",
        "RANDOM_SEED = 0",
        f"CLASS_WEIGHT = {plan.get('class_weight')!r}",
    ]
    if kind == "linear":
        lines += [f"C = {float(plan.get('C', 1.0))!r}",
                  f"ALPHA = {float(plan.get('alpha', 0.0))!r}",
                  f"MAX_ITER = {int(plan.get('max_iter', 2000))!r}"]
    else:
        lines += [f"N_ESTIMATORS = {int(plan.get('n_estimators', 200))!r}",
                  f"MAX_DEPTH = {plan.get('max_depth')!r}",
                  f"MIN_SAMPLES_LEAF = {int(plan.get('min_samples_leaf', 1))!r}",
                  f"MAX_FEATURES = {plan.get('max_features', 'sqrt')!r}"]
    lines.append("# ============================================================")
    return "\n".join(lines)


# ============================================================
# 优化动作 → plan 覆写
# ============================================================

def _step(steps: list, cur, direction: int):
    """在阶梯上从 cur 往 direction（+1/-1）走一格；cur 不在阶梯上就取最近的。"""
    if cur in steps:
        i = steps.index(cur)
    else:
        nums = [s for s in steps if isinstance(s, (int, float)) and not isinstance(s, bool)]
        if isinstance(cur, (int, float)) and nums:
            i = steps.index(min(nums, key=lambda s: abs(s - cur)))
        else:
            i = len(steps) - 1 if direction < 0 else 0
    return steps[max(0, min(len(steps) - 1, i + direction))]


def apply_sklearn_directive(plan: dict, actions: list[str]) -> dict:
    """把诊断动作落成新 plan（调用方已按 model.yaml 白名单过滤）。"""
    p = dict(plan)
    kind = p.get("model_kind")
    is_cls = p.get("task_type") != "regression"
    for act in actions:
        if act == "balance_data" and is_cls:
            p["class_weight"] = "balanced"
        elif kind == "linear":
            if act == "add_regularization":
                if is_cls:
                    p["C"] = _step(_C_STEPS, p.get("C", 1.0), +1)       # C 变小 = 正则变强
                else:
                    p["alpha"] = _step(_ALPHA_STEPS, p.get("alpha", 0.0), +1)
            elif act == "reduce_regularization":
                if is_cls:
                    p["C"] = _step(_C_STEPS, p.get("C", 1.0), -1)
                else:
                    p["alpha"] = _step(_ALPHA_STEPS, p.get("alpha", 0.0), -1)
        elif kind == "random_forest":
            if act == "add_capacity":
                p["n_estimators"] = min(800, int(p.get("n_estimators", 200)) * 2)
                p["max_depth"] = _step(_DEPTH_STEPS, p.get("max_depth"), +1)
                p["min_samples_leaf"] = _step(_LEAF_STEPS, p.get("min_samples_leaf", 1), -1)
            elif act == "reduce_capacity":
                p["max_depth"] = _step(_DEPTH_STEPS, p.get("max_depth"), -1)
                p["min_samples_leaf"] = _step(_LEAF_STEPS, p.get("min_samples_leaf", 1), +1)
            elif act == "add_regularization":
                p["min_samples_leaf"] = _step(_LEAF_STEPS, p.get("min_samples_leaf", 1), +1)
                p["max_features"] = _step(_MAX_FEATURES_STEPS, p.get("max_features", "sqrt"), -1)
    p["planner_reasoning"] = t('mining.sk_models.optimization_override_actions', v1=actions)
    return p


_HP_WATCH = ("C", "alpha", "class_weight", "n_estimators", "max_depth", "min_samples_leaf", "max_features")


def hp_changes(old: dict, new: dict) -> dict:
    return {k: f"{old.get(k)}→{new.get(k)}" for k in _HP_WATCH if old.get(k) != new.get(k)}


# ============================================================
# 规则诊断（阈值来自 model.yaml.diagnose；不看损失曲线）
# ============================================================

_IMB_RATIO = 3.0        # 最大类 / 最小类 ≥ 它算不平衡（与 mining_insight 的判据一致）
_IMB_RECALL = 0.3       # 少数类召回低于它 = 模型基本放弃了这一类


def imbalance_signal(metrics: dict) -> dict | None:
    """从验证集混淆矩阵判"类别不平衡、模型放弃了少数类"。不是这种情况返回 None。

    ★ 10-25 真机（是否退货 482:18）：随机森林把所有样本都判成"不退货"，cm=[[97,0],[4,0]]，
      f1 与常数基线一模一样，而规则诊断只看 train/val 差距，6 轮都在调正则、从没开 class_weight。
    只认混淆矩阵（行 = 真实类别）：sklearn 的 metrics.json 一定有，不依赖洞察有没有判对。
    """
    cm = metrics.get("confusion_matrix")
    if not isinstance(cm, list) or len(cm) < 2:
        return None
    try:
        rows = [[float(x) for x in r] for r in cm]
    except (TypeError, ValueError):
        return None
    support = [sum(r) for r in rows]
    if min(support) <= 0:
        return None
    i_min = support.index(min(support))
    ratio = max(support) / min(support)
    recall = rows[i_min][i_min] / support[i_min]
    if ratio < _IMB_RATIO or recall >= _IMB_RECALL:
        return None
    return {"ratio": ratio, "minority_support": int(support[i_min]),
            "minority_recall": recall, "total": int(sum(support))}


def rule_diagnose(metrics: dict, kind: str, plan: dict | None = None) -> tuple[str, str, list[str]]:
    cfg = get_model_meta(kind).get("diagnose") or {}
    gap_thr = float(cfg.get("overfit_gap", 0.15))
    low = float(cfg.get("underfit_below", 0.6))
    tr, va = metrics.get("train_metric_final"), metrics.get("val_metric_final")
    # 不平衡排在过拟合 / 欠拟合之前：模型放弃少数类时 train/val 差距看起来也像过拟合，
    # 照过拟合去加正则只会让它更彻底地全判多数类。
    imb = imbalance_signal(metrics)
    if imb:
        ev = (t('mining.sk_models.severe_validation_class_imbalance_of_only_of', v1=imb['ratio'], v2=imb['minority_support'], v3=imb['minority_recall']))
        if (plan or {}).get("class_weight") != "balanced":
            return "imbalance", ev, ["balance_data"]
        # 已经开了类别权重仍然这样 → 再给 balance_data 是空转，动作按下面的 train/val 差距给
        ev += t('mining.sk_models.class_weight_balanced_is_already_enabled')
        if tr is not None and va is not None and float(tr) - float(va) > gap_thr:
            return "imbalance", ev, ["add_regularization", "reduce_capacity"]
        return "imbalance", ev, ["add_capacity"]
    if tr is None or va is None:
        return "underfit", t('mining.sk_models.the_training_script_did_not_provide_training'), ["add_capacity"]
    gap = float(tr) - float(va)
    if gap > gap_thr:
        return ("overfit", t('mining.sk_models.train_is_much_higher_than_val_gap', v1=tr, v2=va, v3=gap, v4=gap_thr),
                ["add_regularization", "reduce_capacity"])
    if float(va) < low:
        return ("underfit", t('mining.sk_models.train_val_are_both_low_the_model', v1=tr, v2=va),
                ["add_capacity"])
    return "underfit", t('mining.sk_models.train_val_the_gap_is_normal_but', v1=tr, v2=va), ["add_capacity"]


# ============================================================
# 内评审（静态，按 save_format 查保存方式）
# ============================================================

_EST = {
    ("linear", "regression"): r"\b(LinearRegression|Ridge)\s*\(",
    ("linear", "cls"): r"\bLogisticRegression\s*\(",
    ("random_forest", "regression"): r"\bRandomForestRegressor\s*\(",
    ("random_forest", "cls"): r"\bRandomForestClassifier\s*\(",
}
_EST_NAME = {
    ("linear", "regression"): "LinearRegression / Ridge",
    ("linear", "cls"): "LogisticRegression",
    ("random_forest", "regression"): "RandomForestRegressor",
    ("random_forest", "cls"): "RandomForestClassifier",
}


def check_sklearn_training(code: str, plan: dict) -> list[str]:
    """sklearn 训练脚本的静态检查。返回问题清单（空 = 通过）。"""
    issues: list[str] = []
    kind = plan.get("model_kind")
    tkey = "regression" if plan.get("task_type") == "regression" else "cls"
    if not re.search(_EST.get((kind, tkey), r"$^"), code):
        issues.append(t('mining.sk_models.use_the_model_selected_for_this_run', v1=_EST_NAME.get((kind, tkey), kind)))
    if "joblib.dump" not in code:
        issues.append(t('mining.sk_models.missing_joblib_dump_model_f_model_joblib'))
    # 只认真的 import（注释 / 字符串里提到 torch 不算 —— 10-22 真机误报过）
    if re.search(r"^\s*(import torch|from torch)", code, flags=re.M):
        issues.append(t('mining.sk_models.sklearn_models_must_not_use_torch'))
    if re.search(r"pickle\.dump\s*\(\s*model\s*,", code):
        issues.append(t('mining.sk_models.save_the_model_with_joblib_dump_not'))
    if re.search(r"GridSearchCV|RandomizedSearchCV|cross_val_score", code):
        issues.append(t('mining.sk_models.do_not_use_grid_search_cross_validation'))
    if re.search(r"\.fit\s*\(\s*X_(val|test)", code):
        issues.append(t('mining.sk_models.data_leakage_the_model_fits_validation_test'))
    if ".fit(" not in code:
        issues.append(t('mining.sk_models.missing_model_fit_x_train_y_train'))
    for key in ("val_metric_final", "train_metric_final"):
        if key not in code:
            issues.append(t('mining.sk_models.metrics_is_missing_training_validation_metrics_are', v1=key))
    if "sklearn.metrics" not in code and "from sklearn" not in code:
        issues.append(t('mining.sk_models.calculate_metrics_with_sklearn_metrics'))
    if plan.get("task_type") == "regression" and "inverse_transform" not in code and "_inv(" not in code:
        issues.append(t('mining.sk_models.before_computing_regression_metrics_use_target_scaler'))
    return issues
