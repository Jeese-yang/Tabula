# Linear regression training Skill

## Description
Use sklearn linear models for **regression** (predicting continuous values): ordinary least squares LinearRegression when `ALPHA=0`, or Ridge with L2 regularization when `ALPHA>0`. Train on X_train/y_train from preprocessing, compute validation set R²/RMSE/MAE (after inverse transformation to the original scale), output a coefficient table and diagnostic plots, and save the model with joblib.

## When to use
Use after preprocessing when `model_kind=linear` and `task_type=regression`. Suitable for smaller datasets with roughly linear relationships when users want to quantify each factor's influence.

## Examples

```python
import json, os, pickle
import numpy as np
import joblib
import matplotlib
matplotlib.use("Agg")            # No display in the sandbox; a non-interactive backend is required
import matplotlib.pyplot as plt
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

# Load the regression target scaler saved during preprocessing. Inverse-transform to the original scale before computing metrics.
_target_scaler = None
_ts_path = f"{OUTPUT_DIR}/target_scaler.pkl"
if os.path.exists(_ts_path):
    with open(_ts_path, "rb") as _f:
        _target_scaler = pickle.load(_f)

def _inv(arr):
    """Restore regression values to the original scale; return unchanged if no scaler is available."""
    a = np.asarray(arr, dtype=np.float64).reshape(-1, 1)
    if _target_scaler is not None:
        a = _target_scaler.inverse_transform(a)
    return a.ravel()

# 1. Model: ALPHA comes from the configuration header (0 = ordinary least squares, >0 = Ridge regularization)
if ALPHA and ALPHA > 0:
    model = Ridge(alpha=ALPHA, random_state=RANDOM_SEED)
else:
    model = LinearRegression()

# 2. Train using only the training set
model.fit(X_train, y_train)

# 3. Training set / validation set metrics (original scale)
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

# 4. Unbiased held-out test evaluation: evaluate once, never use for selection. Skip if X_test is empty.
if len(X_test) > 0:
    yt_true_orig, yt_pred_orig = _inv(y_test), _inv(model.predict(X_test))
    test_r2 = float(r2_score(yt_true_orig, yt_pred_orig))
    metrics["test_r2"] = test_r2
    metrics["test_rmse"] = float(np.sqrt(mean_squared_error(yt_true_orig, yt_pred_orig)))
    metrics["test_n_samples"] = int(len(yt_true_orig))
    metrics["val_test_gap"] = float(val_r2 - test_r2)
    print(f"held-out test: r2={test_r2:.4f}, n={len(yt_true_orig)}, val-test gap={metrics['val_test_gap']:+.4f}")

# 5. Coefficient table on the standardized scale: larger absolute coefficients mean greater influence, explaining the linear model
_coef = np.asarray(model.coef_, dtype=np.float64).reshape(-1)
_rank = sorted(zip(feature_cols, _coef.tolist()), key=lambda t: -abs(t[1]))
metrics["top_coefficients"] = [{"feature": c, "coef": round(float(v), 6)} for c, v in _rank[:15]]
with open(f"{OUTPUT_DIR}/feature_importance.json", "w", encoding="utf-8") as f:
    json.dump([{"feature": c, "score": round(float(v), 6)} for c, v in _rank], f, ensure_ascii=False)

# 6. Diagnostic plots
# 6.1 Predicted vs. true and residual plots
fig, axes = plt.subplots(1, 2, figsize=(10, 4))
axes[0].scatter(y_true_orig, y_pred_orig, s=10, alpha=0.6, color="#0F4D92")
_lo, _hi = float(min(y_true_orig.min(), y_pred_orig.min())), float(max(y_true_orig.max(), y_pred_orig.max()))
axes[0].plot([_lo, _hi], [_lo, _hi], "r--", lw=1)
axes[0].set_xlabel("true"); axes[0].set_ylabel("pred"); axes[0].set_title("Pred vs True (val)")
axes[1].scatter(y_pred_orig, y_true_orig - y_pred_orig, s=10, alpha=0.6, color="#B64342")
axes[1].axhline(0, color="gray", lw=1)
axes[1].set_xlabel("pred"); axes[1].set_ylabel("residual"); axes[1].set_title("Residuals (val)")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/pred_residual.png", dpi=120); plt.close()

# 6.2 Coefficient bar chart (top 15)
_top = _rank[:15][::-1]
plt.figure(figsize=(6, max(3, 0.3 * len(_top) + 1)))
plt.barh([str(c)[:20] for c, _ in _top], [v for _, v in _top],
         color=["#0F4D92" if v >= 0 else "#B64342" for _, v in _top])
plt.title("Coefficients (standardized)"); plt.tight_layout()
plt.savefig(f"{OUTPUT_DIR}/feature_importance.png", dpi=120); plt.close()

# 7. Save model (joblib) and metrics
joblib.dump(model, f"{OUTPUT_DIR}/model.joblib")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"Final val r2={val_r2:.4f}, train r2={train_r2:.4f}, rmse={metrics['rmse']:.4f}")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Use X_train / X_val / X_test / y_* / feature_cols from preprocessing directly**; do not reread files, resplit, or apply another scaler.
- Use only `LinearRegression` or `Ridge`, selected by the `ALPHA` constant; do not switch to other models or run grid search.
- **Fit only the training set**; predict only for the validation set and test set.
- Always use `sklearn.metrics`, and **use `_inv` to restore the original scale before computing metrics** (r2/rmse/mae).
- metrics must include `val_metric_final` (= validation set r2) and `train_metric_final` (= training set r2); diagnosis uses these to identify underfitting/overfitting.
- **Save the model only with `joblib.dump(model, f"{OUTPUT_DIR}/model.joblib")`** (never pickle or torch.save).
- matplotlib must use `matplotlib.use("Agg")`.
- Evaluate held-out test once and write test_r2 / test_rmse / test_n_samples / val_test_gap; skip if X_test is empty.

## Output

- Save model.joblib / metrics.json / pred_residual.png / feature_importance.png / feature_importance.json.
- Print final validation set r2, training set r2, and rmse.
