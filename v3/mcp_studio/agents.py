"""验证图里的两个 LLM 步骤：编试调入参（plan_trials）、写 skill 说明文字（skill_prose）。

DeepSeek / 千问：with_structured_output 必须 method=function_calling + tool_choice=auto。
返回 None / 抛异常都不放行成"成功"：planner 返回 None → 有参工具标"规划没有完成"；
prose 返回 None → skill 用代码兜底的描述，并在结果里记 prose_ok=False。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.mcp_studio.prompts import load_prompt

import json
from pathlib import Path
from langchain_openai import ChatOpenAI
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from .places import expand_args, has_tokens


class TrialArg(BaseModel):
    tool: str = Field(description=_t('mcpstudio.agents.tool_name_from_the_supplied_list'))
    args_json: str = Field(description=_t('mcpstudio.agents.trial_arguments_as_a_json_object_string_conforming_to_the_tool_inputschema'))


class TrialPlan(BaseModel):
    trials: list[TrialArg] = Field(default_factory=list,
                                   description=_t('mcpstudio.agents.one_item_per_tool_omit_tools_for_which_valid_arguments_cannot_be_constructed'))

    @field_validator("trials", mode="before")
    @classmethod
    def _coerce(cls, v):
        # LLM 偶尔把列表包成 JSON 字符串返回（review_verdict_str_list_bug 同坑）
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                return []
        return v if isinstance(v, list) else []


class SkillProse(BaseModel):
    description: str = Field(description=_t('mcpstudio.agents.one_sentence_describing_what_this_mcp_server_does_and_when_to_use_it_at_most_200_char'))
    when_to_use: str = Field(default="", description=_t('mcpstudio.agents.when_to_use_it_in_2_4_sentences'))
    tool_notes: dict[str, str] = Field(default_factory=dict,
                                       description=_t('mcpstudio.agents.tool_name_to_one_short_usage_tip_at_most_40_characters_argument_values_and_common_pit'))
    cautions: list[str] = Field(default_factory=list, description=_t('mcpstudio.agents.at_most_5_cautions'))

    @field_validator("tool_notes", mode="before")
    @classmethod
    def _notes(cls, v):
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                return {}
        if isinstance(v, list):  # [{"tool":..,"note":..}] 形态
            return {str(i.get("tool") or i.get("name")): str(i.get("note") or i.get("tip") or "")
                    for i in v if isinstance(i, dict)}
        return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}

    @field_validator("cautions", mode="before")
    @classmethod
    def _cautions(cls, v):
        if isinstance(v, str):
            return [s.strip(" -•\t") for s in v.splitlines() if s.strip(" -•\t")]
        return v if isinstance(v, list) else []


_PLAN_PROMPT = load_prompt('agents', 'plan')

_PROSE_PROMPT = load_prompt('agents', 'prose')


def _launch(entry: dict, *, expanded: bool = True) -> str:
    """expanded=True 给编参用（要真实路径）；False 给写 skill 用 ——
    skill 会随安装包到客户机，不能写死这台机器的目录。"""
    if entry.get("transport") == "stdio":
        args = entry.get("args") or []
        if expanded or not has_tokens(args):
            return _t('mcpstudio.agents.local_process', p0=entry.get('command'), p1=' '.join(expand_args(args)))
        return (_t('mcpstudio.agents.local_process_are_placeholders_expanded_at_runtime_to_the_user_s_desktop_documents_do', p0=entry.get('command'), p1=' '.join(map(str, args))))
    return f"{entry.get('transport')} {entry.get('url')}"


def _llm(base_url: str, api_key: str, model: str) -> ChatOpenAI:
    return ChatOpenAI(base_url=base_url or None, api_key=api_key, model=model or "gpt-4.1",
                      temperature=0, timeout=90, max_retries=1)


def create_planner(base_url: str, api_key: str, model: str):
    llm = _llm(base_url, api_key, model).with_structured_output(
        TrialPlan, method="function_calling", tool_choice="auto")

    async def planner(entry: dict, tools: list[dict], ok_tools: list[dict]) -> dict[str, dict] | None:
        context = "\n".join(f"- {t['name']} {json.dumps(t['trial'].get('args') or {}, ensure_ascii=False)}"
                            f" → {t['trial'].get('result_digest', '')[:600]}"
                            for t in ok_tools) or _t('analysis.chart_insights.none')
        lines = []
        for t in tools:
            ln = (f"- {t['name']}：{t['description'][:300]}\n"
                  f"  schema={json.dumps(t['input_schema'], ensure_ascii=False)[:1200]}")
            tr = t.get("trial") or {}
            if tr.get("tried") and tr.get("ok") is not True:
                ln += (_t('mcpstudio.agents.previous_failure_args_error', p0=json.dumps(tr.get('args'), ensure_ascii=False), p1=str(tr.get('error', ''))[:200]))
            lines.append(ln)
        tl = "\n".join(lines)
        res = await llm.ainvoke(_PLAN_PROMPT.format(name=entry["name"], launch=_launch(entry),
                                                    context=context, tools=tl, cwd=Path.cwd().as_posix()))
        if res is None:
            logger.warning(f"mcp plan_trials {entry['name']}: 结构化输出返回 None，有参工具本次没有被试调")
            return None
        out: dict[str, dict] = {}
        for item in res.trials:
            try:
                args = json.loads(item.args_json) if item.args_json.strip() else {}
            except json.JSONDecodeError:
                continue
            if isinstance(args, dict):
                out[item.tool] = args
        return out

    return planner


def create_prose_writer(base_url: str, api_key: str, model: str):
    llm = _llm(base_url, api_key, model).with_structured_output(
        SkillProse, method="function_calling", tool_choice="auto", include_raw=True)

    async def write(entry: dict, tools: list[dict]) -> dict | None:
        tl = []
        for t in tools:
            tr = t.get("trial") or {}
            r = (_t('mcpstudio.agents.succeeded') + tr.get("result_digest", "")[:300]) if tr.get("ok") else (
                _t('mcpstudio.agents.failed') + str(tr.get("error", ""))[:200] if tr.get("tried") else
                _t('mcpstudio.agents.not_tested') + str(tr.get("skip_reason", "")))
            tl.append(f"- {t['name']}（{t['risk']}）：{t['description'][:300]}\n  {r}")
        prompt = _PROSE_PROMPT.format(name=entry["name"], launch=_launch(entry, expanded=False), tools="\n".join(tl))
        # 工具多时 tool_notes 很长，tool call 偶尔被截断 → parsed=None。记下原因，重试一次。
        for attempt in range(2):
            try:
                res = await llm.ainvoke(prompt)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"mcp skill_prose {entry['name']} 第{attempt + 1}次: LLM 调用失败：{e}")
                continue
            parsed = res.get("parsed") if isinstance(res, dict) else None
            if parsed is not None:
                return parsed.model_dump()
            raw = res.get("raw") if isinstance(res, dict) else None
            why = res.get("parsing_error") if isinstance(res, dict) else None
            finish = (getattr(raw, "response_metadata", None) or {}).get("finish_reason")
            invalid = getattr(raw, "invalid_tool_calls", None)
            logger.warning(f"mcp skill_prose {entry['name']} 第{attempt + 1}次: 结构化输出为空"
                           f"（finish_reason={finish}, parsing_error={why}, "
                           f"invalid_tool_calls={str(invalid)[:200]}）")
        logger.warning(f"mcp skill_prose {entry['name']}: 两次都没拿到，说明文字用兜底")
        return None

    return write
