# 可视化 Skill - 子弹图

## 描述

用「区间背景 + 实际值条 + 目标标记线」三层叠加，一行一个分类，同时表达三件事：

- **实际值**：横向实心条的长度，表示该分类当前的真实完成量（如某团队实际完成 430 万元）。
- **目标值**：一条竖直标记线，落在横轴的目标刻度上（如目标 500 万元）。
- **合格区间 / 预警区间**：条背后的两段底色，合格区间是「可接受的范围」，预警区间是「已接近或触及上限、需要关注的范围」。

一眼就能看出谁达标、谁还差多少、谁已经进入预警地带，适合目标完成度、配额达成、KPI 进度这类「实际 vs 目标 vs 阈值」的对照场景。

## 何时使用

- 存在一个**低基数分类列**（每个分类一行），需要在同一张图里同时对照实际值、目标值和阈值区间。
- 用户提到「目标完成情况」「达成率」「距离目标还差多少」「合格线 / 预警线」「bullet chart」。
- 业务口径天然带有目标与上下限：销售目标与完成额、预算与执行额、产能配额与实际产出、风控限额与实际敞口。
- **不适用**：分类基数很大（>15 行会变成一堵墙）、只需要单纯对比大小（用柱状图）、只需要看时间趋势（用折线图）。

## 重要说明

- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
- 子弹图没有现成的 px 一键接口：以 `px.bar` 作为**实际值主图**，区间用 `fig.add_shape`（`layer="below"`）垫在底层，目标用 `go.Scatter` 的 `line-ns` 竖线标记叠加，全程只产出一张图。
- 区间背景务必设置 `layer="below"`，否则会盖住实际值条。
- 分类轴顺序在绘图前用 `sort_values(ascending=True)` 定好，实际值条与区间背景（按行序号铺设）才能对齐。
- 纵轴分类顺序与区间矩形的行序号一致：第 i 行分类对应 y0=i-0.38 / y1=i+0.38。

## 列选择策略

| 角色 | 选用列 | 处理方式 |
| --- | --- | --- |
| 分类轴（每行一个） | `调单银行` | 低基数分类，作为 y 轴；先 groupby 聚合再按值升序排序 |
| 实际值 | `交易金额` | `groupby("调单银行")["交易金额"].sum()` 作为横条长度 |
| 目标值 | 由 `交易金额` 派生 | 取该列的 0.9 分位数作为目标刻度线（也可替换为业务给定常量） |
| 合格区间 | 由 `交易金额` 派生 | 0 → 目标值，浅绿底色 |
| 预警区间 | 由 `交易金额` 派生 | 目标值 → 最大值 × 1.15，浅红底色 |

`收付标志` / `交易余额` / `交易时间` 本图不用（分类轴若为日期或标志会退化成趋势图或两行图）。

**标识符列不得当分类轴或实际值**：订单编号、身份证号、卡号、流水号这类列即使是数字类型也不是可比较的量——编号没有"实际值 vs 目标值"的语义。数据画像里标注为「标识符」的列基数通常很高，拿来当分类轴会得到几百行子弹条（本图上限约 15 行）。分类轴要用真正的低基数分类（如本例的 `调单银行`）。

## 参考案例

```python
# 选定列: 调单银行(分类轴), 交易金额(实际值; 目标值与区间由该列派生)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_agg = (
    df.groupby("调单银行", as_index=False)["交易金额"]
    .sum()
    .sort_values("交易金额", ascending=True)
)
_cats = _agg["调单银行"].astype(str).tolist()
_target = float(_agg["交易金额"].quantile(0.9))
_warn_hi = float(_agg["交易金额"].max()) * 1.15

st.subheader("各调单银行交易金额达成情况（实际 / 目标 / 预警区间）")

# plotly 图：px.bar 画实际值横条
fig = px.bar(
    _agg,
    x="交易金额",
    y="调单银行",
    orientation="h",
    labels={"交易金额": "交易金额", "调单银行": ""},
    color_discrete_sequence=[_COLORS[0]],
)

# 区间背景：合格区间 0→目标，预警区间 目标→上限
for _i in range(len(_cats)):
    fig.add_shape(
        type="rect", xref="x", yref="y",
        x0=0, x1=_target, y0=_i - 0.38, y1=_i + 0.38,
        fillcolor=_COLORS[1], opacity=0.45, line_width=0, layer="below",
    )
    fig.add_shape(
        type="rect", xref="x", yref="y",
        x0=_target, x1=_warn_hi, y0=_i - 0.38, y1=_i + 0.38,
        fillcolor=_COLORS[2], opacity=0.20, line_width=0, layer="below",
    )

# 目标值：竖向标记线
fig.add_trace(
    go.Scatter(
        x=[_target] * len(_cats),
        y=_cats,
        mode="markers",
        name="目标值",
        marker=dict(symbol="line-ns", size=24, line=dict(width=3, color=_COLORS[2])),
    )
)

fig.update_layout(
    barmode="overlay",
    showlegend=True,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_bullet: 子弹图 按调单银行对比交易金额实际值与目标值、预警区间")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 严格遵守「Streamlit 片段」约定：不出现 `import streamlit`、不出现 `st.set_page_config`；假设 `df` / `px` / `go` / `pd` 已在外部存在。
- 参考案例中 `st.plotly_chart` 恰好出现 1 次，且只输出这一张图；区间背景与目标线必须挂在这同一个 `fig` 上。
- 中文字体必须显式声明：`font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`。
- 参考案例代码块末尾必须有一行 `print("viz_bullet: ...")` 作为产出标记。
- 列名只能取自：`调单银行` / `收付标志` / `交易金额` / `交易余额` / `交易时间`；分类轴用 `调单银行`，度量列用 `交易金额`，不得使用业务举例里的销售额、毛利率、库存、手续费等列，也不得使用 `{{CATEGORY_COL}}` 之类占位符或 `<列名>` 尖括号写法。
- 参考案例开头用注释写明选定列；不得在运行时写 `if "列名" in df.columns` 之类的列存在性判断。
- 区间 shape 必须带 `layer="below"`，实际值条与目标线使用不同颜色区分，预警区间不得抢过实际值条的视觉权重。