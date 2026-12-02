"""脚本生成子智能体入口（薄封装）—— graph 层命名对齐用。

脚本生成是一个独立子系统，实体在 v3/script_agents/（agents/graph/config/state 整套）。
本文件只做 re-export，让 graph/ 目录下各子智能体入口命名对称
（analysis_subagent / ann_subagent / predict_subagent / script_subagent + supervisor 主管图），
不打散 script_agents 子系统的内聚性。

用法：from v3.graph.script_subagent import create_script_agent
"""
from __future__ import annotations

from ..script_agents.graph.script_graph import create_script_agent

__all__ = ["create_script_agent"]
