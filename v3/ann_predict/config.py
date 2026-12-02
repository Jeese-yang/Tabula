"""预测子系统配置 —— 从 .env 读取阈值等可调参数。

设计原则（对齐 ann_agents/config.py 的 MiningConfig）：
- 所有可调阈值集中在此，@property 每次访问读环境变量，便于测试期临时覆盖。
- 每个配置都有合理默认值，.env 不配也能跑。
"""
import os


def _getint(key: str, default: int) -> int:
    """从环境变量读整数，非法值回退默认。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _getfloat(key: str, default: float) -> float:
    """从环境变量读浮点，非法值回退默认。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class PredictConfig:
    """预测子系统的阈值配置。"""

    # ---- 选模型（README §五）----
    @property
    def match_threshold(self) -> float:
        """模型匹配分下限。低于此值视为"没有合适模型"，问用户或建议先训练。"""
        return _getfloat("PREDICT_MATCH_THRESHOLD", 0.70)

    @property
    def match_margin(self) -> float:
        """最高分与次高分的差距下限。小于此值视为"分不清哪个更合适"→ interrupt 让用户挑。"""
        return _getfloat("PREDICT_MATCH_MARGIN", 0.15)

    # 注：MODEL_REGISTRY_KEEP_PER_TARGET 已废弃（2026-08-02）。
    # 原先每目标列只留 top3、超出的静默踢出清单，但磁盘文件留着变孤儿 ——
    # 用户会问"我训的模型去哪了"，且孤儿只能手工翻 uuid 目录删。
    # 现改为不自动裁剪：全部留在清单，由 DELETE /models/{id} 显式删，
    # 堆积问题由 GET/DELETE /models/orphans 处理。

    # ---- 输入校验（设计文档 1.3）----
    @property
    def unseen_cat_ratio(self) -> float:
        """未见类别行占比上限。超过则从 warn 升为 hard —— 因为 reindex(fill_value=0)
        会让该行所有 dummy 全 0（语义=未知类别），模型给出的预测无依据。"""
        return _getfloat("PREDICT_UNSEEN_CAT_RATIO", 0.30)

    @property
    def drift_std(self) -> float:
        """数值分布漂移告警阈值：新数据某列均值偏离训练集均值超过几个训练 std。
        几乎免费——scaler.pkl 里就存着训练集的 mean_/scale_，不需额外落盘任何东西。"""
        return _getfloat("PREDICT_DRIFT_STD", 3.0)

    @property
    def missing_ratio_delta(self) -> float:
        """缺失率告警：新数据某列缺失率比训练时高出多少（绝对值）就告警。"""
        return _getfloat("PREDICT_MISSING_RATIO_DELTA", 0.20)

    # ---- 交付前冒烟测试（README §六）----
    @property
    def smoke_test_tolerance(self) -> float:
        """冒烟测试指标差异容忍度。同数据同模型的确定性推理，arch/权重/激活全对时
        应吻合到 ~1e-6；给 0.05 是宽松兜底（浮点累积、指标实现细微差异）。
        超出 → 报告标红且【不写注册表】，宁可不推荐也不推荐坏模型。"""
        return _getfloat("SMOKE_TEST_TOLERANCE", 0.05)

    @property
    def smoke_test_max_rows(self) -> int:
        """冒烟测试最多用多少行 val 数据。默认 0=不限（用完整 val 集，
        这样重算指标才能与 metrics.json 逐位比对）。设正数则截断（超大 val 时限流）。"""
        return _getint("SMOKE_TEST_MAX_ROWS", 0)

    # ---- split_data.npz 落盘上限（README §六）----
    @property
    def split_dump_max_train(self) -> int:
        """split_data.npz 里 train 最多存多少行（基线对比用，太多没必要且传输慢）。"""
        return _getint("SPLIT_DUMP_MAX_TRAIN", 20000)

    @property
    def split_dump_max_val(self) -> int:
        """split_data.npz 里 val 最多存多少行。★注意：截断会让冒烟测试无法与
        metrics.json 逐位比对（指标基于完整 val 算的），故默认给足够大的值。"""
        return _getint("SPLIT_DUMP_MAX_VAL", 20000)


# 单例，供各模块 import（对齐 ann_agents/config.py 的 mining_config）
predict_config = PredictConfig()
