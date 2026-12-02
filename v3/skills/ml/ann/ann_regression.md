# ANN 回归训练 Skill

## 描述
搭建并训练用于**回归**（预测连续数值）的全连接神经网络。用 MSE/MAE/SmoothL1 损失，输出层 1 维无激活，记录 train/val 损失与 R²、保留 val 最优权重、生成诊断图（含预测vs真实散点+残差图）、落盘模型资产。

## 何时使用
`task_type` 为 `regression`，预处理完成后使用。

## 参考案例

```python
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import TensorDataset, DataLoader
import numpy as np
import copy, json, os, pickle
import matplotlib
matplotlib.use("Agg")            # 沙箱无显示，必须用非交互后端
import matplotlib.pyplot as plt
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

torch.manual_seed(0)             # 固定随机种子

input_dim = X_train.shape[1]

# 载入回归目标 scaler（预处理阶段已对 y 标准化并落盘）。训练在标准化尺度上进行，
# 但最终 rmse/mae 必须反标准化回原始量级才有业务意义。r2 尺度无关，但为一致也还原。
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

# 1. 张量数据集（回归标签 float，且 reshape 成列向量与输出对齐）
train_ds = TensorDataset(torch.tensor(X_train, dtype=torch.float32),
                         torch.tensor(y_train, dtype=torch.float32).view(-1, 1))
val_ds = TensorDataset(torch.tensor(X_val, dtype=torch.float32),
                       torch.tensor(y_val, dtype=torch.float32).view(-1, 1))
train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(val_ds, batch_size=BATCH_SIZE, shuffle=False)

# 2. 网络：输出层维度 = 1、无激活
class ANNRegressor(nn.Module):
    def __init__(self, in_dim, hidden, p_drop, use_bn, activation):
        super().__init__()
        # 激活必须来自 ACTIVATION 常量，不能写死 nn.ReLU()：交付后本地重建网络时按
        # training_plan 的 activation 还原，写死会造成"plan 说 tanh、权重实际是 relu"，
        # 而形状一致 → strict 加载照样成功 → 预测静默错误（只有交付前的推理复核能抓到）。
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
        layers.append(nn.Linear(prev, 1))    # 输出层 1 维，无激活
        self.net = nn.Sequential(*layers)
    def forward(self, x):
        return self.net(x)

model = ANNRegressor(input_dim, HIDDEN_LAYERS, DROPOUT_P, USE_BATCHNORM, ACTIVATION)

# 3. 权重初始化（与激活联动：relu→kaiming，tanh→xavier）
for m in model.modules():
    if isinstance(m, nn.Linear):
        if WEIGHT_INIT == "xavier" or ACTIVATION == "tanh":
            nn.init.xavier_uniform_(m.weight)
        elif WEIGHT_INIT == "default":
            pass                             # 用 PyTorch 默认初始化
        else:
            nn.init.kaiming_uniform_(m.weight, nonlinearity="relu")
        nn.init.zeros_(m.bias)

# 4. 损失（LOSS_FUNCTION 来自 TrainingPlan）+ 优化器
#    mse: nn.MSELoss  mae: nn.L1Loss  smooth_l1: nn.SmoothL1Loss（治 MSE 梯度爆炸）
_loss_map = {"mse": nn.MSELoss, "mae": nn.L1Loss, "smooth_l1": nn.SmoothL1Loss}
criterion = _loss_map[LOSS_FUNCTION]()
# 优化器按 OPTIMIZER 常量选，不写死 Adam —— 否则 plan 里的 optimizer 字段是摆设，
# change_optimizer 优化动作永远无效果（白耗一轮优化且计入停滞计数）。
_opt_map = {"adam": optim.Adam, "sgd": optim.SGD, "rmsprop": optim.RMSprop}
_opt_cls = _opt_map.get(OPTIMIZER, optim.Adam)
if _opt_cls is optim.SGD:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE,
                         momentum=0.9, weight_decay=WEIGHT_DECAY)
else:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE, weight_decay=WEIGHT_DECAY)

# 5. 训练循环：记录曲线 + 早停 + 保留 val 最优权重（回归用 R² 越大越好）
train_loss_hist, val_loss_hist, val_metric_hist = [], [], []
best_val_r2, best_state, best_epoch, patience_left = -1e9, None, 0, EARLY_STOP_PATIENCE
for epoch in range(NUM_EPOCHS):
    model.train()
    running = 0.0
    for xb, yb in train_loader:
        optimizer.zero_grad()
        loss = criterion(model(xb), yb)
        loss.backward()
        if GRAD_CLIP is not None:            # 梯度裁剪（治爆炸）
            nn.utils.clip_grad_norm_(model.parameters(), GRAD_CLIP)
        optimizer.step()
        running += loss.item() * len(yb)
    train_loss = running / len(train_ds)

    # 验证
    model.eval()
    vloss, y_true, y_pred = 0.0, [], []
    with torch.no_grad():
        for xb, yb in val_loader:
            out = model(xb)
            vloss += criterion(out, yb).item() * len(yb)
            y_pred.extend(out.view(-1).tolist())
            y_true.extend(yb.view(-1).tolist())
    val_loss = vloss / len(val_ds)
    val_r2 = r2_score(y_true, y_pred)        # 主裁决指标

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
        print(f"早停于 epoch {epoch+1}，最优 epoch {best_epoch+1}")
        break

# 6. 加载 val 最优权重
model.load_state_dict(best_state)

# 7. 最终指标（验证集，sklearn.metrics）—— 反标准化回原始量级后再算，rmse/mae 才有业务意义
model.eval()
y_true, y_pred = [], []
with torch.no_grad():
    for xb, yb in val_loader:
        y_pred.extend(model(xb).view(-1).tolist())
        y_true.extend(yb.view(-1).tolist())
y_true_orig = _inv(y_true)        # 还原到原始量级（如销售额真实数值）
y_pred_orig = _inv(y_pred)
rmse = float(np.sqrt(mean_squared_error(y_true_orig, y_pred_orig)))
metrics = {
    "task_type": TASK_TYPE,
    "rmse": rmse,
    "mae": float(mean_absolute_error(y_true_orig, y_pred_orig)),
    "r2": float(r2_score(y_true_orig, y_pred_orig)),
    "best_epoch": best_epoch,
}

# 7.5 held-out test 无偏评估：只对交付的 val 最优模型测一次，不参与任何优化选择。
#     test 与 val 的 r2 gap 即"优化在 val 上的过拟合量"（选择偏差读数）。test 为空则跳过。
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

# 8. 诊断图
# 8.1 train/val 损失双曲线
plt.figure(figsize=(6, 4))
plt.plot(train_loss_hist, label="train_loss")
plt.plot(val_loss_hist, label="val_loss")
plt.xlabel("epoch"); plt.ylabel("loss"); plt.legend(); plt.title("Loss Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/loss_curve.png", dpi=120); plt.close()

# 8.2 val R² 曲线
plt.figure(figsize=(6, 4))
plt.plot(val_metric_hist, label="val_r2", color="#0F4D92")
plt.xlabel("epoch"); plt.ylabel("r2"); plt.legend(); plt.title("Val R2 Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/metric_curve.png", dpi=120); plt.close()

# 8.3 预测vs真实散点 + 残差图（看回归误差分布）—— 用原始量级，图才可读
yt, yp = y_true_orig, y_pred_orig
fig, axes = plt.subplots(1, 2, figsize=(10, 4))
axes[0].scatter(yt, yp, s=10, alpha=0.5, color="#0F4D92")
lim = [min(yt.min(), yp.min()), max(yt.max(), yp.max())]
axes[0].plot(lim, lim, "r--")           # 理想对角线
axes[0].set_xlabel("true"); axes[0].set_ylabel("predicted"); axes[0].set_title("Pred vs True")
axes[1].scatter(yp, yt - yp, s=10, alpha=0.5, color="#42949E")
axes[1].axhline(0, color="r", ls="--")
axes[1].set_xlabel("predicted"); axes[1].set_ylabel("residual"); axes[1].set_title("Residuals")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/pred_residual.png", dpi=120); plt.close()

# 9. 落盘模型资产
torch.save(model.state_dict(), f"{OUTPUT_DIR}/model.pth")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"最终 val r2={metrics['r2']:.4f}, rmse={metrics['rmse']:.4f}")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **输出层维度 = 1、无激活函数**（回归不加 sigmoid/softmax）。
- **标签 float 且 `.view(-1, 1)`** 与模型输出 `(N, 1)` 对齐，否则 MSELoss 会因广播算错。
- 损失从 mse / mae / smooth_l1 中按 TrainingPlan 选；梯度爆炸时优先 smooth_l1 或加 grad_clip。
- 用 relu → 配 kaiming；改 tanh 同步换 xavier。
- **必须保留 val 最优权重（以 R² 最大为准）并在训练结束加载**。
- 指标用 `sklearn.metrics`（rmse 用 `sqrt(mean_squared_error)`），不手写。
- **回归目标已在预处理阶段标准化**：训练在标准化尺度上进行（loss/梯度正常），但落盘的 `metrics.json` 里的 rmse/mae/r2 必须先用 `target_scaler.inverse_transform`（`target_scaler.pkl`）把预测值和真实值还原到原始量级再计算，否则 rmse≈1、无业务意义。散点/残差图同样用原始量级。scaler 不存在时（未标准化）按原样计算。
- matplotlib 必须 `matplotlib.use("Agg")`；固定 `torch.manual_seed(0)`。
- **held-out test 只对 val 最优模型评估一次**（预处理产出的 X_test/y_test，同样 `_inv` 反标准化），写入 metrics 的 test_r2/test_rmse/test_n_samples/val_test_gap。test 绝不参与训练或模型选择。X_test 为空则跳过。
- **【结构契约，不可改】网络必须是 `self.net = nn.Sequential(...)`，堆叠顺序固定为 `Linear → [BatchNorm1d] → 激活 → [Dropout]`，末层为裸 `Linear`。** 成员名必须叫 `net`（不能是 `layers`/`model`/`fc`），因为 `state_dict` 的键名（`net.0.weight`）是交付后本地重建网络的唯一依据 —— 模型类只存在于沙箱里，沙箱销毁后只剩权重文件，本地靠这个契约还原结构才能做推理。改了成员名或堆叠顺序会导致交付的模型无法加载。

## 输出要求

- 每 epoch 打印 train_loss / val_loss / val_r2。
- 落盘 model.pth / metrics.json / loss_curve.png / metric_curve.png / pred_residual.png。
- 打印最终验证集 r2 和 rmse。
