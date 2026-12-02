"""ANN 训练子系统的子智能体节点层。

各节点为工厂函数（create_xxx_node），签名 (state: dict) -> dict，
对齐 v3/agents 现有风格（with_structured_output / get_stream_writer 事件 / 降级兜底）。

规划中的节点（按里程碑 M1-M4 填充）：
    mining_insight_agent   可建模性门控 + 任务类型判定（M1）
    mining_planning_agent  训练方案规划（M1）
    preprocessing_agent    预处理代码生成（M2）
    skill_select           按 task_type 选 ML skill + 查阅 lessons（M2）
    train_codegen          deepagent 引用 skill 生成训练脚本（M2）
    inner_review           代码维度评审：数据泄露/维度/危险调用（M3）
    outer_review           指标裁决 + 多模态读诊断图 + 诊断（M4）
    optimize_dispatch      诊断驱动优化：覆写 TrainingPlan 回 codegen（M4）
"""
