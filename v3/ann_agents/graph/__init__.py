"""ANN 训练子系统的图编排层。

规划中（按里程碑 M5 填充）：
    trainer_graph.py   主图工厂 create_ann_trainer_agent：
        data_profiling → mining_insight → mining_planning
          → [preprocessing]? → skill_select → train_codegen
          → inner_review → sandbox_train → outer_review
          → 达标则 memory → retrieve_assets → END
          → 不达标则 optimize_dispatch 回 train_codegen（global_iteration 兜底）

    暂不接入主智能体（v3/main.py），先做到独立子系统 .invoke() 可跑可测
    （类似 v3/verify_sub_agents.py 的三层验证）。
"""

from .trainer_graph import create_ann_trainer_agent

__all__ = ["create_ann_trainer_agent"]
