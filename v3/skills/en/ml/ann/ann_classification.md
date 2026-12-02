# ANN classification training Skill

## Description
Build and train a fully connected neural network (ANN) for **classification** (binary/multiclass). Use CrossEntropyLoss, record train/val losses and metrics, retain weights with the best validation score, generate diagnostic plots, and save model assets.

## When to use
Use after preprocessing when `task_type` is `binary_cls` or `multi_cls`. Binary classification follows the same approach (2-dimensional output + CrossEntropyLoss); **do not use BCELoss**.

## Examples

```python
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import TensorDataset, DataLoader
import numpy as np
import copy, json
import matplotlib
matplotlib.use("Agg")            # No display in the sandbox; a non-interactive backend is required
import matplotlib.pyplot as plt
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, confusion_matrix

torch.manual_seed(0)             # Fix the random seed for reproducibility (training has substantial randomness)

# Reuse X_train/X_val/y_train/y_val from preprocessing directly
input_dim = X_train.shape[1]
num_classes = int(len(np.unique(y_train)))   # Derive the number of classes from actual data

# 1. Tensor datasets and loaders (int64 class indices required by CrossEntropyLoss)
train_ds = TensorDataset(torch.tensor(X_train, dtype=torch.float32),
                         torch.tensor(y_train, dtype=torch.int64))
val_ds = TensorDataset(torch.tensor(X_val, dtype=torch.float32),
                       torch.tensor(y_val, dtype=torch.int64))
train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(val_ds, batch_size=BATCH_SIZE, shuffle=False)

# 2. Network: hidden_layers comes from TrainingPlan; output dimension = class count, without softmax
class ANNClassifier(nn.Module):
    def __init__(self, in_dim, hidden, out_dim, p_drop, use_bn, activation):
        super().__init__()
        # The activation must come from ACTIVATION, never a hardcoded nn.ReLU(): local reconstruction after delivery uses
        # training_plan.activation. Hardcoding can create a mismatch: the plan says tanh but the weights were trained with relu.
        # Matching shapes still pass strict loading, silently corrupting predictions; only pre-delivery inference verification catches it.
        act = {"relu": nn.ReLU, "tanh": nn.Tanh}.get(activation, nn.ReLU)
        layers, prev = [], in_dim
        for h in hidden:
            layers.append(nn.Linear(prev, h))
            if use_bn:
                layers.append(nn.BatchNorm1d(h))
            layers.append(act())             # relu -> kaiming / tanh -> xavier (initialization below follows the activation)
            if p_drop > 0:
                layers.append(nn.Dropout(p_drop))
            prev = h
        layers.append(nn.Linear(prev, out_dim))   # Output layer: no softmax (included in CrossEntropyLoss)
        self.net = nn.Sequential(*layers)
    def forward(self, x):
        return self.net(x)

model = ANNClassifier(input_dim, HIDDEN_LAYERS, num_classes, DROPOUT_P,
                      USE_BATCHNORM, ACTIVATION)

# 3. Weight initialization follows the activation: relu -> kaiming, tanh -> xavier
for m in model.modules():
    if isinstance(m, nn.Linear):
        if WEIGHT_INIT == "xavier" or ACTIVATION == "tanh":
            nn.init.xavier_uniform_(m.weight)
        elif WEIGHT_INIT == "default":
            pass                             # Use PyTorch default initialization
        else:
            nn.init.kaiming_uniform_(m.weight, nonlinearity="relu")
        nn.init.zeros_(m.bias)

# 4. Loss (pass class_weight for class imbalance; the simplest approach) and optimizer
if USE_CLASS_WEIGHT:
    counts = np.bincount(y_train, minlength=num_classes).astype(np.float32)
    weight = torch.tensor(counts.sum() / (counts + 1e-8), dtype=torch.float32)
    criterion = nn.CrossEntropyLoss(weight=weight)
else:
    criterion = nn.CrossEntropyLoss()
# Select the optimizer from OPTIMIZER, never hardcode Adam; otherwise the plan's optimizer field is ignored and
# change_optimizer has no effect, wasting an optimization round while increasing the stagnation counter.
_opt_map = {"adam": optim.Adam, "sgd": optim.SGD, "rmsprop": optim.RMSprop}
_opt_cls = _opt_map.get(OPTIMIZER, optim.Adam)
if _opt_cls is optim.SGD:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE,
                         momentum=0.9, weight_decay=WEIGHT_DECAY)
else:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE, weight_decay=WEIGHT_DECAY)

# 5. Training loop: record curves, use early stopping, and retain weights with the best validation score
train_loss_hist, val_loss_hist, val_metric_hist = [], [], []
best_val_metric, best_state, best_epoch, patience_left = -1.0, None, 0, EARLY_STOP_PATIENCE
for epoch in range(NUM_EPOCHS):
    model.train()
    running = 0.0
    for xb, yb in train_loader:
        optimizer.zero_grad()
        loss = criterion(model(xb), yb)
        loss.backward()
        optimizer.step()
        running += loss.item() * len(yb)
    train_loss = running / len(train_ds)

    # Validation
    model.eval()
    vloss, y_true, y_pred = 0.0, [], []
    with torch.no_grad():
        for xb, yb in val_loader:
            out = model(xb)
            vloss += criterion(out, yb).item() * len(yb)
            y_pred.extend(torch.argmax(out, dim=1).tolist())
            y_true.extend(yb.tolist())
    val_loss = vloss / len(val_ds)
    val_f1 = f1_score(y_true, y_pred, average="macro", zero_division=0)  # Primary decision metric

    train_loss_hist.append(train_loss)
    val_loss_hist.append(val_loss)
    val_metric_hist.append(val_f1)

    # Retain weights with the best validation score (an efficient safeguard against continued overfitting)
    if val_f1 > best_val_metric:
        best_val_metric, best_state, best_epoch = val_f1, copy.deepcopy(model.state_dict()), epoch
        patience_left = EARLY_STOP_PATIENCE
    else:
        patience_left -= 1
    print(f"epoch {epoch+1:3d}  train_loss {train_loss:.4f}  val_loss {val_loss:.4f}  val_f1 {val_f1:.4f}")
    if USE_EARLY_STOPPING and patience_left <= 0:
        print(f"Early stopping at epoch {epoch+1}, best epoch {best_epoch+1}")
        break

# 6. Load weights with the best validation score after training, rather than the final weights
model.load_state_dict(best_state)

# 7. Final metrics (validation set; always use sklearn.metrics)
model.eval()
y_true, y_pred = [], []
with torch.no_grad():
    for xb, yb in val_loader:
        y_pred.extend(torch.argmax(model(xb), dim=1).tolist())
        y_true.extend(yb.tolist())
metrics = {
    "task_type": TASK_TYPE,
    "accuracy": float(accuracy_score(y_true, y_pred)),
    "precision_macro": float(precision_score(y_true, y_pred, average="macro", zero_division=0)),
    "recall_macro": float(recall_score(y_true, y_pred, average="macro", zero_division=0)),
    "f1_macro": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
    "confusion_matrix": confusion_matrix(y_true, y_pred).tolist(),
    "best_epoch": best_epoch,
}

# 7.5 Unbiased held-out test evaluation: evaluate only the delivered model with the best validation score once; never use it for selection.
#     The val-test gap measures overfitting to the validation set during optimization (selection bias). Skip if test is empty.
if len(X_test) > 0:
    yt_true, yt_pred = [], []
    test_ds = TensorDataset(torch.tensor(X_test, dtype=torch.float32),
                            torch.tensor(y_test, dtype=torch.int64))
    with torch.no_grad():
        for xb, yb in DataLoader(test_ds, batch_size=BATCH_SIZE, shuffle=False):
            yt_pred.extend(torch.argmax(model(xb), dim=1).tolist())
            yt_true.extend(yb.tolist())
    n_test = len(yt_true)
    test_f1 = float(f1_score(yt_true, yt_pred, average="macro", zero_division=0))
    metrics["test_f1_macro"] = test_f1
    metrics["test_accuracy"] = float(accuracy_score(yt_true, yt_pred))
    metrics["test_n_samples"] = n_test
    metrics["val_test_gap"] = float(metrics["f1_macro"] - test_f1)
    # Approximate uncertainty for a small test set (+/-1.96*sqrt(p(1-p)/n)) to indicate metric variability
    _p = metrics["test_accuracy"]
    metrics["test_ci95_halfwidth"] = float(1.96 * (max(_p*(1-_p), 1e-9) / max(n_test, 1)) ** 0.5)
    print(f"held-out test: f1_macro={test_f1:.4f}, n={n_test}, "
          f"val-test gap={metrics['val_test_gap']:+.4f}, ±{metrics['test_ci95_halfwidth']:.3f}(95%CI)")

# 8. Diagnostic plots (save PNG with Agg for multimodal external review)
# 8.1 Train/val loss curves (the main diagnostic for underfitting/overfitting)
plt.figure(figsize=(6, 4))
plt.plot(train_loss_hist, label="train_loss")
plt.plot(val_loss_hist, label="val_loss")
plt.xlabel("epoch"); plt.ylabel("loss"); plt.legend(); plt.title("Loss Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/loss_curve.png", dpi=120); plt.close()

# 8.2 Validation primary metric curve
plt.figure(figsize=(6, 4))
plt.plot(val_metric_hist, label="val_f1_macro", color="#0F4D92")
plt.xlabel("epoch"); plt.ylabel("f1_macro"); plt.legend(); plt.title("Val Metric Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/metric_curve.png", dpi=120); plt.close()

# 8.3 Confusion matrix (identify classes with low recall)
cm = np.array(metrics["confusion_matrix"])
plt.figure(figsize=(5, 4))
plt.imshow(cm, cmap="Blues"); plt.colorbar()
for i in range(cm.shape[0]):
    for j in range(cm.shape[1]):
        plt.text(j, i, cm[i, j], ha="center", va="center")
plt.xlabel("predicted"); plt.ylabel("true"); plt.title("Confusion Matrix")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/confusion_matrix.png", dpi=120); plt.close()

# 9. Save model assets (torch.save state_dict and metrics)
torch.save(model.state_dict(), f"{OUTPUT_DIR}/model.pth")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"Final val f1_macro={metrics['f1_macro']:.4f}, accuracy={metrics['accuracy']:.4f}")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Output dimension = number of classes; never add softmax manually** (CrossEntropyLoss includes softmax).
- **Labels must be int64 class indices**, not one-hot.
- Derive the number of classes from actual data using `len(np.unique(y_train))`; do not hardcode it.
- Pair relu with kaiming initialization; switching to tanh requires switching initialization to xavier.
- **Retain weights with the best validation score and load them after training** (`copy.deepcopy` + `load_state_dict`); do not use the final weights.
- Always use `sklearn.metrics`; for classification, use `average="macro"` + `zero_division=0`. Do not implement metrics manually.
- matplotlib must use `matplotlib.use("Agg")` (no display in the sandbox).
- Fix `torch.manual_seed(0)` to reduce training randomness.
- Pass `weight` to CrossEntropyLoss for class imbalance (preferred over resampling).
- **Evaluate the held-out test set once, using only the model with the best validation score** (X_test/y_test from preprocessing). Write test_f1_macro/test_accuracy/test_n_samples/val_test_gap into metrics. Never use test for training or model selection. Skip if X_test is empty.
- **Structural contract; do not change: the network must use `self.net = nn.Sequential(...)`, with the fixed order `Linear → [BatchNorm1d] → activation → [Dropout]` and a final bare `Linear` layer.** The member must be named `net` (never `layers`/`model`/`fc`): `state_dict` keys such as `net.0.weight` are the only basis for reconstructing the network locally after delivery. The model class exists only in the sandbox; after it is destroyed, only the weights remain. Local inference relies on this contract to rebuild the architecture. Changing the member name or layer order makes the delivered model unloadable.

## Output

- Print train_loss / val_loss / the primary validation metric each epoch.
- Save model.pth / metrics.json / loss_curve.png / metric_curve.png / confusion_matrix.png.
- If a test set exists, print held-out test f1_macro, sample count, and val-test gap.
- Print final validation set f1_macro and accuracy.
