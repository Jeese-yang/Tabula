# 可视化 Skill - 分布占比 (viz_distribution)

## 描述
负责生成「分布/占比」维度的单张图表，主图：**饼图**（top-10）或**箱线图**。

## 何时使用
仪表盘布局完成后，第 3 个 viz 子阶段。展示某个维度的占比构成或某数值列的分布形态。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成

## 设计哲学（Nature 风格适配）
- 一图一结论：标题体现"XX的占比结构"或"XX的分布特征"
- 统一色系：饼图使用 `color_discrete_sequence=_COLORS`；箱线图使用 `#0F4D92` 主色
- 去噪：饼图用 `hole=0.4` 环形图减少中心视觉密度；箱线图白底去网格
- 信息聚焦：top-10 后合并为"其他"，避免碎片化

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定方案：

1. **首选方案（饼图）**：基数在 [2, 10] 区间的分类列 + 1 个数值列 → 饼图占比
2. **降级路径 1（饼图 top-10）**：基数 (10, 30] 的分类列 → 取 top-10，其余归为"其他"
3. **降级路径 2（箱线图）**：完全没有合适分类列（仅有数值列）→ 用 `px.box()` 展示首个数值列的分布
4. **降级路径 3（直方图）**：仅 1 个数值列且无分类列 → 用 `px.histogram()` 展示该数值列分布

**★ 标识符列的用法限制**：编号、证号、卡号、订单号、手机号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
- 箱线图/直方图方案：**不要**用标识符列当数值列（编号的分布形态没有业务含义）
- 饼图方案：当分类列时只有基数 ≤ 30 才可用；数值列位置只能做**计数**（"每类有多少个编号"），不要求和

请在代码开头用注释**显式写出你选定的方案和列名**：
```python
# 选定方案: <饼图/饼图top10/箱线图/直方图>, 列=<列名>
```

然后直接生成代码，**不要在运行时用 if 判断列是否存在**。

## 参考案例（饼图方案）

```python
# 选定方案: 饼图, 分类列=收付标志, 数值列=交易金额
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("收付标志金额占比")

pie_df = df.groupby('收付标志')['交易金额'].sum().reset_index()
pie_df = pie_df.nlargest(10, '交易金额')

fig = px.pie(
    pie_df,
    names='收付标志',
    values='交易金额',
    title='收付标志金额占比',
    hole=0.4,
    color_discrete_sequence=_COLORS,
)
fig.update_traces(
    textposition='inside',
    textinfo='percent+label',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
    showlegend=True,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_distribution: 已生成占比饼图（收付标志金额占比）")
```

## 参考案例（箱线图降级方案）

```python
# 选定方案: 箱线图, 列=交易金额
st.subheader("交易金额分布")

fig = px.box(
    df,
    y='交易金额',
    title='交易金额分布（箱线图）',
    points='outliers',
)
fig.update_traces(marker_color='#0F4D92')
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=420,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_distribution: 已生成箱线图（交易金额分布）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 根据方案使用 `px.pie()` / `px.box()` / `px.histogram()` 之一
- 饼图必须使用 `color_discrete_sequence=_COLORS` 统一配色
- 箱线图/直方图必须设置 `plot_bgcolor="white"` 去噪
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写运行时条件判断分支
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_distribution: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某个分类列做过饼图/柱状图，本段应**优先选择不同列**或换用箱线图方案。
