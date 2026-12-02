"""Skill 生成子智能体 — LangGraph 子图实现。

子图结构：memory_query_node → plan_node → gen_node → validate_node → register_node
                                              ↑           ↓ (invalid, retry<2)
                                          fix_node ←──────┘

触发条件：skill_select 映射到 None 时（如 waterfall、funnel 等无现有 Skill 的图表类型）
输入：chart_spec + data_profile + 记忆上下文
输出：新 Skill .md 文件写入 skills/generated/ + 注册到 _registry.json
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.infra.skill_contracts import missing_sections, localize_headings
from v3.analysis_agents.prompts import load_prompt

import ast
import json
import os
import re
from pathlib import Path
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, StateGraph
from loguru import logger
from pydantic import BaseModel, Field

from .models import ChartSpec


# ============================================================
# 配置
# ============================================================

from .._paths import get_base_dir, get_skills_dir

SKILLS_DIR = get_skills_dir()
BASE_DIR = get_base_dir()
GENERATED_DIR = SKILLS_DIR / "generated"
REGISTRY_FILE = SKILLS_DIR / "_registry.json"

# Skill .md 必须包含的章节
REQUIRED_SECTIONS = ("description", "examples", "constraints")
# ★ 曾经还要求 "## 输出要求"（2026-08-20 移除）：8 个 viz 基座**一个都没有这节**
#   （它们用的是 "## 上下文感知"），于是这条要求从一开始就与事实不符 ——
#   LLM 无论怎么写都会被判"缺少必要章节"。判据必须来自"基座自己能通过"，
#   不能凭想象写。移除后 8 个基座全部通过（见 verify_sub_agents 的元测试）。

# 占位符列表
# 修复模式喂给 LLM 的原文上限。★ 超了就**放弃修复**而不是截断 ——
# 理由见 gen_node 修复分支的长注释（截断待修产物 = 篡改输入）。
# 24000 的来由：现有 8 个基座最长 ~5.5k，upgrade 首稿实测 7k，
# 留 3 倍余量；再长就不像 skill 而像 LLM 跑飞了，放弃是对的。
_MAX_FIX_INPUT = 24000

VALID_PLACEHOLDERS = {
    "{{CATEGORY_COL}}",
    "{{NUMERIC_COL}}",
    "{{NUMERIC_COL_2}}",
    "{{DATE_COL}}",
    "{{COLOR_COL}}",
    "{{VALUE_COL}}",
}


# ============================================================
# 子图状态
# ============================================================

class SkillGenState(TypedDict):
    """Skill 生成子图内部状态"""
    # 输入
    trigger_source: str             # "chart_spec"（缺失生成）| "manual" | "upgrade"（评审驱动升级）
    chart_spec: ChartSpec | None
    data_profile: dict
    existing_skills: list[str]
    memory_context: list[dict]      # 从 memory_agent 查询的相关经验
    thread_id: str                  # 会话 ID（用于生成目录命名）
    base_skill: str                 # upgrade 模式：被升级的原 Skill 名
    upgrade_suggestion: str         # upgrade 模式：外层评审给出的改进建议
    # 用户原话（父图透传）。唯一消费方是 memory_query_node —— 喂检索层第③级
    # "相似意图"（2026-09-14，9.13 计划第二步）。
    # ★ 必须声明在这里：LangGraph **静默丢弃** schema 外的 key（同下面 _plan /
    #   _fix_abandoned 的坑）。漏声明的表现不是报错，而是第③级恒拿到空串
    #   → 那一级永远不命中、看起来"实现了但从不生效"（本项目第 7 例静默失效）。
    user_intent: str
    # 内部
    skill_name: str
    skill_draft: str
    validation_errors: list[str]
    retry_count: int
    # 草稿超长、放弃修复的标记（gen_node 置，validate_router 读）。
    # ★ 必须声明在这里：LangGraph 静默丢弃 schema 外的 key —— 漏声明的表现
    #   不是报错，而是路由永远读到 False、于是拿**没改过的草稿**再验一遍、
    #   报同样的错、白烧两轮（同 _plan 那个坑，本项目第 N 次）。
    _fix_abandoned: bool
    # ★ 必须声明在这里：plan_node 返回它（见 plan_node 的 return）、gen_node 读它。
    #   LangGraph 会**静默丢弃**不在 State schema 里的 key —— 漏声明的表现不是报错，
    #   而是 gen_node 拿到的 plan 恒为 None、于是每次都走硬编码占位的降级分支
    #   （chart_description="…图表" / core_logic="使用 plotly 实现"），
    #   SkillPlanModel 规划出的四个字段全部作废、那次规划 LLM 白调。
    #   同类坑见 script_agents/state.py 的 static_result 说明。
    #   类型是 SkillPlanModel 实例（不是 dict），upgrade 模式显式置 None。
    _plan: SkillPlanModel | None
    # 输出
    skill_content: str
    skill_file_path: str
    registered: bool


# ============================================================
# Pydantic 模型
# ============================================================

class SkillPlanModel(BaseModel):
    """LLM 输出的 Skill 规划"""
    skill_name: str = Field(
        description=t('analysis.skill_gen.new_skill_name_in_the_form_viz')
    )
    chart_description: str = Field(
        description=t('analysis.skill_gen.one_sentence_description_of_the_chart_type')
    )
    applicable_conditions: str = Field(
        description=t('analysis.skill_gen.applicable_conditions_data_characteristics_suited_to_this')
    )
    core_logic: str = Field(
        description=t('analysis.skill_gen.core_implementation_logic_plotly_chart_type_and')
    )
    column_requirements: list[str] = Field(
        description=t('analysis.skill_gen.required_column_types_such_as_at_least')
    )


# ============================================================
# Prompt
# ============================================================

_PLAN_SYSTEM_PROMPT = load_prompt('skill_plan', 'system')

_PLAN_USER_TEMPLATE = load_prompt('skill_plan', 'user')

_GEN_SYSTEM_PROMPT = load_prompt('skill_gen', 'system')

_GEN_USER_TEMPLATE = load_prompt('skill_gen', 'user')

_FIX_SYSTEM_PROMPT = load_prompt('skill_fix', 'system')

_FIX_USER_TEMPLATE = load_prompt('skill_fix', 'user')

# ---- upgrade 模式 Prompt（评审驱动的 Skill 优化）----

_UPGRADE_SYSTEM_PROMPT = load_prompt('skill_upgrade', 'system')

_UPGRADE_USER_TEMPLATE = load_prompt('skill_upgrade', 'user')


# ============================================================
# 验证逻辑
# ============================================================

def _validate_skill_md(content: str, skill_name: str) -> list[str]:
    """验证生成的 Skill .md 文件"""
    errors = []

    # 1. 结构检查 — 必须包含关键章节（前缀匹配：允许 "## 参考案例（桑基图）" 这类后缀）
    for section in missing_sections(content, REQUIRED_SECTIONS, title=True):
        errors.append(t('analysis.skill_gen.missing_required_section', v1=section))

    # 2. 提取参考案例中的 Python 代码 —— ★ 必须合并【所有】代码块（2026-08-20 真机）
    #   原先用 re.search 只取**第一个**代码块，而 8 个 viz 基座的第一块都是那行
    #   注释模板（如 `# 选定列: 时间列=<列名>, 数值列=<列名>, 策略=<首选/降级1/降级2>`，
    #   43 字符），真正的参考案例在第 2 块。于是下面 5/6/7 三项（plotly_chart /
    #   中文字体 / print）**必然全部报错** —— 一个 bug 派生三个假错误。
    #   后果：现有 8 个基座拿自己的校验器跑 8/8 全败，LLM 无论生成什么都被打回，
    #   viz 变体永远是 0 个（真机 viz_trend_v2 连续三轮被打回后放弃生成）。
    #   合并而非取最长块的原因：降级方案（如 viz_sankey 的漏斗图备选）也是合法参考案例，
    #   字体/print 可能只写在其中一块里，取单块会漏判。
    code_blocks = re.findall(r"```python\n(.*?)```", content, re.DOTALL)
    if not code_blocks:
        errors.append(t('analysis.skill_gen.missing_python_code_block'))
        return errors

    code = "\n".join(code_blocks)

    # 3. AST 语法检查（替换占位符为合法变量名后检查）
    test_code = code
    for placeholder in VALID_PLACEHOLDERS:
        test_code = test_code.replace(placeholder, '"placeholder_col"')

    try:
        ast.parse(test_code)
    except SyntaxError as e:
        errors.append(t('analysis.skill_gen.reference_example_syntax_error_line', v1=e.lineno, v2=e.msg))

    # 4. 【已移除】占位符检查（2026-08-20 真机 8067dba3）
    #   原先要求参考案例里的列引用必须写成 {{CATEGORY_COL}} 这类占位符，
    #   出现中文列名就判"硬编码"。移除原因是它与既有事实/既有指令三重冲突：
    #   ① 占位符体系**从未在任何真实产物里生效**：v3/skills/*.md 零处使用、
    #      skills/generated/ 下所有历史生成物也零处使用；
    #   ② 8 个 viz 基座的参考案例**故意**写真实列名（df['交易时间']、df['交易金额']），
    #      这是刻意设计 —— 基座越具体，LLM 出图成功率越高（真机 6/6 佐证）；
    #   ③ ★ 与 upgrade 路径的指令正面打架：_UPGRADE_SYSTEM_PROMPT 明写
    #      "保留原 Skill 的结构""保持原有结构，针对评审问题优化参考案例"，
    #      而喂进去的 original_content 用的就是真实列名 —— LLM 照做就被判错、
    #      不照做就违背指令，**无论怎么选都错**。真机 viz_trend_v2 连续三轮
    #      被打回后放弃生成，_registry.json 里 viz 变体因此长期是 0。
    #   （这条判据连拦截都不彻底：viz_category 用 groupby('调单银行') 而非
    #     df['调单银行']，正好绕开正则 —— 修好前两个 bug 后 8 个基座里唯独它通过。）
    #   真正防"编造列名进生产"的关卡在别处且更硬：
    #   analysis_gen_code_subagent._chart_unrealizable_reason 拿 data_profile 的
    #   真实列名校验 ChartSpec，编造的列压根进不了图。
    #   ⚠ 若将来要恢复占位符体系，必须同时改三处：_GEN_SYSTEM_PROMPT、
    #     _UPGRADE_SYSTEM_PROMPT、以及 8 个基座本身 —— 只改校验器必然再次锁死。

    # 5. 必须包含 st.plotly_chart
    if "st.plotly_chart" not in code:
        errors.append(t('analysis.skill_gen.reference_example_is_missing_an_st_plotly'))

    # 6. 必须包含中文字体配置
    if "SimHei" not in code and "WenQuanYi" not in code:
        errors.append(t('analysis.skill_gen.reference_example_is_missing_chinese_font_configuration'))

    # 7. 必须包含 print 确认语句
    if "print(" not in code:
        errors.append(t('analysis.skill_gen.reference_example_is_missing_a_print_confirmation'))

    # 8. ★★ 真实渲染一次（2026-08-30 加，第 5 步门槛 3）
    #   在此之前本校验器**只到 ast.parse**，也就是只验语法 ——
    #   语法对但跑不起来的代码可以顺利入库并被后续会话反复取用。
    #   实测这四类都能过 ast.parse、都被 dry_run 抓住：
    #     · 引用不存在的列（LLM 幻觉列名，最常见）
    #     · 用了未定义的中间变量（整段重写时最常见）
    #     · 对 Series 再 groupby（AttributeError）
    #     · plotly 参数传错类型（font="SimHei" 而非 dict）
    #   ★ 不能拿用户数据跑：参考案例**故意**写另一份数据的真实列名
    #     （见上面第 4 项），拿用户 xlsx 跑必然全报"列不存在"，
    #     那是测试造错了不是 skill 有问题。所以按案例自己引用的列现造合成数据。
    #   ★ 只在前面几项都过了才跑：语法都不对的代码没必要花几秒去渲染。
    #   ★ 环境性失败按通过处理（见 skill_dry_run 内部）——
    #     不能让"我们跑不了"变成"skill 有问题"，那会重演
    #     "假判据锁死变体生成"（第 4 项记的真机事故，viz 变体因此长期是 0）。
    if not errors:
        try:
            from ..tools.skill_dry_run import dry_run_skill_code
            ok, err = dry_run_skill_code(code, skill_name)
            if not ok:
                errors.append(t('analysis.skill_gen.reference_example_could_not_render_dry_run', v1=err[:300]))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"skill_gen: dry_run 调用异常（按通过处理）: {e}")

    return errors


# ============================================================
# 注册表操作
# ============================================================

def _load_registry() -> dict:
    """加载 _registry.json"""
    if REGISTRY_FILE.exists():
        with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"version": 1, "skills": {}}


def _save_registry(registry: dict):
    """保存 _registry.json"""
    os.makedirs(REGISTRY_FILE.parent, exist_ok=True)
    with open(REGISTRY_FILE, "w", encoding="utf-8") as f:
        json.dump(registry, f, ensure_ascii=False, indent=2)


def _register_skill(skill_name: str, file_path: str, base_skill: str = ""):
    """注册新 Skill 到 _registry.json。base_skill 非空表示这是某 Skill 的升级版。"""
    from datetime import datetime
    registry = _load_registry()
    entry = {
        "path": file_path,
        "active": True,
        "created_at": datetime.now().strftime("%Y-%m-%d"),
        "validated": True,
    }
    if base_skill:
        entry["upgraded_from"] = base_skill
    registry["skills"][skill_name] = entry
    _save_registry(registry)


def _next_version_name(base_skill: str) -> str:
    """为 base_skill 生成下一个可用版本号名称。

    viz_category → viz_category_v2 → viz_category_v3 ...
    同时检查内置列表、注册表、generated/ 目录，取最大版本 +1。
    去掉 base_skill 已有的 _vN 后缀，从根名递增。
    """
    import re
    from .skill_loader import get_builtin_skills

    # 剥离已有 _vN 后缀，得到根名
    m = re.match(r"^(.*?)_v(\d+)$", base_skill)
    root = m.group(1) if m else base_skill

    # 收集所有已存在的同根名（清单实时读，不是 import 快照）
    existing = set(get_builtin_skills())
    registry = _load_registry()
    existing.update(registry.get("skills", {}).keys())
    if GENERATED_DIR.exists():
        for md in GENERATED_DIR.rglob(f"{root}*.md"):
            existing.add(md.stem)

    # 找当前最大版本号
    max_v = 1
    pat = re.compile(rf"^{re.escape(root)}_v(\d+)$")
    for name in existing:
        vm = pat.match(name)
        if vm:
            max_v = max(max_v, int(vm.group(1)))
    return f"{root}_v{max_v + 1}"


def _get_example_skill_excerpt() -> str:
    """读取一个现有 Skill 作为格式参考（取 viz_category.md 的前 60 行）"""
    example_path = BASE_DIR / "viz_category.md"
    if not example_path.exists():
        # 兜底：取基座目录下任意一个 viz 开头的
        for p in BASE_DIR.glob("viz_*.md"):
            example_path = p
            break
    if not example_path.exists():
        return t('analysis.skill_gen.no_reference_available')

    with open(example_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    return "".join(lines[:60])


# ============================================================
# 子图工厂
# ============================================================

def create_skill_gen_subgraph(
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1",
):
    """创建 Skill 生成子图，返回编译好的 LangGraph。"""

    plan_llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.2,
    ).with_structured_output(SkillPlanModel, method="function_calling", tool_choice="auto")

    gen_llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.2,
    )

    # ---- 节点 ----

    def memory_query_node(state: SkillGenState) -> dict:
        """查询 memory_agent 获取相关经验"""
        writer = get_stream_writer()
        writer({"type": "progress", "message": t('analysis.skill_gen.looking_up_past_experience')})

        chart_spec = state.get("chart_spec")
        base_skill = state.get("base_skill", "")
        memory_context = []

        try:
            from .memory_agent import query_memories, get_lessons_for_stage

            # 查询相关记忆
            memories = query_memories(limit=3)
            for m in memories:
                memory_context.append({
                    "data_type": m.get("input_features", {}).get("data_type", ""),
                    "lessons": m.get("lessons_learned", []),
                    "summary": m.get("summary", ""),
                })

            # 获取可视化相关教训。
            # ★ upgrade 模式（base_skill 非空）下【不做跨 skill 兜底】（2026-08-18）：
            #   原先"查不到就退回 viz_category"会把**别的 skill** 的教训当成本 skill 的
            #   注入 —— 升级 viz_trend 时读到一堆 viz_category 的经验，那是错误证据。
            #   错误证据比缺失证据更坏：它会把重写往错的方向带，而"没有教训"
            #   下游本来就有"（无历史教训）"的正常措辞。
            #   只有 base_skill 为空（缺失生成路径，压根没有目标 skill）才用通用兜底。
            #   注：变体名（viz_category_v2）由 get_lessons_for_stage 内部剥成根名后再查，
            #   所以升级过的 skill 也能读回自己的历史教训，不需要在这里剥。
            #   ★ profile 传下去做"同一份表优先"（2026-09-13 治串味）。
            #     这里尤其要紧：升级 skill 时把**别份数据**的教训当本份的注入，
            #     等于用错误证据把重写往错方向带（同上面"不做跨 skill 兜底"的理由）。
            _profile = state.get("data_profile") or None
            # 用户原话 → 检索层第③级"相似意图"（2026-09-14）。
            # 父图（analysis_subagent / skill_select）透传进来，见 SkillGenState.user_intent。
            _uintent = state.get("user_intent", "") or ""
            target_stage = base_skill or "viz_category"
            # 教训 wiki T10：wiki 下按 codegen 决策点、只取目标 skill 的模式（理由同上：别的 skill 的
            #   经验是错误证据）；classic 下这三个参数不读。子图 state 隔离，这里不记 hit。
            viz_lessons = get_lessons_for_stage(target_stage, limit=5,
                                                profile=_profile, intent="analysis",
                                                user_intent=_uintent,
                                                decision_point="codegen", state=state,
                                                scope_skill=True)
            if not viz_lessons and not base_skill:
                viz_lessons = get_lessons_for_stage("viz_category", limit=5,
                                                    profile=_profile, intent="analysis",
                                                    user_intent=_uintent,
                                                    decision_point="codegen", state=state,
                                                    scope_skill=True)
            if viz_lessons:
                memory_context.append({
                    "data_type": t('analysis.skill_gen.general_visualization'),
                    "lessons": viz_lessons,
                    "summary": t('analysis.skill_gen.past_lessons_for_the_stage', v1=target_stage),
                })

        except Exception as e:
            logger.warning(f"skill_gen: 查询记忆失败（可能记忆库为空）: {e}")

        logger.info(f"skill_gen: 获取 {len(memory_context)} 条参考经验")
        return {"memory_context": memory_context}

    def plan_node(state: SkillGenState) -> dict:
        """LLM 规划 Skill 结构。upgrade 模式跳过规划，直接算版本号名称。"""
        writer = get_stream_writer()

        # ---- upgrade 模式：不重新规划，用原 Skill 名递增版本号 ----
        if state.get("trigger_source") == "upgrade":
            base_skill = state.get("base_skill", "viz_category")
            new_name = _next_version_name(base_skill)
            logger.info(f"skill_gen[upgrade]: {base_skill} → {new_name}")
            writer({"type": "progress", "message": t('analysis.skill_gen.planning_upgraded_skill', v1=new_name)})
            return {"skill_name": new_name, "_plan": None}

        chart_spec = state.get("chart_spec") or {}
        existing = state.get("existing_skills", [])
        memory_ctx = state.get("memory_context", [])

        writer({"type": "progress", "message": t('analysis.skill_gen.planning_the_skill_structure')})

        # 格式化记忆摘要
        memory_summary = ""
        for ctx in memory_ctx[:3]:
            if ctx.get("lessons"):
                memory_summary += f"- {ctx.get('summary', '')}: {ctx['lessons'][:2]}\n"
        if not memory_summary:
            memory_summary = t('analysis.skill_gen.no_past_experience')

        user_prompt = _PLAN_USER_TEMPLATE.format(
            chart_type=chart_spec.get("chart_type", "unknown"),
            title=chart_spec.get("title", ""),
            x_column=chart_spec.get("x_column", ""),
            y_column=chart_spec.get("y_column", ""),
            existing_skills=existing,
            memory_summary=memory_summary,
        )

        try:
            result: SkillPlanModel = plan_llm.invoke([
                SystemMessage(content=_PLAN_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ])

            # 确保名称不与已有重复
            name = result.skill_name
            if name in existing:
                name = f"{name}_v2"

            logger.info(f"skill_gen: 规划完成 → {name}")
            return {
                "skill_name": name,
                "_plan": result,
            }

        except Exception as e:
            logger.error(f"skill_gen: 规划 LLM 失败: {e}")
            # 降级：从 chart_spec 推断名称
            chart_type = chart_spec.get("chart_type", "custom")
            fallback_name = f"viz_{chart_type}"
            return {
                "skill_name": fallback_name,
                "_plan": None,
                "validation_errors": [t('analysis.skill_gen.planning_failed', v1=str(e)[:100])],
            }

    def gen_node(state: SkillGenState) -> dict:
        """LLM 生成完整 .md 文件"""
        writer = get_stream_writer()
        skill_name = state.get("skill_name", "viz_custom")
        plan = state.get("_plan")
        errors = state.get("validation_errors", [])

        writer({"type": "progress", "message": t('analysis.skill_gen.generating_skill', v1=skill_name)})

        # upgrade 模式：基于原 Skill 内容 + 评审建议 + 教训生成改进版
        if state.get("trigger_source") == "upgrade" and not (errors and state.get("skill_draft")):
            base_skill = state.get("base_skill", "")
            suggestion = state.get("upgrade_suggestion", "") or t('analysis.skill_gen.no_specific_suggestions_improve_comprehensively')
            # 加载原 Skill 内容作为基础
            try:
                from .skill_loader import load_skill_from_md
                original_content = load_skill_from_md(base_skill)
            except Exception as e:
                logger.warning(f"skill_gen[upgrade]: 无法加载原 Skill {base_skill}: {e}")
                original_content = _get_example_skill_excerpt()
            # 汇总记忆教训
            memory_ctx = state.get("memory_context", [])
            lessons = []
            for ctx in memory_ctx[:3]:
                lessons.extend(ctx.get("lessons", [])[:3])
            memory_lessons = "\n".join(f"- {l}" for l in lessons[:8]) or t('analysis.skill_gen.no_past_lessons')
            profile = state.get("data_profile", {})
            data_context = (
                t('analysis.skill_gen.mixed_data_types_columns', v1=[c.get('name') for c in profile.get('columns', [])[:10]])
            )
            # ★★ 2026-09-10：这里原来是 `original_content[:3000]`，与 B11 修掉的
            #   修复分支是**同一个坑的第二处**（铁律 16：同款坏模式要搜全部调用点）。
            #   当时判定"upgrade 喂的是参考资料，截断只是少点上下文"—— 不成立：
            #   `_UPGRADE_SYSTEM_PROMPT` 明写"完整保留原 Skill 的章节结构""输出完整
            #   .md 文件内容"，所以这份原文是**要被整体改写并原样输出的产物**，
            #   不是旁边摊着看的资料。截断它 = 篡改输入（铁律 13）。
            #   实测 8 个基座在 3000 字处会丢的章节：
            #     viz_sankey       3972 字 → 丢 ['## 约束条件', '## 上下文感知']
            #     viz_correlation  3447 字 → 丢 ['## 上下文感知']
            #     viz_grouped_bar  3162 字 → 丢 ['## 上下文感知']
            #   `## 约束条件` 是 REQUIRED_SECTIONS 之一 ⇒ 升级 viz_sankey 时
            #   **首稿必然缺必需章节**，随后掉进 B11 那个"修复回路自造失败"的坑
            #   （多轮报不同的错 + 字符数在掉 → 三轮全败放弃）。
            #   ⇒ 与修复分支同一处置：超长如实放弃，不悄悄砍一刀。
            if len(original_content) > _MAX_FIX_INPUT:
                logger.warning(
                    f"skill_gen[upgrade]: 原 Skill {base_skill} 共 "
                    f"{len(original_content)} 字符，超过上限 {_MAX_FIX_INPUT}，"
                    f"放弃升级（**不截断** —— 截断会让 LLM 把'补全残文'当成"
                    f"'按建议改进'，反而删掉必需章节）")
                return {"skill_draft": "", "_fix_abandoned": True,
                        "validation_errors": [
                            t('analysis.skill_gen.original_skill_content_has_characters_exceeding_the', v1=len(original_content), v2=_MAX_FIX_INPUT)]}
            messages = [
                SystemMessage(content=_UPGRADE_SYSTEM_PROMPT),
                HumanMessage(content=_UPGRADE_USER_TEMPLATE.format(
                    base_skill=base_skill,
                    original_content=original_content,
                    suggestion=suggestion,
                    memory_lessons=memory_lessons,
                    data_context=data_context,
                )),
            ]
        # 修复模式 vs 首次生成
        elif errors and state.get("skill_draft"):
            # ★★ 2026-09-05 真机 707734f5 修：这里原来是 `[:3000]`。
            #   实测 upgrade 首稿 7053 字符 → 截断喂进去只剩前 3000 字 →
            #   LLM 看不到后半段（`## 约束条件` 整节、参考案例里的
            #   st.plotly_chart / 字体配置全在被切掉的部分）→
            #   "输出完整内容"对它而言就是**照它看到的那部分补全** →
            #   第二稿 3793 字符、章节真的少了。于是下一轮报的是
            #   **新的**错误（缺章节 / 缺 plotly_chart / 缺字体），
            #   跟第一轮那个 dry_run 错误毫无关系 —— 修复循环在自己制造失败。
            #   ⇒ 症状为什么难认：日志里三轮各报不同的错，看着像"LLM 能力不行"，
            #     其实是**我们每轮喂给它的原文都是残缺的**。
            #   ⚠ 判据：修复模式的原文**不能截断**。它是"待修的产物"而不是
            #     "参考资料"，截断参考资料只是少点上下文，截断待修产物
            #     等于直接篡改输入。真要防超长就该拒绝进入修复、如实放弃。
            _orig = state["skill_draft"]
            if len(_orig) > _MAX_FIX_INPUT:
                logger.warning(
                    f"skill_gen: 草稿 {len(_orig)} 字符超过修复上限 "
                    f"{_MAX_FIX_INPUT}，放弃修复（**不截断** —— 截断会让 LLM "
                    f"把'补全残文'当成'修错'，反而删掉合法章节）")
                return {"validation_errors": errors,
                        "_fix_abandoned": True}
            messages = [
                SystemMessage(content=_FIX_SYSTEM_PROMPT),
                HumanMessage(content=_FIX_USER_TEMPLATE.format(
                    original_content=_orig,
                    errors="\n".join(f"- {e}" for e in errors),
                )),
            ]
        else:
            example_excerpt = _get_example_skill_excerpt()
            if plan:
                plan_info = {
                    "skill_name": skill_name,
                    "chart_description": plan.chart_description,
                    "applicable_conditions": plan.applicable_conditions,
                    "core_logic": plan.core_logic,
                    "column_requirements": plan.column_requirements,
                }
            else:
                chart_spec = state.get("chart_spec") or {}
                plan_info = {
                    "skill_name": skill_name,
                    "chart_description": t('analysis.skill_gen.chart', v1=chart_spec.get('chart_type', '')),
                    "applicable_conditions": t('analysis.skill_gen.general'),
                    "core_logic": t('analysis.skill_gen.implement_with_plotly'),
                    "column_requirements": [t('analysis.skill_gen.at_least_one_numeric_column')],
                }

            messages = [
                SystemMessage(content=_GEN_SYSTEM_PROMPT),
                HumanMessage(content=_GEN_USER_TEMPLATE.format(
                    example_skill_excerpt=example_excerpt[:1500],
                    **plan_info,
                )),
            ]

        try:
            response = gen_llm.invoke(messages)
            draft = response.content.strip()

            # 去除可能的外层 markdown 包裹
            if draft.startswith("```markdown"):
                draft = draft[len("```markdown"):].strip()
            if draft.startswith("```md"):
                draft = draft[len("```md"):].strip()
            if draft.startswith("```"):
                draft = draft[3:].strip()
            if draft.endswith("```"):
                draft = draft[:-3].strip()

            draft = localize_headings(draft)
            logger.info(f"skill_gen: .md 生成完成 ({len(draft)} 字符)")
            return {"skill_draft": draft, "validation_errors": []}

        except Exception as e:
            logger.error(f"skill_gen: 生成 LLM 失败: {e}")
            return {"skill_draft": "", "validation_errors": [t('analysis.skill_gen.generation_failed', v1=str(e))]}

    def validate_node(state: SkillGenState) -> dict:
        """验证生成的 .md 文件"""
        writer = get_stream_writer()
        draft = state.get("skill_draft", "")
        skill_name = state.get("skill_name", "")

        if not draft:
            return {"validation_errors": [t('analysis.skill_gen.skill_content_is_empty')]}

        errors = _validate_skill_md(draft, skill_name)

        if errors:
            logger.warning(f"skill_gen: 验证失败 ({len(errors)} 项): {errors[:2]}")
            writer({"type": "error", "message": t('analysis.skill_gen.skill_validation_failed', v1=errors[0][:60])})
        else:
            logger.info("skill_gen: 验证通过")
            writer({"type": "progress", "message": t('analysis.skill_gen.skill_passed_validation', v1=skill_name)})

        return {"validation_errors": errors}

    def fix_node(state: SkillGenState) -> dict:
        """重试计数"""
        retry = state.get("retry_count", 0) + 1
        logger.info(f"skill_gen: 修复重试 {retry}/2")
        return {"retry_count": retry}

    def register_node(state: SkillGenState) -> dict:
        """写入文件（日期+thread 子目录）+ 注册到 _registry.json"""
        writer = get_stream_writer()
        skill_name = state.get("skill_name", "")
        draft = state.get("skill_draft", "")
        thread_id = state.get("thread_id", "unknown")

        # 日期+thread 子目录：skills/generated/2026-07-03_abc12345/viz_waterfall.md
        from datetime import datetime
        date_str = datetime.now().strftime("%Y-%m-%d")
        short_id = thread_id[:8] if len(thread_id) > 8 else thread_id
        gen_dir = GENERATED_DIR / f"{date_str}_{short_id}"
        os.makedirs(gen_dir, exist_ok=True)

        file_path = gen_dir / f"{skill_name}.md"
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(draft)

        # 注册（相对于 skills/ 目录）；upgrade 模式记录 upgraded_from 血缘
        relative_path = f"generated/{date_str}_{short_id}/{skill_name}.md"
        base_skill = state.get("base_skill", "") if state.get("trigger_source") == "upgrade" else ""
        _register_skill(skill_name, relative_path, base_skill=base_skill)

        logger.info(f"skill_gen: 已注册 → {file_path}")
        writer({
            "type": "skill_generated",
            "skill_name": skill_name,
            "file_path": str(file_path),
        })
        writer({"type": "progress", "message": t('analysis.skill_gen.new_skill_generated_and_registered', v1=skill_name)})

        return {
            "skill_content": draft,
            "skill_file_path": str(file_path),
            "registered": True,
        }

    # ---- 路由 ----

    def validate_router(state: SkillGenState) -> str:
        errors = state.get("validation_errors", [])
        if not errors:
            return "valid"
        # 草稿超长已放弃修复：再回 gen 只会拿同一份草稿重验、报同样的错。
        if state.get("_fix_abandoned"):
            logger.warning("skill_gen: 草稿超长已放弃修复，不再重试")
            return "give_up"
        retry = state.get("retry_count", 0)
        if retry >= 2:
            # ★ 说清"最后一轮报的错" —— 三轮各报不同的错时，只写"重试超限"
            #   会让人以为是同一个问题修不好，而真相可能是修复循环在
            #   **制造新错误**（2026-09-04 真机就是：dry_run 失败 → 截断喂修复
            #   → 第二稿真的缺了章节）。把末轮错误写出来，下次一眼能看出
            #   "错误在换"而不是"改不对"。
            logger.warning(f"skill_gen: 重试超限，放弃生成（末轮错误: {errors[:3]}）")
            return "give_up"
        return "invalid"

    # ---- 构建子图 ----

    subgraph = StateGraph(SkillGenState)
    subgraph.add_node("memory_query", memory_query_node)
    subgraph.add_node("plan", plan_node)
    subgraph.add_node("gen", gen_node)
    subgraph.add_node("validate", validate_node)
    subgraph.add_node("fix", fix_node)
    subgraph.add_node("register", register_node)

    subgraph.set_entry_point("memory_query")
    subgraph.add_edge("memory_query", "plan")
    subgraph.add_edge("plan", "gen")
    subgraph.add_edge("gen", "validate")
    subgraph.add_conditional_edges(
        "validate",
        validate_router,
        {
            "valid": "register",
            "give_up": END,
            "invalid": "fix",
        },
    )
    subgraph.add_edge("fix", "gen")
    subgraph.add_edge("register", END)

    return subgraph.compile()
