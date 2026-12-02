"""ANN 训练子智能体入口（薄封装）—— graph 层命名对齐用。

ANN 训练是一个独立子系统，实体在 v3/ann_agents/（agents/graph/skills/config 整套）。
本文件只做 re-export，让 graph/ 目录下四个子智能体入口命名对称
（analysis_subagent / ann_subagent / script_subagent + supervisor 主管图），
不打散 ann_agents 子系统的内聚性。

用法：from v3.graph.ann_subagent import create_ann_trainer_agent
"""
from __future__ import annotations

from ..ann_agents.graph import create_ann_trainer_agent

__all__ = ["create_ann_trainer_agent"]
