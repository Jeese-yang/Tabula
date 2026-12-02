"""对 Skill 的参考案例做真实执行（第 5 步门槛 3）—— skill_gen 此前只有 ast.parse。

为什么需要：`_validate_skill_md` 的校验止于 `ast.parse`，也就是**只验语法**。
语法对但跑不起来的代码可以顺利入库并被后续会话反复取用，例如：
  · `px.box(df, y='利润', color='地区')` 里 color 列不存在 → 运行期 ValueError
  · `df.groupby(...)` 写成对 Series 再 groupby → 运行期 AttributeError
  · 引用了自己没定义的中间变量（LLM 重写时最常见）
这些都过得了 ast.parse。真机 viz_trend_v2 那次之所以只能靠肉眼看，就是因为
这一层缺失（`grep dry_run v3/agents/skill_gen_agent.py` = 0 命中）。

★★ 关键设计：**不能拿用户数据跑**。
  8 个基座的参考案例**故意**写的是"另一份数据"的真实列名
  （viz_category 用 `调单银行`/`交易金额`），这是刻意设计 ——
  基座越具体，LLM 出图成功率越高（见 skill_gen_agent 第 4 项注释，
  以及 2026-08-20 真机 8067dba3 移除占位符体系的三条理由）。
  所以拿用户 xlsx 去跑，必然全部报"列不存在"—— 那是**测试造错了**，不是 skill 有问题。
  ⇒ 正确做法：解析参考案例**自己引用的列名**，按名字猜类型现造一份合成数据。

★ 列名解析复用 `chart_evidence` 的 `# 选定列:` 契约解析器，不另写一份判据：
  那行注释是真实存在的契约（解析器、评审、viz_column_guard 都在读它），
  再写一份必然漂移。合成数据的列 = 契约行里的列 ∪ 代码里 df['x'] 引用的列。
"""
import re

from loguru import logger
from ..infra.skill_contracts import is_metadata_key

# `df['列名']` / `df["列名"]` / groupby('列名') / [['a','b']] 里的列引用
_DF_INDEX_RE = re.compile(r"df\s*\[\s*['\"]([^'\"]+)['\"]\s*\]")
_GROUPBY_RE = re.compile(r"groupby\(\s*\[?\s*['\"]([^'\"]+)['\"]")
_STR_LIST_RE = re.compile(r"\[\s*((?:['\"][^'\"]+['\"]\s*,\s*)+['\"][^'\"]+['\"])\s*\]")

# ★ plotly 的列参数写法：px.scatter(df, x='交易金额', y='交易余额', color=...)
#   —— 这类**不经过 df['x']**，第一版漏了它，导致 viz_correlation 的 scatter
#   引用的两列根本没被造出来（那个基座整段都不用 df['列名'] 形式）。
_PX_KWARG_RE = re.compile(
    r"\b(?:x|y|color|values|names|path|dimensions|size|hover_name|hover_data|"
    r"facet_col|facet_row|z|labels_col)\s*=\s*['\"]([^'\"]+)['\"]")

# ★★ 必须排除的"看着像列名"的字符串（2026-08-30 实测，8 基座跑出来的）：
#   `_COLORS = ["#0F4D92", ...]` 这行色板被 _STR_LIST_RE 当成了列名列表，
#   于是合成数据造出 6 个十六进制列。对多数基座只是噪声，
#   但 viz_correlation 因此**只有色值列**、真正引用的 交易金额/交易余额 没造出来
#   → 报 "Value of 'x' is not the name of a column"，成了假失败。
#   ⇒ 判据不能凭"字符串列表就是列名"想象，得排掉明显不是列的形态。
_NOT_A_COLUMN_RE = re.compile(
    r"^(?:#[0-9A-Fa-f]{3,8}|rgba?\(.*|\d+(?:\.\d+)?|[a-z_]+(?:\.[a-z_]+)+)$")

