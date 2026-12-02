"""脚本生成子系统配置 —— 从 .env 读取重试上限/超时等可调参数。

设计原则（对齐 ann_agents/config.py 的 MiningConfig、ann_predict/config.py 的 PredictConfig）：
- 所有可调上限集中在此，@property 每次访问读环境变量，便于测试期临时覆盖。
- 每个配置都有合理默认值，.env 不配也能跑。

设计依据：README.md §十一。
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


class ScriptConfig:
    """脚本生成子系统的重试上限与超时配置。"""

    # ---- 重试三件套（README §六）----
    @property
    def max_code_retry(self) -> int:
        """静态检查不过 / 沙箱执行报错的重生成上限。

        超限且本次还没重生成过 skill → 触发 script_skill_gen 出 _v2、计数归零
        （对齐 ann_agents 的 skill_fix：反复同错强烈暗示是 skill 模板缺陷，
        不是随机的代码生成问题）。默认 3。"""
        return _getint("SCRIPT_MAX_CODE_RETRY", 3)

    @property
    def max_review_retry(self) -> int:
        """评审打回的重生成上限。比 code_retry 小 —— 评审打回是"能跑但不对"，
        改一两次不对就该怀疑 skill 而非继续磨代码。默认 2。"""
        return _getint("SCRIPT_MAX_REVIEW_RETRY", 2)

    @property
    def max_global_iteration(self) -> int:
        """全局迭代上限 —— 防 codegen↔review↔skill_gen 互踢的死循环兜底。"""
        return _getint("SCRIPT_MAX_GLOBAL_ITER", 3)

    # ---- 沙箱 ----
    @property
    def verify_timeout(self) -> int:
        """单遍沙箱执行超时（秒）。脚本是"读表→处理→写表"，比训练轻得多；
        给 120 是留足大表 pandas 读写的余量。三遍验证各自计时，不是总时长。"""
        return _getint("SCRIPT_VERIFY_TIMEOUT", 120)

    # ---- 需求确认中断（README §四）----
    @property
    def max_confirm_rounds(self) -> int:
        """需求确认 interrupt 的循环上限（用户反复 revise 时兜底）。
        超限则按最后一版理解继续，并发一条 progress 说明
        （对齐 mining_insight_agent._MAX_CONFIRM_ROUNDS 的做法）。默认 3。"""
        return _getint("SCRIPT_MAX_CONFIRM_ROUNDS", 3)


# 单例，供各模块 import（对齐 ann_agents 的 mining_config、ann_predict 的 predict_config）
script_config = ScriptConfig()
