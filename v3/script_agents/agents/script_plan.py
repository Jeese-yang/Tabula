"""script_plan 节点 —— 把用户确认过的需求变成实现规格（LLM）。

与 script_intake 的分工（别混）：
  script_intake  面向【用户】：他要什么、我理解对没有 → 会摊给用户确认
  script_plan    面向【代码】：怎么实现、哪些异常要显式处理 → 用户不看

为什么值得单独一个节点、不直接让 codegen 一步到位：
异常处理清单（缺列/空表/类型/编码/文件占用）是三遍验证的判据来源。先把它列出来，
codegen 才有明确的靶子；否则 LLM 写完 happy path 就交差，缺列变体那遍必挂，
白耗一轮沙箱 + 一轮重试。这与 ANN 侧"先 planning 再 codegen"是同一个道理。

本节点无 interrupt、无 think（README §九 只在 intake / review 两处做 think）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.script_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger
from pydantic import BaseModel, Field

from .._util import call_llm_with_retry, safe_stream_writer
from ..id_columns import detect_id_columns
from ..models import IMPORT_WHITELIST


class ScriptPlanModel(BaseModel):
    """with_structured_output 用的实现规格模型。"""
    input_spec: str = Field(
        description=_t('script.script_plan.input_contract_argparse_arguments_positional_path_out_sheet_and')
    )
    output_spec: str = Field(
        description=_t('script.script_plan.output_contract_target_directory_filename_rules_and_behavior_when')
    )
    impl_steps: list[str] = Field(
        description=_t('script.script_plan.implementation_steps_mapped_to_code_structure_which_function_does')
    )
    error_handling: list[str] = Field(
        description=_t('script.script_plan.exceptions_that_must_be_handled_explicitly_describe_each_as')
    )
    deps: list[str] = Field(
        description=_t('script.script_plan.final_dependency_list_select_only_from_the_allowlist')
    )
    planner_reasoning: str = Field(
        description=_t('script.script_plan.planning_rationale_why_functions_are_split_this_way_and')
    )


_SYSTEM_PROMPT = load_prompt('script_plan', 'system')

_USER_TEMPLATE = load_prompt('script_plan', 'user')


def create_script_plan_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回实现规格规划节点。

    节点签名：(state: dict) -> dict
    读取：state["script_spec"]、state["data_profile"]
    写入：state["script_plan"]
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1,
    ).with_structured_output(ScriptPlanModel, method="function_calling", tool_choice="auto")

    def script_plan_node(state: dict) -> dict:
        writer = safe_stream_writer()
        spec: dict = state.get("script_spec") or {}
        profile: dict = state.get("data_profile") or {}

        writer({"type": "progress", "message": _t('script.script_plan.planning_the_script_implementation')})
        logger.info("script_plan 开始")

        # ★ 上游抖动先当场退避重试再谈降级（2026-08-06 真机：一次 502/503 抖动
        #   把 plan 打成规则模式、skill_gen 打成基座、codegen 四轮全空）。
        #   降级本身是对的兜底，但"抖一下就降级"会让整条链的质量白掉一截。
        try:
            from .script_intake import _format_columns_detail

            result, _err = call_llm_with_retry(lambda: llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT.format(
                    whitelist=_t('analysis.text.list_separator').join(sorted(IMPORT_WHITELIST)))),
                HumanMessage(content=_USER_TEMPLATE.format(
                    task_summary=spec.get("task_summary", ""),
                    required_columns=_t('analysis.text.list_separator').join(spec.get("required_columns", [])) or _t('script.script_codegen.unspecified'),
                    steps="\n".join(f"  {i}. {s}" for i, s in
                                    enumerate(spec.get("steps", []), 1)) or _t('script.script_codegen.none'),
                    output_desc=spec.get("output_desc", ""),
                    output_files=_t('analysis.text.list_separator').join(spec.get("output_files", [])) or _t('script.script_codegen.unspecified'),
                    script_name=spec.get("script_name", "process_excel"),
                    notes=spec.get("notes", "") or _t('analysis.chart_insights.none'),
                    file_name=profile.get("file_name", state.get("file_name", "unknown")),
                    row_count=profile.get("row_count", 0),
                    columns_detail=_format_columns_detail(profile),
                )),
            ]), stage="script_plan", writer=writer)
            if _err is not None:
                raise _err
            plan = {
                "input_spec": result.input_spec,
                "output_spec": result.output_spec,
                "impl_steps": list(result.impl_steps),
                "error_handling": list(result.error_handling),
                "deps": list(result.deps),
                "planner_reasoning": result.planner_reasoning,
            }
            logger.info(f"script_plan 完成: {len(plan['impl_steps'])} 步实现, "
                        f"{len(plan['error_handling'])} 条异常处理")
        except Exception as e:
            logger.warning(f"script_plan LLM 调用失败，降级规则模式: {e}")
            writer({"type": "progress", "message": _t('script.script_plan.implementation_planning_is_using_fallback_rules')})
            plan = _rule_based_plan(spec)

        # ---- 确定性兜底：白名单 + 六条必备异常 ----
        # 这些是三遍验证的判据，漏了一条就是"注定要重试一轮"，
        # 不如在这里补齐（纯确定性，没有需要 LLM 判断的空间）。
        plan["deps"] = [d for d in plan["deps"] if d in IMPORT_WHITELIST]
        for must in ("pandas", "openpyxl"):
            if must not in plan["deps"]:
                plan["deps"].append(must)

        plan["error_handling"] = _ensure_baseline_errors(
            plan.get("error_handling", []), spec.get("required_columns", []),
            id_columns=detect_id_columns(profile))

        writer({"type": "progress",
                "message": _t('script.script_plan.implementation_planned_v_steps_and_v_error_handling_requirements', v1=len(plan['impl_steps']), v2=len(plan['error_handling']))})
        return {"script_plan": plan}

    return script_plan_node


# ============================================================
# 确定性兜底
# ============================================================

# 三遍验证直接对应的必备异常处理。key = 识别用的关键词（判断 LLM 是否已覆盖），
# value = 缺失时补进去的条目。
_BASELINE_ERRORS = [
    (("没有传", "未指定", "无参数", "双击", "没有指定", _t('script.script_plan.match_no_path')),
     _t('script.script_plan.no_input_file_path_provided_the_user_double_clicked')),
    (("不存在", "找不到", _t('script.script_plan.match_not_found')),
     _t('script.script_plan.file_does_not_exist_print_file_not_found_path')),
    (("缺少", "缺列", "必需列", "缺失列", _t('script.script_plan.match_missing_columns')),
     _t('script.script_plan.required_columns_missing_print_the_missing_columns_and_the')),
    (("空表", "没有数据", "空文件", "只有表头", _t('script.script_plan.match_empty')),
     _t('script.script_plan.table_has_no_data_headers_only_print_the_file')),
    (("读取", "打不开", "格式", _t('script.script_plan.match_read_failure')),
     _t('script.script_plan.excel_read_failure_invalid_format_file_locked_print_the')),
    (("Permission", "占用", "被打开", "写入失败", _t('script.script_plan.match_write_failure')),
     _t('script.script_plan.output_write_failure_because_the_file_is_open_in')),
]

# ★ 数据保真基线（2026-08-03 真机暴露，见 id_columns.py）：
#   不是"异常处理"而是"读表方式"，但同样属于"漏了就注定要重试一轮"的固定要求，
#   所以放在一起补。真机那次三遍验证全过、评审放行，用户拿到的表却已经错了。
_ID_DTYPE_ENTRY = (
    _t('script.script_plan.read_identifier_columns_id_numbers_codes_card_numbers_phone')
)
_ID_DTYPE_HINTS = ("dtype", "字符串读", "标识符", "身份证", "前导零", _t('script.script_plan.match_read_strings'))


def _ensure_baseline_errors(errors: list[str], required_columns: list[str],
                            id_columns: list[str] | None = None) -> list[str]:
    """补齐三遍验证必须覆盖的异常情形 + 数据保真要求。

    为什么是"补"而不是"打回重规划"：这些是确定的工程要求，不随需求变化。
    让 LLM 重试一轮去补一条它忘了的固定项，纯属浪费 —— 直接加上。

    id_columns 非空时额外补一条 dtype=str 要求（真机暴露的静默数据损坏）。
    """
    out = list(errors)
    joined = " ".join(out)
    for keywords, entry in _BASELINE_ERRORS:
        if not any(k in joined for k in keywords):
            out.append(entry)
    if id_columns and not any(h in joined for h in _ID_DTYPE_HINTS):
        cols = _t('analysis.text.list_separator').join(id_columns)
        out.append(_t('script.script_plan.v_columns_to_read_as_strings_in_this_task', v1=_ID_DTYPE_ENTRY, v2=cols))
    return out


def _rule_based_plan(spec: dict) -> dict:
    """LLM 失败时的降级规格。给出的是骨架，靠 _ensure_baseline_errors 补异常处理。"""
    cols = spec.get("required_columns", [])
    name = spec.get("script_name", "process_excel")
    return {
        "input_spec": (_t('script.script_plan.an_optional_argparse_positional_argument_path_accepts_the_excel')),
        "output_spec": _t('script.script_plan.write_results_to_the_directory_specified_by_out_default', v1=spec.get('output_files') or ['处理结果.xlsx']),
        "impl_steps": [
            _t('script.script_plan.parse_args_parses_command_line_arguments_falling_back_to'),
            _t('script.script_plan.load_excel_path_reads_the_file_checks_required_columns', v1=cols),
            _t('script.script_plan.process_df_performs_the_requested_processing'),
            _t('script.script_plan.write_the_result_file_and_print_progress'),
            _t('script.script_plan.main_connects_the_steps_above'),
        ],
        "error_handling": [],   # 交给 _ensure_baseline_errors 补齐六条
        "deps": spec.get("deps") or ["pandas", "openpyxl"],
        "planner_reasoning": _t('script.script_plan.fallback_rules_plan_v_using_the_standard_skeleton_and', v1=name),
    }