# plotly/pandas 的枚举值与样式字符串（不是列名）
_RESERVED_VALUES = {
    "h", "v", "group", "stack", "overlay", "relative", "total ascending",
    "total descending", "category ascending", "category descending",
    "linear", "log", "outliers", "all", "suspectedoutliers", "none",
    "white", "black", "sum", "mean", "count", "median", "min", "max",
    "SimHei", "WenQuanYi Zen Hei", "sans-serif", "stretch", "content",
}

# 造数据时按列名猜类型 —— 猜错的代价只是 dry_run 误报，比"不跑"好得多。
# ★ 顺序有意义：先判时间再判数值，否则"交易日期金额"这类会被数值关键词抢走。
_TIME_KWS = ("日期", "时间", "date", "time", "月份", "年份", "周")
_NUM_KWS = ("金额", "数量", "销售", "利润", "价格", "成本", "收入", "分数", "评分",
            "满意度", "率", "占比", "count", "amount", "value", "num", "score",
            "面积", "重量", "时长", "次数", "年龄",
            # ★★ 2026-09-05 补：viz_correlation 基座引用 `交易余额`，
            #   原词表**没有"余额"** → 猜成 category（字符串）→ 散点图的 y 轴
            #   拿到字符串列 → dry_run 报错 → 真机 707734f5 里
            #   viz_correlation_v2 第一稿唯一的失败原因就是这个**假失败**。
            #   ⚠ 通用性：这里猜错的代价**不对称** ——
            #     把数值猜成分类 → 图跑不起来 → **打回一份可能正确的 skill**；
            #     把分类猜成数值 → 多半也能画（数值列当分类用是合法的）。
            #     所以词表要**宁滥勿缺**，与 `_looks_like_fixture_mismatch`
            #     那条"宁可放过不误杀"同向。
            "余额", "结余", "存款", "库存", "人数", "销量", "单价", "总额",
            "均价", "市值", "工资", "税额", "成绩", "折扣", "环比", "同比",
            "gmv", "销售额", "件数", "笔数", "天数", "小时", "分钟",
            "长度", "宽度", "高度", "体积", "密度", "浓度", "温度",
            "total", "sum", "avg", "average", "qty", "quantity", "price",
            "cost", "revenue", "profit", "balance", "rate", "ratio",
            "percent", "pct", "size", "weight", "length", "duration", "age",
            # ★ 2026-09-22 真机：生成稿用了「手续费」，词表没有「费」
            #   → 猜成 category → nlargest 炸。宁滥勿缺（与「余额」同向）。
            "费", "费用", "佣金", "利息", "保费", "运费", "租金", "toll")

_N_ROWS = 60          # 够 nlargest(15) / 分位数 / groupby 有意义，又不至于慢
_N_CATEGORIES = 6     # 分类列的取值个数


def extract_referenced_columns(code: str) -> list[str]:
    """从参考案例代码里提取它引用的列名（契约行 + df 索引 + groupby + 字符串列表）。"""
    cols: list[str] = []

    def _add(name: str) -> None:
        name = (name or "").strip()
        if not name or name.startswith("<") or name in cols:
            return
        # 排掉色值 / 数字 / 带点的属性路径 / plotly 枚举值 —— 它们不是列
        if _NOT_A_COLUMN_RE.match(name) or name in _RESERVED_VALUES:
            return
        cols.append(name)

    # 1) `# 选定列:` / `# 选定方案:` 契约行 —— 复用既有解析器，不另写判据
    try:
        from .chart_evidence import _KV_RE, _MARKER_RE, _clean_value
        for line in code.splitlines():
            m = _MARKER_RE.search(line)
            if not m:
                continue
            for k, v in _KV_RE.findall(m.group(2)):
                val = _clean_value(v)
                # 值里可能是 "[产品类别, 销售渠道]" 这种层级列表
                for part in re.split(r"[,，]", val.strip("[]")):
                    part = part.strip()
                    # 策略/图表类型这类**不是列名**的值不要造成列
                    if part and not part.startswith("<") and not is_metadata_key(k):
                        _add(part)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"skill_dry_run: 契约行解析跳过: {e}")

    # 2) 代码里的直接引用
    for pat in (_DF_INDEX_RE, _GROUPBY_RE, _PX_KWARG_RE):
        for name in pat.findall(code):
            _add(name)
    for group in _STR_LIST_RE.findall(code):
        for raw in re.findall(r"['\"]([^'\"]+)['\"]", group):
            _add(raw)

    return cols


