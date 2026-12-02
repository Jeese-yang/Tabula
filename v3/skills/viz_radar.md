# 可视化 Skill - 雷达图

## 描述

把同一个对象的多个度量画在一圈等角射线上，首尾相连成一个闭合多边形。每条射线是一个度量，顶点离圆心越远表示该度量越强。

多个对象叠在同一张图里，比的是**形状**而不是单个数值：谁的多边形更饱满（整体更强）、谁在某个方向明显凹进去（短板）、两个对象是不是同一种偏科结构。这是它和柱状图的根本区别——柱状图能比大小，但看不出"结构"。

适合画能力画像、多指标体检、几个对象的综合对照。

## 何时使用

- 有 **3 个及以上可比度量**，且需要看的是"综合结构"而不是某一个数的大小。
- 对照的对象数量少（2-6 个），每个对象一个多边形；再多就会糊成一团。
- 用户提到「画像」「多维对比」「综合评估」「能力模型」「短板 / 强项」「雷达图」「蛛网图」。
- **不适用**：
  - 度量只有 1-2 个（射线撑不成多边形，用柱状图）。
  - 度量之间**量纲不可比**且未归一化（金额 3000 万和满意度 8.5 分画在同一圈上，小的那个永远贴着圆心，图是错的）。
  - 度量之间没有可比性（把"销售额"和"退货率"当同一类强弱画，语义上讲不通）。
  - 对象很多（>6）或需要精确读数（雷达图读数很差，用表格或柱状图）。

## 重要说明

- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
- **归一化是这个图型的正确画法，不是可选项**：多个度量量纲不同时，必须先各自缩放到同一区间（本例用 min-max 到 0-100）再画，否则量级大的度量会把小的压成一个点。归一化后原始值放进 `customdata` + `hovertemplate`，读数不丢。
- 闭合多边形要**首尾补一个点**：`theta` 和 `r` 都要把第一项再追加到末尾，否则多边形会缺一条边。
- 用 `go.Scatterpolar` + `fill="toself"`，多个对象就是多个 trace 叠在同一个 `fig` 上。
- 每个 trace 的填充要半透明（`opacity` 或 rgba），否则后画的会完全盖住先画的。

## 列选择策略

| 角色 | 选用列 | 处理方式 |
| --- | --- | --- |
| 对象（每个一个多边形） | `调单银行` | 低基数分类，取合计值最大的前 5 个，避免多边形糊在一起 |
| 度量一（规模） | `交易金额` | `groupby("调单银行")["交易金额"].sum()`，min-max 归一到 0-100 |
| 度量二（存量） | `交易余额` | 按银行取**均值**（存量求和无业务含义），min-max 归一到 0-100 |
| 度量三（活跃度） | 由 `交易金额` 派生 | `groupby("调单银行").size()` 得交易笔数，min-max 归一到 0-100 |

三个度量量纲完全不同（金额 / 余额 / 笔数），所以**必须归一化**——这正是"何时使用"里那条不可比禁令的正面示范。`收付标志` / `交易时间` 本图不用（标志是二值、不构成强弱度量；时间维度请用趋势图）。

**标识符列不得当度量**：订单编号、身份证号、卡号、流水号这类列虽然可能是数字类型，但它们是**身份**不是**数量**——把编号归一化后画进雷达，多边形的形状没有任何业务含义。数据画像里被标注为「标识符」的列，既不能作度量射线，也不宜作对象轴（基数通常过高，每行一个多边形会糊成一团）。对象轴要用真正的低基数分类（如本例的 `调单银行`）。

## 参考案例

