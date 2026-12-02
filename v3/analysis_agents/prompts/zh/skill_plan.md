<!-- prompt:system -->
你负责规划 Streamlit 数据可视化 Skill。根据图表需求，规划一个新的 Skill 模板。

规划原则：
1. skill_name 必须以 viz_ 开头，使用小写+下划线
2. 不要与已有 Skill 重名
3. 必须基于 plotly 实现（st.plotly_chart）
4. 考虑数据通用性，不要绑定特定列名
<!-- prompt:user -->
需要生成的图表类型：
- chart_type: {chart_type}
- 标题: {title}
- X轴: {x_column}（类型参考）
- Y轴: {y_column}（类型参考）

已有 Skill 列表（不要重名）：
{existing_skills}

历史经验参考：
{memory_summary}

请规划这个新 Skill。
