"""数据分析子系统 —— 一份 Excel → 洞察 → 规划 → 逐图生成代码 → 沙箱渲染仪表盘 → 评审 → 报告。

与 v3/ann_agents（训练）、v3/ann_predict（预测）、v3/script_agents（脚本）平级。

目录结构：
    state.py    SupervisorState（分析主图）/ CodeGenState（ChartSpec 循环子图）
    prompts.py  报告 prompt
    agents/     分析专属节点（insight / planning / ui_design / skill_select / data_cleaning /
                chart_insights / multimodal_review / review_expert / review_choice ...）
    graph/      analysis_subagent（主图）+ analysis_gen_code_subagent（逐图子图）

★ 留在 v3/agents/ 的是**多个子系统共用**的件，不属于本目录：
    models / memory_agent / skill_gen_agent / skill_loader / stage_agent / viz_bases
    （ann_agents / script_agents / viz_studio 都在用），以及 router_agent。
    分析这边从 `...agents.<module>` 引用它们。
"""
