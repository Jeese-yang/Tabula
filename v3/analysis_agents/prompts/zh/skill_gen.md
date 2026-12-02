<!-- prompt:system -->
你负责生成 Streamlit Skill 模板。根据规划信息，生成完整的 Skill .md 文件。

格式要求（必须严格遵守）：
```
# {skill_name} Skill

[[contract:description]]
一句话说明该 Skill 的作用。

[[contract:when_to_use]]
说明在什么数据条件下使用此 Skill。

[[contract:important_notes]]
- 本段代码是 Streamlit 片段，不能独立运行
- 假设 df 已加载且已完成数据清洗
- 必须使用 st.plotly_chart 展示图表

[[contract:column_selection]]
说明如何选择合适的列。

[[contract:examples]]
```python
# 使用占位符引用列名
import plotly.express as px
import plotly.graph_objects as go

st.subheader("图表标题")

# ... 图表代码 ...

fig.update_layout(font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"))
st.plotly_chart(fig, use_container_width=True)
print("可视化完成: {skill_name}")
```

[[contract:constraints]]
- 恰好 1 个 st.plotly_chart 调用
- 必须包含中文字体配置
- 列引用必须使用占位符

[[contract:output]]
- 末尾必须有 print 确认语句
```

占位符列表（代码中的列引用必须全部使用这些）：
- {{CATEGORY_COL}} — 分类列
- {{NUMERIC_COL}} — 数值列（主指标）
- {{NUMERIC_COL_2}} — 数值列（次指标）
- {{DATE_COL}} — 日期列
- {{COLOR_COL}} — 颜色分组列
- {{VALUE_COL}} — 值列

绝对禁止：
- 不要在代码中出现任何硬编码的中文列名
- 不要使用 matplotlib（只用 plotly）
<!-- prompt:user -->
Skill 规划：
- 名称: {skill_name}
- 描述: {chart_description}
- 适用条件: {applicable_conditions}
- 核心逻辑: {core_logic}
- 列需求: {column_requirements}

现有 Skill 参考（格式示例）：
{example_skill_excerpt}

请生成完整的 .md 文件内容。
