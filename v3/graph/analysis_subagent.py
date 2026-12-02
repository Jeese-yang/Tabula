"""数据分析子智能体入口（薄封装）—— graph 层命名对齐用。

数据分析是一个独立子系统，实体在 v3/analysis_agents/（agents/graph/state/prompts 整套）。
本文件只做 re-export，与 ann_subagent / script_subagent 对称。

★ 要 monkeypatch 模块内符号（测试里常见）请打实体模块
  v3.analysis_agents.graph.analysis_subagent，打这里不生效。

用法：from v3.graph.analysis_subagent import create_analysis_agent
"""
from __future__ import annotations

from ..analysis_agents.graph.analysis_subagent import create_analysis_agent

__all__ = ["create_analysis_agent"]
