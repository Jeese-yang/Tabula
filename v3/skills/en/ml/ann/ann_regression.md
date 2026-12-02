# ANN regression training Skill

## Description
Build and train a fully connected neural network for **regression** (predicting continuous values). Use MSE/MAE/SmoothL1 loss, a one-dimensional output without activation, record train/val losses and R², retain weights with the best validation score, generate diagnostic plots (predicted vs. true scatter and residual plots), and save model assets.

## When to use
Use after preprocessing when `task_type` is `regression`.

## Examples

```python
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import TensorDataset, DataLoader
import numpy as np
import copy, json, os, pickle
import matplotlib
matplotlib.use("Agg")            # No display in the sandbox; a non-interactive backend is required
import matplotlib.pyplot as plt
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

torch.manual_seed(0)             # Fix the random seed

input_dim = X_train.shape[1]

# Load the regression target scaler saved during preprocessing. Training uses standardized targets, but final
# rmse/mae must use the original scale for business meaning. r2 is scale-independent; restore it too for consistency.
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

# 1. Tensor datasets (float regression labels reshaped as column vectors to match outputs)
train_ds = TensorDataset(torch.tensor(X_train, dtype=torch.float32),
                         torch.tensor(y_train, dtype=torch.float32).view(-1, 1))
val_ds = TensorDataset(torch.tensor(X_val, dtype=torch.float32),
                       torch.tensor(y_val, dtype=torch.float32).view(-1, 1))
train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(val_ds, batch_size=BATCH_SIZE, shuffle=False)

# 2. Network: output dimension = 1, without activation
class ANNRegressor(nn.Module):
    def __init__(self, in_dim, hidden, p_drop, use_bn, activation):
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
            layers.append(act())
            if p_drop > 0:
                layers.append(nn.Dropout(p_drop))
            prev = h
        layers.append(nn.Linear(prev, 1))    # One-dimensional output layer without activation
        self.net = nn.Sequential(*layers)
    def forward(self, x):
        return self.net(x)

model = ANNRegressor(input_dim, HIDDEN_LAYERS, DROPOUT_P, USE_BATCHNORM, ACTIVATION)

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

# 4. Loss (LOSS_FUNCTION comes from TrainingPlan) and optimizer
#    mse: nn.MSELoss  mae: nn.L1Loss  smooth_l1: nn.SmoothL1Loss (helps with exploding MSE gradients)
_loss_map = {"mse": nn.MSELoss, "mae": nn.L1Loss, "smooth_l1": nn.SmoothL1Loss}
criterion = _loss_map[LOSS_FUNCTION]()
# Select the optimizer from OPTIMIZER, never hardcode Adam; otherwise the plan's optimizer field is ignored and
# change_optimizer has no effect, wasting an optimization round while increasing the stagnation counter.
_opt_map = {"adam": optim.Adam, "sgd": optim.SGD, "rmsprop": optim.RMSprop}
_opt_cls = _opt_map.get(OPTIMIZER, optim.Adam)
if _opt_cls is optim.SGD:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE,
                         momentum=0.9, weight_decay=WEIGHT_DECAY)
else:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE, weight_decay=WEIGHT_DECAY)

# 5. Training loop: record curves, early stopping, and best validation weights (higher regression R² is better)
train_loss_hist, val_loss_hist, val_metric_hist = [], [], []
best_val_r2, best_state, best_epoch, patience_left = -1e9, None, 0, EARLY_STOP_PATIENCE
for epoch in range(NUM_EPOCHS):
    model.train()
    running = 0.0
    for xb, yb in train_loader:
        optimizer.zero_grad()
        loss = criterion(model(xb), yb)
        loss.backward()
        if GRAD_CLIP is not None:            # Gradient clipping to control exploding gradients
            nn.utils.clip_grad_norm_(model.parameters(), GRAD_CLIP)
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
            y_pred.extend(out.view(-1).tolist())
            y_true.extend(yb.view(-1).tolist())
    val_loss = vloss / len(val_ds)
    val_r2 = r2_score(y_true, y_pred)        # Primary decision metric

    train_loss_hist.append(train_loss)
    val_loss_hist.append(val_loss)
    val_metric_hist.append(val_r2)

    if val_r2 > best_val_r2:
        best_val_r2, best_state, best_epoch = val_r2, copy.deepcopy(model.state_dict()), epoch
        patience_left = EARLY_STOP_PATIENCE
    else:
        patience_left -= 1
    print(f"epoch {epoch+1:3d}  train_loss {train_loss:.4f}  val_loss {val_loss:.4f}  val_r2 {val_r2:.4f}")
    if USE_EARLY_STOPPING and patience_left <= 0:
        print(f"Early stopping at epoch {epoch+1}, best epoch {best_epoch+1}")
        break

# 6. Load weights with the best validation score
model.load_state_dict(best_state)

# 7. Final metrics (validation set, sklearn.metrics): inverse-transform to the original scale for meaningful rmse/mae
model.eval()
y_true, y_pred = [], []
with torch.no_grad():
    for xb, yb in val_loader:
        y_pred.extend(model(xb).view(-1).tolist())
        y_true.extend(yb.view(-1).tolist())
y_true_orig = _inv(y_true)        # Restore the original scale (e.g., actual sales values)
y_pred_orig = _inv(y_pred)
rmse = float(np.sqrt(mean_squared_error(y_true_orig, y_pred_orig)))
metrics = {
    "task_type": TASK_TYPE,
    "rmse": rmse,
    "mae": float(mean_absolute_error(y_true_orig, y_pred_orig)),
    "r2": float(r2_score(y_true_orig, y_pred_orig)),
    "best_epoch": best_epoch,
}

# 7.5 Unbiased held-out test evaluation: evaluate only the delivered model with the best validation score once; never use it for selection.
#     The val-test r2 gap measures overfitting to the validation set during optimization (selection bias). Skip if test is empty.
if len(X_test) > 0:
    test_ds = TensorDataset(torch.tensor(X_test, dtype=torch.float32),
                            torch.tensor(y_test, dtype=torch.float32))
    yt_true, yt_pred = [], []
    with torch.no_grad():
        for xb, yb in DataLoader(test_ds, batch_size=BATCH_SIZE, shuffle=False):
            yt_pred.extend(model(xb).view(-1).tolist())
            yt_true.extend(yb.view(-1).tolist())
    yt_true_orig, yt_pred_orig = _inv(yt_true), _inv(yt_pred)
    test_r2 = float(r2_score(yt_true_orig, yt_pred_orig))
    metrics["test_r2"] = test_r2
    metrics["test_rmse"] = float(np.sqrt(mean_squared_error(yt_true_orig, yt_pred_orig)))
    metrics["test_n_samples"] = len(yt_true)
    metrics["val_test_gap"] = float(metrics["r2"] - test_r2)
    print(f"held-out test: r2={test_r2:.4f}, n={len(yt_true)}, val-test gap={metrics['val_test_gap']:+.4f}")

# 8. Diagnostic plots
# 8.1 Train/val loss curves
plt.figure(figsize=(6, 4))
plt.plot(train_loss_hist, label="train_loss")
plt.plot(val_loss_hist, label="val_loss")
plt.xlabel("epoch"); plt.ylabel("loss"); plt.legend(); plt.title("Loss Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/loss_curve.png", dpi=120); plt.close()

# 8.2 Validation R² curve
plt.figure(figsize=(6, 4))
plt.plot(val_metric_hist, label="val_r2", color="#0F4D92")
plt.xlabel("epoch"); plt.ylabel("r2"); plt.legend(); plt.title("Val R2 Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/metric_curve.png", dpi=120); plt.close()

# 8.3 Predicted vs. true scatter and residual plots (regression error distribution); use the original scale for readability
yt, yp = y_true_orig, y_pred_orig
fig, axes = plt.subplots(1, 2, figsize=(10, 4))
axes[0].scatter(yt, yp, s=10, alpha=0.5, color="#0F4D92")
lim = [min(yt.min(), yp.min()), max(yt.max(), yp.max())]
axes[0].plot(lim, lim, "r--")           # Ideal diagonal
axes[0].set_xlabel("true"); axes[0].set_ylabel("predicted"); axes[0].set_title("Pred vs True")
axes[1].scatter(yp, yt - yp, s=10, alpha=0.5, color="#42949E")
axes[1].axhline(0, color="r", ls="--")
axes[1].set_xlabel("predicted"); axes[1].set_ylabel("residual"); axes[1].set_title("Residuals")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/pred_residual.png", dpi=120); plt.close()

# 9. Save model assets
torch.save(model.state_dict(), f"{OUTPUT_DIR}/model.pth")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"Final val r2={metrics['r2']:.4f}, rmse={metrics['rmse']:.4f}")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Output dimension = 1, without activation** (no sigmoid/softmax for regression).
- **Use float labels and `.view(-1, 1)`** to align with model output `(N, 1)`; otherwise broadcasting causes incorrect MSELoss calculations.
- Select mse / mae / smooth_l1 according to TrainingPlan; prefer smooth_l1 or add grad_clip for exploding gradients.
- Pair relu with kaiming; switching to tanh also requires switching to xavier.
- **Retain weights with the best validation score (maximum R²) and load them after training**.
- Use `sklearn.metrics` (rmse = `sqrt(mean_squared_error)`); do not implement metrics manually.
- **The regression target is standardized during preprocessing**: training uses the standardized scale for stable losses/gradients, but rmse/mae/r2 saved in `metrics.json` must be computed after `target_scaler.inverse_transform` (`target_scaler.pkl`) restores predictions and true values to the original scale. Otherwise rmse≈1 has no business meaning. Scatter/residual plots must also use the original scale. If no scaler exists (no standardization), compute metrics as-is.
- matplotlib must use `matplotlib.use("Agg")`; fix `torch.manual_seed(0)`.
- **Evaluate the held-out test set once, using only the model with the best validation score** (X_test/y_test from preprocessing; inverse-transform with `_inv` as well). Write test_r2/test_rmse/test_n_samples/val_test_gap into metrics. Never use test for training or model selection. Skip if X_test is empty.
- **Structural contract; do not change: the network must use `self.net = nn.Sequential(...)`, with the fixed order `Linear → [BatchNorm1d] → activation → [Dropout]` and a final bare `Linear` layer.** The member must be named `net` (never `layers`/`model`/`fc`): `state_dict` keys such as `net.0.weight` are the only basis for reconstructing the network locally after delivery. The model class exists only in the sandbox; after it is destroyed, only the weights remain. Local inference relies on this contract to rebuild the architecture. Changing the member name or layer order makes the delivered model unloadable.

## Output

- Print train_loss / val_loss / val_r2 each epoch.
- Save model.pth / metrics.json / loss_curve.png / metric_curve.png / pred_residual.png.
- Print final validation set r2 and rmse.