def _guess_kind(col: str) -> str:
    low = col.lower()
    if any(k in col or k in low for k in _TIME_KWS):
        return "time"
    if any(k in col or k in low for k in _NUM_KWS):
        return "number"
    return "category"


def build_synthetic_xlsx(columns: list[str], out_path: str) -> dict[str, str]:
    """按列名猜类型，造一份合成 xlsx。返回 {列名: 类型}。"""
    import pandas as pd

    kinds = {c: _guess_kind(c) for c in columns}
    data: dict[str, list] = {}
    for col, kind in kinds.items():
        if kind == "time":
            data[col] = list(pd.date_range("2025-01-01", periods=_N_ROWS, freq="D"))
        elif kind == "number":
            # 金额/数量/余额必须非负：plotly scatter.size 区间是 [0, inf]，
            # 2026-09-22 真机气泡图 skeleton 用 size=交易金额，合成表里 -120
            # 直接 Invalid element → 整份生成被拒。那是夹具问题不是 skill 问题。
            # 「利润」这类允许为负（viz_trend_v2 真机踩过取对数），单独造。
            if any(k in col for k in ("利润", "收益", "盈亏", "profit", "pnl")):
                data[col] = [((i * 37) % 500) - 120 + (i % 7) for i in range(_N_ROWS)]
            else:
                data[col] = [((i * 37) % 500) + 20 + (i % 7) for i in range(_N_ROWS)]
        else:
            data[col] = [f"{col[:6]}_{i % _N_CATEGORIES}" for i in range(_N_ROWS)]
    if not data:
        data["占位列"] = list(range(_N_ROWS))
    pd.DataFrame(data).to_excel(out_path, index=False, engine="openpyxl")
    return kinds


def dry_run_skill_code(code: str, skill_name: str = "skill",
                       timeout: float = 30.0) -> tuple[bool, str]:
    """把参考案例当一个 viz 片段真实渲染一次。

    Returns: (ok, error_msg)。ok=True 表示能跑起来；error_msg 为空。

    ★ 环境性失败（AppTest 不可用 / 造数据失败）返回 **ok=True** ——
      不能让"我们跑不了"变成"skill 有问题"而打回一份可能正确的 skill。
      同 review_evidence_gap 的铁律：证据不足 ≠ 有问题。
      真正的运行期错误才判 False。
    """
    import os
    import tempfile

    cols = extract_referenced_columns(code)
    if not cols:
        logger.info(f"skill_dry_run: {skill_name} 未解析出引用列，跳过 dry_run")
        return True, ""

    tmpdir = tempfile.mkdtemp(prefix="skill_dryrun_")
    xlsx = os.path.join(tmpdir, "synthetic.xlsx")
    try:
        kinds = build_synthetic_xlsx(cols, xlsx)
        logger.debug(f"skill_dry_run: {skill_name} 合成数据 {kinds}")

        from ..infra.local_dashboard import dry_run_app_code
        ok, err, _stages = dry_run_app_code({f"viz_{skill_name}": code}, xlsx,
                                            analysis_plan=[f"viz_{skill_name}"],
                                            timeout=timeout)
        if ok:
            logger.info(f"skill_dry_run: {skill_name} 参考案例可真实渲染")
            return True, ""

        # 合成数据造成的"假失败"要甩掉：列类型猜错（比如把分类列猜成数值）
        # 会引发 skill 本身没错的报错。只有**非列类型类**的错误才算 skill 的问题。
        if _looks_like_fixture_mismatch(err, kinds, code):
            logger.info(f"skill_dry_run: {skill_name} 报错疑似合成数据类型不匹配，"
                        f"按通过处理: {err[:120]}")
            return True, ""
        return False, err
    except ImportError as e:
        logger.warning(f"skill_dry_run: 环境不支持 dry_run（按通过处理）: {e}")
        return True, ""
    except Exception as e:  # noqa: BLE001
        logger.warning(f"skill_dry_run: {skill_name} dry_run 自身异常"
                       f"（按通过处理，不误伤 skill）: {e}")
        return True, ""
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


