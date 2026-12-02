"""全局配置 — 从 .env 读取重试次数等可调参数。

设计原则（见 IMPLEMENTATION_PLAN.md §6）：
- 所有重试上限集中在此，替换散落在各子图里的硬编码 >= 2
- 用 os.getenv 风格，与 main.py 现有读取方式一致
- 每个配置都有合理默认值，.env 不配也能跑
"""
import os


def _getint(key: str, default: int) -> int:
    """从环境变量读整数，非法值时回退默认。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _getfloat(key: str, default: float) -> float:
    """从环境变量读浮点，非法值时回退默认。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _getbool(key: str, default: bool) -> bool:
    """从环境变量读布尔。

    ★ 只有明确的真值串算 True（`1/true/yes/on`，忽略大小写），其余一律 False。
      不写成 `bool(os.getenv(key))` —— 那样 `SKILL_AUTO_MERGE=false` 会是 True，
      "配了关闭却打开了"这种失效方式不会报错、只会悄悄写基座。
    """
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class RetryConfig:
    """重试与迭代上限配置。每次访问属性时读环境变量，便于测试期临时覆盖。"""

    @property
    def max_code_retry(self) -> int:
        """单段代码生成/语法/执行的重试上限。"""
        return _getint("MAX_CODE_RETRY", 2)

    @property
    def max_visual_retry(self) -> int:
        """内层视觉评审（数据分析子图内）重试上限。"""
        return _getint("MAX_VISUAL_RETRY", 2)

    @property
    def max_review_retry(self) -> int:
        """外层评审专家回路重试上限。"""
        return _getint("MAX_REVIEW_RETRY", 1)

    @property
    def max_ui_design_retry(self) -> int:
        """UI 设计方案校验重试上限。"""
        return _getint("MAX_UI_DESIGN_RETRY", 2)

    @property
    def max_cleaning_retry(self) -> int:
        """数据清洗代码重试上限。"""
        return _getint("MAX_CLEANING_RETRY", 2)

    @property
    def max_global_iteration(self) -> int:
        """全局迭代上限 — 防 A→B→A 互踢的死循环兜底。"""
        return _getint("MAX_GLOBAL_ITERATION", 3)

    @property
    def min_charts(self) -> int:
        """规划层强制的最少可视化图表数（不足则校验失败 → 触发修正重试）。"""
        return _getint("MIN_CHARTS", 4)

    @property
    def richer_min(self) -> int:
        """资格为真时，布局里至少几张更丰富的图（overlay ∪ 加深单一）。

        0 = 不强制，外评审也不得以「全是单一」打回。
        负数当没配，回退默认 1。真正的下限还要再和资格集合大小取 min
        （见 viz_eligibility.quota），这里不看表。
        """
        n = _getint("RICHER_MIN", 1)
        return 1 if n < 0 else n

    @property
    def richer_max(self) -> int:
        """资格为真时最多几张 richer，避免把 min_charts 全占满。

        配得比 RICHER_MIN 还小 → 抬到 MIN。不静默丢掉下限。
        """
        n = _getint("RICHER_MAX", 2)
        if n < 0:
            n = 2
        return max(n, self.richer_min)

    @property
    def merge_min_fingerprints(self) -> int:
        """Skill 变体合并回基座所需的**不同 file_fingerprint 个数**（第 5 步门槛 2）。

        默认 2：手上 viz 变体是 0 条、一轮真机只产生一个 fingerprint，
        取 3 意味着至少三轮不同数据的真机才可能合并一次，回路验证成本高到跑不动；
        2 已经能区分"形态性"（跨数据都成立 → 可进基座）与"这份数据特有"
        （业务语义性 → 只写教训、不动基座）。
        ★ 单次成功**不合并**这条不因 N 而变：N=1 等于取消门槛 2，别这么配。
        """
        return _getint("MERGE_MIN_FINGERPRINTS", 2)

    @property
    def skill_auto_merge(self) -> bool:
        """交付前是否自动把够格的 Skill 变体合并回基座（第 5 步 5b 的图内入口）。

        ★★ **默认 False（2026-09-04 产品决定：不改基座）。**
          现在的"合并"语义是 `base_path.write_text(变体全文)` ——
          **拿变体整文件覆写基座**，不是"结合基座生成新的"、也没有 LLM 参与。
          三道闸（资格/结构不漂移/dry_run）全都是为了防这个覆写出事，
          其中闸②存在的唯一理由就是"整文件替换会让基座**逐代丢章节**"。
          既然决定基座不可写，这条路就没有前提了。

        ★ 代码**保留不删**：`merge_skills.py`（人工 CLI）+ `skill_evolve`（图内）
          都在，三道闸和快照回滚也都在，配 true 立刻能用。
          留着的理由：这套判据是真机踩出来的，删掉等于把"为什么不能整文件覆写"
          这段知识一起删掉；哪天改成增量合并，闸②③照样要用。

        ⚠ 配 true 之前先想清楚基座被覆写后怎么回退（有 `.pre_merge` 快照，
          `python -m v3.tools.merge_skills --rollback <基座>`）。
        """
        return _getbool("SKILL_AUTO_MERGE", False)

    @property
    def review_pass_score(self) -> float:
        """外层评审通过门槛（1-10，支持小数如 8.5）。score < 该值 → 判不合格，触发 Skill 重写。
        默认 9.0，要求严苛：低于门槛就重写 Skill。"""
        return _getfloat("REVIEW_PASS_SCORE", 9.0)


