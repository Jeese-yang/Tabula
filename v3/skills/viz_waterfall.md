# 可视化 Skill - 瀑布图

## 描述

用一串**浮空的台阶柱**把"起点怎么一步步变成终点"拆开：每根柱子是一次增加或减少，柱子悬在上一根的落点上，最后一根落回坐标轴当总计。增项和减项用不同颜色，一眼看出哪几步在往上推、哪几步在往下拖。

它和柱状图的区别在于**柱子之间有前后因果**：柱状图的柱子彼此独立（各分类各自的量），瀑布图的柱子是累积过程中的一段增量。所以它回答的是"差额是怎么来的"，而不是"谁大谁小"。

适合拆解构成与变化归因：净额由哪些收支构成、利润从收入一路扣到净利经过了哪些项、本月比上月多出来的量分别来自哪几块。

## 何时使用

- 需要展示**构成拆解**或**变化归因**：起点 + 若干加减项 + 终点，且各项加起来等于终点。
- 各项之间有明确的**增 / 减方向**（流入流出、收支、同比增减）。
- 用户提到「构成」「拆解」「归因」「怎么变成的」「增减明细」「净额构成」「瀑布图」「桥图」「bridge」。
- **不适用**：
  - 各分类彼此独立、不构成累加过程（用柱状图）。
  - 只有分类和总量、没有增减方向（用柱状图或树图）。
  - 各项加起来不等于终点（数值对不上，瀑布图会画出一个错误的收尾台阶）。
  - 项数过多（>15 个台阶会挤成锯齿，先聚合小项为"其他"）。

## 重要说明

- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
- **用 `go.Waterfall`，不要用 `go.Bar` 手工模拟**：手工模拟要自己算每根柱的 base 偏移，一旦有负值就会错位，而 `go.Waterfall` 的 `measure` 参数就是为这件事设计的。
- `measure` 列表与 `x` / `y` **等长且一一对应**：增减项填 `"relative"`，总计项填 `"total"`。总计那一项的 `y` 传 0（`go.Waterfall` 自己累加，不要手动填合计值，否则会翻倍）。
- 增减颜色用 `increasing` / `decreasing` 声明，总计用 `totals`；不要靠 `marker_color` 逐根指定（那会覆盖掉方向语义）。
- `connector` 打开（默认即开），台阶之间的虚线是瀑布图的读图线索。
- 有负值是正常的（减项本来就是负数），不要对数值取绝对值。

## 列选择策略

| 角色 | 选用列 | 处理方式 |
| --- | --- | --- |
| 拆解项（每项一个台阶） | `调单银行` × `收付标志` | 按银行 + 收付方向聚合，每个组合一个台阶 |
| 增减量 | `交易金额` | `groupby([...])["交易金额"].sum()`；`收付标志` 为付出方向时取负 |
| 方向判定 | `收付标志` | 决定该台阶是增项还是减项（进 `measure` 前先定符号） |
| 终点 | 由上述派生 | 末尾追加一项 `measure="total"`，`y` 填 0 |

`交易余额` 不选作增减量：它是**存量**，不构成累加过程的增量（余额相加等于终点这件事不成立）。`交易时间` 本图不用（时间维度请用趋势图）。

**标识符列不得当增减量或拆解项**：订单编号、身份证号、卡号、流水号这类列即使是数字类型也不是可累加的流量——把编号当增减量累加出来的"净额"没有任何含义。数据画像里标注为「标识符」的列拿来当拆解项也不合适：基数过高会得到几百个台阶，瀑布图会挤成一片锯齿。拆解项要用真正的低基数分类（如本例的 `调单银行` × `收付标志`）。

## 参考案例

```python
# 选定列: 调单银行(拆解项), 收付标志(增减方向), 交易金额(增减量; 终点由其累加派生)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "调单银行": df["调单银行"],
    "收付标志": df["收付标志"],
    "交易金额": df["交易金额"],
})
_agg = _src.groupby(["调单银行", "收付标志"], as_index=False).sum()

# 收付方向决定符号：第一类标志当流入(+)，其余当流出(-)
_flags = sorted(_agg["收付标志"].astype(str).unique())
_inflow = _flags[0] if _flags else ""
_agg["方向金额"] = _agg.apply(
    lambda r: float(r["交易金额"]) if str(r["收付标志"]) == _inflow else -float(r["交易金额"]),
    axis=1,
)
_agg["台阶"] = _agg["调单银行"].astype(str) + "·" + _agg["收付标志"].astype(str)
_agg = _agg.sort_values("方向金额", ascending=False)

# measure 与 x/y 等长：增减项 relative，末尾追加一个 total（y 填 0，不手填合计）
_x = _agg["台阶"].tolist() + ["净额"]
_y = _agg["方向金额"].tolist() + [0.0]
_measure = ["relative"] * len(_agg) + ["total"]

st.subheader("各调单银行收付构成瀑布（增减拆解至净额）")

# plotly 图：go.Waterfall 自己处理台阶浮空与累加
fig = go.Figure(
    go.Waterfall(
        x=_x,
        y=_y,
        measure=_measure,
        orientation="v",
        increasing=dict(marker_color=_COLORS[1]),
        decreasing=dict(marker_color=_COLORS[2]),
        totals=dict(marker_color=_COLORS[0]),
        connector=dict(line=dict(color="#999999", width=1)),
        hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>",
    )
)

fig.update_layout(
    yaxis=dict(title="交易金额"),
    showlegend=False,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_waterfall: 瀑布图 按调单银行与收付标志拆解交易金额增减并累加至净额")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 严格遵守「Streamlit 片段」约定：不出现 `import streamlit`、不出现 `st.set_page_config`；假设 `df` / `px` / `go` / `pd` 已在外部存在。
- 参考案例中 `st.plotly_chart` 恰好出现 1 次，全部台阶与总计必须在同一个 `fig` 上。
- 中文字体必须显式声明：`font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`。
- 参考案例代码块末尾必须有一行 `print("viz_waterfall: ...")` 作为产出标记。
- 列名只能取自：`调单银行` / `收付标志` / `交易金额` / `交易余额` / `交易时间`；拆解项用 `调单银行` 与 `收付标志`，增减量用 `交易金额`，不得使用业务举例里的销售额、毛利率、库存、手续费等列，也不得使用 `{{CATEGORY_COL}}` 之类占位符或 `<列名>` 尖括号写法。
- 参考案例开头用注释写明选定列；不得在运行时写 `if "列名" in df.columns` 之类的列存在性判断。
- **必须用 `go.Waterfall`**，不得用 `go.Bar` + 手工 base 偏移模拟台阶。
- `measure` 必须与 `x` / `y` 等长且一一对应；增减项填 `"relative"`，总计项填 `"total"`。
- 总计项的 `y` 必须传 0，不得手动填入合计值（`go.Waterfall` 自行累加，手填会翻倍）。
- 增 / 减 / 总计颜色必须通过 `increasing` / `decreasing` / `totals` 声明，不得用 `marker_color` 逐根覆盖方向语义。
- 减项保留负号，不得对数值取绝对值；`connector` 不得关闭。
- 增减量必须是可累加的流量（金额 / 数量），不得选存量余额或比率作增减量。
