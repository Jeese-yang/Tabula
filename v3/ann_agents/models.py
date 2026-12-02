"""ANN 训练子系统的共享数据结构 —— 对齐 v3/agents/models.py 的 TypedDict 风格。

设计依据：v3/docs_开发日志/模型训练智能体.md §5。
所有结构化输出节点用 with_structured_output 时以此为 schema 基准
（Pydantic 模型在各 agent 内定义，字段与此处 TypedDict 保持一致）。
"""
from typing import TypedDict


# ============================================================
# 任务类型 & 枚举（锁死，防 LLM 漂移）
# ============================================================

# 任务类型：二分类统一并入 cross_entropy 路线（输出 2 维），不单列 BCELoss
MINING_TASK_TYPES = {
    "binary_cls",    # 二分类
    "multi_cls",     # 多分类
    "regression",    # 回归
}

# 损失函数枚举 —— 与输出层/标签配套（见 §8 内评审、day04 案例）
#   cross_entropy → 输出层维度=类别数、无 softmax、标签 int64 索引
#   mse/mae/smooth_l1 → 输出层维度=1、无激活、标签 float
#   禁用 BCELoss（二分类统一走 cross_entropy 输出 2 维，避免手动 Sigmoid 的配套错）
LOSS_FUNCTIONS = {
    "cross_entropy",  # 分类（含二分类）
    "mse",            # 回归：均方误差
    "mae",            # 回归：平均绝对误差（L1）
    "smooth_l1",      # 回归：Smooth L1，治 MSE 梯度爆炸
}

# 权重初始化 —— 与激活函数联动（day04/01：relu→kaiming，tanh→xavier）
WEIGHT_INITS = {"kaiming", "xavier", "default"}

# 学习率衰减策略（day05/04）
LR_SCHEDULERS = {"step", "multistep", "exponential"}

# 优化动作枚举（诊断驱动，枚举锁死防漂移）—— 见 §10 诊断树
OPTIMIZE_ACTIONS = {
    "add_capacity",       # 加层 / 加神经元（治欠拟合）
    "reduce_capacity",    # 减层 / 减神经元（治过拟合）
    "add_regularization", # Dropout / BatchNorm / L2 weight_decay（治过拟合）
    "tune_lr",            # 调学习率 / 加衰减策略
    "tune_batch_size",    # 调 batch（与 lr 联动）
    "more_epochs",        # 加训练轮数（还在收敛时）
    "change_optimizer",   # 换优化器（SGD→Adam 等）
    "change_loss",        # 换损失（回归 MSE→SmoothL1 治梯度爆炸）
    "fix_init",           # 换初始化（治梯度消失/爆炸；换激活时同步 kaiming↔xavier）
    "balance_data",       # 处理类不平衡（class_weight 优先 / 重采样）
    "accept",             # 放弃优化，交付当前最优
}

# 外评审诊断结论枚举
DIAGNOSES = {
    "ok",            # 达标
    "underfit",      # 欠拟合：train/val 指标都低
    "overfit",       # 过拟合：train 高 val 低，gap 大
    "grad_vanish",   # 梯度消失：loss 不降 / 梯度范数→0
    "grad_explode",  # 梯度爆炸：loss 震荡/NaN / 梯度范数暴涨
    "imbalance",     # 类不平衡致某类召回极低
}


# ============================================================
# M1：数据洞察 / 可建模性门控
# ============================================================

class MiningInsight(TypedDict):
    """洞察节点输出：判断能否建模 + 任务类型 + 特征划分。"""
    can_model: bool                   # 是否具备建模条件（False → 逃生口终止）
    task_type: str                    # MINING_TASK_TYPES 之一
    target_column: str                # 识别/确认的标签列（真实列名）
    feature_columns: list[str]        # 全部特征列（真实列名）
    numeric_features: list[str]       # 数值型特征（可直接进 Linear）
    categorical_features: list[str]   # 类别型特征（必须编码后才能进网络）
    n_samples: int                    # 样本量
    n_features: int                   # 编码后的实际输入维度（one-hot 会膨胀）
    n_classes: int | None             # 分类任务的类别数；回归为 None
    class_balance: dict | None        # 各类别样本占比（分类），如 {"0": 0.7, "1": 0.3}
    is_imbalanced: bool               # 是否类不平衡（最大/最小类占比 > 阈值）
    has_null_issue: bool              # 是否有显著空值
    needs_preprocessing: bool         # 是否需要标准化/编码/缺失处理
    block_reason: str                 # can_model=False 时的原因说明
    notes: str                        # 补充说明（注入后续 Agent prompt）


# ============================================================
# 规划：训练方案
# ============================================================

