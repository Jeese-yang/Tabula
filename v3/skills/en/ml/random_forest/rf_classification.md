# Random forest classification training Skill

## Description
Use sklearn `RandomForestClassifier` for **classification** (binary/multiclass). The configuration header supplies tree count, depth, minimum leaf samples, and feature fraction considered at each split; use `class_weight="balanced"` for class imbalance. Train on X_train/y_train from preprocessing, compute f1_macro and other validation set metrics, output feature importance and a confusion matrix, and save the model with joblib.

## When to use
Use after preprocessing when `model_kind=random_forest` and `task_type` is `binary_cls` / `multi_cls`. A preferred choice for tabular classification with small to medium datasets (hundreds to tens of thousands of rows): stable and less prone to overfitting.

## Examples

```python
import json
import numpy as np
import joblib
import matplotlib
matplotlib.use("Agg")            # No display in the sandbox; a non-interactive backend is required
import matplotlib.pyplot as plt
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (accuracy_score, precision_score, recall_score,
                             f1_score, confusion_matrix)

# 1. Model: all hyperparameters come from the configuration header (n_jobs=1: sandbox CPU throttling makes threads slower)
model = RandomForestClassifier(
    n_estimators=N_ESTIMATORS, max_depth=MAX_DEPTH, min_samples_leaf=MIN_SAMPLES_LEAF,
    max_features=MAX_FEATURES, class_weight=CLASS_WEIGHT,
    random_state=RANDOM_SEED, n_jobs=1,
)

# 2. Train using only the training set
model.fit(X_train, y_train)

# 3. Training set / validation set metrics
_tr_pred = model.predict(X_train)
y_pred = model.predict(X_val)
y_true = np.asarray(y_val).astype(np.int64)
train_f1 = float(f1_score(y_train, _tr_pred, average="macro", zero_division=0))
val_f1 = float(f1_score(y_true, y_pred, average="macro", zero_division=0))
metrics = {
    "task_type": TASK_TYPE,
    "model_kind": "random_forest",
    "accuracy": float(accuracy_score(y_true, y_pred)),
    "precision_macro": float(precision_score(y_true, y_pred, average="macro", zero_division=0)),
    "recall_macro": float(recall_score(y_true, y_pred, average="macro", zero_division=0)),
    "f1_macro": val_f1,
    "confusion_matrix": confusion_matrix(y_true, y_pred).tolist(),
    "n_classes": int(len(np.unique(y_train))),
    "val_metric_final": val_f1,
    "train_metric_final": train_f1,
}

# 4. Unbiased held-out test evaluation: evaluate once, never use for selection. Skip if X_test is empty.
if len(X_test) > 0:
    yt_true = np.asarray(y_test).astype(np.int64)
    yt_pred = model.predict(X_test)
    test_f1 = float(f1_score(yt_true, yt_pred, average="macro", zero_division=0))
    n_test = int(len(yt_true))
    metrics["test_f1_macro"] = test_f1
    metrics["test_accuracy"] = float(accuracy_score(yt_true, yt_pred))
    metrics["test_n_samples"] = n_test
    metrics["val_test_gap"] = float(val_f1 - test_f1)
    _p = metrics["test_accuracy"]
    metrics["test_ci95_halfwidth"] = float(1.96 * (max(_p * (1 - _p), 1e-9) / max(n_test, 1)) ** 0.5)
    print(f"held-out test: f1_macro={test_f1:.4f}, n={n_test}, val-test gap={metrics['val_test_gap']:+.4f}")

# 5. Feature importance (also evidence of label leakage: be wary if one column dominates all others)
_imp = np.asarray(model.feature_importances_, dtype=np.float64)
_rank = sorted(zip(feature_cols, _imp.tolist()), key=lambda t: -t[1])
metrics["top_features"] = [{"feature": c, "importance": round(float(v), 6)} for c, v in _rank[:15]]
with open(f"{OUTPUT_DIR}/feature_importance.json", "w", encoding="utf-8") as f:
    json.dump([{"feature": c, "score": round(float(v), 6)} for c, v in _rank], f, ensure_ascii=False)

# 6. Diagnostic plots
# 6.1 Confusion matrix
cm = np.array(metrics["confusion_matrix"])
plt.figure(figsize=(5, 4))
plt.imshow(cm, cmap="Blues"); plt.colorbar()
for i in range(cm.shape[0]):
    for j in range(cm.shape[1]):
        plt.text(j, i, cm[i, j], ha="center", va="center")
plt.xlabel("predicted"); plt.ylabel("true"); plt.title("Confusion Matrix")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/confusion_matrix.png", dpi=120); plt.close()

# 6.2 Feature importance (top 15)
_top = _rank[:15][::-1]
plt.figure(figsize=(6, max(3, 0.3 * len(_top) + 1)))
plt.barh([str(c)[:20] for c, _ in _top], [v for _, v in _top], color="#0F4D92")
plt.title("Feature Importance"); plt.tight_layout()
plt.savefig(f"{OUTPUT_DIR}/feature_importance.png", dpi=120); plt.close()

# 7. Save model (joblib) and metrics
joblib.dump(model, f"{OUTPUT_DIR}/model.joblib", compress=3)   # Random forests can reach tens of MB; compression reduces size to about one third
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"Final val f1_macro={val_f1:.4f}, train f1_macro={train_f1:.4f}, accuracy={metrics['accuracy']:.4f}")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Use X_train / X_val / X_test / y_* / feature_cols from preprocessing directly**; do not reread files, resplit, or apply another scaler.
- Use only `RandomForestClassifier`, with parameters from `N_ESTIMATORS` / `MAX_DEPTH` / `MIN_SAMPLES_LEAF` / `MAX_FEATURES` / `CLASS_WEIGHT` / `RANDOM_SEED` constants; set `n_jobs=1`. Do not switch models or run grid search.
- Labels are int64 class indices, not one-hot.
- **Fit only the training set**; predict only for the validation set and test set.
- Always use `sklearn.metrics` with `average="macro"` + `zero_division=0`.
- metrics must include `val_metric_final` (= validation set f1_macro) and `train_metric_final` (= training set f1_macro).
- **Save the model only with `joblib.dump(model, f"{OUTPUT_DIR}/model.joblib", compress=3)`** (random forest files are large; compression is required).
- matplotlib must use `matplotlib.use("Agg")`.

## Output

- Save model.joblib / metrics.json / confusion_matrix.png / feature_importance.png / feature_importance.json.
- Print final validation set f1_macro, training set f1_macro, and accuracy.
