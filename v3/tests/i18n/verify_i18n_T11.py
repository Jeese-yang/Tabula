"""T11 双语契约离线验收；每种语言在临时目录和独立进程运行。"""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

V3 = Path(__file__).resolve().parents[2]


def english_contracts(text):
    """旧阶段验收迁移：同一协议身份应在英文提示词中出现英文拼写。"""
    from v3.infra.skill_contracts import SECTIONS, MARKERS
    for zh, en in SECTIONS.values():
        text = text.replace('## ' + zh, '## ' + en)
    for zh, en in MARKERS.values():
        text = text.replace('# ' + zh + ':', '# ' + en + ':')
    return text


def child():
    import dotenv
    dotenv.load_dotenv = lambda *a, **kw: False
    import socket
    socket.socket.connect = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('offline only'))
    from v3.infra import skill_contracts as c
    from v3.infra.i18n import get_lang
    from v3.tools.chart_evidence import parse_chart_comment
    from v3.tools.skill_dry_run import extract_referenced_columns
    from v3.tools.skill_merge import check_structure
    from v3.agents.skill_gen_agent import _validate_skill_md
    from v3.ann_agents.agents.skill_rewrite import _lightweight_validate
    from v3.script_agents.agents.script_skill_gen import _validate
    from v3.mcp_studio.skill_build import build_skill_md
    from v3.mcp_studio.skill_check import check_skill
    checks = 0

    def check(name, ok):
        nonlocal checks
        assert ok, name
        checks += 1

    lang = get_lang()
    for key, names in c.SECTIONS.items():
        for i, source in enumerate(('zh', 'en')):
            md = c.heading(key, source) + ' (detail)\nbody\n'
            check('identity ' + key, c.sections(md)[0].identity == key)
            check('localize ' + key, c.localize_headings(md).startswith(c.heading(key)))
            check('idempotence ' + key, c.localize_headings(c.localize_headings(md)) == c.localize_headings(md))
        check('token ' + key, c.expand_contracts('[[contract:' + key + ']]') == c.heading(key))
    for fence in ('```', '~~~~'):
        fake = fence + '\n# title\n## Description\n## Examples\n## Constraints\n' + fence
        check('fenced titles rejected', len(c.missing_sections(fake, ('description', 'examples', 'constraints'), title=True)) == 4)
    check('inline titles rejected', bool(c.missing_sections('text ## Description', ('description',))))
    check('prefix impostor rejected', bool(c.missing_sections('## DescriptionExtra', ('description',))))
    check('closing hash requires separator', bool(c.missing_sections('## Description#', ('description',))))
    check('wrong heading level rejected', bool(c.missing_sections('### Description', ('description',))))
    check('CRLF and closing hashes', not c.missing_sections('## Description ###\r\n', ('description',)))
    check('unknown section preserved', c.localize_headings('## Custom\nbody') == '## Custom\nbody')
    check('body and code untouched', c.localize_headings('## 描述\n描述\n```python\n## 描述\n```').endswith('描述\n```python\n## 描述\n```'))
    check('mixed merge', check_structure('## 描述\n## 参考案例（A）', '## Description\n## Examples (B)')[0])
    check('unknown loss rejected', not check_structure('## Custom', '## Description')[0])
    check('lost constraint rejected', not check_structure('## Constraints', '## Output')[0])
    check('fenced merge rejected', not check_structure('## Constraints', '```\n## Constraints\n```')[0])
    # 实际合并写入/快照/回滚链路；资格和代码执行分别已有独立验收，此处隔离它们。
    from v3.tools import skill_merge as merge, skill_trials, skill_dry_run
    root = Path(tempfile.mkdtemp(prefix='i18n_T11_merge_'))
    (root / 'en').mkdir()
    target = root / ('en' if lang == 'en' else '') / 'viz_fixture.md'
    base = '# fixture\n' + '\n'.join(c.heading(k) for k in ('description','examples','constraints'))
    target.write_text(base, encoding='utf-8')
    variant = root / 'variant.md'
    other = 'en' if lang == 'zh' else 'zh'
    draft = '# fixture\n' + '\n'.join(c.heading(k, other) for k in ('description','examples','constraints')) + '\n```python\nprint("fixture")\n```'
    variant.write_text(draft, encoding='utf-8')
    eligibility = {'eligible':True,'base':'viz_fixture','qualified':[1,2]}
    with patch.object(merge, 'SKILLS_DIR', root), patch.object(merge, '_find_variant_file', return_value=variant), patch.object(skill_trials, 'merge_eligibility', return_value=eligibility), patch.object(skill_dry_run, 'dry_run_skill_code', return_value=(True,'')):
        check('merge dry does not write', not merge.merge_variant('variant', dry=True)['merged'] and target.read_text(encoding='utf-8') == base and not merge.snapshot_path('viz_fixture').exists())
        check('cross-language actual merge', merge.merge_variant('variant')['merged'])
        check('merge writes current language', c.heading('examples') in target.read_text(encoding='utf-8') and c.heading('examples',other) not in target.read_text(encoding='utf-8'))
        check('merge keeps code', 'print("fixture")' in target.read_text(encoding='utf-8'))
        check('snapshot unchanged', merge.snapshot_path('viz_fixture').read_text(encoding='utf-8') == base)
        check('rollback works', merge.rollback('viz_fixture')['ok'] and target.read_text(encoding='utf-8') == base)
    profile = {'columns': [{'name': s} for s in ('region', 'amount', 'balance', 'area')]}
    for source in ('zh', 'en'):
        prefix = c.marker('columns', source)
        for metadata in ('策略', '图表类型', '方案', 'strategy', 'chart_type', 'chart type', 'plan', 'barmode', 'Strategy'):
            code = f'{prefix} category=region, value=amount, {metadata}=area'
            parsed = parse_chart_comment(code, profile)
            check('metadata excluded ' + metadata, parsed['columns'] == ['region', 'amount'] and list(parsed['params'].values()) == ['area'])
            check('dryrun excludes metadata ' + metadata, extract_referenced_columns(code) == ['region', 'amount'])
        code = c.marker('plan', source) + ' scatter (amount vs balance, color region)'
        check('free plan', parse_chart_comment(code, profile)['columns'] == ['amount', 'balance', 'region'])
        check('hierarchy', parse_chart_comment(prefix + ' hierarchy=[region, amount], value=balance', profile)['columns'] == ['region', 'amount', 'balance'])
        check('hallucination excluded', parse_chart_comment(prefix + ' value=missing', profile)['unknown_values'] == ['missing'])
    check('English case/fullwidth colon', parse_chart_comment('# SELECTED COLUMNS：value=amount', profile)['columns'] == ['amount'])

    # 实际英文基座仅在内存转换，T12 未完成也可验新契约；代码执行仍走真实 dry_run。
    for base_lang in ('zh', 'en'):
        root = Path(os.environ['SKILLS_DIR']) / ('en' if base_lang == 'en' else '')
        for p in sorted(root.glob('viz_*.md')):
            original = p.read_text(encoding='utf-8')
            errors = _validate_skill_md(original, p.stem)
            check('original viz gate ' + str(p), not errors)
            normalized = c.localize_headings(original)
            check('localized viz gate ' + str(p), not _validate_skill_md(normalized, p.stem))
            check('base merge parity ' + str(p), check_structure(original, normalized)[0])
        for p in sorted((root / 'ml').rglob('*.md')):
            if p.stem.startswith(('ann_', 'linear_', 'random_forest_')):
                md = c.localize_headings(p.read_text(encoding='utf-8'))
                check('ML headings ' + p.stem, not c.missing_sections(md, ('description','examples','constraints','output')))
        md = c.localize_headings((root / 'script_excel_tool.md').read_text(encoding='utf-8'))
        check('script base headings', not c.missing_sections(md, ('description','examples','constraints','output')))
    for source in ('zh', 'en'):
        md = '\n'.join(c.heading(k, source) for k in ('description','examples','constraints','output'))
        check('ML real validator', not _lightweight_validate(md + '\n```python\njoblib.dump(model, "model.joblib")\n```', sklearn_model=True))
        code = 'import argparse, sys\nif __name__ == "__main__":\n    print(sys.argv)\n    sys.exit(0)\n'
        check('script real validator', not _validate(md + '\n```python\n' + code + '```'))

    tool = {'name':'probe', 'risk':'read', 'required':[], 'description':'', 'input_schema':{'type':'object'}, 'trial':{'ok':False}}
    md = build_skill_md('fixture', {'transport':'stdio','command':'fixture'}, [tool], {'when_to_use':'Use the tool'})
    check('MCP producer language', c.heading('unverified') in md and c.heading('when_to_use') in md)
    check('MCP own gate', not check_skill(md, 'fixture', [tool]))
    for source in ('zh', 'en'):
        legacy = md.replace(c.heading('unverified'), c.heading('unverified', source))
        check('MCP historical gate', not check_skill(legacy, 'fixture', [tool]))
    check('MCP missing section rejected', bool(check_skill(md[:md.index(c.heading('unverified'))], 'fixture', [tool])))
    fake = md.replace(c.heading('unverified'), '```text\n' + c.heading('unverified')) + '\n```'
    check('MCP fenced heading rejected', bool(check_skill(fake, 'fixture', [tool])))
    check('MCP heading boundary', c.section_body('## Unverified tools\n### probe\ndetails\n## Cautions\nother', 'unverified').strip() == '### probe\ndetails')

    from types import SimpleNamespace
    from v3.viz_studio.agents import gen_agents
    supplied = '# fixture\n' + c.heading('description', other) + '\nbody'
    class FakeModel:
        def __init__(self, **kwargs):
            pass
        def invoke(self, messages):
            check('model prompt current language', c.heading('description') in messages[0].content)
            return SimpleNamespace(content=supplied)
    with patch.object(gen_agents, 'ChatOpenAI', FakeModel), patch.object(gen_agents, 'format_chart_catalog', return_value='fixture'), patch.object(gen_agents, 'safe_stream_writer', return_value=lambda event: None):
        result = gen_agents.create_write_node('fixture', 'dummy')({'mode':'skeleton'})
        check('actual producer normalizes legacy model response', result['draft_md'] == c.localize_headings(supplied))

    for area in ('analysis_agents','ann_agents','script_agents','viz_studio'):
        module = importlib.import_module(f'v3.{area}.prompts')
        for p in (V3 / area / 'prompts' / lang).glob('*.md'):
            for part in re.findall(r'<!-- prompt:([a-z_]+) -->\n', p.read_text(encoding='utf-8')):
                prompt = module.load_prompt(p.stem, part)
                check('resolved prompt ' + str(p) + part, '[[contract:' not in prompt)
                if lang == 'en':
                    check('no Chinese contracts ' + str(p) + part, not any('## ' + names[0] in prompt for names in c.SECTIONS.values()))
        # 资源回退也必须使用当前 APP_LANG 的契约。
        temp = Path(tempfile.mkdtemp())
        (temp / 'zh').mkdir()
        (temp / 'zh' / 'fixture.md').write_text('<!-- prompt:system -->\n[[contract:description]]', encoding='utf-8')
        with patch.object(module, 'PROMPT_DIR', temp):
            check('fallback current contract', module.load_prompt('fixture') == c.heading('description'))
    print(f'{lang}: {checks} PASS / 0 FAIL')


def main():
    if '--child' in sys.argv:
        child()
        return
    from v3.tests.i18n.verify_i18n_T10 import clean_env
    for lang in ('zh', 'en'):
        with tempfile.TemporaryDirectory(prefix='i18n_T11_') as temp:
            root = Path(temp)
            shutil.copytree(V3 / 'skills', root / 'skills', ignore=shutil.ignore_patterns('generated','mcp','previews','_registry.json','_trials.json'))
            env = clean_env()
            env.update(APP_LANG=lang, SKILLS_DIR=str(root/'skills'), MEMORY_DIR=str(root/'memory'), PYTHONPATH=str(V3.parent))
            run = subprocess.run([sys.executable, '-B', '-m', 'v3.tests.i18n.verify_i18n_T11', '--child'], cwd=root, env=env, text=True, encoding='utf-8', capture_output=True)
            if run.returncode:
                print(run.stdout + run.stderr)
                raise SystemExit(run.returncode)
            print(run.stdout.strip().splitlines()[-1])


if __name__ == '__main__':
    main()
