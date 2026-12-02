# 可视化 Skill - 分组/堆叠柱状图 (viz_grouped_bar)

## 描述
负责生成「分组柱状图」或「堆叠柱状图」，展示两个分类维度交叉对比下的数值指标。主图：**分组柱状图**（`barmode='group'`），备选：堆叠柱状图（`barmode='stack'`）。

## 何时使用
当需要对比**两个分类维度**的交叉关系时。例如：各银行按收付标志的交易金额对比、各部门按季度的业绩对比。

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
- 直接标注优于图例：当分组数 ≤ 4 时考虑 text_auto 直接标注数值

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定 1 个主分类列(X) + 1 个分组分类列(color) + 1 个数值列(Y)：

1. **主分类列(X)**：基数（unique 数）在 [2, 15] 区间的 object/category 列。优先选业务含义明显的列（如"调单银行"、"部门"、"地区"）
2. **分组分类列(color)**：基数在 [2, 8] 区间的另一个 object/category 列。优先选与 X 正交的维度（如"收付标志"、"季度"、"类型"）
3. **数值列(Y)**：金额、数量类列（如"交易金额"、"销售额"）
4. **降级路径**：若主分类列基数 > 15，先 groupby 取 top-10 再画
5. **barmode 选择**：分组数 ≤ 4 且主分类数 ≤ 10 → `'group'`；否则 → `'stack'`

**★ 标识符列的用法限制**：编号、证号、卡号、订单号、手机号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
- 主分类列(X) / 分组列(color)：只有基数 ≤ 30 时可用。基数上千的订单号会把图画成一片密条
- 数值列(Y)：只能做**计数**（如"每个地区每个渠道有多少个客户编号"），**不要求和或求均值**

请在代码开头用注释**显式写出你选定的列名**：
```python
# 选定列: 主分类=<列名>, 分组列=<列名>, 数值列=<列名>, barmode=<group|stack>
```

## 参考案例

```python
# 选定列: 主分类=调单银行, 分组列=收付标志, 数值列=交易金额, barmode=group
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("各银行按收付标志的交易金额对比")

agg_df = df.groupby(['调单银行', '收付标志'])['交易金额'].sum().reset_index()
# 取 top-10 主分类
top_cats = df.groupby('调单银行')['交易金额'].sum().nlargest(10).index.tolist()
agg_df = agg_df[agg_df['调单银行'].isin(top_cats)]

fig = px.bar(
    agg_df,
    x='调单银行',
    y='交易金额',
    color='收付标志',
    barmode='group',
    title='各银行按收付标志的交易金额对比 (Top 10)',
    color_discrete_sequence=_COLORS,
    text_auto='.2s',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False, categoryorder='total descending'),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=480,
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
)
st.plotly_chart(fig, use_container_width=True)

print("viz_grouped_bar: 已生成分组柱状图（各银行按收付标志的交易金额对比）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 必须使用 `px.bar()` 并指定 `color=<分组列>` 和 `barmode='group'` 或 `barmode='stack'`
- 必须使用 `color_discrete_sequence=_COLORS` 统一配色
- 必须有 1 个 `st.subheader()` 标题
- 必须设置 `plot_bgcolor="white"` + `xaxis=dict(showgrid=False)` 去噪
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 主分类基数 > 15 时必须 top-10/top-15 截取
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写条件分支选列——列名已在生成时确定
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_grouped_bar: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某个分类列，本段应**优先选择不同的列**，避免与其他 viz 段重复。如果主分类列与 viz_category 相同，应选择不同的分组维度或不同的聚合方式。
