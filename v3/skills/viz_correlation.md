# 可视化 Skill - 维度关联 (viz_correlation)

## 描述
负责生成「多维度关联」的单张图表，主图：**相关性热力图**。

## 何时使用
仪表盘布局完成后，第 4 个 viz 子阶段。展示多个数值列之间的相关性，或两个数值变量的关系。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定方案，并直接生成

## 设计哲学（Nature 风格适配）
- 一图一结论：标题体现"XX之间的关联"
- 配色语义化：热力图保留 `RdBu_r` 发散色阶（正相关蓝色、负相关红色，语义正确）
- 去噪：散点图白底、低透明度 (0.6) 减少过度绘制
- 统一色系：散点图分组色用 `_COLORS` 色板

## 列选择策略（生成前先确定，再写代码）

**关键规则：相关性热力图只能用 numeric 列。身份证号、IP 地址、MAC 地址、流水号、银行名称、备注、摘要这类即使列名看起来是数字、也不是数值列！必须严格按 `df.dtypes` 判断。**

**★ 补充：编号/证号/卡号这类是标识符列**，即使 dtype 是 int64（纯数字的身份证号读进来就是 int64，`select_dtypes` 会把它当数值列选出来）也不该进相关性矩阵 ——
两个编号之间的"相关系数"没有业务含义。选完 numeric 列后，把列名含"编号/证号/卡号/单号/ID"的列剔掉。

按下面的优先级**在生成代码前**选定方案：

1. **首选方案（热力图）**：`df.select_dtypes(include='number')` 后剩下 ≥ 3 列 → 计算相关性后画热力图。**只能用 select_dtypes 的结果**，不能手填列名
2. **降级路径 1（散点图）**：select_dtypes('number') 恰有 2 列 → 用 `px.scatter()` 展示二者关系，颜色用某分类列
3. **降级路径 2（分组堆叠柱）**：数值列 < 2 → 选 2 个分类列（基数都 ≤ 10）做交叉计数，画堆叠柱
4. **降级路径 3（计数柱）**：实在没有合适列 → 任选 1 个分类列做 value_counts，画柱状图

**必须在代码中用 `df.select_dtypes(include='number')` 动态获取数值列**，不要手填列名清单。手填的话 LLM 你很容易把身份证号/IP/银行名误当数值列，会 crash。

请在代码开头用注释**显式写出你选定的方案**：
```python
# 选定方案: <热力图/散点图/堆叠柱/计数柱>
```

然后直接生成代码，**不要在运行时用 if 判断列是否存在**。

## 参考案例（热力图方案 — 必须用 select_dtypes）

```python
# 选定方案: 热力图
st.subheader("数值列相关性")

# 必须用 select_dtypes 自动筛 numeric 列，不要手填列名
numeric_df = df.select_dtypes(include='number')
# 排除全空或只有一个非空值的列（无法计算相关性）
numeric_df = numeric_df.loc[:, numeric_df.nunique() > 1]
corr = numeric_df.corr()

fig = px.imshow(
    corr,
    text_auto='.2f',
    title='数值列相关性热力图',
    color_continuous_scale='RdBu_r',
    zmin=-1,
    zmax=1,
    aspect='auto',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print(f"viz_correlation: 已生成相关性热力图 ({corr.shape[0]} 个数值列)")
```

## 参考案例（散点图降级方案）

```python
# 选定方案: 散点图
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("交易金额 vs 交易余额")

fig = px.scatter(
    df,
    x='交易金额',
    y='交易余额',
    color='收付标志',
    title='交易金额与交易余额关系',
    opacity=0.6,
    color_discrete_sequence=_COLORS,
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_correlation: 已生成散点图（金额 vs 余额）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 如果选择热力图方案，**必须用 `df.select_dtypes(include='number')`** 自动筛列，禁止手填列名
- 热力图保留 `color_continuous_scale='RdBu_r'` 发散色阶（语义正确）
- 散点图必须使用 `color_discrete_sequence=_COLORS` + `opacity=0.6`
- 不要把"身份证号"、"IP地址"、"流水号"、"银行名称"、"备注"、"摘要"等当作数值列
- 根据方案使用 `px.imshow()` / `px.scatter()` / `px.bar()` 之一
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 必须设置 `plot_bgcolor="white"` 去噪
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写运行时条件判断分支
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_correlation: ...")` 确认信息

## 上下文感知
本段是 4 个 viz 段中的最后一段。如果上下文中提示已使用过的列，可优先选择尚未使用的列做关联分析。
