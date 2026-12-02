"""mining 场景特征：确定性分档（T02）。

分档值是签名的一部分（T05：`mining|<dp>|<task_type>|n:<n>|f:<f>|imb:<imb>|diag:<diag>|act:<act>`），
所以**档名定下就不要改**；改阈值后必须全量重建模式库（设计稿 §3 L3）。
缺失值一律记 `_`（与 T05 签名约定一致），不猜。
"""
from __future__ import annotations

from typing import Any

MISSING = "_"

# 样本量档：下界含、上界不含。499 → "<500"，500 → "500-2k"，2000 → "2k-10k"。
N_BUCKETS: tuple[tuple[float, str], ...] = (
    (500, "<500"),
    (2000, "500-2k"),
    (10000, "2k-10k"),
)
N_TOP = ">10k"

# 特征数档：<10 / 10–50（含 50）/ >50
F_LOW, F_HIGH = 10, 50

# 少数类占比档（分类）：<10% 高度不平衡 / 10%–30% 中度 / ≥30% 均衡
IMB_HIGH, IMB_MID = 0.10, 0.30

TASK_TYPES = ("binary_cls", "multi_cls", "regression")


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def n_bucket(n: Any) -> str:
    v = _num(n)
    if v is None or v <= 0:
        return MISSING
    for upper, label in N_BUCKETS:
        if v < upper:
            return label
    return N_TOP


def f_bucket(f: Any) -> str:
    v = _num(f)
    if v is None or v <= 0:
        return MISSING
    if v < F_LOW:
        return "<10"
    if v <= F_HIGH:
        return "10-50"
    return ">50"


def imbalance_bucket(task_type: str, class_balance: Any) -> str:
    """回归恒 `na`；分类按最小类占比分档；拿不到占比记 `_`。

    ★ 用 class_balance（洞察算的占比）而不是 is_imbalanced：
      后者是 LLM 洞察给的布尔，前者是数据画像里的确定性读数（约定 4）。
    """
    if task_type == "regression":
        return "na"
    if not isinstance(class_balance, dict) or not class_balance:
        return MISSING
    shares = [_num(v) for v in class_balance.values()]
    shares = [s for s in shares if s is not None and s >= 0]
    if len(shares) < 2:
        return MISSING
    total = sum(shares)
    if total <= 0:
        return MISSING
    minority = min(shares) / total          # 兼容占比和计数两种写法
    if minority < IMB_HIGH:
        return "high"
    if minority < IMB_MID:
        return "mid"
    return "balanced"


def scene_of(state: dict, *, diagnosis: str | None = None) -> dict:
    """从 mining state 取场景特征。diagnosis 由调用方按"该轮"传入。"""
    insight = state.get("mining_insight") or {}
    task_type = str(state.get("task_type") or insight.get("task_type") or "")
    if task_type not in TASK_TYPES:
        task_type = MISSING
    return {
        "task_type": task_type,
        **({"target": insight.get("target_column", "")} if state.get("model_kind") == "catboost" else {}),
        "n_bucket": n_bucket(insight.get("n_samples")),
        "f_bucket": f_bucket(insight.get("n_features")),
        "imbalance": imbalance_bucket(task_type, insight.get("class_balance")),
        "model_kind": str(state.get("model_kind") or "ann"),
        "diagnosis": str(diagnosis or "") or MISSING,
    }
