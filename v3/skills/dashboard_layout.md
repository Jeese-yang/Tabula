# 仪表盘布局 Skill

## 描述
负责生成 Streamlit 仪表盘的**页面标题、侧边栏筛选器、侧边栏 KPI 指标卡片**。本段不产出任何图表（图表由后续的 viz_* 段生成）。

## 何时使用
统计分析完成后、所有 viz_* 段生成图表之前，搭建仪表盘的整体框架。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载和清洗）
- 假设 `import pandas as pd` 已导入
- **本段不要生成 `st.plotly_chart` / `st.altair_chart` / `st.line_chart` 等任何图表**——图表由后续 viz_* 段负责
- KPI 卡片用 `st.sidebar.metric` 是允许的（KPI 不算图表）

## 参考案例

```python
# ===== 页面标题 =====
st.title("数据分析仪表盘")
st.markdown("---")

# ===== 侧边栏筛选器 =====
st.sidebar.header("数据筛选")

# 分类列筛选器（仅对 unique 数 ≤ 30 的 object 列生成，最多前 3 个）
categorical_cols = df.select_dtypes(include=['object']).columns.tolist()
filter_count = 0
for col in categorical_cols:
    if filter_count >= 3:
        break
    options = df[col].dropna().unique().tolist()
    if 1 < len(options) <= 30:
        selected = st.sidebar.multiselect(
            f"选择{col}",
            options=options,
            default=options,
        )
        df = df[df[col].isin(selected)]
        filter_count += 1

# 日期范围筛选（如果有日期列）
date_cols = df.select_dtypes(include=['datetime64']).columns.tolist()
if not date_cols and '交易时间' in df.columns:
    try:
        df['交易时间_dt'] = pd.to_datetime(df['交易时间'])
        date_cols = ['交易时间_dt']
    except Exception:
        pass

if date_cols:
    date_col = date_cols[0]
    min_date = df[date_col].min()
    max_date = df[date_col].max()
    if pd.notna(min_date) and pd.notna(max_date):
        date_range = st.sidebar.date_input(
            "日期范围",
            value=[min_date, max_date],
            min_value=min_date,
            max_value=max_date,
        )
        if len(date_range) == 2:
            df = df[(df[date_col] >= pd.Timestamp(date_range[0])) &
                    (df[date_col] <= pd.Timestamp(date_range[1]))]

# 显示筛选后数据量
st.sidebar.markdown(f"**筛选后数据量:** {len(df)} 条")

# ===== 侧边栏 KPI 指标卡片（放在筛选器下方，2×2 网格）=====
st.sidebar.markdown("---")
st.sidebar.subheader("关键指标")

# 侧边栏窄：大数用 _short 缩成"1.2万 / 3.4亿"，标签不超过 6 个字
def _short(v):
    if pd.isna(v):
        return "-"
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if a >= 1e4:
        return f"{v / 1e4:.2f}万"
    return f"{v:,.2f}" if v != int(v) else f"{int(v):,}"

_kpi_row1 = st.sidebar.columns(2)
_kpi_row1[0].metric("总记录数", _short(len(df)))
if '交易金额' in df.columns:
    _kpi_row1[1].metric("金额总计", _short(df['交易金额'].sum()))

_kpi_row2 = st.sidebar.columns(2)
if '交易金额' in df.columns:
    _kpi_row2[0].metric("金额均值", _short(df['交易金额'].mean()))
if '交易余额' in df.columns:
    _kpi_row2[1].metric("余额总计", _short(df['交易余额'].sum()))

print("dashboard_layout: 已生成页面标题、侧边栏筛选器、侧边栏 KPI 指标卡片（2×2 网格）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 必须包含 `st.title()` 页面标题
- 必须包含 `st.sidebar.subheader("关键指标")` + 至少 2 个 `st.sidebar.columns(2)` 布局的 KPI 卡片
- KPI 数值用 `_short()` 缩写（万 / 亿），标签不超过 6 个字（侧边栏两列很窄，长了会被截成"1,…"）
- 标题、小标题不要加 emoji / 图标（组装时也会剥掉）
- KPI 卡片必须放在侧边栏筛选器之后（使用 `st.sidebar.columns(2)` 2×2 网格）
- 必须包含 `st.sidebar.multiselect()` 分类筛选器（自动选择 unique ≤ 30 的列）
- 如有 datetime 列，必须包含 `st.sidebar.date_input()` 日期筛选器
- **禁止**调用 `st.plotly_chart` / `st.altair_chart` / `st.line_chart` / `st.bar_chart` / `st.area_chart` 等任何图表函数
- 禁止 `import altair as alt`（图表完全交给后续 viz_* 段）
- 不要调用 `st.set_page_config()`
- 筛选后的 df 变量会传递给后续 viz_* 段
- 使用真实列名，不要猜测
- 代码末尾必须 `print("dashboard_layout: ...")` 确认信息

## 输出要求

- 打印确认信息说明生成了哪些筛选器和 KPI
