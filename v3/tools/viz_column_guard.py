"""可视化列适用性 —— 确定性判据，供 ui_design 规划层 + codegen 逃生口复用。

★ 为什么不直接照搬 script 侧的 `looks_like_id_column`（这是本模块存在的全部理由）：

那个函数刻意**宁可多判**，它自己的注释写着"多加个 dtype=str 只是让列变成文本，无害"。
这个不对称在可视化里**反过来**了：

  · script 侧：多判 = 无害（列变文本）    漏判 = 静默数据损坏
  · viz  侧：漏判 = 一张无意义的图        多判 = **丢掉一个合法的分析维度**

`"产品代码"` 命中词表里的"代码"，可它只有 8 个取值时是个**好用的分类轴**
（柱状图按产品代码分组完全合理）。照 script 的口径一律排除就把它冤枉了 ——
而 min_charts=4 是硬门槛，冤枉一个维度就少一张图、或者逼 LLM 去凑更差的组合。

所以这里把两件事分开判：**是不是标识符** × **用在什么位置**。
标识符只在两种用法下**确定**是错的：
  ① 当原始值轴（散点/热力图的轴、箱线/小提琴的数值轴 —— 这些图直接画每行的值，
     编号的大小本身被当成量在用，没有聚合能救）
  ② 当高基数分类轴（1000 个订单号画 1000 根柱子；取 top-15 也只是 15 个任意订单）
其余情况放行。这条"分角色"是判据本身的一部分，不是保守裕度。

★ 尤其**不拦**柱/折线/饼图的 y 轴 —— 那里可能是 count 聚合（"每天注册了多少用户"
  是拿 `用户编号` 当度量位，但完全合法）。真机 75878d5f 的第一张图就是这个形态，
  第一版判据拦了它，是照真机产物改回来的。ChartSpec 里没有聚合方式字段，
  在规划层分不出 sum 和 count，所以这里选择**漏判"对订单号求和"**
  （画出来是张怪图，但看得见、评审能说出来）而不误杀"数订单号"
  （误杀 = 少一张图，而 min_charts=4 是硬门槛，逃生口每拦一张就逼一轮重排版）。

判据来源都是 profile 里现成的字段（sample_values / unique_count / dtype，见
infra/data_profiler.py），不新增数据采集。
"""
from __future__ import annotations

from ..script_agents.id_columns import looks_like_id_column

# 基数上限：超过这个数的标识符列当分类轴已无意义。
# 取 30 不是拍的 —— 8 个 viz 基座的「列选择策略」自己写的就是
# "基数在 [2, 30] 区间的 object/category 列"为首选、">30 走降级 top-15"。
# 判据与 skill 的措辞同源，避免出现"skill 说可以、校验说不行"那种互相打架
# （校验器那三个 bug 就是这么来的）。
_MAX_ID_CATEGORY_CARDINALITY = 30

# 哪些 (chart_type, field) 位置上放标识符**一定**错 —— 即"原始值轴"：
# 这些图型直接画每一行的值（散点画点、箱线画分布），标识符的数值大小本身
# 就被拿去当量使用，没有聚合能救。
#
# ★★ 为什么**不**包括柱状/折线/饼图的 y 轴（真机产物纠正的第一版）：
#   真机 75878d5f 的第一张图是
#     `# 选定列: 时间列=注册日期, 数值列=用户编号(按注册日期计数), 策略=首选`
#   —— `用户编号` 在度量位，但聚合方式是 **count**（每天注册了多少用户），
#   这是最常见的合法分析之一。"对订单号求和"没意义，"数订单号有几个"有意义。
#   而规划层的 ChartSpec **没有聚合方式字段**（只有 x/y/color/chart_type），
#   分不出 sum 和 count，所以在 y 轴上一律拦就会误杀真实产物里的合法图。
#   宁可漏判「对订单号求和」（画出来是一张怪图，但看得见、能被评审说出来），
#   也不误杀「数订单号」—— 误杀的代价是少一张图，而 min_charts=4 是硬门槛，
#   逃生口每拦一张就逼一轮重排版。
#   这一版判据是照真机产物改的，不是凭想象定的。
_RAW_VALUE_AXIS: dict[str, tuple[str, ...]] = {
    "scatter": ("x_column", "y_column"),
    "heatmap": ("x_column", "y_column"),
    "boxplot": ("y_column",),
    "violin": ("y_column",),
}


def is_identifier_column(col_info: dict) -> bool:
    """这一列是不是「标识符」（不参与算术、只用来标识/匹配）。

    直接复用 script 侧的确定性识别器，不另写一套判据 ——
    先例见 analysis 截图重试复用 `is_transient_api_error`。
    """
    return looks_like_id_column(col_info.get("name", ""), col_info)