```python
# 选定列: 调单银行(对象), 交易金额(度量一; 度量三笔数由其派生), 交易余额(度量二)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_amt = pd.DataFrame({"调单银行": df["调单银行"], "交易金额": df["交易金额"]})
_bal = pd.DataFrame({"调单银行": df["调单银行"], "交易余额": df["交易余额"]})

# 金额是流量 → 求和；余额是存量 → 取均值（存量求和没有业务含义）
_agg = _amt.groupby("调单银行", as_index=False).sum()
_agg = _agg.merge(_bal.groupby("调单银行", as_index=False).mean(), on="调单银行")
_agg = _agg.merge(
    _amt.groupby("调单银行", as_index=False).size().rename(columns={"size": "交易笔数"}),
    on="调单银行",
)

# 对象太多雷达会糊：按规模取前 5
_agg = _agg.sort_values("交易金额", ascending=False).head(5).reset_index(drop=True)

_metrics = ["交易金额", "交易余额", "交易笔数"]

# ★ 归一化：三个度量量纲不同，不缩放的话金额会把余额和笔数压成圆心一点
_norm = _agg.copy()
for _m in _metrics:
    _lo = float(_agg[_m].min())
    _hi = float(_agg[_m].max())
    _span = _hi - _lo
    # 全相等时给中位高度，不要除以 0
    _norm[_m] = 50.0 if _span == 0 else (_agg[_m] - _lo) / _span * 100.0

st.subheader("各调单银行多维画像（归一化 0-100）")

# plotly 图：每个银行一个闭合多边形
fig = go.Figure()
for _i, _row in _norm.iterrows():
    _raw = _agg.loc[_i]
    # 首尾补一个点才能闭合
    _theta = _metrics + [_metrics[0]]
    _r = [float(_row[_m]) for _m in _metrics]
    _r.append(_r[0])
    _hover = [float(_raw[_m]) for _m in _metrics]
    _hover.append(_hover[0])
    fig.add_trace(
        go.Scatterpolar(
            r=_r,
            theta=_theta,
            fill="toself",
            name=str(_row["调单银行"]),
            line=dict(color=_COLORS[_i % len(_COLORS)], width=2),
            opacity=0.55,
            customdata=_hover,
            hovertemplate="%{theta}<br>归一化 %{r:.1f}<br>原值 %{customdata:,.2f}<extra></extra>",
        )
    )

fig.update_layout(
    polar=dict(radialaxis=dict(visible=True, range=[0, 100])),
    showlegend=True,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_radar: 雷达图 按调单银行对比交易金额/交易余额/交易笔数三维画像（已归一化）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 严格遵守「Streamlit 片段」约定：不出现 `import streamlit`、不出现 `st.set_page_config`；假设 `df` / `px` / `go` / `pd` 已在外部存在。
- 参考案例中 `st.plotly_chart` 恰好出现 1 次，多个对象是同一个 `fig` 上的多个 trace，不得拆成两张图。
- 中文字体必须显式声明：`font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`。
- 参考案例代码块末尾必须有一行 `print("viz_radar: ...")` 作为产出标记。
- 列名只能取自：`调单银行` / `收付标志` / `交易金额` / `交易余额` / `交易时间`；对象轴用 `调单银行`，度量用 `交易金额`、`交易余额` 与由 `交易时间` 派生的笔数，不得使用业务举例里的销售额、毛利率、库存、手续费等列，也不得使用 `{{METRIC_COL}}` 之类占位符或 `<列名>` 尖括号写法。
- 参考案例开头用注释写明选定列；不得在运行时写 `if "列名" in df.columns` 之类的列存在性判断。
- **度量数必须 ≥ 3**：少于 3 个不画雷达（多边形退化成线段），改用柱状图。
- **量纲不同的度量必须归一化后再画**，且径向轴范围固定 `[0, 100]`；原始值通过 `customdata` + `hovertemplate` 保留，不允许只显示归一化值而丢掉真实读数。
- 归一化时分母为 0（该度量所有对象取值相同）必须给固定值，不得出现除零。
- 闭合多边形的 `theta` / `r` 必须首尾各补一个点；trace 填充必须半透明，后画的不得完全遮挡先画的。
- 对象数量控制在 6 个以内（超出先按主度量取 top N）。