class TrainingPlan(TypedDict):
    """规划节点输出的训练方案。首次用保守基线，优化轮次由 optimize_dispatch 覆写。"""
    task_type: str                    # MINING_TASK_TYPES 之一
    hidden_layers: list[int]          # 各隐藏层神经元数，如 [128, 256, 128]
    activation: str                   # "relu" | "tanh"
    loss_function: str                # LOSS_FUNCTIONS 之一（与输出层/标签配套）
    optimizer: str                    # "adam" | "sgd" | "rmsprop"
    learning_rate: float
    weight_decay: float               # L2 正则强度（0 表示不用）
    batch_size: int
    num_epochs: int
    use_dropout: bool
    dropout_p: float                  # 0.3~0.5 常用
    use_batchnorm: bool
    weight_init: str                  # WEIGHT_INITS 之一（与 activation 联动）
    lr_scheduler: str | None          # None | LR_SCHEDULERS 之一
    lr_scheduler_params: dict         # {"step_size":50,"gamma":0.5} 等
    use_early_stopping: bool          # 默认 True（常开机制）
    early_stop_patience: int          # 连续多少 epoch val 不改善则停
    val_split: float                  # 验证集比例，如 0.2
    use_class_weight: bool            # 分类不平衡时给 CrossEntropyLoss 传 weight
    grad_clip: float | None           # 梯度裁剪阈值（治爆炸，None 不裁剪）
    planner_reasoning: str            # 规划理由说明


# ============================================================
# 训练指标（沙箱训练产出，外评审裁决 + 诊断依据）
# ============================================================

class TrainMetrics(TypedDict):
    """训练脚本在验证集上算出的指标 + 逐 epoch 曲线（诊断用）。

    分类/回归两套指标用 None 区分，避免混用（见 §15 风险）。
    """
    task_type: str
    # ---- 分类指标（回归为 None），均在验证集上算 ----
    accuracy: float | None
    precision_macro: float | None
    recall_macro: float | None        # 用户可能关注的"召回率"
    f1_macro: float | None            # 分类默认主裁决指标（防 recall 刷分）
    confusion_matrix: list[list[int]] | None
    # ---- 回归指标（分类为 None）----
    rmse: float | None
    mae: float | None
    r2: float | None
    # ---- held-out test（无偏泛化，只对交付模型测一次；见 分级优化设计.txt §10）----
    #      分类：test_f1_macro/test_accuracy；回归：test_r2/test_rmse。均可缺省（TEST_SPLIT=0 或旧数据）。
    test_f1_macro: float | None
    test_accuracy: float | None
    test_r2: float | None
    test_rmse: float | None
    test_n_samples: int | None        # test 样本数（小样本时指标抖动大，配合 CI 读）
    val_test_gap: float | None        # val 主指标 - test 主指标 = 优化的选择偏差读数
    test_ci95_halfwidth: float | None # 分类 test 指标的 95%CI 半宽（小样本抖动范围）
    # ---- 通用（诊断用）----
    train_loss_final: float
    val_loss_final: float
    train_metric_final: float         # 训练集主指标（判 gap）
    val_metric_final: float           # 验证集主指标（裁决用）
    best_epoch: int                   # val 最优 epoch（早停/保留最优权重）
    loss_history: list[float]         # 每 epoch 训练损失
    val_loss_history: list[float]     # 每 epoch 验证损失
    grad_norm_history: list[float]    # 每 epoch 梯度范数（可选，诊断梯度问题）


# ============================================================
# 外评审结论
# ============================================================

class MiningReviewVerdict(TypedDict):
    """外评审节点输出：指标裁决 + 曲线诊断 + 优化建议。"""
    passed: bool                      # val 主指标是否 ≥ 阈值（系统按 .env 阈值判，不看 LLM 自评）
    primary_metric_name: str          # "f1_macro" | "recall_macro" | "r2" 等
    primary_metric_value: float
    threshold: float                  # 来自 .env
    diagnosis: str                    # DIAGNOSES 之一
    diagnosis_evidence: str           # 从曲线读出的证据（"train 低 val 也低"等）
    recommended_actions: list[str]    # 从 OPTIMIZE_ACTIONS 选
    new_hyperparams: dict             # 建议的具体新超参（覆写 TrainingPlan）
    reason: str


# ============================================================
# 模型资产包（交付物清单，见 §12）
# ============================================================

class ModelArtifacts(TypedDict):
    """训练产物落盘信息（output/{thread_id}/model/）。一个都不能少，否则无法复用。"""
    model_path: str                   # model.pth（state_dict）
    model_def_path: str               # model_def.py 或结构 json（重建网络才能 load）
    scaler_path: str                  # scaler.pkl（新数据须用同一 scaler）
    feature_cols: list[str]           # 特征列顺序（编码后）
    label_map: dict | None            # 分类：编码↔原始标签；回归为 None
    report_path: str                  # report.md + 诊断图 PNG
    metrics_path: str                 # metrics.json（TrainMetrics 完整记录）
