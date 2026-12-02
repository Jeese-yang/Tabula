"""skill_select 节点 —— 按任务类型选配 ML Skill + 查阅历史教训。

职责（见 docs_开发日志/模型训练智能体.md §6、§7）：
- 分类 → ann_classification；回归 → ann_regression。
- 恒附带 ml_optimization（承载诊断优化知识，供优化轮次注入）。
- needs_preprocessing → 附带 ml_preprocessing。
- 固定步骤查阅 memory/lessons，把相关教训存入 state.skill_lessons，
  供 codegen 注入 prompt（对齐 v3/analysis_agents/agents/skill_select.py 的做法）。

skill 名与 v3/skills/ 下的 .md 文件一一对应（skill_loader 按名加载）。
"""
from __future__ import annotations

from v3.infra.i18n import t

from langgraph.config import get_stream_writer
from loguru import logger

from .._util import safe_stream_writer
from ..models import MiningInsight
from ..ml_models import get_model_meta, train_skill_for


def select_ml_skills(insight: MiningInsight, model_kind: str | None = None) -> list[str]:
    """确定性选出本次训练需要的 skill 集合（保序、去重）。

    训练 skill / 优化 skill 由模型元数据决定（skills/ml/<kind>/model.yaml，10-21）；
    model_kind 缺省 = ANN，与改造前完全一致。
    """
    meta = get_model_meta(model_kind)
    skills: list[str] = []
    if insight.get("needs_preprocessing") and model_kind != "catboost":
        skills.append("ml_preprocessing")
    skills.append(train_skill_for(model_kind, insight.get("task_type", "multi_cls")))
    if meta.get("optimization_skill"):
        skills.append(meta["optimization_skill"])  # 恒附带，承载诊断优化知识
    # 去重保序
    seen, clean = set(), []
    for s in skills:
        if s not in seen:
            clean.append(s); seen.add(s)
    return clean


def create_skill_select_node():
    """返回 skill 选配节点（确定性，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：state["mining_insight"]
    写入：state["selected_skills"]（list[str]）、state["skill_lessons"]（{skill: [lessons]}）
    """
    def skill_select_node(state: dict) -> dict:
        writer = safe_stream_writer()
        insight: MiningInsight = state.get("mining_insight", {})

        skills = select_ml_skills(insight, state.get("model_kind"))
        logger.info(f"skill_select: 选配 skills={skills}")
        writer({"type": "progress", "message": t('mining.skill_select.selected_training_skills', v1=', '.join(skills))})

        # 固定步骤：查阅历史教训（失败不阻塞）
        # ★ 2026-09-18：查完必须发 lessons_consulted，0 条也发。
        #   以前只 logger.info，前端永远看不到「对照历史经验」这一步
        #   （analysis 有事件、mining 没有 —— 用户真机两轮 ANN 因此以为没查）。
        skill_lessons: dict[str, list[str]] = {}
        total = 0
        _lw_injected: list = []
        writer({"type": "progress", "message": t('analysis.skill_select.consulting_past_lessons')})
        try:
            from ...agents.memory_agent import get_lessons_for_stage
            for s in skills:
                # profile → "同一份表优先"；intent 限定训练侧的桶（2026-09-13）
                lessons = get_lessons_for_stage(
                    s, limit=3, profile=state.get("data_profile") or None,
                    intent="mining",
                    # 用户原话 → 检索层第③级"相似意图"（2026-09-14）
                    # ★ 2026-09-15 改喂 user_raw：教训里存的是原话，
                    #   查询侧也必须是原话，否则是拿模型的话比用户的话。
                    user_intent=state.get("user_raw", "") or "",
                    # 教训 wiki T10：wiki 下按 train_codegen 决策点、只取本 skill 的模式；classic 不读
                    decision_point="train_codegen", state=state, scope_skill=True,
                    injected_out=_lw_injected)
                if lessons:
                    skill_lessons[s] = lessons
                    total += len(lessons)
                    logger.info(f"skill_select: {s} 查到 {len(lessons)} 条历史教训")
        except Exception as e:
            logger.warning(f"skill_select: 查阅历史教训失败（不影响主流程）: {e}")

        writer({
            "type": "lessons_consulted",
            "skills": list(skill_lessons.keys()),
            "total": total,
            "message": (t('analysis.skill_select.consulted_past_lessons_across_skills', v1=len(skill_lessons), v2=total)
                        if total else t('analysis.skill_select.no_past_experience_available_for_reference_yet')),
        })

        from ...lesson_wiki.consult import merged_injected
        return {"selected_skills": skills, "skill_lessons": skill_lessons,
                **merged_injected(state, _lw_injected)}

    return skill_select_node
