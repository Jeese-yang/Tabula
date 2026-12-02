# 可视化 Skill - 树图/旭日图 (viz_treemap)

## 描述
负责生成「树状图」或「旭日图」，展示层级分类数据的占比关系。主图：**树状图**（`px.treemap`），备选：旭日图（`px.sunburst`）。

## 何时使用
当数据有**2-3个层级分类维度**且需要展示各层级的数值占比时。例如：地区→城市→门店的销售额分布、银行→账户类型→交易状态的金额占比。比饼图信息量更大，适合展示层级关系。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成
- **不要写 `if categorical_cols` / `if numeric_cols` 这种条件判断**

## 设计哲学（Nature 风格适配）
- 一图一结论：标题体现"XX的层级占比结构"
- 统一色系：使用连续色标 `[[0, '#8BCF8B'], [0.5, '#3775BA'], [1, '#0F4D92']]` 映射数值大小
- 去噪：保持图表干净，不添加过多边框和装饰
- 层级清晰：path 参数从大到小排列，让用户从宏观到微观逐级阅读

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定 2-3 个分类列(path) + 1 个数值列(values)：

1. **层级分类列(path)**：选 2-3 个 object/category 列，按从大到小排列（如 地区→城市）。优先选基数从大到小递增的列组合
2. **数值列(values)**：金额、数量类列，作为面积/占比的度量
3. **降级路径 1**：只有 1 个分类列时退化为单层 treemap（groupby 后画）
4. **降级路径 2**：若任一层级基数 > 50，先取该层 top-20
5. **图表选择**：层级 = 2 且叶子总数 < 30 → `px.sunburst`（更紧凑）；否则 → `px.treemap`

**★ 标识符列不适合做层级**：编号、证号、卡号、订单号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
- 层级列(path)：标识符列基本都不合适 —— 每个编号自成一格，会得到成百上千个面积相同的小方块，看不出任何层级结构。只有基数 ≤ 30 才考虑
- 数值列(values)：只能做**计数**（如"每个地区有多少个订单编号"），**不要对编号求和** —— 面积会按编号大小失真

请在代码开头用注释**显式写出你选定的列名**：
```python
# 选定列: 层级=[<列1>, <列2>], 数值列=<列名>, 图表类型=<treemap|sunburst>
```

## 参考案例

```python
# 选定列: 层级=[调单银行, 收付标志], 数值列=交易金额, 图表类型=treemap
st.subheader("银行-收付标志交易金额层级占比")

agg_df = df.groupby(['调单银行', '收付标志'])['交易金额'].sum().reset_index()
# 过滤掉过小的条目（占比 < 1%）避免碎片化
total = agg_df['交易金额'].sum()
agg_df = agg_df[agg_df['交易金额'] >= total * 0.01]

fig = px.treemap(
    agg_df,
    path=['调单银行', '收付标志'],
    values='交易金额',
    color='交易金额',
    color_continuous_scale=[[0, '#8BCF8B'], [0.5, '#3775BA'], [1, '#0F4D92']],
    title='银行-收付标志交易金额层级占比',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=520,
    margin=dict(t=48, b=10, l=10, r=10),
)
fig.update_traces(
    textinfo="label+percent parent",
    textfont_size=12,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_treemap: 已生成树状图（银行-收付标志交易金额层级占比）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 必须使用 `px.treemap()` 或 `px.sunburst()`
- 必须指定 `path=[...]`（至少 2 个层级）和 `values=<数值列>`
- 必须使用 Nature 风格连续色标（不用默认 Plotly 彩虹色）
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写条件分支选列——列名已在生成时确定
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_treemap: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某些分类列，本段应**优先选择不同的层级组合**，提供不同视角的占比信息。
