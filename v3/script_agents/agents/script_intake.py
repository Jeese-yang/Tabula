"""script_intake 节点 —— 需求结构化（LLM + think），以及独立的需求确认中断节点。

★ 为什么拆成两个节点（照抄 mining 侧 mining_insight / confirm_target 的拆法）：
  LangGraph 里含 `interrupt()` 的节点在 resume 时【从整个函数头部重跑】，interrupt()
  返回注入的答复。所以放在 interrupt 之前的副作用会执行两次 ——
  LLM 调用会重复计费、think 打字机会在前端重放一遍。
  故：
    script_intake  = LLM 结构化 + think（无 interrupt，跑完就 checkpoint）
    confirm_spec   = 只有 interrupt（无 LLM 无 think，重跑代价≈0）
  这不是风格选择，是 interrupt 语义的硬约束。mining 侧就是这么做的。

修正循环（README §四）：confirm_spec 收到 revise → 回边到 script_intake 带 feedback
重新结构化 → 再确认。上限 script_config.max_confirm_rounds，超限按最后一版继续。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.script_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.types import interrupt
from loguru import logger
from pydantic import BaseModel, Field

from ...infra.streaming import stream_think
from .._util import safe_stream_writer
from ..config import script_config
from ..models import IMPORT_WHITELIST, OUTPUT_SHAPES


# ============================================================
# Pydantic 模型（with_structured_output 需要 BaseModel）
# ============================================================

class ScriptSpecModel(BaseModel):
    """需求理解的结构化输出。

    ★ 这些字段会原样摊给用户确认（README §四），所以措辞必须是用户看得懂的话，
      不是内部术语。写 prompt 时要强调这一点。
    """
    task_summary: str = Field(
        description=_t('script.script_intake.summarize_what_the_user_wants_the_script_to_do')
    )
    required_columns: list[str] = Field(
        description=_t('script.script_intake.input_column_names_required_by_the_script_select_only')
    )
    steps: list[str] = Field(
        description=_t('script.script_intake.processing_steps_in_plain_language_one_sentence_per_step')
    )
    output_desc: str = Field(
        description=_t('script.script_intake.one_sentence_description_of_the_output_e_g_an')
    )
    output_files: list[str] = Field(
        description=_t('script.script_intake.result_filename_exactly_one_xlsx_file_e_g_xlsx')
    )
    output_shape: str = Field(
        default="other",
        description=_t('script.script_intake.result_table_shape_one_of_split_sheets_summary_add')
    )
    deps: list[str] = Field(
        description=_t('script.script_intake.required_third_party_libraries_choose_only_from_the_allowlist')
    )
    script_name: str = Field(
        description=_t('script.script_intake.script_filename_without_py_use_lowercase_english_letters_and')
    )
    notes: str = Field(
        description=_t('script.script_intake.additional_notes_or_edge_cases_use_an_empty_string')
    )
    reasoning: str = Field(
        description=_t('script.script_intake.how_you_understood_the_request_and_why_you_split')
    )


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('script_intake', 'system')

_USER_TEMPLATE = load_prompt('script_intake', 'user')

_REVISE_BLOCK = load_prompt('script_intake', 'revise')


# ============================================================
# 辅助
# ============================================================

def _format_columns_detail(profile: dict) -> str:
    """把画像里的列信息压成 prompt 用的紧凑文本。"""
    lines = []
    for c in profile.get("columns", []):
        parts = [_t('script.script_intake.v_v', v1=c.get('name'), v2=c.get('dtype', '?'))]
        if c.get("unique_count") is not None:
            parts.append(_t('script.script_intake.unique_values_v', v1=c['unique_count']))
        if c.get("null_rate"):
            parts.append(_t('script.script_intake.null_rate_v', v1=c['null_rate']))
        samples = c.get("sample_values") or c.get("categories")
        if samples:
            parts.append(_t('script.script_intake.examples_v', v1=list(samples)[:4]))
        lines.append(_t('mining.text.comma').join(parts))
    return "\n".join(lines) or _t('script.script_codegen.no_column_information')


def _column_names(profile: dict) -> list[str]:
    return [c.get("name", "") for c in profile.get("columns", []) if c.get("name")]


def _rule_based_spec(profile: dict, user_intent: str) -> dict:
    """LLM 失败时的降级：给一个最小可用的 spec。

    不追求准确 —— 反正下一步就是让用户确认（README §四），用户会看到并纠正。
    这里的价值是【不让流程崩掉】：宁可给个粗糙理解让用户改，也不要直接报错让用户重来。
    """
    cols = _column_names(profile)
    return {
        "task_summary": (user_intent or _t('script.script_intake.process_this_excel_data'))[:120],
        "required_columns": cols[:5],
        "steps": [_t('script.script_intake.read_the_excel_file'), _t('script.script_intake.process_the_data_as_requested'), _t('script.script_intake.write_the_result_to_a_new_excel_file')],
        "output_desc": _t('script.script_intake.processed_excel_file'),
        "output_files": ["处理结果.xlsx"],
        "output_shape": "other",
        "deps": ["pandas", "openpyxl"],
        "script_name": "process_excel",
        "notes": _t('script.script_intake.requirement_understanding_fell_back_to_rules_please_check_that'),
    }


def _normalize_output(spec: dict) -> None:
    """把 output_files / output_shape 收敛到产物契约（原地改）。

    契约：一个 .xlsx 结果文件；多组 → 同一文件里多个 sheet（不是多个文件）。
    """
    files = [str(f) for f in (spec.get("output_files") or []) if str(f).strip()]
    xlsx = next((f for f in files if f.lower().endswith(".xlsx")), "")
    if not xlsx:
        stem = (files[0].rsplit(".", 1)[0] if files else "") or "处理结果"
        xlsx = f"{stem}.xlsx"
    # 文件名里的路径段去掉（结果只写在 --out 目录根下）
    xlsx = xlsx.replace("\\", "/").rsplit("/", 1)[-1]
    if files != [xlsx]:
        logger.info(f"script_intake: output_files {files} → [{xlsx!r}]（产物契约：一个 xlsx）")
    spec["output_files"] = [xlsx]
    if spec.get("output_shape") not in OUTPUT_SHAPES:
        spec["output_shape"] = "other"


def _spec_summary_for_user(spec: dict) -> dict:
    """从 ScriptSpec 里抽出给用户看的部分（进 interrupt 的 summary 字段）。

    ★ 字段名与对接文档约定一致（input_columns / steps / output_desc / deps）——
      前端按固定 key 读，改名就是破坏契约。
    """
    return {
        "task_summary": spec.get("task_summary", ""),
        "input_columns": spec.get("required_columns", []),
        "steps": spec.get("steps", []),
        "output_desc": spec.get("output_desc", ""),
        "deps": spec.get("deps", []),
    }


def _spec_as_text(spec: dict) -> str:
    """把 spec 压成一段可读文字（进 revise 的"上一版理解"、进 interrupt 的 question）。"""
    steps = "\n".join(f"  {i}. {s}" for i, s in enumerate(spec.get("steps", []), 1))
    return (
        _t('script.script_intake.task_v_columns_used_v_processing_steps_v_output', v1=spec.get('task_summary', ''), v2=_t('analysis.text.list_separator').join(spec.get('required_columns', [])) or _t('analysis.chart_insights.none'), v3=steps or _t('script.script_codegen.none'), v4=spec.get('output_desc', ''))
    )


def _resolve_answer(answer) -> tuple[str, str]:
    """把 resume 注入的 answer 归一成 (action, feedback)。

    兼容多种前端回传形态（对齐 mining 侧 _resolve_answer 的宽容度）：
      {"action":"confirm"} / "confirm" / "" / None  → ("confirm", "")
      {"action":"revise","feedback":"..."}          → ("revise", "...")
      直接传字符串 "改成按月份拆"                    → ("revise", "改成按月份拆")
    """
    if answer is None:
        return "confirm", ""
    if isinstance(answer, str):
        s = answer.strip()
        if s == "" or s.lower() == "confirm":
            return "confirm", ""
        return "revise", s
    if isinstance(answer, dict):
        action = (answer.get("action") or "").lower()
        if action == "revise":
            fb = (answer.get("feedback") or answer.get("message") or "").strip()
            # revise 但没给意见 → 无从修改，当确认处理（否则会空转一轮）
            return ("revise", fb) if fb else ("confirm", "")
        return "confirm", ""
    return "confirm", ""


# ============================================================
# 节点工厂：需求结构化（LLM + think，无 interrupt）
# ============================================================

def create_script_intake_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回需求结构化节点。

    节点签名：async (state: dict) -> dict
    读取：state["user_intent"]、state["data_profile"]、state["file_name"]、
          state["script_spec"]（revise 时的上一版）、state["revise_feedback"]
    写入：state["script_spec"]

    async：为了用 stream_think 流式吐"我怎么理解你的需求"
    （asyncio.sleep 让出事件循环，不阻塞同进程其他请求）。
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1,
    ).with_structured_output(ScriptSpecModel, method="function_calling", tool_choice="auto")

    async def script_intake_node(state: dict) -> dict:
        writer = safe_stream_writer()
        profile: dict = state.get("data_profile", {}) or {}
        user_intent: str = state.get("user_intent") or _t('script.script_intake.process_this_excel_data')
        feedback: str = state.get("revise_feedback") or ""
        previous: dict = state.get("script_spec") or {}

        is_revise = bool(feedback and previous)
        writer({"type": "progress",
                "message": _t('script.script_intake.reconsidering_your_request_based_on_your_corrections') if is_revise else _t('script.script_intake.understanding_your_request')})
        logger.info(f"script_intake 开始（revise={is_revise}）")

        valid_cols = _column_names(profile)

        try:
            revise_block = _REVISE_BLOCK.format(
                previous=_spec_as_text(previous), feedback=feedback,
            ) if is_revise else ""

            # 教训 wiki T10：wiki 模式下包装层塞进来的经验块（classic 下没有，prompt 不变）
            from ...lesson_wiki.consult import append_block
            result: ScriptSpecModel = await llm.ainvoke([
                SystemMessage(content=_SYSTEM_PROMPT.format(
                    whitelist=_t('analysis.text.list_separator').join(sorted(IMPORT_WHITELIST)))),
                HumanMessage(content=append_block(_USER_TEMPLATE.format(
                    user_intent=user_intent,
                    file_name=profile.get("file_name", state.get("file_name", "unknown")),
                    sheet_name=state.get("source_sheet") or profile.get("active_sheet") or _t('script.script_intake.first_sheet'),
                    row_count=profile.get("row_count", 0),
                    column_count=profile.get("column_count", 0),
                    columns_detail=_format_columns_detail(profile),
                    sample_rows=str(profile.get("sample_rows", []))[:800],
                    revise_block=revise_block,
                ), state)),
            ])

            spec = {
                "task_summary": result.task_summary,
                "required_columns": list(result.required_columns),
                "steps": list(result.steps),
                "output_desc": result.output_desc,
                "output_files": list(result.output_files),
                "output_shape": result.output_shape,
                "deps": list(result.deps),
                "script_name": result.script_name,
                "notes": result.notes,
            }
            think_text = result.reasoning
            logger.info(f"script_intake 完成: {spec['script_name']}, "
                        f"{len(spec['steps'])} 步, 依赖 {spec['deps']}")

        except Exception as e:
            logger.warning(f"script_intake LLM 调用失败，降级规则模式: {e}")
            writer({"type": "progress", "message": _t('script.script_intake.requirement_understanding_is_using_fallback_rules')})
            spec = _rule_based_spec(profile, user_intent)
            think_text = (_t('script.script_intake.requirement_understanding_fell_back_to_rules_and_may_be'))

        # ---- 确定性净化：LLM 可能编造列名 / 越过依赖白名单，这里兜住 ----
        # 不回退重问，直接改对 —— 列名与白名单都是确定的事实，没有需要 LLM 判断的空间。
        if valid_cols:
            bogus = [c for c in spec["required_columns"] if c not in valid_cols]
            if bogus:
                spec["required_columns"] = [c for c in spec["required_columns"]
                                            if c in valid_cols]
                logger.warning(f"script_intake: 剔除编造的列名 {bogus}")
                spec["notes"] = (spec.get("notes", "") +
                                 _t('script.script_intake.removed_columns_that_do_not_exist_in_the_data', v1=bogus)).strip()

        off_list = [d for d in spec["deps"] if d not in IMPORT_WHITELIST]
        if off_list:
            spec["deps"] = [d for d in spec["deps"] if d in IMPORT_WHITELIST]
            logger.warning(f"script_intake: 剔除白名单外依赖 {off_list}")
            spec["notes"] = (spec.get("notes", "") +
                             _t('script.script_intake.dependencies_v_are_not_in_the_allowlist_and_were', v1=off_list)).strip()
        # pandas/openpyxl 是读写 Excel 的基本盘，缺了脚本必然跑不起来
        for must in ("pandas", "openpyxl"):
            if must not in spec["deps"]:
                spec["deps"].append(must)

        # ★ 产物契约（2026-09-28）：恰好一个 .xlsx。LLM 给出多个文件 / csv 时确定性改正，
        #   否则下游 prompt 会照着"多个文件"去写，沙箱判据又要求一个 —— 注定白烧一轮。
        _normalize_output(spec)

        # ★ think 必须在这个节点里发完（本节点无 interrupt，所以不会重放）。
        #   前端"思考气泡"靠 think_done 收束；若 think 与 interrupt 同节点，
        #   气泡会卡在"思考中"直到 resume（前端已踩过这个坑）。
        await stream_think(writer, think_text, stage="script_intake")

        writer({"type": "script_intake_done",
                "script_name": spec["script_name"],
                "steps": spec["steps"],
                "required_columns": spec["required_columns"],
                "message": _t('script.script_intake.the_request_has_been_organized_into_v_processing_steps', v1=len(spec['steps']))})

        # revise_feedback 用完清空：否则下一轮 intake 会以为还在修正模式
        return {"script_spec": spec, "revise_feedback": ""}

    return script_intake_node


# ============================================================
# 节点工厂：需求确认中断（只有 interrupt，无 LLM 无 think）
# ============================================================

def create_confirm_spec_node():
    """返回需求确认中断节点（不需 LLM，纯交互）。

    节点签名：(state: dict) -> dict
    读取：state["script_spec"]、state["spec_confirmed"]、state["confirm_rounds"]
    写入：state["spec_confirmed"]、state["confirm_rounds"]、state["revise_feedback"]

    ★ 本节点刻意【不做任何昂贵操作】：含 interrupt 的节点 resume 时从头重跑，
      放什么进来就重复执行什么。这里只有读 state + interrupt + 写 state。
    """

    def confirm_spec_node(state: dict) -> dict:
        writer = safe_stream_writer()
        spec: dict = state.get("script_spec") or {}
        rounds: int = state.get("confirm_rounds", 0)

        # 已确认过 → 直接放行（防重复中断；revise 回边后二次经过本节点时靠计数区分）
        if state.get("spec_confirmed"):
            return {}

        # 超上限：不再问，按最后一版理解继续（对齐 confirm_target 的兜底策略）
        if rounds >= script_config.max_confirm_rounds:
            logger.warning(f"confirm_spec: {rounds} 轮仍未确认，按当前理解继续")
            writer({"type": "progress",
                    "message": _t('script.script_intake.continuing_with_the_current_understanding_the_limit_of_v', v1=rounds)})
            return {"spec_confirmed": True}

        question = (
            _t('script.script_intake.here_is_how_i_understand_your_request_is_this')
            + _spec_as_text(spec)
            + _t('script.script_intake.once_confirmed_i_will_start_writing_the_script_if')
        )

        # interrupt 在此暂停，等 /route resume 分支通过 Command(resume=...) 注入答复
        answer = interrupt({
            "kind": "confirm_requirement",
            "question": question,
            "summary": _spec_summary_for_user(spec),
        })

        action, feedback = _resolve_answer(answer)

        if action == "revise":
            logger.info(f"confirm_spec: 用户要求修正（第 {rounds + 1} 轮）: {feedback[:60]}")
            writer({"type": "progress", "message": _t('script.script_intake.corrections_received_reconsidering_your_request')})
            return {"confirm_rounds": rounds + 1, "revise_feedback": feedback,
                    "spec_confirmed": False}

        logger.info(f"confirm_spec: 用户确认需求理解（{spec.get('script_name')}）")
        writer({"type": "progress", "message": _t('script.script_intake.requirements_confirmed_planning_the_script')})
        return {"spec_confirmed": True, "confirm_rounds": rounds + 1}

    return confirm_spec_node
