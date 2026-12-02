# 线性回归训练 Skill

## 描述
用 sklearn 线性模型做**回归**（预测连续数值）：`ALPHA=0` 时是普通最小二乘 LinearRegression，`ALPHA>0` 时是带 L2 正则的 Ridge。在预处理产出的 X_train/y_train 上训练，在验证集上算 R²/RMSE/MAE（反标准化回原始量级），输出系数表、诊断图，用 joblib 落盘模型。

## 何时使用
`model_kind=linear` 且 `task_type=regression`，预处理完成后使用。适合想看"每个因素影响多大"、数据量不大、关系大致线性的场景。

## 参考案例

```python
import json, os, pickle
import numpy as np
import joblib
import matplotlib
matplotlib.use("Agg")            # 沙箱无显示，必须用非交互后端
import matplotlib.pyplot as plt
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

# 载入回归目标 scaler（预处理阶段已对 y 标准化并落盘）。指标必须反标准化回原始量级再算。
_target_scaler = None
_ts_path = f"{OUTPUT_DIR}/target_scaler.pkl"
if os.path.exists(_ts_path):
    with open(_ts_path, "rb") as _f:
        _target_scaler = pickle.load(_f)

def _inv(arr):
    """把标准化尺度的回归值还原到原始量级；无 scaler 时原样返回。"""
    a = np.asarray(arr, dtype=np.float64).reshape(-1, 1)
    if _target_scaler is not None:
        a = _target_scaler.inverse_transform(a)
    return a.ravel()

# 1. 模型：ALPHA 来自配置头（0 = 普通最小二乘，>0 = Ridge 正则）
if ALPHA and ALPHA > 0:
    model = Ridge(alpha=ALPHA, random_state=RANDOM_SEED)
else:
    model = LinearRegression()

# 2. 训练（只用训练集）
model.fit(X_train, y_train)

# 3. 训练集 / 验证集指标（原始量级）
_tr_pred = model.predict(X_train)
_va_pred = model.predict(X_val)
y_true_orig, y_pred_orig = _inv(y_val), _inv(_va_pred)
train_r2 = float(r2_score(_inv(y_train), _inv(_tr_pred)))
val_r2 = float(r2_score(y_true_orig, y_pred_orig))
metrics = {
    "task_type": TASK_TYPE,
    "model_kind": "linear",
    "rmse": float(np.sqrt(mean_squared_error(y_true_orig, y_pred_orig))),
    "mae": float(mean_absolute_error(y_true_orig, y_pred_orig)),
    "r2": val_r2,
    "val_metric_final": val_r2,
    "train_metric_final": train_r2,
}

# 4. held-out test 无偏评估：只测一次，不参与任何选择。X_test 为空则跳过。
if len(X_test) > 0:
    yt_true_orig, yt_pred_orig = _inv(y_test), _inv(model.predict(X_test))
    test_r2 = float(r2_score(yt_true_orig, yt_pred_orig))
    metrics["test_r2"] = test_r2
    metrics["test_rmse"] = float(np.sqrt(mean_squared_error(yt_true_orig, yt_pred_orig)))
    metrics["test_n_samples"] = int(len(yt_true_orig))
    metrics["val_test_gap"] = float(val_r2 - test_r2)
    print(f"held-out test: r2={test_r2:.4f}, n={len(yt_true_orig)}, val-test gap={metrics['val_test_gap']:+.4f}")

# 5. 系数表（标准化尺度上的系数，绝对值越大影响越大）—— 线性模型的可解释性就在这里
_coef = np.asarray(model.coef_, dtype=np.float64).reshape(-1)
_rank = sorted(zip(feature_cols, _coef.tolist()), key=lambda t: -abs(t[1]))
metrics["top_coefficients"] = [{"feature": c, "coef": round(float(v), 6)} for c, v in _rank[:15]]
with open(f"{OUTPUT_DIR}/feature_importance.json", "w", encoding="utf-8") as f:
    json.dump([{"feature": c, "score": round(float(v), 6)} for c, v in _rank], f, ensure_ascii=False)

# 6. 诊断图
# 6.1 预测 vs 真实 + 残差
fig, axes = plt.subplots(1, 2, figsize=(10, 4))
axes[0].scatter(y_true_orig, y_pred_orig, s=10, alpha=0.6, color="#0F4D92")
_lo, _hi = float(min(y_true_orig.min(), y_pred_orig.min())), float(max(y_true_orig.max(), y_pred_orig.max()))
axes[0].plot([_lo, _hi], [_lo, _hi], "r--", lw=1)
axes[0].set_xlabel("true"); axes[0].set_ylabel("pred"); axes[0].set_title("Pred vs True (val)")
axes[1].scatter(y_pred_orig, y_true_orig - y_pred_orig, s=10, alpha=0.6, color="#B64342")
axes[1].axhline(0, color="gray", lw=1)
axes[1].set_xlabel("pred"); axes[1].set_ylabel("residual"); axes[1].set_title("Residuals (val)")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/pred_residual.png", dpi=120); plt.close()

# 6.2 系数条形图（前 15）
_top = _rank[:15][::-1]
plt.figure(figsize=(6, max(3, 0.3 * len(_top) + 1)))
plt.barh([str(c)[:20] for c, _ in _top], [v for _, v in _top],
         color=["#0F4D92" if v >= 0 else "#B64342" for _, v in _top])
plt.title("Coefficients (standardized)"); plt.tight_layout()
plt.savefig(f"{OUTPUT_DIR}/feature_importance.png", dpi=120); plt.close()

# 7. 落盘模型（joblib）+ 指标
joblib.dump(model, f"{OUTPUT_DIR}/model.joblib")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"最终 val r2={val_r2:.4f}, train r2={train_r2:.4f}, rmse={metrics['rmse']:.4f}")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **X_train / X_val / X_test / y_* / feature_cols 由预处理产出，直接用**，不要重新读文件、不要重新划分、不要再做 scaler。
- 模型只能是 `LinearRegression` 或 `Ridge`，由 `ALPHA` 常量决定；不要换成别的模型、不要做网格搜索。
- **只在训练集上 fit**，验证集和测试集只 predict。
- 指标一律用 `sklearn.metrics`，且**必须先 `_inv` 反标准化回原始量级再算**（r2/rmse/mae）。
- metrics 必须含 `val_metric_final`（= 验证集 r2）和 `train_metric_final`（= 训练集 r2），诊断靠这两个数判欠拟合/过拟合。
- **保存模型必须且只能用 `joblib.dump(model, f"{OUTPUT_DIR}/model.joblib")`**（不要 pickle、不要 torch.save）。
- matplotlib 必须 `matplotlib.use("Agg")`。
- held-out test 只评估一次，写入 test_r2 / test_rmse / test_n_samples / val_test_gap；X_test 为空则跳过。

## 输出要求

- 落盘 model.joblib / metrics.json / pred_residual.png / feature_importance.png / feature_importance.json。
- 打印最终验证集 r2、训练集 r2 和 rmse。
