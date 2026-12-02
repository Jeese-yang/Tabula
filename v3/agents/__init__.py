"""共享子智能体层 —— 多个子系统共用的件。

数据分析专属节点已迁到 v3/analysis_agents/agents/（2026-09-27）。这里留下的：
- 数据模型：models.py（InsightReport / LayoutPlan / ChartSpec / ExecutionPlan ...）
- memory_agent（教训读写，ann/script 都用）/ skill_gen_agent（skill 生成子图，ann/viz_studio 都用）
- 代码生成支撑：stage_agent（DeepAgent 工厂）/ skill_loader（Skill .md 加载）/ viz_bases（基座清单）
- 主入口：router_agent（意图路由）
"""
from .models import (
    InsightReport, LayoutPlan, ChartSpec, ComparisonResult,
    CleaningPlan, CleaningStep,
    MemoryEntry, InputFeatures, Decision, Outcome,
    ExecutionPlan, PLAN_STAGES, SUPERVISOR_TARGETS,
)
from .memory_agent import create_memory_node, query_memories, get_lessons_for_stage
from .skill_gen_agent import create_skill_gen_subgraph, SkillGenState

# 代码生成支撑
from .stage_agent import create_stage_agent
from .skill_loader import get_skill_content, get_available_skills, AVAILABLE_SKILLS

__all__ = [
    # 数据模型
    "InsightReport",
    "LayoutPlan",
    "ChartSpec",
    "ComparisonResult",
    "CleaningPlan",
    "CleaningStep",
    "MemoryEntry",
    "InputFeatures",
    "Decision",
    "Outcome",
    "ExecutionPlan",
    "PLAN_STAGES",
    "SUPERVISOR_TARGETS",
    # 共享节点/子图
    "create_memory_node",
    "query_memories",
    "get_lessons_for_stage",
    "create_skill_gen_subgraph",
    "SkillGenState",
    # 代码生成支撑
    "create_stage_agent",
    "get_skill_content",
    "AVAILABLE_SKILLS",
]
