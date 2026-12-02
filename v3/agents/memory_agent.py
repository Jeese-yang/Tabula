"""记忆沉淀子智能体 — 任务完成后收集全链路经验，写入本地结构化文件。

核心机制：
- 从 state 收集用户输入 + 智能体输出
- 从 logs/structured/ 读取本 thread 的 warning/error 日志
- 构建三元组（InputFeatures → Decision → Outcome）
- 用 LangChain summarization 生成摘要 + lessons_learned
- 写入 memory/entries/{date}_{thread_id}.json + 索引
- 按日期淘汰 30 天前的记忆
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.agents.prompts import load_prompt

import hashlib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field

from .models import (
    Decision,
    InputFeatures,
    MemoryEntry,
    Outcome,
    InsightReport,
)


# ============================================================
# 存储抽象接口（RAG / SQLite 升级预留）
# ============================================================

from typing import Protocol


class MemoryStore(Protocol):
    """记忆存储抽象。当前实现为 JSON 文件；未来可替换为 SQLite / 向量库。"""

    def store(self, entry: MemoryEntry) -> str:
        """持久化一条记忆，返回存储路径/ID。"""
        ...

    def query(self, data_type: str | None, min_success_rate: float, limit: int) -> list[MemoryEntry]:
        """按条件检索记忆。"""
        ...

    def get_lessons(self, stage: str, limit: int) -> list[str]:
        """获取指定阶段的历史教训。"""
        ...

    def evict(self, retention_days: int) -> int:
        """淘汰过期记忆，返回删除数量。"""
        ...


# ============================================================
# 配置
# ============================================================

MEMORY_DIR = Path("memory")
ENTRIES_DIR = MEMORY_DIR / "entries"
# unrealizable 逃生口即时沉淀的细粒度教训。**写入侧与读取侧必须共用这个常量**：
# 写入曾是 codegen 子图里的字面量 Path("memory/lessons")、读取是这里的模块常量，
# 两者恰好一致所以没暴露，但一旦改 cwd 或打包路径就会"写到一处、读另一处，两边都不报错"。
# 消费方：get_lessons_for_stage（注入 codegen prompt）、skill_scope（判形态性/场景性）。
LESSONS_DIR = MEMORY_DIR / "lessons"
INDEX_FILE = MEMORY_DIR / "index.jsonl"
RETENTION_DAYS = 30


# ============================================================
# Pydantic 模型（LLM 输出结构）
# ============================================================

class MemorySummaryModel(BaseModel):
    """LLM 输出的经验摘要"""
    __doc__ = _t('memory.memory_agent.schema_description')
    summary: str = Field(
        description=_t('memory.memory_agent.summarize_the_core_lessons_from_this_analysis_in_one_paragraph')
    )
    lessons_learned: list[str] = Field(
        description=(
            _t('memory.memory_agent.specific_lessons_in_the_form_when_do_because_focus_on')
        )
    )


# ============================================================
# Prompt
# ============================================================

_SUMMARY_SYSTEM_PROMPT = load_prompt('memory', 'system')

_SUMMARY_USER_TEMPLATE = load_prompt('memory', 'user')


# ============================================================
# 辅助函数
# ============================================================

def _compute_fingerprint(profile: dict) -> str:
    """计算 data_profile 的摘要哈希（用于去重和相似度匹配）"""
    key_parts = [
        str(profile.get("row_count", 0)),
        str(profile.get("column_count", 0)),
        str(sorted(c["name"] for c in profile.get("columns", []))),
        str(sorted(c["dtype"] for c in profile.get("columns", []))),
    ]
    raw = "|".join(key_parts)
    return hashlib.md5(raw.encode()).hexdigest()[:12]


def _extract_input_features(profile: dict, insight: dict) -> InputFeatures:
    """从 data_profile + insight_report 提取 InputFeatures"""
    columns = profile.get("columns", [])
    numeric_count = sum(
        1 for c in columns
        if "int" in c.get("dtype", "") or "float" in c.get("dtype", "")
    )
    categorical_count = sum(
        1 for c in columns
        if c.get("dtype") == "object" and c.get("unique_count", 0) <= 30
    )
    has_datetime = any("datetime" in c.get("dtype", "") for c in columns)

    key_cols = insight.get("key_dimensions", []) + insight.get("key_metrics", [])

    return InputFeatures(
        data_type=insight.get("data_type", _t('analysis.data_cleaning.unknown')),
        column_count=profile.get("column_count", len(columns)),
        row_count=profile.get("row_count", 0),
        has_datetime=has_datetime or bool(insight.get("time_column")),
        has_null_issue=insight.get("has_null_issue", False),
        numeric_col_count=numeric_count,
        categorical_col_count=categorical_count,
        key_columns=key_cols[:6],
    )


def _extract_decisions(state: dict) -> list[Decision]:
    """从 state 提取关键决策"""
    decisions: list[Decision] = []

    # 清洗决策
    cleaning_summary = state.get("cleaning_summary", "")
    if cleaning_summary:
        decisions.append(Decision(
            stage="data_cleaning",
            action=cleaning_summary[:100],
            reason=_t('memory.memory_agent.automatically_decided_based_on_the_data_profile'),
        ))

    # 分析计划决策
    plan = state.get("analysis_plan", [])
    if plan:
        viz_stages = [s for s in plan if s.startswith("viz_")]
        decisions.append(Decision(
            stage="planning",
            action=_t('memory.memory_agent.selected_v_visualization_types_v', v1=len(viz_stages), v2=viz_stages),
            reason=_t('memory.memory_agent.based_on_data_characteristics_and_the_insight_report'),
        ))

    # ChartSpec 循环结果（阶段5新增，利用 chart_results）
    chart_results = state.get("chart_results", [])
    if chart_results:
        failed = [c for c in chart_results if not c.get("success")]
        unrealizable = [c for c in chart_results if c.get("unrealizable")]
        action = _t('memory.memory_agent.v_v_charts_succeeded', v1=len(chart_results) - len(failed), v2=len(chart_results))
        if failed:
            action += _t('memory.memory_agent.failed_v', v1=[c['chart_id'] for c in failed[:3]])
        if unrealizable:
            action += _t('analysis.review_expert.unrealizable', v1=[c['chart_id'] for c in unrealizable[:3]])
        decisions.append(Decision(
            stage="viz_generation",
            action=action,
            reason=_t('memory.memory_agent.chartspec_loop_results'),
        ))

    return decisions


def _extract_outcomes(state: dict) -> list[Outcome]:
    """从 executed_code 提取执行结果"""
    outcomes: list[Outcome] = []
    executed = state.get("executed_code", [])

    # 按 stage 分组统计
    stage_results: dict[str, dict] = {}
    for record in executed:
        stage = record.get("stage", "unknown")
        if stage not in stage_results:
            stage_results[stage] = {"success": True, "errors": [], "retries": 0}
        if not record.get("success"):
            stage_results[stage]["success"] = False
            err = record.get("error", "")[:100]
            if err:
                stage_results[stage]["errors"].append(err)
            stage_results[stage]["retries"] += 1

    for stage, result in stage_results.items():
        outcomes.append(Outcome(
            stage=stage,
            success=result["success"],
            error_summary="; ".join(result["errors"][:2]) if result["errors"] else "",
            retry_count=result["retries"],
        ))

    return outcomes


def _format_decisions(decisions: list[Decision]) -> str:
    """格式化决策列表为文本"""
    if not decisions:
        return _t('memory.memory_agent.no_records')
    lines = []
    for d in decisions:
        lines.append(_t('memory.memory_agent.v_v_reason_v', v1=d['stage'], v2=d['action'], v3=d['reason']))
    return "\n".join(lines)


def _format_outcomes(outcomes: list[Outcome]) -> str:
    """格式化结果列表为文本"""
    if not outcomes:
        return _t('memory.memory_agent.no_records')
    lines = []
    for o in outcomes:
        status = "✓" if o["success"] else "✗"
        line = f"- [{o['stage']}] {status}"
        if not o["success"]:
            line += _t('memory.memory_agent.error_v', v1=o['error_summary'][:60])
        if o["retry_count"] > 0:
            line += _t('memory.memory_agent.v_retries', v1=o['retry_count'])
        lines.append(line)
    return "\n".join(lines)


def _format_error_logs(error_logs: list[dict]) -> str:
    """格式化错误日志为文本"""
    if not error_logs:
        return _t('memory.memory_agent.no_error_logs')
    lines = []
    for log in error_logs[:10]:  # 最多 10 条
        lines.append(
            f"- [{log.get('level', '?')}] {log.get('module', '')}:{log.get('function', '')} "
            f"| {log.get('message', '')[:80]}"
        )
    if len(error_logs) > 10:
        lines.append(_t('memory.memory_agent.v_more', v1=len(error_logs) - 10))
    return "\n".join(lines)


# ============================================================
# 淘汰机制
# ============================================================

def evict_old_memories(retention_days: int = RETENTION_DAYS):
    """删除超过 retention_days 天前的记忆文件，同步更新 index。

    日期子目录结构：memory/entries/2026-07-01/xxx.json
    按目录名解析日期，过期则整目录删除。
    """
    if not ENTRIES_DIR.exists():
        return

    cutoff = datetime.now() - timedelta(days=retention_days)
    cutoff_str = cutoff.strftime("%Y-%m-%d")

    removed_dirs: list[str] = []
    removed_files: list[str] = []

    for item in ENTRIES_DIR.iterdir():
        if item.is_dir():
            # 日期子目录：目录名即日期 (2026-07-01)
            if item.name < cutoff_str:
                for f in item.glob("*.json"):
                    removed_files.append(f"entries/{item.name}/{f.name}")
                import shutil
                shutil.rmtree(item)
                removed_dirs.append(item.name)
                logger.info(f"memory: 淘汰过期日期目录 {item.name}")
        elif item.is_file() and item.suffix == ".json":
            # 兼容旧格式扁平文件：2026-06-27_abc123.json
            date_prefix = item.stem[:10]
            if date_prefix < cutoff_str:
                removed_files.append(f"entries/{item.name}")
                item.unlink()
                logger.info(f"memory: 淘汰过期记忆 {item.name}")

    # 同步更新 index
    if removed_files and INDEX_FILE.exists():
        remaining_lines = []
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    fname = entry.get("file", "")
                    if fname not in removed_files:
                        remaining_lines.append(line)
                except json.JSONDecodeError:
                    continue

        with open(INDEX_FILE, "w", encoding="utf-8") as f:
            for line in remaining_lines:
                f.write(line + "\n")

    if removed_dirs or removed_files:
        logger.info(f"memory: 共淘汰 {len(removed_dirs)} 个日期目录, {len(removed_files)} 条记忆")


# ============================================================
# 检索接口（供 skill_gen_agent 使用）
# ============================================================

def query_memories(
    data_type: str | None = None,
    min_success_rate: float = 0.0,
    limit: int = 5,
) -> list[MemoryEntry]:
    """按条件检索记忆条目，按时间倒序返回。

    Args:
        data_type: 筛选数据类型（如"时序数据"、"分类对比数据"）
        min_success_rate: 最低成功率
        limit: 返回数量上限
    """
    if not INDEX_FILE.exists():
        return []

    candidates: list[tuple[str, dict]] = []
    with open(INDEX_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                meta = json.loads(line)
            except json.JSONDecodeError:
                continue

            # 过滤
            if data_type and meta.get("data_type") != data_type:
                continue
            if meta.get("success_rate", 0) < min_success_rate:
                continue

            candidates.append((meta.get("timestamp", ""), meta))

    # 按时间倒序
    candidates.sort(key=lambda x: x[0], reverse=True)

    # 加载完整 entry
    results: list[MemoryEntry] = []
    for _, meta in candidates[:limit]:
        entry_path = MEMORY_DIR / meta.get("file", "")
        if entry_path.exists():
            try:
                with open(entry_path, "r", encoding="utf-8") as f:
                    results.append(json.load(f))
            except (json.JSONDecodeError, IOError):
                continue

    return results


def _strip_version_suffix(stage: str) -> str:
    """剥掉 skill 名末尾的 _vN，得到根名（viz_category_v2 → viz_category）。

    ★★ 2026-09-14（9.13 计划第二步）：实现已搬进
       `tools/lesson_retrieval.strip_version_suffix`，本函数只是**转发**。

       为什么要搬：这个剥离必须在检索层内部完成，否则将来换向量实现时那条路
       会绕过它 —— 而绕过去的表现是静默的（"升级过的 skill 教训池突然空了"）。
       为什么这里还留一个名字：`verify_sub_agents` 的 P0-4 断言与外部代码
       按这个名字引用它，删掉是无谓的连带改动。**不要在这里复制一份实现**，
       两份正则迟早漂移（命名靠 skill_gen 生成、还原靠这里，本来就要求同源）。
    """
    from ..tools.lesson_retrieval import strip_version_suffix
    return strip_version_suffix(stage)


def _wiki_lessons_or_none(stage: str, limit: int, *, profile: dict | None,
                          intent: str | None, user_intent: str,
                          decision_point: str | None, state: dict | None,
                          role: str | None, scope_skill: bool = False,
                          injected_out: list | None = None) -> list[str] | None:
    """教训 wiki（T06）分支。返回 None = 不走 wiki（classic 模式 / 降级），调用方照原逻辑检索。

    ★ 单独成函数而不是把 classic 搬走：get_lessons_for_stage 的函数体保持原样
      （verify_sub_agents 守着"它是检索层的薄壳"），wiki 只在最前面多一次判断。
    ★ T10：scope_skill=True → 只要实例里出现过 stage 这个 skill（按根名）的模式。
      决策点级的模式不分 skill，升级 viz_trend 时读到 viz_category 的经验就是串味。
      injected_out 传列表 → 追加本次真正进了返回值的模式（给 feedback 记 hit / relapse）。
    """
    from ..config import lesson_config
    if lesson_config.engine != "wiki":
        return None
    if not intent or not decision_point:
        logger.info(f"教训检索未经 wiki（调用方未给 intent / decision_point），退回 classic：stage={stage}")
        return None
    try:
        from ..lesson_wiki.retrieval import wiki_lessons_with_hits
        st = dict(state or {})
        st.setdefault("data_profile", profile or {})
        st.setdefault("user_raw", user_intent or "")
        n = min(limit, lesson_config.per_decision_limit)
        got, used = wiki_lessons_with_hits(intent, decision_point, state=st, limit=n, role=role,
                                           skill=stage if scope_skill else None)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"教训检索（wiki）失败，退回 classic：{type(e).__name__}: {e}")
        return None
    if not got:
        logger.info(f"教训检索未经 wiki（模式库为空或无匹配），退回 classic：stage={stage}")
        return None
    if injected_out is not None:
        injected_out.extend({"pattern_id": h["pattern"]["id"], "signature": h["pattern"]["signature"],
                             "kind": h["pattern"]["kind"], "decision_point": decision_point,
                             "node": f"lessons:{stage}"} for h in used)
    logger.info(f"教训检索（wiki）：{intent}/{decision_point} 命中 {len(got)} 条"
                + (f"（限 skill={stage}）" if scope_skill else ""))
    return got


def get_lessons_for_stage(stage: str, limit: int = 10, *,
                          profile: dict | None = None,
                          intent: str | None = None,
                          user_intent: str = "",
                          decision_point: str | None = None,
                          state: dict | None = None,
                          role: str | None = None,
                          scope_skill: bool = False,
                          injected_out: list | None = None) -> list[str]:
    """获取指定阶段的历史教训。

    ★ 教训 wiki（T06）：LESSON_ENGINE=wiki 且调用方给了 intent + decision_point 时，
      先查模式库（_wiki_lessons_or_none）；空或异常退回下面的原逻辑。
      classic 下 decision_point / state / role 不读；同语言原文保持，跨语言正文经出口适配。

    两个来源（细粒度优先，通用补齐）：
    1. memory/lessons/ 中的细粒度教训（unrealizable 即时沉淀的，针对具体 skill）— 优先
    2. memory/entries/ 中完整 entry 的 lessons_learned（通用经验摘要）— 补齐

    ★ stage 传变体名（viz_category_v2）时按根名（viz_category）检索，见
      _strip_version_suffix。三个子系统共用本函数，所以剥离只在这里做一次
      ——不要让各调用方自己剥，那会变成三份判据、迟早漂移。

    Args:
        profile: 当前任务的 data_profile。**传了就按"同一份表"优先排序**
                 （2026-09-13 加，治跨数据集串味）。
        intent:  analysis | mining | script。传了就只读该子系统的桶。
        user_intent: 用户原话。第③级"相似意图"的输入（2026-09-14 加）。
                 拿不到就留空，**不要拿 LLM 转写的摘要顶替** ——
                 那样比的是模型的话不是用户的话。

    ★★ 三个新参数**都有默认值、都是关键字参数**：生产调用方一行不动也能跑，
      按需逐个补（渐进迁移）。不给默认值就是一次性大改，
      而"一次只动一处"是本项目反复吃过教训的排期原则。

    ★★ 2026-09-14（9.13 计划第二步）：`lessons/` 那一半的**全部检索判据**已搬进
      `tools/lesson_retrieval`，本函数只剩"调检索层 + 拿 entries 摘要补齐"。
      别在这里重新加排序/过滤逻辑 —— 加在这里就绕过了将来的向量实现，
      而绕过去的表现是静默的（本项目已栽 6 次"写了没人读/读了恒为空"）。

    【串味是怎么来的，为什么排序而不是过滤】（判据现在在 lesson_retrieval，理由留这）
      此前只按 skill 名匹配 → "不要用 月收入 / 信用评分 画散点"这种只对某份
      客户数据成立的教训，会被注入到"分析销售数据"的 prompt 里，
      让模型去回避两个**根本不存在的列**。危害是**静默的**：不报错，
      只表现为模型莫名避开某些选择。
      ⇒ 但**不能直接过滤掉别人的教训**："别的数据上的教训"不等于错的教训
        （形态性规则恰恰是跨数据成立的，那是 skill_scope 判 morphological 的那类）。
        所以做法是**同表优先 + 异表降权并标注来源**，让 LLM 自己判断适用性。
        这与"证据不足 ≠ 有问题"是同一条原则的反面。
    """
    _wiki = _wiki_lessons_or_none(stage, limit, profile=profile, intent=intent,
                                  user_intent=user_intent, decision_point=decision_point,
                                  state=state, role=role, scope_skill=scope_skill,
                                  injected_out=injected_out)
    if _wiki is not None:
        return _wiki

    from ..tools.lesson_retrieval import retrieve_lessons, strip_version_suffix

    # 变体名（_vN）统一还原成根名：来源 2（entries）的匹配也要用根名。
    # ★ 来源 1 的剥离由检索层内部再做一次（幂等），不是重复劳动 ——
    #   检索层必须自己保证这件事，否则向量那条路会绕过它。
    stage = strip_version_suffix(stage)
    is_viz_skill = stage.startswith("viz_")

    # 来源 1（优先）：lessons/（unrealizable 即时沉淀的细粒度教训，最具针对性）
    protected = {}
    bodies = {}
    lessons: list[str] = retrieve_lessons(
        stage, limit=limit, profile=profile, intent=intent,
        user_intent=user_intent, lesson_dir=LESSONS_DIR, protected_out=protected, bodies_out=bodies)

    # 来源 2（补齐）：entries（完整经验摘要中的 lessons_learned）
    if len(lessons) < limit and ENTRIES_DIR.exists():
        for entry_file in sorted(ENTRIES_DIR.rglob("*.json"), reverse=True):
            if len(lessons) >= limit:
                break
            try:
                with open(entry_file, "r", encoding="utf-8") as f:
                    entry: MemoryEntry = json.load(f)
            except (json.JSONDecodeError, IOError):
                continue

            # 匹配逻辑：精确匹配 stage 名，或 viz skill 匹配任何 viz_chart_* outcome
            outcomes = entry.get("outcomes", [])
            outcome_stages = [o.get("stage", "") for o in outcomes]
            has_stage = stage in outcome_stages
            if not has_stage and is_viz_skill:
                has_stage = any(s.startswith("viz_chart_") for s in outcome_stages)

            if has_stage:
                for l in entry.get("lessons_learned", []):
                    if len(lessons) >= limit:
                        break
                    if l not in lessons:  # 去重
                        protected[len(lessons)] = (entry.get("input_features") or {}).get("key_columns", [])
                        lessons.append(l)

    from ..lesson_wiki.output_language import adapt_texts
    originals = [bodies.get(i, (text, ""))[0] for i, text in enumerate(lessons[:limit])]
    return [text + bodies.get(i, ("", ""))[1]
            for i, text in enumerate(adapt_texts(originals, protected=protected)) if text]


# ============================================================
# 节点工厂
# ============================================================

def create_memory_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回可挂到主图的记忆沉淀节点函数。

    节点签名：(state: dict) -> dict
    读取：state 中的多个字段 + logs/structured/ 日志
    写入：memory/ 目录
    """
    summary_llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
    ).with_structured_output(MemorySummaryModel, method="function_calling", tool_choice="auto")

    def collect_and_summarize(state: dict) -> dict:
        """记忆沉淀节点 — 收集、摘要、存储、淘汰"""
        writer = get_stream_writer()
        writer({"type": "progress", "message": _t('memory.memory_agent.saving_analysis_experience')})
        logger.info("memory_agent: 开始收集经验")

        thread_id = state.get("thread_id", "unknown")
        profile = state.get("data_profile", {})
        insight = state.get("insight_report", {})
        plan = state.get("analysis_plan", [])

        # 1. 提取结构化信息
        input_features = _extract_input_features(profile, insight)
        decisions = _extract_decisions(state)
        outcomes = _extract_outcomes(state)
        fingerprint = _compute_fingerprint(profile)

        # 2. 读取本 thread 的错误日志
        from ..log_config import read_thread_errors
        today_str = datetime.now().strftime("%Y-%m-%d")
        error_logs = read_thread_errors(thread_id, today_str)

        # 3. LLM 摘要
        success_count = sum(1 for o in outcomes if o["success"])
        total_count = len(outcomes) or 1

        try:
            user_prompt = _SUMMARY_USER_TEMPLATE.format(
                data_type=input_features["data_type"],
                row_count=input_features["row_count"],
                column_count=input_features["column_count"],
                has_datetime=input_features["has_datetime"],
                has_null_issue=input_features["has_null_issue"],
                key_columns=input_features["key_columns"],
                analysis_plan=plan,
                decisions_text=_format_decisions(decisions),
                outcomes_text=_format_outcomes(outcomes),
                error_logs_text=_format_error_logs(error_logs),
            )

            result: MemorySummaryModel = summary_llm.invoke([
                SystemMessage(content=_SUMMARY_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ])
            summary = result.summary
            lessons = result.lessons_learned

        except Exception as e:
            logger.warning(f"memory_agent: LLM 摘要失败，降级: {e}")
            summary = (
                _t('memory.memory_agent.data_type_v_size_v_x_v_success_rate_v', v1=input_features['data_type'], v2=input_features['row_count'], v3=input_features['column_count'], v4=success_count, v5=total_count)
            )
            lessons = []

        # 4. 构建 MemoryEntry
        now = datetime.now()
        entry = MemoryEntry(
            thread_id=thread_id,
            timestamp=now.isoformat(),
            data_fingerprint=fingerprint,
            input_features=input_features,
            decisions=decisions,
            outcomes=outcomes,
            summary=summary,
            lessons_learned=lessons,
        )

        # 5. 写入文件（日期子目录：memory/entries/2026-07-03/{short_id}.json）
        date_str = now.strftime("%Y-%m-%d")
        short_id = thread_id[:8] if len(thread_id) > 8 else thread_id
        date_dir = ENTRIES_DIR / date_str
        os.makedirs(date_dir, exist_ok=True)
        entry_filename = f"{short_id}.json"
        entry_path = date_dir / entry_filename

        with open(entry_path, "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False, indent=2)

        # 6. 追加索引
        os.makedirs(MEMORY_DIR, exist_ok=True)
        index_line = {
            "thread_id": thread_id,
            "timestamp": now.isoformat(),
            "data_fingerprint": fingerprint,
            "data_type": input_features["data_type"],
            "success_rate": success_count / total_count,
            "lessons_count": len(lessons),
            "file": f"entries/{date_str}/{entry_filename}",
        }
        with open(INDEX_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(index_line, ensure_ascii=False) + "\n")

        # 7. 淘汰旧记忆
        evict_old_memories()

        logger.info(
            f"memory_agent: 经验已沉淀 → {entry_filename}，"
            f"教训 {len(lessons)} 条，成功率 {success_count}/{total_count}"
        )
        writer({
            "type": "progress",
            "message": _t('memory.memory_agent.experience_saved_v_lessons', v1=len(lessons)),
        })

        return {"memory_entry": entry, "memory_file_path": str(entry_path)}

    return collect_and_summarize
