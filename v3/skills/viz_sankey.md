# 可视化 Skill - 桑基图/漏斗图 (viz_sankey)

## 描述
负责生成「桑基图」或「漏斗图」，展示数据流向或阶段转化。主图：**桑基图**（`go.Sankey`），备选：漏斗图（`px.funnel`）。

## 何时使用
当数据有**流向/转化关系**时。例如：付款方→收款方的资金流、渠道→状态→结果的转化路径。漏斗图适合单条有序阶段的递减展示（如 申请→审核→通过→放款）。

## 重要说明
- 你生成的代码是 Streamlit app 的一个"片段"，会被嵌入到完整的 app.py 中
- 不要写 `import streamlit as st` 或 `st.set_page_config` — 这些由系统自动添加
- 假设 `df` 变量已经存在（已加载、清洗、经过侧边栏筛选）
- 假设 `import plotly.express as px`、`import plotly.graph_objects as go`、`import pandas as pd` 已导入
- **本段必须且仅能产出 1 个 `st.plotly_chart` 调用，不允许多于或少于 1 个**
- **不要在图表生成处用 `if` 包裹**——你必须在写代码前就选定列，并直接生成
- **不要写 `if categorical_cols` / `if numeric_cols` 这种条件判断**

## 设计哲学（Nature 风格适配）
- 一图一结论：标题体现"XX的流向/转化"
- 统一色系：桑基图节点用 `_COLORS` 色板循环分配；漏斗图用 `color_discrete_sequence`
- 去噪：保持图表干净，桑基图链接用低透明度（opacity=0.4）避免视觉杂乱
- 信息聚焦：只展示流量最大的 top-N 条链路，过滤掉碎片流

## 列选择策略（生成前先确定，再写代码）

**桑基图（流向型）**：
1. **源列(source)**：一个分类列，作为流的起点（如"付款银行"、"来源渠道"）
2. **目标列(target)**：另一个分类列，作为流的终点（如"收款银行"、"目标状态"）
3. **流量列(value)**：数值列，作为流的粗细度量（如"交易金额"、"笔数"）
4. **降级路径**：若 source 或 target 基数 > 15，先取 top-10 链路

**漏斗图（阶段型，备选）**：
1. **阶段列**：一个有序分类列（如"审批阶段"、"状态"）
2. **数值列**：各阶段的数值（如"笔数"、"金额"）
3. **触发条件**：当只有 1 个适合的分类列且它有明确的顺序语义时，选漏斗图

**★ 标识符列不能当节点列**：编号、证号、卡号、订单号这类列是**标识符**不是度量，
即使 dtype 是 int64（纯数字的身份证号读进来就是 int64）也不是数值列。
- 源列/目标列/阶段列：标识符列不合适 —— 每个编号自成一个节点，会得到上千个节点、每条流量都是 1，图完全不可读。只有基数 ≤ 30 才考虑
- 流量列(value)：只能做**计数**（如"这条链路上有多少笔订单"），**不要对编号求和** —— 流的粗细会按编号大小失真

请在代码开头用注释**显式写出你选定的列名**：
```python
# 选定方案: sankey, source=<列名>, target=<列名>, value=<列名>
# 或: funnel, stage=<列名>, value=<列名>
```

## 参考案例（桑基图）

```python
# 选定方案: sankey, source=调单银行, target=收付标志, value=交易金额
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("银行-收付标志资金流向")

# 聚合并取 top 链路
flow_df = df.groupby(['调单银行', '收付标志'])['交易金额'].sum().reset_index()
flow_df = flow_df.nlargest(20, '交易金额')

# 构建桑基图数据
sources = flow_df['调单银行'].tolist()
targets = flow_df['收付标志'].tolist()
values = flow_df['交易金额'].tolist()

# 创建节点列表（去重）
all_nodes = list(dict.fromkeys(sources + targets))
node_indices = {name: i for i, name in enumerate(all_nodes)}

# 节点颜色循环分配
node_colors = [_COLORS[i % len(_COLORS)] for i in range(len(all_nodes))]

fig = go.Figure(go.Sankey(
    node=dict(
        pad=20,
        thickness=20,
        label=all_nodes,
        color=node_colors,
    ),
    link=dict(
        source=[node_indices[s] for s in sources],
        target=[node_indices[t] for t in targets],
        value=values,
        color='rgba(15, 77, 146, 0.3)',
    ),
))
fig.update_layout(
    title='银行-收付标志资金流向 (Top 20)',
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=520,
    margin=dict(t=48, b=10, l=10, r=10),
)
st.plotly_chart(fig, use_container_width=True)

print("viz_sankey: 已生成桑基图（银行-收付标志资金流向）")
```

## 参考案例（漏斗图 — 备选）

```python
# 选定方案: funnel, stage=审批阶段, value=笔数
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("审批流程各阶段转化")

funnel_df = df.groupby('审批阶段').size().reset_index(name='笔数')
# 按业务顺序排列（如果有明确顺序）
# funnel_df = funnel_df.sort_values('笔数', ascending=False)

fig = px.funnel(
    funnel_df,
    x='笔数',
    y='审批阶段',
    color_discrete_sequence=_COLORS,
    title='审批流程各阶段转化',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_sankey: 已生成漏斗图（审批流程各阶段转化）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须且仅 1 个** `st.plotly_chart` 调用
- 桑基图必须使用 `go.Sankey()`；漏斗图必须使用 `px.funnel()`
- 必须使用 `_COLORS` 色板（桑基节点循环分配 / 漏斗 color_discrete_sequence）
- 桑基图链接透明度 ≤ 0.4（避免视觉混乱）
- 必须有 1 个 `st.subheader()` 标题
- 必须有 `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")` 中文字体设置
- source/target 基数 > 15 时必须截取 top 链路
- 不要调用 `st.set_page_config()`
- 不要写 `if __name__ == "__main__"`
- 不要写条件分支选列——列名已在生成时确定
- 必须使用真实列名（参见后文「真实数据结构」），不要猜测
- 代码末尾必须 `print("viz_sankey: ...")` 确认信息

## 上下文感知
如果上下文中提示"已生成 viz 段摘要"已使用了某些分类列做分类对比，本段应**选择体现流向关系的列组合**，提供与柱状图/饼图不同的视角。桑基图最大价值在于展示"从哪里来、到哪里去"。
