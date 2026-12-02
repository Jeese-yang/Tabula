"""数据分析子系统的图编排层。

- analysis_subagent.create_analysis_agent：数据分析主图。
- analysis_gen_code_subagent.create_analysis_subgraph：主图内部的 ChartSpec 循环子图。

为避免导入包即拉起 deepagents / daytona 等重依赖，此处不做符号再导出。
"""
