# 可视化 Skill - 柱线复合图

## 描述

同一张图、同一条横轴上叠两件事：柱子是一个量，折线是另一个量。横轴可以是时间（每月规模对水平），也可以是分类（各类别的量对另一个量）。两个量读法不同，所以放在一起比单独两张图更容易对照。

感官上这就是复合图：一个坐标系里既有柱又有线。帕累托（降序柱 + 同一列派生的累计占比线）也是这种画法，不另开一类。

## 何时使用

- 横轴是时间或低基数分类，且有两个需要对照的数值：柱看规模（求和），线看水平、均值、比率或另一个独立度量。
- 用户提到「柱线」「复合图」「双轴」「规模和趋势一起看」「柱状加折线」。
- **不适用**：只要趋势（折线图）、只要分类大小（柱状图）、只要一根条上的实际/目标/区间（子弹图）、只要增减台阶拆到净额（瀑布图）。
- 折线如果只是柱子那一列自己的累计占比，仍然用本图，不要再登记成另一种 chart_type。

## 重要说明

- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
- 用 `go.Figure()`：一条 `go.Bar` + 一条 `go.Scatter`，都挂在同一个 fig 上
- 两个度量相差一个数量级以上才把折线放到右轴（`yaxis="y2"`）；量级接近则两条都走主轴，不要无故开副轴
- 时间轴先降到月再画，避免日粒度挤成一堵墙
- 标识符列（订单编号、身份证号、卡号、流水号）不得当柱或线的度量，也不得当分类轴

## 列选择策略

| 角色 | 选用列 | 处理方式 |
| --- | --- | --- |
| 横轴 | `交易时间` | 转时间后按月归并 |
| 柱（规模） | `交易金额` | 按月求和 |
| 线（水平） | `交易余额` | 按月取均值 |

`收付标志` / `调单银行` 本例不用。没有时间列时，横轴改成低基数分类（如 `调单银行`），柱、线的聚合方式不变。

## 参考案例

```python
# 选定列: 交易时间(横轴), 交易金额(柱, 按月求和), 交易余额(线, 按月均值)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "交易时间": pd.to_datetime(df["交易时间"], errors="coerce"),
    "交易金额": df["交易金额"],
    "交易余额": df["交易余额"],
}).dropna()
_src["交易时间"] = _src["交易时间"].dt.to_period("M").dt.to_timestamp()

_agg = (
    _src.groupby("交易时间", as_index=False)
    .agg(交易金额=("交易金额", "sum"), 交易余额=("交易余额", "mean"))
    .sort_values("交易时间")
)

st.subheader("交易金额规模与交易余额水平（柱 + 折线）")

# plotly 图：柱走主轴，余额与金额量级不同，折线走右轴
fig = go.Figure()
fig.add_trace(
    go.Bar(
        x=_agg["交易时间"],
        y=_agg["交易金额"],
        name="交易金额（月合计）",
        marker_color=_COLORS[0],
        opacity=0.85,
    )
)
fig.add_trace(
    go.Scatter(
        x=_agg["交易时间"],
        y=_agg["交易余额"],
        name="交易余额（月均值）",
        mode="lines+markers",
        yaxis="y2",
        line=dict(color=_COLORS[2], width=2),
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
print("viz_combo: 柱线复合图 按月对照交易金额规模与交易余额水平")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 严格遵守「Streamlit 片段」约定：不出现 `import streamlit`、不出现 `st.set_page_config`；假设 `df` / `px` / `go` / `pd` 已在外部存在。
- 参考案例中 `st.plotly_chart` 恰好出现 1 次；柱和线必须在同一个 `fig` 上。
- 中文字体必须显式声明：`font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`。
- 参考案例代码块末尾必须有一行 `print("viz_combo: ...")` 作为产出标记。
- 列名只能取自：`调单银行` / `收付标志` / `交易金额` / `交易余额` / `交易时间`；不得使用占位符或 `<列名>` 尖括号写法。
- 参考案例开头用注释写明选定列；不得在运行时写 `if "列名" in df.columns`。
- 必须是 1 条 `go.Bar` + 1 条 `go.Scatter`。两个度量相差一个数量级以上，折线才设 `yaxis="y2"` 并配置 `yaxis2`；否则两条都用主轴。
- 时间横轴必须先归到月。标识符列不得当度量或分类轴。
