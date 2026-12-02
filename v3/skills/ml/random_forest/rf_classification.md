# 随机森林分类训练 Skill

## 描述
用 sklearn `RandomForestClassifier` 做**分类**（二分类 / 多分类）。树的数量、深度、叶子最少样本数、每次分裂考虑的特征比例由配置头给定，类不平衡时用 `class_weight="balanced"`。在预处理产出的 X_train/y_train 上训练，在验证集上算 f1_macro 等指标，输出特征重要性、混淆矩阵，用 joblib 落盘模型。

## 何时使用
`model_kind=random_forest` 且 `task_type` 为 `binary_cls` / `multi_cls`，预处理完成后使用。中小数据量（几百到几万行）的表格分类首选，稳、不容易过拟合。

## 参考案例

```python
import json
import numpy as np
import joblib
import matplotlib
matplotlib.use("Agg")            # 沙箱无显示，必须用非交互后端
import matplotlib.pyplot as plt
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (accuracy_score, precision_score, recall_score,
                             f1_score, confusion_matrix)

# 1. 模型：超参全部来自配置头（n_jobs=1：沙箱 CPU 限流，多线程反而慢）
model = RandomForestClassifier(
    n_estimators=N_ESTIMATORS, max_depth=MAX_DEPTH, min_samples_leaf=MIN_SAMPLES_LEAF,
    max_features=MAX_FEATURES, class_weight=CLASS_WEIGHT,
    random_state=RANDOM_SEED, n_jobs=1,
)

# 2. 训练（只用训练集）
model.fit(X_train, y_train)

# 3. 训练集 / 验证集指标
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

# 4. held-out test 无偏评估：只测一次，不参与任何选择。X_test 为空则跳过。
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

# 5. 特征重要性（也是标签泄露的硬证据：某一列重要性远超其他列时要警惕）
_imp = np.asarray(model.feature_importances_, dtype=np.float64)
_rank = sorted(zip(feature_cols, _imp.tolist()), key=lambda t: -t[1])
metrics["top_features"] = [{"feature": c, "importance": round(float(v), 6)} for c, v in _rank[:15]]
with open(f"{OUTPUT_DIR}/feature_importance.json", "w", encoding="utf-8") as f:
    json.dump([{"feature": c, "score": round(float(v), 6)} for c, v in _rank], f, ensure_ascii=False)

# 6. 诊断图
# 6.1 混淆矩阵
cm = np.array(metrics["confusion_matrix"])
plt.figure(figsize=(5, 4))
plt.imshow(cm, cmap="Blues"); plt.colorbar()
for i in range(cm.shape[0]):
    for j in range(cm.shape[1]):
        plt.text(j, i, cm[i, j], ha="center", va="center")
plt.xlabel("predicted"); plt.ylabel("true"); plt.title("Confusion Matrix")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/confusion_matrix.png", dpi=120); plt.close()

# 6.2 特征重要性（前 15）
_top = _rank[:15][::-1]
plt.figure(figsize=(6, max(3, 0.3 * len(_top) + 1)))
plt.barh([str(c)[:20] for c, _ in _top], [v for _, v in _top], color="#0F4D92")
plt.title("Feature Importance"); plt.tight_layout()
plt.savefig(f"{OUTPUT_DIR}/feature_importance.png", dpi=120); plt.close()

# 7. 落盘模型（joblib）+ 指标
joblib.dump(model, f"{OUTPUT_DIR}/model.joblib", compress=3)   # 随机森林动辄几十 MB，压缩后约 1/3
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"最终 val f1_macro={val_f1:.4f}, train f1_macro={train_f1:.4f}, accuracy={metrics['accuracy']:.4f}")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **X_train / X_val / X_test / y_* / feature_cols 由预处理产出，直接用**，不要重新读文件、不要重新划分、不要再做 scaler。
- 模型只能是 `RandomForestClassifier`，参数来自 `N_ESTIMATORS` / `MAX_DEPTH` / `MIN_SAMPLES_LEAF` / `MAX_FEATURES` / `CLASS_WEIGHT` / `RANDOM_SEED` 常量；`n_jobs=1`；不要换模型、不要做网格搜索。
- 标签是 int64 类别索引，不要 one-hot。
- **只在训练集上 fit**，验证集和测试集只 predict。
- 指标一律用 `sklearn.metrics`，`average="macro"` + `zero_division=0`。
- metrics 必须含 `val_metric_final`（= 验证集 f1_macro）和 `train_metric_final`（= 训练集 f1_macro）。
- **保存模型必须且只能用 `joblib.dump(model, f"{OUTPUT_DIR}/model.joblib", compress=3)`**（随机森林文件大，必须压缩）。
- matplotlib 必须 `matplotlib.use("Agg")`。

## 输出要求

- 落盘 model.joblib / metrics.json / confusion_matrix.png / feature_importance.png / feature_importance.json。
- 打印最终验证集 f1_macro、训练集 f1_macro 和 accuracy。
