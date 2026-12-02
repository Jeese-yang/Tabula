"""SKILL.md 确定性校验 —— 方案 4 的 skill_validate，也被激活闸复用。

校验什么：
  1. frontmatter 合法，name = mcp-<server>（deepagents 要求与目录同名），description 非空
  2. 每个工具都被提到（按工具名字面出现）
  3. 「调用示例」里的每个 json 块：tool 存在、args 过 inputSchema、
     且 (tool, args) 必须是一次 **成功** 试调的实录 —— skill 里不能出现没调通过的示例
  4. 没试调成功的工具，正文里要出现在「未验证」一节

只报问题清单，不改写正文。返回空列表 = 通过。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.infra.skill_contracts import section_body

import json
import re

import yaml

from .models import skill_dir_name
from .probe import schema_error

_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
# 示例块约定：```json 里放 {"tool": ..., "args": {...}}
_JSON_BLOCK_RE = re.compile(r"```json\s*\n(.*?)\n```", re.S)


def _canon(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def check_skill(md: str, server: str, tools: list[dict]) -> list[str]:
    errs: list[str] = []
    md = (md or "").replace("\r\n", "\n")
    m = _FM_RE.match(md)
    if not m:
        return [_t('mcpstudio.skill_check.missing_yaml_frontmatter_the_opening_block')]
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        return [_t('mcpstudio.skill_check.frontmatter_is_not_valid_yaml', p0=e)]
    if not isinstance(fm, dict):
        return [_t('mcpstudio.skill_check.frontmatter_is_not_a_key_value_mapping')]
    want = skill_dir_name(server)
    if fm.get("name") != want:
        errs.append(_t('mcpstudio.skill_check.frontmatter_name_must_be_got', p0=want, p1=fm.get('name')))
    desc = str(fm.get("description") or "").strip()
    if not desc:
        errs.append(_t('mcpstudio.skill_check.frontmatter_is_missing_description'))
    elif len(desc) > 1024:
        errs.append(_t('mcpstudio.skill_check.description_exceeds_1024_characters'))

    body = md[m.end():]
    by_name = {t["name"]: t for t in tools}
    missing = [n for n in by_name if n not in body]
    if missing:
        errs.append(_t('mcpstudio.skill_check.these_tools_are_not_mentioned_in_the_body', p0=', '.join(missing)))

    ok_trials = {(t["name"], _canon(t["trial"].get("args") or {}))
                 for t in tools if t["trial"].get("ok") is True}
    examples = 0
    for raw in _JSON_BLOCK_RE.findall(body):
        try:
            ex = json.loads(raw)
        except json.JSONDecodeError:
            errs.append(_t('mcpstudio.skill_check.example_is_not_valid_json', p0=raw[:80]))
            continue
        if not isinstance(ex, dict) or "tool" not in ex:
            continue  # 不是调用示例的 json 块（如返回值样例），不管
        examples += 1
        name, args = ex.get("tool"), ex.get("args") or {}
        if name not in by_name:
            errs.append(_t('mcpstudio.skill_check.example_refers_to_nonexistent_tool', p0=name))
            continue
        bad = schema_error(by_name[name]["input_schema"], args)
        if bad:
            errs.append(_t('mcpstudio.skill_check.example_arguments_for_violate_the_schema', p0=name, p1=bad))
        elif (name, _canon(args)) not in ok_trials:
            errs.append(_t('mcpstudio.skill_check.example_is_not_a_recorded_successful_trial', p0=name, p1=_canon(args)))
    if ok_trials and examples == 0:
        errs.append(_t('mcpstudio.skill_check.no_call_examples_at_least_one_recorded_successful_trial_is_required'))

    unverified = [n for n, t in by_name.items() if t["trial"].get("ok") is not True]
    if unverified:
        section = section_body(body, "unverified")
        if section is None:
            errs.append(_t('mcpstudio.skill_check.missing_the_unverified_tools_section_some_tools_were_not_successfully_tested'))
        else:
            lost = [n for n in unverified if n not in section]
            if lost:
                errs.append(_t('mcpstudio.skill_check.unverified_tools_section_is_missing', p0=', '.join(lost)))
    return errs
