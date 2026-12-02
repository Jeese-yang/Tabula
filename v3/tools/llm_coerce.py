"""结构化输出的**数值字段**类型兜底（2026-09-01 真机 22ea00cd）。

── 病灶 ────────────────────────────────────────────────────────
deepseek-v4-flash 给 `ReviewVerdictModel.score` 返回了 **8.5**，
而字段声明是 `score: int` → pydantic 拒收 →
`with_structured_output` **整个抛异常** → 走降级分支 →
target=accept 强制交付，**评分/分派/skill 升级一次都没执行**。

8.5 是个完全合理的评分，模型没做错任何事 —— 是 schema 太窄。

★ 这是 2026-08-19 那个"外评审整轮静默作废"的**第二种形态**。
  上次修的是 `strengths`/`issues` 的 str→list，当时注释里写了
  "宁可接受格式脏、也不能让整轮评审因为两个列表字段而作废" ——
  但只给那两个字段加了 validator，**没意识到同一句话对 `score: int`
  一模一样成立**。⇒ 教训不是"再补一个字段"，而是
  **凡是暴露给 LLM 的字段，类型都必须按"模型可能给邻近类型"来兜**。

── 为什么在模型层兜而不是改 prompt ────────────────────────────
prompt 里写"必须给整数"是概率性的，validator 是确定性的。
既有先例：DeepSeek/千问必须 method=function_calling + tool_choice=auto
才能出结构化输出，但那一层只保证"有结构化输出"，**管不到字段类型对不对**
（见 review_expert.ReviewVerdictModel 的长注释）。

── 为什么这个文件放在 tools/ ──────────────────────────────────
agents / ann_agents / script_agents 三个子系统都有暴露给 LLM 的数值字段
（截至本次：review_expert.score、multimodal_review.overall_score、
router_agent.confidence、mining_insight.n_classes、
mining_planning 的 learning_rate/batch_size/num_epochs/dropout_p）。
判据写一次、六处复用，避免"每处各写一遍、漏一处就再炸一次"。
"""
from __future__ import annotations

import math
import re

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def coerce_int(v, *, default: int | None = None):
    """把 LLM 可能给出的各种"其实是整数"的东西变成 int。

    处理：8.5 → 8 / "8" → 8 / "8分" → 8 / " 9 " → 9 / True → 1 / None → default
    认不出来的原样透传（交给 pydantic 报错 —— 兜底不该把真错误也吞掉）。

    ★ 小数一律 **向下取整（floor）**，不是四舍五入。
      理由不是"简单"，是**判据方向**：评分门槛是"≥N 才通过"，
      而 prompt 明确要求"只有近乎完美才给 9-10"。8.5 四舍五入成 9
      正好把"有瑕疵"抬成"近乎完美"、直接翻转结论。
      向下取整最坏是多重做一轮（代价：一轮生成），
      向上取整最坏是把不合格的交付出去（代价：用户拿到坏结果）。
      ⇒ 取整方向必须朝着"更保守"那一侧，与门槛的比较方向配套。
      负数同理走 floor（-8.5 → -9），语义上也是"更严"。
    """
    if v is None:
        return default
    if isinstance(v, bool):          # bool 是 int 的子类，必须先判
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return default
        return math.floor(v)
    if isinstance(v, str):
        m = _NUM_RE.search(v)
        if m:
            return math.floor(float(m.group()))
        return default
    return v                          # 认不出 → 交给 pydantic


def coerce_float(v, *, default: float | None = None):
    """float 字段的对应兜底：8 → 8.0 / "0.85" → 0.85 / "85%" → 0.85 / None → default。

    ★ 百分号要单独处理：`confidence: float` 描述是"0~1"，模型给 "85%" 时
      裸取数字会得到 85.0 —— 一个**语义完全错**的值，而且不会报错
      （类型对了），比抛异常更危险。凡是有量纲/范围约定的字段，
      "类型转对了"不等于"值对了"。
    """
    if v is None:
        return default
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        f = float(v)
        return default if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(v, str):
        m = _NUM_RE.search(v)
        if not m:
            return default
        f = float(m.group())
        if "%" in v:
            f = f / 100.0
        return f
    return v


def coerce_int_list(v, *, default=None):
    """list[int] 字段的兜底：[128.0, 256] → [128,256] / "128,256" → [128,256]。

    用于 TrainingPlanModel.hidden_layers —— 模型把层宽写成 128.0
    或写成一句 "128, 256, 128" 都见过，两种都不该让整个训练规划作废
    （作废的后果是退回保守基线，那一轮优化白跑）。
    """
    if v is None:
        return [] if default is None else default
    if isinstance(v, str):
        return [math.floor(float(x)) for x in _NUM_RE.findall(v)]
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            c = coerce_int(x)
            if isinstance(c, int):
                out.append(c)
        return out
    return v
