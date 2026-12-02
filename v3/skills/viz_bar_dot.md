# 可视化 Skill - 柱点对照图

## 描述

同一张图、同一个分类轴上叠两种不同的画法：柱子是一个量（实际），点是另一个量（计划、目标或同期对照）。点不是一条走势，所以不用折线把它们连起来。读者比的是「这一类做到没有」，不是「另一个量随时间怎么走」。

感官上这是复合图：一个坐标系里既有柱又有点。它不是柱线复合（柱 + 折线走势），也不是子弹图（一根条上的实际 / 目标竖线 / 区间）。

## 何时使用

- 横轴是低基数分类，且有两个需要对照的数值：柱看实际（求和或计数），点看计划、定额或另一个同期量。
- 用户提到「计划对比实际」「目标对照」「柱上加点」「达成对照」。
- **不适用**：点要连成走势（柱线复合）、只要分类大小（柱状图）、一根条上还要画区间（子弹图）、横轴是时间且看的是趋势（折线图）。

## 重要说明

- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
- 用 `go.Figure()`：一条 `go.Bar` + 一条 `go.Scatter(mode="markers")`，都挂在同一个 fig 上。点不要连线。
- 两个度量量级接近时都走主轴，计划点和实际柱才能上下对齐。相差一个数量级以上才把点放到右轴（`yaxis="y2"`）。
- 标识符列（订单编号、身份证号、卡号、流水号）不得当柱或点的度量，也不得当分类轴。

## 列选择策略

| 角色 | 选用列 | 处理方式 |
| --- | --- | --- |
| 横轴（分类） | `调单银行` | 按银行归并，不排序成累计 |
| 柱（实际） | `交易金额` | 按银行求和 |
| 点（对照） | `交易余额` | 按银行取均值，当作对照水平 |

`收付标志` / `交易时间` 本例不用。没有 `调单银行` 时，横轴改成别的低基数分类，柱、点的聚合方式不变。

## 参考案例

```python
# 选定列: 调单银行(横轴), 交易金额(柱, 求和), 交易余额(点, 均值)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "调单银行": df["调单银行"].astype(str),
    "交易金额": df["交易金额"],
    "交易余额": df["交易余额"],
}).dropna()

_agg = (
    _src.groupby("调单银行", as_index=False)
    .agg(交易金额=("交易金额", "sum"), 交易余额=("交易余额", "mean"))
    .sort_values("交易金额", ascending=False)
)

st.subheader("各调单银行交易金额与交易余额对照（柱 + 点）")

fig = go.Figure()
fig.add_trace(
    go.Bar(
        x=_agg["调单银行"],
        y=_agg["交易金额"],
        name="交易金额（合计）",
        marker_color=_COLORS[0],
        opacity=0.85,
    )
)
fig.add_trace(
    go.Scatter(
        x=_agg["调单银行"],
        y=_agg["交易余额"],
        name="交易余额（均值）",
        mode="markers",
        yaxis="y2",
        marker=dict(color=_COLORS[2], size=12, symbol="diamond",
                    line=dict(color="white", width=1)),
    )
)
fig.update_layout(
    yaxis=dict(title="交易金额"),
    yaxis2=dict(title="交易余额", overlaying="y", side="right", showgrid=False),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    plot_bgcolor="white",
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_bar_dot: 柱点对照 各调单银行交易金额合计与交易余额均值")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 严格遵守「Streamlit 片段」约定：不出现 `import streamlit`、不出现 `st.set_page_config`；假设 `df` / `px` / `go` / `pd` 已在外部存在。
- 参考案例中 `st.plotly_chart` 恰好出现 1 次；柱和点必须在同一个 `fig` 上。
- 中文字体必须显式声明：`font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`。
- 参考案例代码块末尾必须有一行 `print("viz_bar_dot: ...")` 作为产出标记。
- 列名只能取自：`调单银行` / `收付标志` / `交易金额` / `交易余额` / `交易时间`；不得使用占位符或 `<列名>` 尖括号写法。
- 参考案例开头用注释写明选定列；不得在运行时写 `if "列名" in df.columns`。
- 必须是 1 条 `go.Bar` + 1 条 `go.Scatter`，且 Scatter 的 `mode` 只含 `markers`，不得写成 `lines`。
- 两个度量相差一个数量级以上，点才设 `yaxis="y2"`；量级接近时都走主轴。
- 标识符列不得当度量或分类轴。
