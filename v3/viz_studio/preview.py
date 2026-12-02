"""海报文件约定：{SKILLS_DIR}/previews/{name}.png。skill 没有数据源，文件可空。"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import re
from pathlib import Path

from .._paths import get_base_dir, get_skills_dir
from ..agents.viz_bases import VizBase, is_valid_root_name, sanitize_display_title


def preview_dir() -> Path:
    return get_skills_dir() / "previews"


def preview_path(name: str) -> Path:
    return preview_dir() / f"{name}.png"


def demo_xlsx_path() -> Path:
    """海报演示表。参考案例没写死列名（按 dtype 自动筛）时用它。

    **路径固定**：`{SKILLS_DIR}/previews/_demo.xlsx`。用户可以通过
    `POST /viz-skills/demo-table` 上传覆盖这一个文件（前端「上传 excel 模板」按钮）。
    下划线开头：与 `{name}.png` 区分，也不会被当成某个槽的海报。
    缺文件则回退到按列名现造。
    """
    return preview_dir() / "_demo.xlsx"


# 海报演示表的形状要求。不是洁癖：形状不够，图就画不出或没内容可看。
#   数值列 < 2  → 热力图退化成 1×1 单格（恒为 1）、散点图没有 y 轴
#   分类列 < 2  → 分组柱 / 树图 / 桑基的第二层缺失
#   无时间列    → 趋势图只能退化成 index 累计
_MIN_NUMERIC, _MIN_CATEGORY = 2, 1


def inspect_demo_table(path: Path | None = None) -> dict:
    """体检演示表，返回 {ok, rows, numeric, category, time, warnings}。

    ★ 只警告、不拒收（除了完全读不出来）：用户的表能画出几类图是他自己的选择，
      我们把"哪几类图会画不好"说清楚就够了。硬拦反而会让他不知道该改什么。
    """
    import pandas as pd

    p = path or demo_xlsx_path()
    if not p.is_file():
        return {"ok": False, "error": _t('vizstudio.preview.demo_table_is_missing'), "warnings": []}
    try:
        df = pd.read_excel(p)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": _t('vizstudio.preview.cannot_read_this_xlsx_file', p0=e), "warnings": []}

    numeric = [str(c) for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
    time_cols = [str(c) for c in df.columns
                 if pd.api.types.is_datetime64_any_dtype(df[c])]
    category = [str(c) for c in df.columns
                if str(c) not in numeric and str(c) not in time_cols
                and 2 <= df[c].nunique() <= 20]

    warnings: list[str] = []
    if len(df) < 10:
        warnings.append(_t('vizstudio.preview.only_rows_boxplots_quantile_charts_may_lack_shape', p0=len(df)))
    if len(numeric) < _MIN_NUMERIC:
        warnings.append(
            _t('vizstudio.preview.only_numeric_columns_correlation_heatmaps_will_collapse_to_a_single_cell_at_least_2_r', p0=len(numeric)))
    if len(category) < _MIN_CATEGORY + 1:
        warnings.append(
            _t('vizstudio.preview.only_low_cardinality_categorical_columns_grouped_bars_treemaps_sankey_charts_may_lack', p0=len(category)))
    if not time_cols:
        warnings.append(_t('vizstudio.preview.no_datetime_column_trend_charts_can_only_plot_cumulative_values_by_row_number'))

    return {
        "ok": True,
        "rows": int(len(df)),
        "numeric": numeric,
        "category": category,
        "time": time_cols,
        "warnings": warnings,
    }


def has_preview(name: str) -> bool:
    return bool(name) and preview_path(name).is_file()


def preview_url(name: str) -> str:
    """列表里的相对路径。前端 toAbsUrl 补 8000。没有文件返回空串。"""
    if not is_valid_root_name(name) or not has_preview(name):
        return ""
    return f"/viz-skills/{name}/preview"


# `<列名>` / `<treemap|sunburst>` 这类**占位符**：尖括号里没有空白。
# ★ 判据不能是"块里有没有 `<`"（第一版就是，被真机打回）：
#   viz_treemap 的参考案例里有一句注释「占比 < 1%」，
#   viz_correlation 里有 `numeric_df.nunique() > 1`——都含裸的比较符号。
#   按裸 `<` 判会把**真正的参考案例**当成模板跳掉，于是 8 个基座里
#   viz_treemap 一份代码都抽不出来。所以只认"尖括号紧贴非空白内容"的形态。
#
# ★★ 2026-09-24 同形态第二次发作：plotly 的 `hovertemplate` 里
#   `<br>` 换行、`<extra></extra>` 隐藏 trace 名都是**官方标准写法**，
#   形态上与 `<列名>` 完全一致（尖括号紧贴非空白）。现有 9 个基座恰好
#   都没在 hovertemplate 里用它们，所以漏洞一直没被触发；雷达/帕累托/
#   瀑布三个基座一用上，参考案例就整块被当模板跳掉。
#   ⇒ HTML 标签是**已知有限集**，先排除掉再判占位符。
#   判据教训同前：不要拿"长得像"当判据，要拿"是什么"当判据。
_HTML_TAG_RE = re.compile(
    r"</?(?:br|extra|b|i|em|strong|sub|sup|span|a)\b[^<>]*/?>",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"<[^<>\s][^<>]*>")


def _has_placeholder(block: str) -> bool:
    """块里有没有列名占位符。先剥掉 plotly/HTML 标签再判。"""
    return bool(_PLACEHOLDER_RE.search(_HTML_TAG_RE.sub("", block)))


def reference_code(md: str) -> str:
    """取第一份**不含占位符**的 ```python —— 参考案例，不是策略模板。

    ★ 基座 md 的第一个 python 块常是「# 选定列: 分类列=<列名>」这种策略模板，
      里面全是 `<列名>` 占位符，拿它去解析列名只会得到空列表
      （刀 1 真机踩过：8 个基座全部解析不出列）。
      不按章节标题找 —— 各基座标题写法不统一（「## 参考案例」/
      「## 参考案例（饼图方案）」/「## 参考案例（桑基图）」）。
    """
    marker = "```python"
    start = 0
    while True:
        i = md.find(marker, start)
        if i < 0:
            return ""
        rest = md[i + len(marker):]
        j = rest.find("```")
        block = rest[:j] if j >= 0 else rest
        if not _has_placeholder(block):
            return block
        start = i + len(marker)


def label_for(base: VizBase) -> str:
    """卡片标题。图标和中英混写不当标题，退回根名的中文空档（viz_area → area）。

    ★ 展示层清洗，不改 yaml。存量标题（📈 累计走势）不用重写清单也能收干净；
      混写标题（「viz 气泡图」）整段丢掉，不留半截英文。
    """
    title = sanitize_display_title(base.simple_title or "")
    if title:
        return title
    return base.name.removeprefix("viz_").replace("_", " ")


def unlink_preview(name: str) -> None:
    """删除成功后顺带清海报。没有文件不算失败。"""
    if not name:
        return
    path = preview_path(name)
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
