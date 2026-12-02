"""预测子系统的共享数据结构 —— 对齐 ann_agents/models.py 的 TypedDict 风格。

设计依据：README.md §四（模型资产包契约）、§五（注册表契约）。
所有结构化输出节点用 with_structured_output 时以此为 schema 基准。
"""
from typing import TypedDict


# ============================================================
# 模型结构（从 state_dict 反演，见 README §四）
# ============================================================

# builder 重建契约的版本号。锁定 mlp_v1 = Linear → [BatchNorm] → Activation → [Dropout]
# 顺序堆叠 + 末层裸 Linear（与 ann_classification.md / ann_regression.md 模板一致）。
# 将来 skill 模板换网络形态就升 mlp_v2，旧模型仍按各自 contract 加载，不会静默错配。
BUILDER_CONTRACT = "mlp_v1"

# 支持的激活函数（唯一不可从 state_dict 反演的字段，取自 training_plan）
ACTIVATIONS = {"relu", "tanh"}


class ModelArch(TypedDict):
    """model_arch.json 的结构 —— 重建网络所需的全部信息。

    关键设计（README §四）：除 activation 外全部由 state_dict 反演，
    保证 arch 与权重【由构造一致】，不存在 plan 与实际生成代码的漂移。
    """
    builder_contract: str        # BUILDER_CONTRACT，锁定重建方式
    in_dim: int                  # 第一个 2D 权重的 shape[1]
    out_dim: int                 # 最后一个 2D 权重的 shape[0]（分类=类别数，回归=1）
    hidden_layers: list[int]     # 中间各 2D 权重的 shape[0]
    activation: str              # ACTIVATIONS 之一；★唯一不可反演项，取自 training_plan
    use_batchnorm: bool          # 是否存在 *.running_mean 键
    task_type: str               # MINING_TASK_TYPES 之一（透传，供推理选后处理分支）
    derived_from: str            # "state_dict"（反演）；留字段便于将来区分来源
    state_dict_keys: list[str]   # 原始键名清单，供键名不匹配时的位置重映射诊断


# ============================================================
# 推理资产包（加载后的运行时对象，非落盘结构）
# ============================================================

class PredictBundle(TypedDict):
    """load_bundle 的返回 —— 推理所需的全部运行时对象。

    dropout_p 不在此列：model.eval() 关闭 Dropout，推理时无影响（README §四）。
    """
    arch: dict                   # ModelArch
    model: object               # 已 load_state_dict 且 .eval() 的 nn.Module
    scaler: object              # sklearn StandardScaler（特征标准化 + 漂移基准）
    target_scaler: object | None # 回归的目标 scaler；分类为 None
    feature_cols: list[str]      # one-hot 后的列顺序，reindex 对齐依据
    label_map: dict | None       # {类别索引: 原始标签名}；回归为 None
    remapped: bool               # 是否走了位置重映射（=检出模板漂移，README §七）
    artifacts_dir: str           # 资产目录（诊断用）


# ============================================================
# 冒烟测试（交付前验证，README §六）
# ============================================================

class SmokeTestResult(TypedDict):
    """交付前推理冒烟测试结果。

    一条同时验证四件事：arch 契约没漂移、模型真的可推理、artifacts 三者同源、
    scaler/target_scaler/label_map 配套正确。
    """
    passed: bool                 # 是否通过（差异在容忍度内）
    reason: str                  # 未通过的原因（可读中文，写进报告）
    metric_name: str             # 比对的主指标名（f1_macro / r2）
    recomputed: float | None     # 本地重算值
    reported: float | None       # metrics.json 中的值
    diff: float | None           # |重算 - 报告|
    tolerance: float             # 容忍阈值（config.smoke_test_tolerance）
    n_samples: int               # 参与比对的 val 样本数
    load_strict: bool            # True=strict 加载成功；False=走了位置重映射
    remapped: bool               # 是否发生位置重映射（模板漂移信号）


class BaselineResult(TypedDict):
    """sklearn 基线对比结果（README §六）。

    比"与随机基线比"有说服力得多：r2=0.35 听着还行，但若线性回归能到 0.34，
    这个 ANN 就没有存在意义。
    """
    metric_name: str             # 与 ANN 同一主指标
    ann: float | None            # ANN 的 val 主指标
    dummy: float | None          # DummyClassifier(most_frequent) / DummyRegressor(mean)
    linear: float | None         # LogisticRegression / LinearRegression
    ann_beats_linear: bool       # ANN 是否优于线性基线
    ann_beats_dummy: bool        # ANN 是否优于常数基线
    note: str                    # 可读结论（写进报告）


# ============================================================
# 注册表（README §五）
# ============================================================

class ModelRecord(TypedDict):
    """memory/models/registry.json 中的一条模型记录。

    ★ 匹配用 raw_input_columns（原始 Excel 列），不是 feature_cols —— 后者是 one-hot
    展开后的产物（城市_北京…），拿来匹配用户的原始新数据毫无意义。
    """
    model_id: str                # ann_{thread_id 前8位}
    thread_id: str
    task_type: str
    target_column: str
    raw_input_columns: list[str] # ★原始 Excel 列（numeric + categorical），匹配依据
    raw_numeric: list[str]       # 原始数值列（校验时判类型）
    raw_categorical: list[str]   # 原始类别列（校验未见类别）
    artifacts_dir: str           # output/{tid}/model
    metrics: dict                # 关键指标摘要（val + test）
    baseline_metrics: dict       # BaselineResult 摘要
    usability: str               # usable | marginal | unusable
    smoke_test_passed: bool      # 必须 True 才入表
    created_at: str


class ModelCandidate(TypedDict):
    """匹配打分后的候选模型（供 select_model 决策/让用户挑）。"""
    record: dict                 # ModelRecord
    score: float                 # 综合匹配分 0~1
    column_overlap: float        # 原始列 Jaccard 重叠率
    missing_columns: list[str]   # 新数据缺的必需列（非空则不可用）
    extra_columns: list[str]     # 新数据多出的列（无害，仅提示）
    reason: str                  # 可读的打分理由


# ============================================================
# 输入校验（README §三 / 设计文档 1.3）
# ============================================================

# 校验问题级别：hard=阻断（interrupt 问用户）；warn=放行但记录进结果备注
VALIDATION_LEVELS = {"hard", "warn"}


class ValidationIssue(TypedDict):
    """单条校验问题。"""
    level: str                   # VALIDATION_LEVELS 之一
    code: str                    # 机器可读代码（missing_columns / unseen_category / drift ...）
    message: str                 # 可读中文说明
    detail: dict                 # 结构化细节（涉及哪些列、比例多少）


class ValidationResult(TypedDict):
    """输入校验总结果。"""
    ok: bool                     # 无 hard 问题
    issues: list[dict]           # ValidationIssue 列表
    n_rows: int
    hard_count: int
    warn_count: int
