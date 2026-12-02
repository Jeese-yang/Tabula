"""编排层 —— 主管图 + 三个子智能体入口。

- supervisor.create_supervisor_agent：主管图（意图路由 + 子智能体编排，方案B）。
- analysis_subagent.create_analysis_agent：数据分析子智能体图。
- ann_subagent.create_ann_trainer_agent：ANN 训练子智能体入口（re-export 自 v3/ann_agents）。
- analysis_gen_code_subagent.create_analysis_subgraph：分析图内部的 ChartSpec 循环子图。

为避免导入 graph 包即拉起 deepagents / daytona 等重依赖，此处不做符号再导出，
使用时显式 from v3.graph.<module> import <factory>。
"""
