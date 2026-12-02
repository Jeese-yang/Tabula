"""组装 SKILL.md —— LLM 只写说明文字，示例由代码从试调实录渲染。

为什么不让 LLM 直接写整份 md：示例必须是实录（方案 2.3）。让 LLM 抄示例，
它会"顺手改得更好看"（改参数、补字段），校验就会挂；而且 md 结构一乱，
deepagents 的 frontmatter 解析会静默跳过整个 skill。同 chart_insights：LLM 出文字，代码出结构。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.infra.skill_contracts import heading

import json

from .models import skill_dir_name
from .places import has_tokens

_RISK_LABEL = {
    "read": _t('mcpstudio.skill_build.read_only'),
    "read_guess": _t('mcpstudio.skill_build.read_only_inferred_from_the_name_not_declared_by_the_server'),
    "write": _t('mcpstudio.skill_build.has_side_effects_user_approval_required_for_every_call'),
    "unknown": _t('mcpstudio.skill_build.read_write_risk_is_unknown_user_approval_required_for_every_call'),
}


def _fm_str(s: str) -> str:
    # frontmatter 里一律用 JSON 字符串（合法 YAML），免得冒号、引号把 YAML 弄坏
    return json.dumps(" ".join(str(s or "").split()), ensure_ascii=False)


def build_skill_md(server: str, entry: dict, tools: list[dict], prose: dict | None) -> str:
    prose = prose if isinstance(prose, dict) else {}
    notes = prose.get("tool_notes") if isinstance(prose.get("tool_notes"), dict) else {}
    desc = str(prose.get("description") or "").strip()
    if not desc:
        names = ", ".join(t["name"] for t in tools[:6])
        desc = _t('mcpstudio.skill_build.instructions_for_mcp_server_providing_tools', p0=server, p1=len(tools), p2=names)
    desc = desc[:1000]
    when = str(prose.get("when_to_use") or "").strip()
    cautions = [str(c).strip() for c in (prose.get("cautions") or []) if str(c).strip()]

    out = ["---", f"name: {skill_dir_name(server)}", f"description: {_fm_str(desc)}", "---", ""]
    out += [f"# MCP：{server}", ""]
    if entry.get("transport") == "stdio":
        out.append(_t('mcpstudio.skill_build.local_process', p0=entry.get('command', ''), p1=' '.join(map(str, entry.get('args') or []))))
        if has_tokens(entry.get("args") or []):
            out += ["", _t('mcpstudio.skill_build.are_path_placeholders_expanded_on_each_computer_at_startup_to_the_user_s_desktop_docu')]
    else:
        out.append(_t('mcpstudio.skill_build.remote_address', p0=entry.get('url', ''), p1=entry.get('transport')))
    out += ["", _t('mcpstudio.skill_build.prefix_tool_names_with_the_server_name_when_calling') + server + _t('mcpstudio.skill_build.tool_name'), ""]
    if when:
        out += [heading("when_to_use"), "", when, ""]

    out += [_t('mcpstudio.skill_build.tools'), ""]
    for t in tools:
        tr = t.get("trial") or {}
        state = _t('mcpstudio.skill_build.trial_succeeded') if tr.get("ok") is True else (
            _t('mcpstudio.skill_build.trial_failed') if tr.get("tried") else _t('mcpstudio.skill_build.not_tested'))
        out.append(f"### {t['name']}")
        out.append("")
        out.append(_t('mcpstudio.skill_build.risk', p0=_RISK_LABEL.get(t['risk'], t['risk']), p1=state))
        if t.get("required"):
            out.append(_t('mcpstudio.skill_build.required_arguments', p0=', '.join(t['required'])))
        if t.get("description"):
            out.append(_t('mcpstudio.skill_build.description_original_server_text', p0=' '.join(t['description'].split())[:300]))
        note = str(notes.get(t["name"]) or "").strip()
        if note:
            out.append(_t('mcpstudio.skill_build.usage_tip', p0=note[:300]))
        out.append("")

    ok_tools = [t for t in tools if (t.get("trial") or {}).get("ok") is True]
    if ok_tools:
        out += [_t('mcpstudio.skill_build.call_examples_actual_trials_recorded_during_registration'), ""]
        for t in ok_tools:
            tr = t["trial"]
            out.append(f"{t['name']}（{tr.get('latency_ms', 0)}ms）：")
            out.append("")
            out.append("```json")
            out.append(json.dumps({"tool": t["name"], "args": tr.get("args") or {}}, ensure_ascii=False))
            out.append("```")
            out.append("")
            out.append(_t('mcpstudio.skill_build.result_summary'))
            out.append("")
            out.append("```text")
            out.append((tr.get("result_digest") or "").replace("```", "ˋˋˋ"))
            out.append("```")
            out.append("")

    bad = [t for t in tools if (t.get("trial") or {}).get("ok") is not True]
    if bad:
        out += [heading("unverified"), "",
                _t('mcpstudio.skill_build.these_tools_were_not_successfully_tested_during_registration_or_were_skipped_for_safe'), ""]
        for t in bad:
            tr = t.get("trial") or {}
            why = tr.get("error") or tr.get("skip_reason") or _t('mcpstudio.skill_build.not_tested_377')
            out.append(f"- {t['name']}：{' '.join(str(why).split())[:200]}")
        out.append("")

    if cautions:
        out += [_t('mcpstudio.skill_build.cautions'), ""] + [f"- {c[:300]}" for c in cautions[:8]] + [""]
    return "\n".join(out)
