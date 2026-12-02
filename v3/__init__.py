"""v3 主包初始化。

v3 是 analysis_agent 的升级基线（多子智能体架构）。作为包运行：
    python -m v3.main            # 启动 FastAPI（在 analysis_agent/ 目录下）

分层：
    graph/   编排层（主图 + 数据分析子图）
    agents/  子智能体层（8 个已实现 + planning/review 脚手架）
    infra/   基础设施（沙箱 / 画像 / 本地仪表盘 / 视觉评审）
    tools/   代码验证工具
    skills/  Skill .md 模板库
"""
