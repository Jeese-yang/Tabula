# 可视化 Skill - 分类对比 (viz_category)

## 描述
负责生成「分类对比」维度的单张图表，主图：**水平柱状图**（top-N 排序）。

## 何时使用
仪表盘布局完成后，第 1 个 viz 子阶段。展示某个分类列下不同类别的数值汇总对比。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成
- **不要写 `if categorical_cols` / `if numeric_cols` 这种条件判断**

## 设计哲学（Nature 风格适配）
- 一图一结论：每张图必须服务于一个明确的分析目的，标题应体现结论方向
- 统一色系：使用固定色板 `_COLORS`，不用 Plotly 默认彩虹色
- 去噪：白底、隐藏顶部/右侧网格，仅保留必要的 Y 轴网格线
- 直接标注优于图例：使用 `text_auto` 在柱体上直接标注数值，隐藏冗余图例

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定 1 个分类列 + 1 个数值列：

1. **首选分类列**：基数（unique 数）在 [2, 30] 区间的 object/category 列。优先选业务含义明显的列（如"调单银行"、"收付标志"、"部门"、"类型"等）
2. **首选数值列**：金额、数量类列（如"交易金额"、"销售额"、"数量"）。优先选数值范围大、有汇总意义的列
3. **降级路径 1**：若所有分类列基数都 > 30，选基数最小的那个分类列，然后 top-15
4. **降级路径 2**：若完全没有数值列，用 `df.groupby(cat_col).size()` 作为计数指标

**★ 标识符列的用法限制**：编号、证号、卡号、订单号、手机号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
- 当分类列：只有基数 ≤ 30 时可用（如只有 8 个取值的"产品代码"）。基数上千的订单号会画出上千根柱子，取 top-15 也只是 15 个任意编号，没有意义
- 当数值列：只能做**计数**（`.size()` / `.nunique()`，如"每个地区有多少个客户编号"），**不要对它求和或求均值**

请在代码开头用注释**显式写出你选定的列名**：
```python
# 选定列: 分类列=<列名>, 数值列=<列名>, 策略=<首选/降级1/降级2>
```

然后直接基于这两个列名生成代码，**不要在运行时再判断列是否存在**。

## 参考案例

```python
# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("调单银行交易金额对比")

stats_df = df.groupby('调单银行')['交易金额'].sum().reset_index()
stats_df = stats_df.nlargest(15, '交易金额').sort_values('交易金额', ascending=True)

fig = px.bar(
    stats_df,
    x='交易金额',
    y='调单银行',
    orientation='h',
    title='调单银行交易金额对比 (Top 15)',
    color='交易金额',
    color_continuous_scale=[[0, '#8BCF8B'], [1, '#0F4D92']],
    text_auto='.2s',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=False, categoryorder='total ascending'),
    showlegend=False,
    height=480,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_category: 已生成水平柱状图（调单银行交易金额对比）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 必须使用 `px.bar()` 生成水平柱状图（`orientation='h'`），top-15
- 必须使用 Nature 色板（`color_continuous_scale=[[0, '#8BCF8B'], [1, '#0F4D92']]` 或 `color_discrete_sequence=_COLORS`）
- 必须设置 `plot_bgcolor="white"` + `xaxis=dict(showgrid=False)` 去噪
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写 `if categorical_cols` / `if numeric_cols` 这种判断分支——列名已在生成时确定
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_category: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某个分类列或数值列，本段应**优先选择不同的列**，避免与其他 viz 段重复。