# 单例，供各模块 import
retry_config = RetryConfig()


# ============================================================
# 教训 RAG 的 embedding 配置（9.13 计划第三步，2026-09-14）
# ============================================================

class EmbeddingConfig:
    """教训检索层的 embedding / 向量库配置。每次访问属性重读环境变量（同 RetryConfig）。

    ★ `base_url` / `api_key` 留空时**回落到 `VISION_*`**：那两个键指向的正是百炼
      `dashscope.aliyuncs.com/compatible-mode/v1`，同一个账号同一把 key，只是 model
      参数不同。留独立键是为了将来能拆开换厂商/分开计费 —— 直接写死复用 `VISION_*`
      会让"改 embedding 端点"变成"改视觉模型端点"这种诡异操作。

    ★★ `enabled` 是**总开关**，不是"可用性探测"。两者必须分开：
      前者是用户意愿（教训正文含真实列名，走 API 就是出网，客户环境可能要求关掉），
      后者是运行时事实（探测失败）。混成一个的话，"用户主动关了"和"配错了"
      会在日志里长得一样 —— 而本项目已经吃过 7 次静默失效，不能再造第 8 次。
    """

    @property
    def enabled(self) -> bool:
        """是否启用向量检索。false = 完全不调 embedding、不建库，走规则检索。

        ⚠ 默认 **False**：走 API 意味着教训正文（含真实列名，真机数据里出现过
          身份证号相关列名）会发到阿里云。这种事不该靠"忘了配"来决定，
          必须是用户显式打开。
        """
        return _getbool("EMBEDDING_ENABLED", False)

    @property
    def base_url(self) -> str:
        """embedding 端点。留空 → 回落 VISION_BASE_URL。"""
        return (os.getenv("EMBEDDING_BASE_URL") or "").strip() \
            or (os.getenv("VISION_BASE_URL") or "").strip()

    @property
    def api_key(self) -> str:
        """embedding 凭证。留空 → 回落 VISION_API_KEY。"""
        return (os.getenv("EMBEDDING_API_KEY") or "").strip() \
            or (os.getenv("VISION_API_KEY") or "").strip()

    @property
    def model_name(self) -> str:
        """embedding 模型名。

        ★ 2026-09-14 实测 `qwen3.7-text-embedding-flash` 在百炼 OpenAI 兼容端点
          可用（dim=1024）。9-14 上午文档里记的"未核实到"已作废。
          **没有默认值**：拿一个猜的模型名去调，失败信息会指向端点而不是配置，
          排查方向会被带偏。空 → 探测直接判"未配置"，说得明白。
        """
        return (os.getenv("EMBEDDING_MODEL_NAME") or "").strip()

    @property
    def min_score(self) -> float:
        """向量相似度（余弦）下限，低于此值不算第③级 similar_intent。

        ★ 0.45 是**实测**定的（2026-09-14，千问 flash 模型）：
            同义诉求（"各部门销售额" vs "每个部门的营收对比"）  0.735
            同类诉求（"各部门销售额" vs "近几个月卖得怎么样"）  0.500
            跨类噪声（分析 vs 训练模型 / 拆表 / 换个诉求）      0.18~0.42
          0.45 卡在"同类"下沿与"跨类"上沿之间。
          ⚠ 换模型必须重测这条线 —— 不同 embedding 的余弦尺度不通用，
            照抄一个数字等于关掉这道门槛。
        """
        return _getfloat("EMBEDDING_MIN_SCORE", 0.45)

    @property
    def top_k(self) -> int:
        """向量召回条数。比 limit 取大些（召回后还要按级别重排、可能被过滤）。"""
        return _getint("EMBEDDING_TOP_K", 30)


embedding_config = EmbeddingConfig()


