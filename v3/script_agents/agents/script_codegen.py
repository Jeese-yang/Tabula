"""script_codegen 节点 —— 生成脚本（LLM，流式）。

★ 刻意不用 `agents/stage_agent.create_stage_agent`：
  那个工厂按 **skill 名**从 skill_loader 加载内容（查内置列表 → 注册表 → generated/），
  而本子系统的任务专属 skill **刻意不进注册表**（README §五：不复用的一次性文件
  登记进去只会让注册表膨胀）。所以这里把 skill 内容直接注入 system prompt，
  不引入"为了用工厂而必须注册"的倒挂依赖。

注入四样（顺序即优先级，后面的更具体、更该被遵守）：
  1. 任务专属 skill（含基座的失败模式 + 本任务骨架）
  2. 真实列名（防编造）
  3. 实现规格里的 error_handling（三遍验证的判据）
  4. 上一轮的失败反馈（静态检查问题 / 沙箱 traceback / 评审意见）
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.script_agents.prompts import load_prompt

from langchain_core.messages import AIMessageChunk, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from ...tools.code_sanitize import strip_code_fences
from .._util import (
    LLM_MAX_RETRY,
    call_llm_with_retry,
    is_transient_api_error,
    safe_stream_writer,
)
from ..id_columns import detect_id_columns, dtype_directive
from ..models import DANGEROUS_CALL_PATHS, IMPORT_WHITELIST


_SYSTEM_TEMPLATE = load_prompt('script_codegen', 'system')

_USER_TEMPLATE = load_prompt('script_codegen', 'user')

_RETRY_BLOCK = load_prompt('script_codegen', 'retry')


def _format_failures(state: dict) -> str:
    """把本轮失败信息拼成修正清单。

    三种失败对应不同的修法，所以要分开列而不是糊成一段：
      静态检查  → 违反了硬性契约（缺 argparse / 命中黑名单 / 无守卫）
      沙箱执行  → 真实 traceback，或"没有优雅报错"
      评审打回  → 结果不对 / 不合需求 / 不够鲁健
    """
    parts = []
    if state.get("static_errors"):
        parts.append(_t('script.script_codegen.static_checks_failed_mandatory_contracts_violated') + "\n".join(
            f"- {e}" for e in state["static_errors"][:12]))
    if state.get("verify_error"):
        parts.append(_t('script.script_codegen.sandbox_verification_failed') + str(state["verify_error"])[:2500])
    review = state.get("script_review") or {}
    if review and not review.get("passed", True):
        lines = [f"- {i}" for i in (review.get("issues") or [])[:12]]
        if review.get("suggestion"):
            lines.append(_t('script.script_codegen.suggested_improvement_v', v1=review['suggestion']))
        if lines:
            parts.append(_t('script.script_codegen.review_rejected_the_script') + "\n".join(lines))
    return "\n\n".join(parts) or _t('script.script_codegen.no_specific_failure_information_recheck_all_mandatory_contracts')


def create_script_codegen_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回脚本代码生成节点。

    节点签名：(state: dict) -> dict
    读取：script_spec / script_plan / skill_content / data_profile /
          script_code（上一版）/ static_errors / verify_error / script_review
    写入：script_code、code_retry(+1 当本次是重试)
    """
    llm = ChatOpenAI(base_url=base_url, api_key=api_key, model=model, temperature=0.1)

    def script_codegen_node(state: dict) -> dict:
        writer = safe_stream_writer()
        spec: dict = state.get("script_spec") or {}
        plan: dict = state.get("script_plan") or {}
        profile: dict = state.get("data_profile") or {}
        prev_code: str = state.get("script_code") or ""

        failures = _format_failures(state)
        is_retry = bool(prev_code) and failures != _t('script.script_codegen.no_specific_failure_information_recheck_all_mandatory_contracts')

        writer({"type": "progress",
                "message": _t('script.script_codegen.fixing_the_script_based_on_feedback') if is_retry else _t('script.script_codegen.generating_script_code')})
        logger.info(f"script_codegen 开始（retry={is_retry}）")

        from .script_intake import _column_names

        cols = _column_names(profile)
        retry_block = _RETRY_BLOCK.format(
            failures=failures, prev_code=prev_code[:6000]) if is_retry else ""

        system = _SYSTEM_TEMPLATE.format(
            skill_content=state.get("skill_content") or _t('script.script_codegen.no_skill_template_generate_code_using_the_contracts_below'),
            columns=_t('analysis.text.list_separator').join(cols) or _t('script.script_codegen.no_column_information'),
            whitelist=_t('analysis.text.list_separator').join(sorted(IMPORT_WHITELIST)),
            banned=_t('analysis.text.list_separator').join(sorted(DANGEROUS_CALL_PATHS)[:16]) + _t('script.script_codegen.etc'),
        )
        user = _USER_TEMPLATE.format(
            task_summary=spec.get("task_summary", ""),
            steps="\n".join(f"  {i}. {s}" for i, s in
                            enumerate(spec.get("steps", []), 1)) or _t('script.script_codegen.none'),
            input_spec=plan.get("input_spec", _t('script.script_codegen.argparse_positional_argument_sys_argv_fallback')),
            output_spec=plan.get("output_spec", _t('script.script_codegen.write_to_the_output_directory')),
            output_files=_t('analysis.text.list_separator').join(spec.get("output_files", [])) or _t('script.script_codegen.unspecified'),
            impl_steps="\n".join(f"  {i}. {s}" for i, s in
                                 enumerate(plan.get("impl_steps", []), 1)) or _t('script.script_codegen.none'),
            error_handling="\n".join(f"  - {e}" for e in
                                     plan.get("error_handling", [])) or _t('script.script_codegen.none'),
            deps=_t('analysis.text.list_separator').join(plan.get("deps", spec.get("deps", []))),
            # ★ ID 列 dtype 指令（2026-08-03 真机暴露：裸 read_excel 会把
            #   身份证号/前导零编号静默写坏，见 id_columns.py 的模块说明）
            id_directive=dtype_directive(detect_id_columns(profile)),
            retry_block=retry_block,
        )

        # ★ 上游抖动先当场重试（指数退避），不要让它变成"下一轮 codegen"——
        #   后者会消耗 code_retry 预算、还可能触发 skill 重生成，
        #   而问题根本不在 skill 也不在代码里。
        code, err = call_llm_with_retry(
            lambda: _stream_code(llm, system, user, writer),
            stage="script_codegen", writer=writer)

        if err is not None:
            e = err
            logger.error(f"script_codegen 失败: {e}")
            # ★★ 服务故障与"代码写错了"必须分开（2026-08-06 真机）：
            #   服务挂了时一行代码都没生成，把空代码交给 static_review 会被判成
            #   syntax 错误，于是流程去"修"一个不存在的代码问题 ——
            #   重试、重生成 skill、全局迭代耗尽，最后什么都没产出，
            #   而报给用户的原因（语法不通过）是错的。
            #   这与 sandbox_verify 的环境故障硬终止是同一个判断（见 after_verify_router）：
            #   不是脚本的问题就不要拿脚本去顶。
            if is_transient_api_error(e):
                reason = (_t('script.script_codegen.the_code_generation_service_is_temporarily_unavailable_still_failing', v1=LLM_MAX_RETRY, v2=str(e)[:200]))
                writer({"type": "error", "message": _t('script.script_codegen.task_stopped_v', v1=reason)})
                return {"script_code": "", "blocked": True, "block_reason": reason}
            # 非瞬时故障（提示词过长、鉴权失败、模型不存在…）：这类重试也没用，
            # 同样如实终止 —— 交给 static_review 判"语法错误"只会掩盖真实原因。
            reason = _t('script.script_codegen.code_generation_failed_not_a_network_issue_v', v1=str(e)[:200])
            writer({"type": "error", "message": _t('script.script_codegen.task_stopped_v', v1=reason)})
            return {"script_code": "", "blocked": True, "block_reason": reason}

        logger.info(f"script_codegen 完成（{len(code)} 字符）")

        out = {"script_code": code}
        if is_retry:
            out["code_retry"] = state.get("code_retry", 0) + 1
        # 新一版代码出来了，上一版的失败信息必须清掉 ——
        # 否则 static_review 通过后，残留的 verify_error 会让 _format_failures
        # 在下一轮误以为还有未修的问题，且 skill 重生成的触发判断也会被污染。
        out.update({"static_errors": [], "verify_error": ""})
        return out

    return script_codegen_node


def _stream_code(llm, system: str, user: str, writer) -> str:
    """流式跑 LLM 收集代码（对齐 train_codegen._stream_agent_code 的事件形态）。

    事件用 code_token / code_done（已在 _CUSTOM_SSE_EVENTS 白名单里，前端复用现成处理）。
    """
    code = ""
    for chunk in llm.stream([SystemMessage(content=system), HumanMessage(content=user)]):
        piece = chunk.content if isinstance(chunk, AIMessageChunk) else ""
        if piece:
            code += piece
            writer({"type": "code_token", "stage": "script", "content": piece})
    writer({"type": "code_done", "stage": "script"})
    # strip_code_fences：提取代码块 + dedent + 全角标点兜底（五轮真机 bug 的单一事实源）
    return strip_code_fences(code)
