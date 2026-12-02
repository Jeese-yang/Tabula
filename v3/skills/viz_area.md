# 可视化 Skill - 时间面积趋势 (viz_area)

## 描述
负责生成「时间面积趋势」维度的单张图表，主图：**面积图**（折线 + 下方填充，带标记点）。

## 何时使用
仪表盘布局完成后，第 2 个 viz 子阶段。展示数值指标随时间的累积量或总体规模变化趋势，既看走势方向、也看量级厚度时使用。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成

## 设计哲学（Nature 风格适配）
- 一图一结论：标题应体现走势方向与量级（如"XX的累计增长走势"、"XX的规模变化"）
- 统一色系：主线与填充统一使用 `#0F4D92`（深蓝）系，填充用同色低透明度 `rgba(15,77,146,0.18)`
- 去噪：白底、隐藏顶部/右侧网格，仅保留 Y 轴淡灰参考线
- 清晰标记：`markers=True` 让数据点可见，线宽 2.5，面积填充到 y=0 基线

## 列选择策略（生成前先确定，再写代码）

按下面的优先级**在生成代码前**选定 1 个时间列 + 1 个数值列：

1. **首选时间列**：dtype 为 datetime64 的列（如"交易时间"、"日期"、"创建时间"）
2. **首选数值列**：金额、计数类（如"交易金额"、"交易余额"、"数量"）
3. **降级路径 1**：无 datetime 列，但有可解析为日期的 object 列（列名包含"日期/时间/date/time"），先 `pd.to_datetime(df[col], errors='coerce')` 再聚合
4. **降级路径 2**：完全无日期列 → 使用 `df.index` 作为 x 轴，第一个数值列的**累计值** (`.cumsum()`) 作为 y 轴，展示"累计走势"

**面积图建议加累计线**：若单日值波动太大、看不清总量，可对该数值列再取 `.cumsum()` 作为面积高度，
标题改为"XX的累计走势"，但**不要**因此增加第二个 `st.plotly_chart`。

**★ 标识符列当数值列时只能计数**：编号、证号、卡号、订单号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
趋势图里它们**只能做计数**（如"每天新注册了多少个用户编号"，用 `.size()` 或 `.nunique()`），
**不要对它求和或求均值** —— 把订单号加起来得到的数没有任何含义。

请在代码开头用注释**显式写出你选定的列名和策略**：
```python
# 选定列: 时间列=<列名>, 数值列=<列名>, 策略=<首选/降级1/降级2>
```

然后直接生成代码，**不要在运行时用 if 判断列是否存在**。

## 参考案例（含累计面积与标记点）

```python
# 选定列: 时间列=交易时间, 数值列=交易金额, 策略=首选
st.subheader("交易金额累计走势（面积图）")

df['_area_date'] = pd.to_datetime(df['交易时间'], errors='coerce').dt.date
daily = df.dropna(subset=['_area_date']).groupby('_area_date')['交易金额'].sum().reset_index()
daily.columns = ['日期', '交易金额']
daily = daily.sort_values('日期')
daily['累计交易金额'] = daily['交易金额'].cumsum()

fig = px.area(
    daily,
    x='日期',
    y='累计交易金额',
    title='累计交易金额走势',
    markers=True,
)
fig.update_traces(
    line=dict(color='#0F4D92', width=2.5),
    fillcolor='rgba(15,77,146,0.18)',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=420,
    xaxis_title='日期',
    yaxis_title='累计交易金额',
    hovermode='x unified',
)
st.plotly_chart(fig, use_container_width=True)

print("viz_area: 已生成时间面积趋势图（交易金额累计）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 必须使用 `px.area()` 生成面积图（带 `markers=True`，填充到 y=0 基线）
- 主线条颜色必须为 `#0F4D92`（深蓝），线宽 2.5，填充色必须为 `rgba(15,77,146,0.18)`
- 必须设置 `plot_bgcolor="white"` + `xaxis=dict(showgrid=False)` 去噪
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写运行时条件判断分支，按选定策略**直接写代码**
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_area: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某个数值列，本段应**优先选择不同的数值列**，避免重复。