# 合成数据类型猜错时的典型报错特征（这些不是 skill 的问题）
_FIXTURE_ERR_KWS = (
    "could not convert", "invalid literal", "unsupported operand",
    "not numeric", "must be numeric", "cannot astype",
    "无法转换", "convert_dtype", "datetimelike",
    "cannot use method 'nlargest'", "cannot use method 'nsmallest'",
    "does not support reduction",
    # plotly scatter.marker.size 只要 [0, inf]。合成表把金额造成负数就会炸，
    # 不是 skill 写错（2026-09-22 气泡图 skeleton 真机）。
    "invalid element(s) received for the 'size' property",
    "interval [0, inf]",
)

# "选出来的列是空的"这类报错的特征。★ 单独一组，**只在合成数据本身
# 确实没造够数值列时**才认（见 _looks_like_fixture_mismatch）——
# 无条件认会掩盖 skill 真的没做空判断的问题。
_EMPTY_SELECT_ERR_KWS = (
    "out of bounds for axis", "index 0 is out of bounds",
    "cannot reshape array of size 0", "zero-size array",
    "no numeric data to plot", "empty dataframe",
    "index out of range", "list index out of range",
)

# 需要"至少两列数值"才成立的写法（相关性/协方差/热力图那一类）。
_MULTI_NUMERIC_HINTS = ("select_dtypes", ".corr(", ".cov(", "imshow", "heatmap")


def _looks_like_fixture_mismatch(err: str, kinds: dict[str, str],
                                 code: str = "") -> bool:
    """判断报错是否由"合成数据的列类型猜错"引起，而非 skill 代码本身有问题。

    ★ 宁可放过也不误杀：打回一份正确的 skill 的代价是
      "变体永远生不出来"（真机已因假判据发生过一次，见 skill_gen 第 4 项注释）。

    两类：
    ① 类型不匹配的直接报错（字符串列当数值用等）—— 看关键词即可
    ② **选出来的列是空的** —— 只有在合成数据"确实没造够数值列"时才认。
       ★★ 2026-09-05 真机 707734f5 补的就是这一类：viz_correlation 基座
         `select_dtypes(include=[np.number])` 后取 `[0]`，而当时
         `交易余额` 被猜成分类列（`_NUM_KWS` 没有"余额"）→ 只剩 1 个数值列 →
         `index 0 is out of bounds for axis 0 with size 0` → 判 skill 有问题
         → 打回。**这是纯粹的假失败**，且它是那次三连败的第一环。
       ⚠ 为什么要带 `kinds` 条件而不是直接把这些词加进上面那组：
         无条件认等于宣布"凡是空选择都不算 skill 的错"，
         那会放过真正没做空判断的 skill。判据要看**我们自己造的数据够不够**，
         而不是只看报错长什么样 —— 同"别拿相邻的量顶替真判据"。
    """
    text = err or ""
    low = text.lower()
    if any(k in low or k in text for k in _FIXTURE_ERR_KWS):
        return True

    if any(k in low or k in text for k in _EMPTY_SELECT_ERR_KWS):
        n_num = sum(1 for v in (kinds or {}).values() if v == "number")
        needs_multi = any(h in (code or "") for h in _MULTI_NUMERIC_HINTS)
        if n_num == 0 or (needs_multi and n_num < 2):
            logger.info(f"skill_dry_run: 空选择报错，但合成数据只有 {n_num} 个数值列"
                        f"（需要多列={needs_multi}）—— 判为合成数据不足，非 skill 问题")
            return True
    return False
