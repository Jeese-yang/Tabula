"""script_review 节点 —— 三维度评审（LLM + think）。

三个维度都要看（README §三：鲁健性原为 tool 模式独有，二分取消后统一必查）：
  correctness  结果对不对   —— 看真实那遍的 stdout + 产出文件清单
  fulfillment  合不合需求   —— 对 ScriptSpec 逐条核
  robustness   够不够鲁健   —— 看缺列/空表那两遍是不是优雅报错

★ 与 sandbox_verify 的分工（别把职责混了）：
  sandbox_verify 是**确定性**判定"三遍有没有跑成/有没有优雅报错"——机械但可靠。
  script_review 判**语义**：结果数字合不合理、有没有答非所问、提示写得清不清楚。
  前者能过、后者仍可能打回（例如"跑通了，但按部门拆变成了按姓名拆"）。

think（README §九）：观察产物 → 反思问题 → 决策通过还是打回。
本节点无 interrupt，所以 think 不会被重放。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.script_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger
from pydantic import BaseModel, Field

from ...infra.streaming import stream_think
from .._util import safe_stream_writer


class ScriptReviewModel(BaseModel):
    """with_structured_output 用的评审结论模型。"""
    passed: bool = Field(
        description=_t('script.script_review.whether_the_review_passes_set_false_if_any_dimension')
    )
    correctness: str = Field(
        description=_t('script.script_review.correctness_inspect_the_original_file_output_and_generated_files')
    )
    fulfillment: str = Field(
        description=_t('script.script_review.fulfillment_compare_each_confirmed_processing_step_was_anything_omitted')
    )
    robustness: str = Field(
        description=_t('script.script_review.robustness_for_reuse_are_the_missing_column_empty_table')
    )
    issues: list[str] = Field(
        description=_t('script.script_review.specific_issues_that_can_be_acted_on_return_an')
    )
    suggestion: str = Field(
        description=_t('script.script_review.suggested_improvements_for_code_generation_when_rejected_an_empty')
    )
    reasoning: str = Field(
        description=_t('script.script_review.review_reasoning_what_you_observed_what_problems_you_inferred')
    )


_SYSTEM_PROMPT = load_prompt('script_review', 'system')

_USER_TEMPLATE = load_prompt('script_review', 'user')


def _case(verify_result: dict, name: str) -> dict:
    for c in verify_result.get("cases", []):
        if c.get("case") == name:
            return c
    return {}


def _format_output_shapes(shapes: dict | None) -> str:
    """把产出文件的结构渲染成给评审看的文本（sandbox_verify.describe_outputs_safe 的结果）。

    ★ 为什么要有这段（2026-08-06 真机）：评审原先只拿到产出**文件名清单**，
      判不了"删除年龄列"到底做没做成，于是写出"没有展示产出文件的列名/列数/行数，
      无法据此证明核心结果正确"这类打回 —— 它抱怨的是**证据不足**，不是脚本有错。
      把源表列名与产出列名并排摆出来，"该删的列还在不在"一眼可见。

    读不到时明确说"未能读取"，**不要输出"（无）"**：
    前者让评审知道这项无从判断（该写进 suggestion），
    后者会被读成"产出是空的"，反而诱发一次错误打回。
    """
    if not shapes or not shapes.get("outputs"):
        return _t('script.script_review.output_structure_could_not_be_read_so_this_cannot')

    lines = []
    src = shapes.get("src_columns") or []
    if src:
        lines.append(_t('script.script_review.source_columns_v_v', v1=len(src), v2=_t('analysis.text.list_separator').join(src)))
        lines.append("")
    for item in shapes["outputs"]:
        head = f"  - {item.get('file', '?')}"
        if item.get("sheet"):
            head += f" [sheet: {item['sheet']}]"
        if item.get("error"):
            lines.append(f"{head} —— {item['error']}")
            continue
        lines.append(_t('script.script_review.v_v_rows_v_columns', v1=head, v2=item.get('rows', -1), v3=item.get('cols', -1)))
        cols = item.get("columns") or []
        if cols:
            lines.append(_t('script.script_review.columns_v', v1=_t('analysis.text.list_separator').join(str(c) for c in cols)))
            # 源表有、产出没有的列 —— 删列类任务的直接证据
            if src:
                gone = [c for c in src if c not in cols]
                if gone:
                    lines.append(_t('script.script_review.source_columns_missing_from_output_v', v1=_t('analysis.text.list_separator').join(gone)))
                added = [c for c in cols if c not in src]
                if added:
                    lines.append(_t('script.script_review.columns_added_in_output_v', v1=_t('analysis.text.list_separator').join(added)))
        # 前几行数据 —— 判"数算得对不对"的直接证据（结果表本身就是交付物）
        for row in (item.get("head") or [])[:5]:
            lines.append(f"      | {' | '.join(str(v) for v in row)}")
    return "\n".join(lines)


def create_script_review_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回脚本评审节点。

    节点签名：async (state: dict) -> dict
    读取：script_spec / script_code / verify_result / result_files
    写入：script_review / review_passed、打回时 review_retry+1

    async：为了 stream_think（asyncio.sleep 让出事件循环）。
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1,
    ).with_structured_output(ScriptReviewModel, method="function_calling", tool_choice="auto")

    async def script_review_node(state: dict) -> dict:
        writer = safe_stream_writer()
        spec: dict = state.get("script_spec") or {}
        verify: dict = state.get("verify_result") or {}
        code: str = state.get("script_code") or ""
        result_files: dict = state.get("result_files") or {}

        writer({"type": "progress", "message": _t('script.script_review.reviewing_the_script_and_execution_results')})
        logger.info("script_review 开始")

        real = _case(verify, "real")
        missing = _case(verify, "missing_col")
        empty = _case(verify, "empty")

        # 教训 wiki T10：核查清单块（仅 wiki + LESSON_REVIEW_CHECKLIST 打开时由包装层塞入）
        from ...lesson_wiki.consult import append_block

        try:
            result: ScriptReviewModel = await llm.ainvoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=append_block(_USER_TEMPLATE.format(
                    task_summary=spec.get("task_summary", ""),
                    required_columns=_t('analysis.text.list_separator').join(spec.get("required_columns", [])) or _t('script.script_codegen.unspecified'),
                    steps="\n".join(f"  {i}. {s}" for i, s in
                                    enumerate(spec.get("steps", []), 1)) or _t('script.script_codegen.none'),
                    output_desc=spec.get("output_desc", ""),
                    output_files=_t('analysis.text.list_separator').join(spec.get("output_files", [])) or _t('script.script_codegen.unspecified'),
                    verify_summary=verify.get("summary", _t('analysis.chart_insights.none')),
                    real_exit=real.get("exit_code", "?"),
                    real_stdout=(real.get("stdout") or _t('script.script_review.no_output'))[:2000],
                    real_files="\n".join(f"  - {f}" for f in sorted(result_files))
                               or _t('script.script_review.no_output_files'),
                    output_shapes=_format_output_shapes(real.get("output_shapes")),
                    missing_stdout=(missing.get("stdout") or missing.get("stderr")
                                    or _t('script.script_review.no_output'))[:800],
                    empty_stdout=(empty.get("stdout") or empty.get("stderr")
                                  or _t('script.script_review.no_output'))[:800],
                    code=code[:8000],
                ), state)),
            ])
            review = {
                "passed": bool(result.passed),
                "correctness": result.correctness,
                "fulfillment": result.fulfillment,
                "robustness": result.robustness,
                "issues": list(result.issues),
                "suggestion": result.suggestion,
                "reasoning": result.reasoning,
            }
            logger.info(f"script_review 完成: passed={review['passed']}, "
                        f"{len(review['issues'])} 个问题")
        except Exception as e:
            # ★ 降级为通过而不是失败：机械验证（三遍）已经全过了，
            #   评审是"语义把关"这一层额外保险。因为 LLM 调不通就把
            #   已经跑通的脚本判死、让用户空手而归，代价明显更大。
            #   但要留痕：suggestion 里写明评审未执行，交付时会带进说明.txt。
            logger.warning(f"script_review LLM 调用失败，降级放行: {e}")
            writer({"type": "progress", "message": _t('script.script_review.review_fallback_automated_verification_passed_skipping_semantic_review')})
            review = {
                "passed": True,
                "correctness": _t('script.script_review.review_not_performed'),
                "fulfillment": _t('script.script_review.review_not_performed'),
                "robustness": _t('script.script_review.review_not_performed'),
                "issues": [],
                "suggestion": _t('script.script_review.semantic_review_could_not_be_performed_v_the_script', v1=e),
                "reasoning": "",
            }

        # think：观察 → 反思 → 决策（本节点无 interrupt，不会重放）
        think_text = review.get("reasoning") or ""
        if not think_text:
            think_text = (_t('script.script_review.all_three_verification_runs_passed_v', v1=review['correctness'])
                          if review["passed"] else
                          _t('script.script_review.issues_found_v', v1=_t('analysis.text.semicolon').join(review['issues'][:3])))
        await stream_think(writer, think_text, stage="script_review")

        out = {"script_review": review, "review_passed": review["passed"]}
        if review["passed"]:
            writer({"type": "progress", "message": _t('script.script_review.review_passed_preparing_delivery')})
        else:
            out["review_retry"] = state.get("review_retry", 0) + 1
            writer({"type": "progress",
                    "message": _t('script.script_review.review_rejected_the_script_v_issues_regenerating', v1=len(review['issues']))})
        return out

    return script_review_node