class LessonConfig:
    """教训 wiki 开关（2026-11-01，T06）。每次现读环境变量（apply=live）。"""

    ENGINES = ("classic", "wiki")

    @property
    def engine(self) -> str:
        """wiki = 先查模式库，空或异常退回 classic（默认，2026-11-08 起）；classic = 原检索逻辑。

        非法值按 classic 处理（不让一个拼错的配置把检索换成没验证过的路径）。
        """
        v = (os.getenv("LESSON_ENGINE") or "wiki").strip().lower()   # 2026-11-08 起默认 wiki
        return v if v in self.ENGINES else "classic"

    @property
    def per_decision_limit(self) -> int:
        """每个决策点最多注入几条模式。"""
        return max(1, _getint("LESSON_PER_DECISION_LIMIT", 5))

    @property
    def dedup_threshold(self) -> float:
        """近似判定（T09）向量预筛的余弦阈值。初值同 llm_wiki DEDUP_PREFILTER_THRESHOLD。"""
        v = _getfloat("LESSON_DEDUP_THRESHOLD", 0.68)
        return min(0.99, max(0.3, v))

    @property
    def dedup_top_k(self) -> int:
        """近似判定每个模式最多取几个近邻。"""
        return max(1, _getint("LESSON_DEDUP_TOP_K", 8))

    @property
    def review_checklist(self) -> bool:
        """（T10）wiki 模式下是否往 analysis / script 评审 prompt 注入"待核查清单"。默认关。

        单独开关的理由：评审被历史清单带偏 = 按经验打分的自我确认（评审证据不足、分数饱和都栽过），
        风险与规划 / 写代码处的注入不同，要能单独关。
        """
        return _getbool("LESSON_REVIEW_CHECKLIST", False)


lesson_config = LessonConfig()


# ============================================================
# Nature 风格配色板（从 nature-skills 提取，适配 Plotly）
# ============================================================
# 设计哲学：统一色系、一图一结论、去噪。
# 说明：skill 代码片段在生成的 app.py 内运行，无法 import v3.config，
# 因此每个 skill .md 的参考代码会内联 _COLORS 列表。这里的常量供
# Python 代码路径（测试、文档、后续 Python 侧引用）作为规范来源。

NATURE_PALETTE = {
    "blue_main":      "#0F4D92",   # 主色 — 主要指标/主方法
    "blue_secondary": "#3775BA",   # 次蓝
    "green":          "#8BCF8B",   # 正向/增长
    "red":            "#B64342",   # 对比/下降
    "teal":           "#42949E",   # 强调
    "violet":         "#9A4D8E",   # 强调
    "neutral_light":  "#CFCECE",   # 中性浅
    "neutral_mid":    "#767676",   # 中性中
    "neutral_dark":   "#4D4D4D",   # 中性深
}

# 有序分类色序列（供 Plotly px.bar color=... / colorway 使用）
NATURE_COLOR_SEQUENCE = [
    "#0F4D92", "#8BCF8B", "#B64342", "#42949E",
    "#9A4D8E", "#3775BA", "#CFCECE", "#767676",
]

# 各 viz skill 统一应用的 Plotly 布局模板（干净、去噪、白底）
PLOTLY_CLEAN_LAYOUT = dict(
    font=dict(family="SimHei, WenQuanYi Zen Hei, Arial, sans-serif"),
    plot_bgcolor="white",
    paper_bgcolor="white",
    xaxis=dict(showgrid=False, zeroline=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF", zeroline=False),
    colorway=NATURE_COLOR_SEQUENCE,
    margin=dict(t=48, b=40, l=60, r=20),
)

# skill .md 里内联的那行色板字面量 —— 必须与 NATURE_COLOR_SEQUENCE 前 6 色一致。
# ★ 为什么是"一行字面量"而不是让 skill import 这个常量：
#   skill 代码片段在**生成的 app.py 内**运行，import 不到 v3.config（见上面说明），
#   所以 8 个基座各内联一份是这条硬约束的必然结果，消不掉。
#   能消的是"漏一处无人报错"—— verify 拿这个常量逐个基座比对，
#   哪份副本改漏了/改歪了立刻失败。config.py 自称"规范来源"，
#   在此之前**没有任何代码读它**（三个色板常量在 Python 侧零引用），
#   等于规范和副本各活各的。
SKILL_COLORS_LINE = (
    '_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]'
)

# 图表高度：值本身不统一是**有意的**（桑基/树图需要更高，趋势图更扁），
# 不该硬收敛成一个数。这里只钉住取值范围，防止出现 200 或 900 这种破坏版式的值
# （两列网格下过高会把截图撑出视口 —— 截图已为此踩过三次坑）。
SKILL_CHART_HEIGHT_RANGE = (400, 560)
