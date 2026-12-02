# ANN 分类训练 Skill

## 描述
搭建并训练用于**分类**（二分类/多分类）的全连接神经网络（ANN）。用 CrossEntropyLoss，训练过程记录 train/val 损失与指标、保留 val 最优权重、生成诊断图、落盘模型资产。

## 何时使用
`task_type` 为 `binary_cls` 或 `multi_cls`，预处理完成后使用。二分类也统一走这条路线（输出 2 维 + CrossEntropyLoss），**不用 BCELoss**。

## 参考案例

```python
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import TensorDataset, DataLoader
import numpy as np
import copy, json
import matplotlib
matplotlib.use("Agg")            # 沙箱无显示，必须用非交互后端
import matplotlib.pyplot as plt
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, confusion_matrix

torch.manual_seed(0)             # 固定随机种子，保证可复现（训练随机性大）

# X_train/X_val/y_train/y_val 来自预处理阶段；这里演示直接续用
input_dim = X_train.shape[1]
num_classes = int(len(np.unique(y_train)))   # 类别数来自真实数据

# 1. 张量数据集 + 加载器（标签 int64 类别索引，CrossEntropyLoss 要求）
train_ds = TensorDataset(torch.tensor(X_train, dtype=torch.float32),
                         torch.tensor(y_train, dtype=torch.int64))
val_ds = TensorDataset(torch.tensor(X_val, dtype=torch.float32),
                       torch.tensor(y_val, dtype=torch.int64))
train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(val_ds, batch_size=BATCH_SIZE, shuffle=False)

# 2. 网络：hidden_layers 来自 TrainingPlan；输出层维度 = 类别数、无 softmax
class ANNClassifier(nn.Module):
    def __init__(self, in_dim, hidden, out_dim, p_drop, use_bn, activation):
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
            layers.append(act())             # relu→kaiming / tanh→xavier（下面初始化联动）
            if p_drop > 0:
                layers.append(nn.Dropout(p_drop))
            prev = h
        layers.append(nn.Linear(prev, out_dim))   # 输出层：无 softmax（CrossEntropyLoss 内含）
        self.net = nn.Sequential(*layers)
    def forward(self, x):
        return self.net(x)

model = ANNClassifier(input_dim, HIDDEN_LAYERS, num_classes, DROPOUT_P,
                      USE_BATCHNORM, ACTIVATION)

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

# 4. 损失（类不平衡时传 class_weight，最轻量）+ 优化器
if USE_CLASS_WEIGHT:
    counts = np.bincount(y_train, minlength=num_classes).astype(np.float32)
    weight = torch.tensor(counts.sum() / (counts + 1e-8), dtype=torch.float32)
    criterion = nn.CrossEntropyLoss(weight=weight)
else:
    criterion = nn.CrossEntropyLoss()
# 优化器按 OPTIMIZER 常量选，不写死 Adam —— 否则 plan 里的 optimizer 字段是摆设，
# change_optimizer 优化动作永远无效果（白耗一轮优化且计入停滞计数）。
_opt_map = {"adam": optim.Adam, "sgd": optim.SGD, "rmsprop": optim.RMSprop}
_opt_cls = _opt_map.get(OPTIMIZER, optim.Adam)
if _opt_cls is optim.SGD:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE,
                         momentum=0.9, weight_decay=WEIGHT_DECAY)
else:
    optimizer = _opt_cls(model.parameters(), lr=LEARNING_RATE, weight_decay=WEIGHT_DECAY)

# 5. 训练循环：记录曲线 + 早停 + 保留 val 最优权重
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

    # 验证
    model.eval()
    vloss, y_true, y_pred = 0.0, [], []
    with torch.no_grad():
        for xb, yb in val_loader:
            out = model(xb)
            vloss += criterion(out, yb).item() * len(yb)
            y_pred.extend(torch.argmax(out, dim=1).tolist())
            y_true.extend(yb.tolist())
    val_loss = vloss / len(val_ds)
    val_f1 = f1_score(y_true, y_pred, average="macro", zero_division=0)  # 主裁决指标

    train_loss_hist.append(train_loss)
    val_loss_hist.append(val_loss)
    val_metric_hist.append(val_f1)

    # 保留 val 最优权重（性价比最高的优化，避免死跑过拟合）
    if val_f1 > best_val_metric:
        best_val_metric, best_state, best_epoch = val_f1, copy.deepcopy(model.state_dict()), epoch
        patience_left = EARLY_STOP_PATIENCE
    else:
        patience_left -= 1
    print(f"epoch {epoch+1:3d}  train_loss {train_loss:.4f}  val_loss {val_loss:.4f}  val_f1 {val_f1:.4f}")
    if USE_EARLY_STOPPING and patience_left <= 0:
        print(f"早停于 epoch {epoch+1}，最优 epoch {best_epoch+1}")
        break

# 6. 训练结束加载 val 最优权重（不是最后一版）
model.load_state_dict(best_state)

# 7. 最终指标（验证集，一律用 sklearn.metrics）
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

# 7.5 held-out test 无偏评估：只对交付的 val 最优模型测一次，不参与任何优化选择。
#     test 与 val 的 gap 即"优化在 val 上的过拟合量"（选择偏差读数）。test 为空则跳过。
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
    # 小样本 test 的粗略标准误（±1.96·sqrt(p(1-p)/n)），提醒指标的抖动范围
    _p = metrics["test_accuracy"]
    metrics["test_ci95_halfwidth"] = float(1.96 * (max(_p*(1-_p), 1e-9) / max(n_test, 1)) ** 0.5)
    print(f"held-out test: f1_macro={test_f1:.4f}, n={n_test}, "
          f"val-test gap={metrics['val_test_gap']:+.4f}, ±{metrics['test_ci95_halfwidth']:.3f}(95%CI)")

# 8. 诊断图（Agg 后端存 PNG，供外评审多模态读图）
# 8.1 train/val 损失双曲线（诊断总开关：欠拟合/过拟合）
plt.figure(figsize=(6, 4))
plt.plot(train_loss_hist, label="train_loss")
plt.plot(val_loss_hist, label="val_loss")
plt.xlabel("epoch"); plt.ylabel("loss"); plt.legend(); plt.title("Loss Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/loss_curve.png", dpi=120); plt.close()

# 8.2 val 主指标曲线
plt.figure(figsize=(6, 4))
plt.plot(val_metric_hist, label="val_f1_macro", color="#0F4D92")
plt.xlabel("epoch"); plt.ylabel("f1_macro"); plt.legend(); plt.title("Val Metric Curve")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/metric_curve.png", dpi=120); plt.close()

# 8.3 混淆矩阵（看召回低在哪一类）
cm = np.array(metrics["confusion_matrix"])
plt.figure(figsize=(5, 4))
plt.imshow(cm, cmap="Blues"); plt.colorbar()
for i in range(cm.shape[0]):
    for j in range(cm.shape[1]):
        plt.text(j, i, cm[i, j], ha="center", va="center")
plt.xlabel("predicted"); plt.ylabel("true"); plt.title("Confusion Matrix")
plt.tight_layout(); plt.savefig(f"{OUTPUT_DIR}/confusion_matrix.png", dpi=120); plt.close()

# 9. 落盘模型资产（torch.save state_dict + 指标）
torch.save(model.state_dict(), f"{OUTPUT_DIR}/model.pth")
with open(f"{OUTPUT_DIR}/metrics.json", "w", encoding="utf-8") as f:
    json.dump(metrics, f, ensure_ascii=False, indent=2)
print(f"最终 val f1_macro={metrics['f1_macro']:.4f}, accuracy={metrics['accuracy']:.4f}")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **输出层维度 = 类别数，绝不手动加 softmax**（CrossEntropyLoss 内含 softmax）。
- **标签必须是 int64 类别索引**，不是 one-hot。
- 类别数来自真实数据 `len(np.unique(y_train))`，不硬编码。
- 用 relu → 配 kaiming 初始化；若改 tanh 激活，初始化同步换 xavier。
- **必须保留 val 最优权重并在训练结束加载**（`copy.deepcopy` + `load_state_dict`），不能用最后一版。
- 指标一律用 `sklearn.metrics`，分类用 `average="macro"` + `zero_division=0`，不手写。
- matplotlib 必须 `matplotlib.use("Agg")`（沙箱无显示）。
- 固定 `torch.manual_seed(0)`，缓解训练随机性。
- 类不平衡时给 CrossEntropyLoss 传 `weight`（优先于重采样）。
- **held-out test 只对 val 最优模型评估一次**（预处理产出的 X_test/y_test），写入 metrics 的 test_f1_macro/test_accuracy/test_n_samples/val_test_gap。test 绝不参与训练或模型选择。X_test 为空则跳过。
- **【结构契约，不可改】网络必须是 `self.net = nn.Sequential(...)`，堆叠顺序固定为 `Linear → [BatchNorm1d] → 激活 → [Dropout]`，末层为裸 `Linear`。** 成员名必须叫 `net`（不能是 `layers`/`model`/`fc`），因为 `state_dict` 的键名（`net.0.weight`）是交付后本地重建网络的唯一依据 —— 模型类只存在于沙箱里，沙箱销毁后只剩权重文件，本地靠这个契约还原结构才能做推理。改了成员名或堆叠顺序会导致交付的模型无法加载。

## 输出要求

- 每 epoch 打印 train_loss / val_loss / val 主指标。
- 落盘 model.pth / metrics.json / loss_curve.png / metric_curve.png / confusion_matrix.png。
- 若有 test 集，打印 held-out test f1_macro、样本数、val-test gap。
- 打印最终验证集 f1_macro 和 accuracy。
