# ANN 训练诊断优化 Skill

## 描述
承载"训练不达标时怎么调"的诊断知识。**核心原则：不做盲目随机搜索，先诊断欠拟合还是过拟合，方向相反地选动作。** 供交付评审读诊断图后定方向、供 optimize_dispatch 覆写 TrainingPlan 时注入 prompt。

## 何时使用
交付评审判定 val 主指标未达阈值时，据此把诊断结论映射为具体优化动作与新超参。恒随分类/回归训练 skill 一起附带。

## 诊断决策树

先读 **train/val 损失双曲线 + 主指标曲线**，这是诊断总开关：

### 1. 欠拟合 underfit —— train 指标低 & val 指标也低（两者都不行）
容量或训练不足。动作（可组合）：
- `add_capacity`：加层 / 加神经元（如 `[128,256,128]` → `[256,512,256,128]`）
- `more_epochs`：损失还在降就多训（配合早停不会浪费）
- `tune_lr`：lr 太小 → 调大（如 1e-4 → 1e-3）
- `tune_batch_size`：batch 过大导致更新太粗 → 调小
- `change_optimizer`：SGD → Adam

### 2. 过拟合 overfit —— train 指标高 & val 指标低（gap 大）
动作（可组合）：
- `add_regularization`：Dropout（p=0.3~0.5）/ BatchNorm / L2（weight_decay=1e-4~1e-3）
- `reduce_capacity`：减层 / 减神经元
- `balance_data`：若同时类不平衡
- 早停已默认常开，可收紧 `early_stop_patience`

### 3. 梯度消失 grad_vanish —— loss 几乎不降 / 梯度范数趋 0
- `fix_init`：确保 relu 配 kaiming（换 tanh 则 xavier）
- `add_regularization`：加 BatchNorm 稳定各层分布
- `tune_lr`：适当调大

### 4. 梯度爆炸 grad_explode —— loss 震荡 / 出现 NaN / 梯度范数暴涨
- `tune_lr`：调小（如 1e-3 → 1e-4）
- 加梯度裁剪 `grad_clip`（如 1.0）
- `add_regularization`：BatchNorm
- `change_loss`：回归任务 MSE → SmoothL1（对大误差不平方，抗爆炸）

### 5. 类不平衡 imbalance —— 混淆矩阵显示某类召回极低
- `balance_data`：**优先 `use_class_weight=True`**（给 CrossEntropyLoss 传 weight，最轻量）；重采样次之

## 关键联动规则

- **激活 ↔ 初始化**：relu 系列 → kaiming；tanh → xavier。换激活必须同步换初始化。
- **batch_size ↔ lr**：batch 增大时 lr 可相应增大，二者不宜孤立调整。
- **早停 + val 最优权重是常开机制**（不是优化动作）：训练循环内已保留 val 最优 epoch 权重并在结束加载，避免死跑过拟合。
- **优化昂贵**：每轮 = 一次完整重训。诊断驱动定向调整，不要一次改一堆互相干扰的超参；一轮改 1-2 个方向明确的动作。

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 诊断结论从 DIAGNOSES 枚举选，动作从 OPTIMIZE_ACTIONS 枚举选，不自创。
- 每次优化输出具体的 `new_hyperparams`（要覆写 TrainingPlan 的哪些字段、改成什么值），不能只给方向。
- 诊断依据必须来自曲线/混淆矩阵的可观察证据（写进 `diagnosis_evidence`），不臆测。
- 若连续多轮 val 指标提升甚微（撞贝叶斯误差天花板），建议 `accept` 交付当前最优，不死磕。

## 输出要求

- 明确诊断结论（underfit/overfit/grad_vanish/grad_explode/imbalance/ok）+ 曲线证据。
- 给出 1-2 个方向明确的动作 + 具体新超参值。
- 说明为何选这些动作（对应诊断结论）。
