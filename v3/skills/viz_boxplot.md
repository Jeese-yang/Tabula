# 可视化 Skill - 箱线图/小提琴图 (viz_boxplot)

## 描述
负责生成「箱线图」或「小提琴图」，展示数值指标在不同分类下的分布形态、中位数和异常值。主图：**箱线图**（`px.box`），备选：小提琴图（`px.violin`）。

## 何时使用
当需要展示数值列的**分布形态**（中位数、四分位距、异常值）时。特别适合：不同类别间的数值分布对比、异常值发现。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成
- **不要写 `if categorical_cols` / `if numeric_cols` 这种条件判断**

## 设计哲学（Nature 风格适配）
- 一图一结论：每张图必须服务于一个明确的分析目的，标题应体现结论方向（如"XX的分布差异"）
- 统一色系：使用固定色板 `_COLORS`，不用 Plotly 默认彩虹色
- 去噪：白底、隐藏顶部/右侧网格，仅保留必要的 Y 轴网格线
- 突出异常值：使用 `points='outliers'` 或 `points='all'`（数据量 < 100 时）

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定 1 个数值列(Y) + 可选 1 个分类列(X)：

1. **数值列(Y)**：金额、数量、比率类列。优先选数值范围大、有分布意义的列
2. **分类列(X)**：基数在 [2, 10] 区间的 object/category 列。给箱线图提供分组维度
3. **降级路径 1**：若无合适分类列，画单个箱线图（无 x 轴分组）
4. **降级路径 2**：若分类列基数 > 10，取频率最高的 top-8 类别
5. **图表选择**：分类数 ≤ 5 且数据量 > 500 → `px.violin`（信息量更大）；否则 → `px.box`

**★ 标识符列不能当数值列(Y)**：编号、证号、卡号、订单号、手机号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
箱线图/小提琴图画的是**原始值的分布**，一堆编号的"四分位数"没有任何业务含义。
分类列(X) 用标识符列也不合适，除非它基数 ≤ 30。

请在代码开头用注释**显式写出你选定的列名**：
```python
# 选定列: 数值列=<列名>, 分类列=<列名|无>, 图表类型=<box|violin>
```

## 参考案例

```python
# 选定列: 数值列=交易金额, 分类列=调单银行, 图表类型=box
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("各银行交易金额分布")

# 取 top-8 类别
top_cats = df['调单银行'].value_counts().nlargest(8).index.tolist()
plot_df = df[df['调单银行'].isin(top_cats)]

fig = px.box(
    plot_df,
    x='调单银行',
    y='交易金额',
    color='调单银行',
    title='各银行交易金额分布对比 (Top 8)',
    color_discrete_sequence=_COLORS,
    points='outliers',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=480,
    showlegend=False,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_boxplot: 已生成箱线图（各银行交易金额分布对比）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 必须使用 `px.box()` 或 `px.violin()`
- 必须使用 `color_discrete_sequence=_COLORS` 统一配色
- 必须有 1 个 `st.subheader()` 标题
- 必须设置 `plot_bgcolor="white"` + `xaxis=dict(showgrid=False)` 去噪
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 分类基数 > 10 时必须截取 top-8
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写条件分支选列——列名已在生成时确定
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_boxplot: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某个数值列或分类列，本段应**优先选择不同的列组合**，避免与其他 viz 段重复。