def axis_problem(col_info: dict, role: str) -> str:
    """标识符列用在 role 位置是否有问题。返回空串表示可用，否则返回原因。

    role ∈ {"raw_value", "category"}。**只在这两种用法下拒绝**，见模块头注释。
    """
    if not is_identifier_column(col_info):
        return ""

    name = col_info.get("name", "")
    if role == "raw_value":
        return (f"'{name}' 是标识符列（不参与算术的编号/证号类），"
                f"这个图型直接画它的原始值，编号的大小本身没有量的含义")

    if role == "category":
        uniq = col_info.get("unique_count")
        if isinstance(uniq, int) and uniq > _MAX_ID_CATEGORY_CARDINALITY:
            return (f"'{name}' 是标识符列且基数过高（{uniq} 个取值 > "
                    f"{_MAX_ID_CATEGORY_CARDINALITY}），当分类轴会画出无意义的图"
                    f"（取 top-N 也只是 N 个任意编号）")
    return ""


def chart_axis_problem(chart: dict, profile: dict) -> str:
    """检查一个 ChartSpec 的各轴有没有把标识符列放错位置。空串表示没问题。

    ★ 与 `_chart_unrealizable_reason` 的既有 dtype 检查是**互补**的两件事：
      那边查"y 轴 dtype 是不是数值"（拦得住字符串列当数值轴），
      这边查"这列语义上是不是标识符"（拦得住**纯数字的**身份证号/订单号 ——
      它们 dtype 就是 int64，dtype 检查一路放行）。
      真机 CustNo=110101199003078888 就是 int64，只有这条判据能拦。
    """
    col_map = {c.get("name"): c for c in profile.get("columns", []) if c.get("name")}
    chart_type = chart.get("chart_type", "")
    raw_value_fields = _RAW_VALUE_AXIS.get(chart_type, ())

    for field in ("x_column", "y_column", "color_column"):
        col_name = chart.get(field)
        if not col_name:
            continue
        col_info = col_map.get(col_name)
        if not col_info:
            continue  # 列不存在由既有的列名存在性检查负责报，这里不抢它的活

        if field in raw_value_fields:
            role = "raw_value"
        elif field == "y_column":
            # y 轴但不是原始值轴（柱/折线/饼等）→ 可能是 count 聚合，放行。
            # 这不是"忘了判"，是上面 _RAW_VALUE_AXIS 注释里那条真机纠正。
            continue
        else:
            role = "category"

        reason = axis_problem(col_info, role)
        if reason:
            return f"{field}={reason}"
    return ""


def identifier_columns(profile: dict) -> list[str]:
    """profile 里所有标识符列的列名（供 prompt 标注 / 观测用）。"""
    return [
        c["name"] for c in profile.get("columns", [])
        if c.get("name") and is_identifier_column(c)
    ]


def format_identifier_hint(profile: dict) -> str:
    """给规划层 prompt 的标注段。空串表示这份数据没有标识符列。

    ★ 说"怎么用"而不是"不能用"：一律禁用会把低基数的 `产品代码`
      这类合法分类轴也堵死（见模块头注释的不对称）。
    """
    id_cols = identifier_columns(profile)
    if not id_cols:
        return ""
    listed = "、".join(id_cols)
    # ★ 措辞必须与 chart_axis_problem 的判据**逐条对应**（本文件的两个出口同源）：
    #   校验器那三个 bug 的成因就是"prompt 要求一套、判据查另一套"，
    #   LLM 照 prompt 写反而被判错。所以下面每一条都是判据真的会拦的东西，
    #   判据放行的（如柱状图 y 轴 count）这里就不写成禁令。
    return (
        f"\n## ★ 标识符列（编号/证号/卡号类，用法受限）\n"
        f"下面这些列是**标识符**不是度量：{listed}\n"
        f"- **不要**用作散点图 / 热力图的轴，也不要当箱线图/小提琴图的数值列"
        f"（这些图直接画原始值，编号的大小没有量的含义）\n"
        f"- 基数低（≤{_MAX_ID_CATEGORY_CARDINALITY} 个取值）时**可以**当分类轴；"
        f"基数高时不要用（会画出几百根无意义的柱子）\n"
        f"- 放在 y_column 时只能是**计数**用途（如「按日期统计有多少个编号」），"
        f"不要对它求和或求均值\n"
        f"注意：这类列即使 dtype 是 int64 也不是数值列。\n"
    )
