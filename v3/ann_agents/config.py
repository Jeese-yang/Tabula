"""ANN 训练子系统配置 —— 从 .env 读取阈值/超时/迭代上限等可调参数。

设计原则（对齐 v3/config.py 的 RetryConfig）：
- 所有可调上限集中在此，用 os.getenv 风格，与 main.py 一致。
- 每个配置都有合理默认值，.env 不配也能跑。
- @property 每次访问读环境变量，便于测试期临时覆盖。

设计依据：v3/docs_开发日志/模型训练智能体.md §11。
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


def _getstr(key: str, default: str) -> str:
    """从环境变量读字符串，空值回退默认。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


class MiningConfig:
    """ANN 训练子系统的阈值与迭代上限配置。"""

    @property
    def mining_pass_metric(self) -> str:
        """分类主裁决指标名。默认 f1_macro（比单看 recall 更稳，防"全预测正类"刷分）。
        回归任务由外评审按 task_type 自动切 r2。"""
        value = _getstr("MINING_PASS_METRIC", "f1_macro")
        return value if value in ("f1_macro", "recall_macro", "accuracy") else "f1_macro"

    @property
    def mining_pass_threshold(self) -> float:
        """达标阈值（前期固定手调）。分类：主指标 ≥ 该值；回归：r2 ≥ 该值。"""
        return _getfloat("MINING_PASS_THRESHOLD", 0.80)

    @property
    def test_split(self) -> float:
        """held-out test 集占比（见 分级优化设计.txt §10 决策A前置校准）。
        test 在预处理阶段切出，优化循环(optimize_dispatch/global_best/outer_review)一律不碰，
        只在末尾对交付的单个模型测一次=无偏估计。优化的选择偏差全落在 val，test 提供真实泛化读数。
        默认 0.15：小数据下别切太多(否则 train 不够)，分类用 stratify 保证 test 含正类。0=关闭。"""
        return _getfloat("TEST_SPLIT", 0.15)

    @property
    def max_code_retry(self) -> int:
        """训练/预处理代码生成的重试上限（内评审不过 → 重生成）。"""
        return _getint("MAX_TRAIN_CODE_RETRY", 2)

    @property
    def max_optimize_iteration(self) -> int:
        """优化轮次上限（每轮 = 一次重训，昂贵！防死磕贝叶斯误差天花板）。"""
        return _getint("MAX_OPTIMIZE_ITERATION", 3)

    @property
    def max_global_iteration(self) -> int:
        """全局迭代上限 —— 防 codegen↔optimize 互踢的死循环兜底。"""
        return _getint("MAX_MINING_GLOBAL_ITERATION", 4)

    @property
    def train_timeout(self) -> int:
        """沙箱训练超时（秒），远大于渲染。沙箱多为 CPU，大数据/多 epoch 需调大。"""
        return _getint("TRAIN_TIMEOUT", 1800)

    # ---- 沙箱生命周期（Daytona auto lifecycle，见 sandbox.py create_sandbox）----
    @property
    def sandbox_auto_stop_interval(self) -> int:
        """沙箱【空闲】自动停止的分钟数（注意：计的是无活动时长，不是总运行时长——
        只要在跑代码就不断重置，长训练不会被误停）。0=禁用自动停止。
        默认 30：连续 30 分钟无活动才停。

        ★ 2026-08-04 从 10 → 30。10min 在含 interrupt 的流程里不够用：
          script 的需求确认、mining 的选列确认都会停下来等用户，用户离开一会儿
          回来时沙箱已被停掉并删除（auto_delete=0），后续 run_code 报
          "server rejected WebSocket connection: HTTP 404"（= 沙箱已不存在），
          而这个报错看不出是超时引起的，会被判成环境故障直接硬终止。"""
        return _getint("SANDBOX_AUTO_STOP_INTERVAL", 30)

    @property
    def sandbox_auto_delete_interval(self) -> int:
        """沙箱【停止后】自动删除的分钟数。负=禁用（停了不删，会攒孤儿沙箱），
        0=停止即删，正=停止后 N 分钟删。
        默认 0：兜底孤儿沙箱（用户中断后关页面永不 resume 时，Daytona 云端自动清，
        不依赖本进程存活/前端/resume 协议）。"""
        return _getint("SANDBOX_AUTO_DELETE_INTERVAL", 0)

    @property
    def early_stop_patience(self) -> int:
        """早停耐心（默认常开机制）：连续多少 epoch val 不改善则停。"""
        return _getint("EARLY_STOP_PATIENCE", 10)

    @property
    def imbalance_ratio(self) -> float:
        """判类不平衡的最大/最小类占比阈值，超过则 is_imbalanced=True。"""
        return _getfloat("IMBALANCE_RATIO", 3.0)

    @property
    def min_samples_to_model(self) -> int:
        """可建模最小样本量门控，低于则 can_model=False。"""
        return _getint("MIN_SAMPLES_TO_MODEL", 50)

    @property
    def default_num_epochs(self) -> int:
        """规划基线的默认训练轮数。
        Daytona 沙箱 CPU 限流严重（实测 10 steps 需 7s），500 行数据用 20 epochs
        已足够收敛（early stopping 也会提前终止），50 epochs 会超出 600s 超时。
        """
        return _getint("DEFAULT_NUM_EPOCHS", 20)

    @property
    def default_batch_size(self) -> int:
        """规划基线的默认批大小。"""
        return _getint("DEFAULT_BATCH_SIZE", 32)

    @property
    def default_learning_rate(self) -> float:
        """规划基线的默认学习率（Adam）。"""
        return _getfloat("DEFAULT_LEARNING_RATE", 1e-3)

    # ---- 分级优化（见 docs_开发日志/分级优化设计.txt）----
    @property
    def optimize_min_delta(self) -> float:
        """算不算"有效改善"的绝对增量阈值（回归 r2 / 分类 f1 都是 0~1，用绝对值）。
        小于此值视为噪声级抖动，不算进步。effective 判定与升级扳机都用它。"""
        return _getfloat("OPTIMIZE_MIN_DELTA", 0.01)

    @property
    def optimize_stall_patience(self) -> int:
        """融合优化循环（决策A）：常规 plan 优化连续多少轮没破全局最优 → 判定停滞、
        升级到特征工程（最贵手段）。默认 2：给 plan 覆写足够爬坡机会再升级。"""
        return _getint("OPTIMIZE_STALL_PATIENCE", 2)

    @property
    def max_feature_attempts(self) -> int:
        """融合优化循环（决策A）：特征工程（升级后）最多试几轮，用尽仍不达标 → 交付
        全局最优。默认 2。总轮数仍受 max_optimize_iteration/max_global_iteration 硬顶。"""
        return _getint("MAX_FEATURE_ATTEMPTS", 2)


# 单例，供各模块 import（对齐 v3/config.py 的 retry_config）
mining_config = MiningConfig()
