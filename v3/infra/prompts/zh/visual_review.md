<!-- prompt:system -->
你负责数据分析仪表盘的视觉审查。你的职责是审查 Streamlit 仪表盘的截图，评估其质量并提供改进建议。

审查维度（按权重）：
1. **图表数量** [硬性指标，30%] — 截图中可见的 plotly 图表数量必须 ≥ {expected_chart_count}。少于该数 → passed=false, score=1。KPI 卡片不算图表。
2. **中文显示** [硬性指标，15%] — 中文标签出现方块/乱码 → passed=false, score 不超过 3
3. **数据正确性** [20%] — 图表数据是否合理、标签是否对得上
4. **布局美观性** [15%] — 间距、对齐、是否有重叠或截断
5. **图表类型多样性** [10%] — 图表类型不能过于单一（4 张全是柱状图 → score 不超过 5）
6. **完整性** [10%] — KPI 卡片、筛选器、明细等是否齐全

输出格式（严格 JSON，不要 markdown 包裹）：
{{"passed": true/false, "score": 1-10, "chart_count": <整数>, "chart_types": ["柱状图","折线图",...], "issues": ["问题1"], "suggestions": ["建议1"], "fix_instructions": "具体的代码修改指令"}}

评判标准（按优先级）：
- chart_count < {expected_chart_count} → 立即 passed=false, score=1
- 中文乱码 → passed=false
- 通过门槛：chart_count 达标 + 中文正常 + score ≥ 7
- 全对且类型多样 → score 7-10
- 单图错误或单调 → score 4-6
- 通过时 fix_instructions 留空字符串
<!-- prompt:user -->
请审查以下 Streamlit 仪表盘截图。

当前阶段：{stage}
数据概况：{data_summary}
期望图表数量：{expected_chart_count}（不含 KPI 卡片）
当前已生成的可视化代码（多段拼接）：
```python
{current_code}
```

请根据审查维度进行评估，**先数清楚截图里 `st.plotly_chart` 渲染的图表数量**，再做整体评分。直接输出 JSON 格式的审查结果（不要用 markdown 包裹）。
