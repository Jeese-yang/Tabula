"""T12: static English skill resources; offline synthetic examples and contract evidence.

Run: PYTHONUTF8=1 .venv/Scripts/python.exe -B -m v3.tests.i18n.verify_i18n_T12
T13 joint acceptance and the global English-resource residual scan are separate tasks.
"""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from v3.infra.skill_contracts import MARKER_RE, SECTIONS, sections, section_id

V3 = Path(__file__).resolve().parents[2]
SKILLS = V3 / 'skills'
CJK = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U000323af]')

LANGUAGE_RULES = {
    'zh': '- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。',
    'en': '- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.',
}


def skill_baseline_bytes(path: Path, lang: str) -> bytes:
    """Validate the language rule placement and remove it for historical byte checks."""
    raw = path.read_bytes()
    text = raw.decode('utf-8')
    constraints = [s for s in sections(text) if s.identity == 'constraints']
    lines = text.splitlines()
    rule = LANGUAGE_RULES[lang]
    assert all(other not in lines for key, other in LANGUAGE_RULES.items() if key != lang), path
    assert lines.count(rule) == bool(constraints), path
    if not constraints:
        return raw

    assert len(constraints) == 1 and constraints[0].level == 2, path
    heading_end = constraints[0].end
    newline = '\r\n' if text.startswith('\r\n', heading_end) else '\n'
    start = heading_end + len(newline)
    if text.startswith(newline, start):
        start += len(newline)
    addition = rule + newline
    assert text.startswith(addition, start), path
    return (text[:start] + text[start + len(addition):]).encode('utf-8')


# Display headings are not machine contracts. Keep explicit bilingual expectations
# here so a lost/reordered heading cannot pass merely because it is now English.
DISPLAY_TITLES = {
    'ANN 分类训练 Skill': 'ANN classification training Skill',
    'ANN 回归训练 Skill': 'ANN regression training Skill',
    'ANN 训练诊断优化 Skill': 'ANN training diagnosis and optimization Skill',
    'Excel 处理脚本 Skill（基座）': 'Excel processing script Skill (base)',
    'MCP 使用规范': 'MCP usage guidelines',
    'ML 数据预处理 Skill': 'ML data preprocessing Skill',
    '仪表盘布局 Skill': 'Dashboard layout Skill',
    '可视化 Skill - 分布占比 (viz_distribution)': 'Visualization Skill - Distribution and proportions (viz_distribution)',
    '可视化 Skill - 分类对比 (viz_category)': 'Visualization Skill - Category comparison (viz_category)',
    '可视化 Skill - 分组/堆叠柱状图 (viz_grouped_bar)': 'Visualization Skill - Grouped/stacked bars (viz_grouped_bar)',
    '可视化 Skill - 子弹图': 'Visualization Skill - Bullet chart',
    '可视化 Skill - 时间趋势 (viz_trend)': 'Visualization Skill - Time trends (viz_trend)',
    '可视化 Skill - 时间面积趋势 (viz_area)': 'Visualization Skill - Area trends over time (viz_area)',
    '可视化 Skill - 柱点对照图': 'Visualization Skill - Bar and dot comparison',
    '可视化 Skill - 柱线复合图': 'Visualization Skill - Bar and line combination',
    '可视化 Skill - 树图/旭日图 (viz_treemap)': 'Visualization Skill - Treemap/sunburst (viz_treemap)',
    '可视化 Skill - 桑基图/漏斗图 (viz_sankey)': 'Visualization Skill - Sankey/funnel (viz_sankey)',
    '可视化 Skill - 气泡图': 'Visualization Skill - Bubble chart',
    '可视化 Skill - 瀑布图': 'Visualization Skill - Waterfall chart',
    '可视化 Skill - 箱线图/小提琴图 (viz_boxplot)': 'Visualization Skill - Box/violin plots (viz_boxplot)',
    '可视化 Skill - 维度关联 (viz_correlation)': 'Visualization Skill - Relationships among dimensions (viz_correlation)',
    '可视化 Skill - 雷达图': 'Visualization Skill - Radar chart',
    '数据加载 Skill': 'Data loading Skill',
    '数据清洗 Skill': 'Data cleaning Skill',
    '线性回归训练 Skill': 'Linear regression training Skill',
    '线性模型优化 Skill': 'Linear model optimization Skill',
    '统计分析 Skill': 'Statistical analysis Skill',
    '读文件': 'Read documents',
    '通用任务流程（SOP）': 'General task workflow (SOP)',
    '逻辑回归训练 Skill': 'Logistic regression training Skill',
    '随机森林优化 Skill': 'Random forest optimization Skill',
    '随机森林分类训练 Skill': 'Random forest classification training Skill',
    '随机森林回归训练 Skill': 'Random forest regression training Skill',
    '1. 欠拟合 underfit —— train 指标低 & val 指标也低（两者都不行）': '1. Underfit — low training and validation metrics (both are poor)',
    '2. 过拟合 overfit —— train 指标高 & val 指标低（gap 大）': '2. Overfit — high training and low validation metrics (large gap)',
    '3. 梯度消失 grad_vanish —— loss 几乎不降 / 梯度范数趋 0': '3. Vanishing gradients (grad_vanish) — loss barely decreases / gradient norm approaches 0',
    '4. 梯度爆炸 grad_explode —— loss 震荡 / 出现 NaN / 梯度范数暴涨': '4. Exploding gradients (grad_explode) — oscillating loss / NaNs / surging gradient norm',
    '5. 类不平衡 imbalance —— 混淆矩阵显示某类召回极低': '5. Class imbalance — confusion matrix shows very low recall for a class',
    '形状① 逐组写多个 sheet': 'Pattern 1: Write multiple sheets by group',
    '形状② 汇总成一张表': 'Pattern 2: Aggregate into one table',
    '形状③ 原表加计算列': 'Pattern 3: Add calculated columns to the source table',
    '形状④ 过滤清洗后输出': 'Pattern 4: Filter, clean, and write the result',
}
SUFFIXES = {
    '建议': 'recommended',
    '★ 选一种，不要全抄': '★ choose one; do not copy all',
    '生成前先确定，再写代码': 'decide before generating code',
    '含累计面积与标记点': 'including cumulative area and markers',
    '散点图降级方案': 'scatter plot fallback',
    '桑基图': 'Sankey chart',
    '漏斗图 — 备选': 'funnel chart — alternative',
    '热力图方案 — 必须用 select_dtypes': 'heatmap — select_dtypes required',
    '箱线图降级方案': 'box plot fallback',
    '饼图方案': 'pie chart',
    'plan 覆写，用原 skill 重训': 'overridden by the plan; retrain with the original skill',
    '这些是踩过的，不是假想': 'observed failures, not hypothetical ones',
    '如"把这些发票汇总成表"': 'e.g. "summarize these invoices in a table"',
    '线性模型最有效的手段': 'the most effective approach for linear models',
    'Nature 风格适配': 'adapted to Nature style',
    '★ 所有形状都必须遵守，违反会被判不合格': '★ required for every pattern; violations fail validation',
}
CONTRACT_BODIES = {
    '时间列=<列名>, 数值列=<列名>, 策略=<首选/降级1/降级2>': 'time=<column_name>, value=<column_name>, strategy=<preferred/fallback1/fallback2>',
    '时间列=交易时间, 数值列=交易金额, 策略=首选': 'time=transaction_time, value=transaction_amount, strategy=preferred',
    '调单银行(横轴), 交易金额(柱, 求和), 交易余额(点, 均值)': 'retrieval_bank(x axis), transaction_amount(bars, sum), transaction_balance(dots, mean)',
    '数值列=<列名>, 分类列=<列名|无>, 图表类型=<box|violin>': 'value=<column_name>, category=<column_name|none>, chart_type=<box|violin>',
    '数值列=交易金额, 分类列=调单银行, 图表类型=box': 'value=transaction_amount, category=retrieval_bank, chart_type=box',
    '交易金额(x) / 交易余额(y) / 交易金额(size) / 收付标志(color)': 'transaction_amount(x) / transaction_balance(y) / transaction_amount(size) / payment_direction(color)',
    '调单银行(分类轴), 交易金额(实际值; 目标值与区间由该列派生)': 'retrieval_bank(category axis), transaction_amount(actual; target and ranges derived from this column)',
    '分类列=<列名>, 数值列=<列名>, 策略=<首选/降级1/降级2>': 'category=<column_name>, value=<column_name>, strategy=<preferred/fallback1/fallback2>',
    '分类列=调单银行, 数值列=交易金额, 策略=首选': 'category=retrieval_bank, value=transaction_amount, strategy=preferred',
    '交易时间(横轴), 交易金额(柱, 按月求和), 交易余额(线, 按月均值)': 'transaction_time(x axis), transaction_amount(bars, monthly sum), transaction_balance(line, monthly mean)',
    '<热力图/散点图/堆叠柱/计数柱>': '<heatmap/scatter/stacked bars/count bars>',
    '热力图': 'heatmap',
    '散点图': 'scatter (transaction_amount vs transaction_balance, colored by payment_direction)',
    '<饼图/饼图top10/箱线图/直方图>, 列=<列名>': '<pie/top10 pie/box/histogram>, column=<column_name>',
    '饼图, 分类列=收付标志, 数值列=交易金额': 'pie, category=payment_direction, value=transaction_amount',
    '箱线图, 列=交易金额': 'box, column=transaction_amount',
    '主分类=<列名>, 分组列=<列名>, 数值列=<列名>, barmode=<group|stack>': 'category=<column_name>, group=<column_name>, value=<column_name>, barmode=<group|stack>',
    '主分类=调单银行, 分组列=收付标志, 数值列=交易金额, barmode=group': 'category=retrieval_bank, group=payment_direction, value=transaction_amount, barmode=group',
    '调单银行(对象), 交易金额(度量一; 度量三笔数由其派生), 交易余额(度量二)': 'retrieval_bank(entity), transaction_amount(measure 1; measure 3 count derived from it), transaction_balance(measure 2)',
    'sankey, source=<列名>, target=<列名>, value=<列名>': 'sankey, source=<column_name>, target=<column_name>, value=<column_name>',
    'sankey, source=调单银行, target=收付标志, value=交易金额': 'sankey, source=retrieval_bank, target=payment_direction, value=transaction_amount',
    'funnel, stage=审批阶段, value=笔数': 'funnel, stage=approval_stage, value=transaction_count',
    '层级=[<列1>, <列2>], 数值列=<列名>, 图表类型=<treemap|sunburst>': 'hierarchy=[<column1>, <column2>], value=<column_name>, chart_type=<treemap|sunburst>',
    '层级=[调单银行, 收付标志], 数值列=交易金额, 图表类型=treemap': 'hierarchy=[retrieval_bank, payment_direction], value=transaction_amount, chart_type=treemap',
    '调单银行(拆解项), 收付标志(增减方向), 交易金额(增减量; 终点由其累加派生)': 'retrieval_bank(component), payment_direction(increase/decrease direction), transaction_amount(change; endpoint derived by accumulation)',
}


def english_title(title: str) -> str:
    if title in DISPLAY_TITLES:
        return DISPLAY_TITLES[title]
    identity = section_id(title)
    if identity not in SECTIONS:
        raise AssertionError('Unmapped display title: ' + title)
    suffix = re.search(r'[（(]([^）)]*)[）)]\s*$', title)
    return SECTIONS[identity][1] + (' (' + SUFFIXES[suffix[1]] + ')' if suffix else '')


def expected_headings(text: str) -> list[str]:
    return ['#' * s.level + ' ' + english_title(s.title) for s in sections(text)]


def actual_headings(text: str) -> list[str]:
    return ['#' * s.level + ' ' + s.title for s in sections(text)]


def english_contract(line: str) -> str:
    match = MARKER_RE.search(line)
    if not match:
        raise AssertionError(line)
    prefix = 'Selected columns' if match[1] == '选定列' else 'Selected plan'
    return '# ' + prefix + ': ' + CONTRACT_BODIES[match[2].strip()]


def python_blocks(text: str) -> list[str]:
    return re.findall(r'^```python[^\n]*\n(.*?)^```\s*$', text, re.M | re.S)


def ast_digest(text: str) -> str:
    return sha256('\n'.join(ast.dump(ast.parse(b)) for b in python_blocks(text)).encode()).hexdigest()


# Filled from the pre-T12 English resources, before any heading/comment edits.
EN_AST_SHA256 = {'dashboard_layout.md': 'e3366f241b6bd96cb670c6336232e13f5a0311290bc76526ba5e33cb849563b2',
 'data_cleaning.md': 'b8b7aa0c615a9ecf84ba4aafbd9afcb894aeb913aa053b68f0cb687646d89f1a',
 'data_loading.md': 'ad52a8256784e370e84ef9645416a85cbc733997760332eda3a22c79c025053b',
 'general/document-reading/SKILL.md': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'general/general-task/SKILL.md': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'general/mcp-usage/SKILL.md': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ml/_shared/ml_preprocessing.md': 'df7525d7a81ba2646fc09f9433d719b248118901065557ed84e2f20de7e20da4',
 'ml/ann/ann_classification.md': 'ce9c1a5dd1ad944fa88d975bce3e10dbde4d60ea01d0d20f42e0adcf97af97d8',
 'ml/ann/ann_regression.md': '49f09db1c22661f48fd87b2292bd262ec8eb58507d999073f927bccc16d481f2',
 'ml/ann/ml_optimization.md': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ml/linear/linear_classification.md': '3f8a1444d48cacac46d9835ba419376a788d9dfbb26b95f1b6b3f7c53e87f392',
 'ml/linear/linear_optimization.md': '575c822bf36adf3f99524421c39e82bed27ad32a81949e68159fa567ce91dd29',
 'ml/linear/linear_regression.md': '64398bfcddeac177bf8c70219ee9455afca6a3cdd5e6f65910584a04ec254942',
 'ml/random_forest/rf_classification.md': 'e0bfaa84fe646b185f4be9baba401eda7d38ecad3328813cb4319e579a2fb962',
 'ml/random_forest/rf_optimization.md': 'fcd7b3ca863d11ffbe84674c5d86662cd08b1a4dc79274472d3e4c1ef1659f9f',
 'ml/random_forest/rf_regression.md': 'cb2a5074ff7e5c44e10c46666fd41a81b132f1ac10a750bbd763ad595c87fa12',
 'script_excel_tool.md': '4c210de631c2fa3513c2929e9eb3486a8b2ec9e74024e3c2f0149dd27c1c2cbc',
 'statistical_analysis.md': 'd1822e93ccfbbdec6011094b54e4c9e49e3cdd49e398274d00e9808e9436abed',
 'viz_area.md': 'f32b2d1b18cba91ef72299bc838d3715787317c89f7d6b408fc1795fd299b3d6',
 'viz_bar_dot.md': '86c0996be864439d625f768855bc587847a86756743f2dcb5d86f43fa5d32a25',
 'viz_boxplot.md': '9e4ed4f664bb994101c6c525a88cb33bf650fe0ce9bc558655388afcadcdbbf6',
 'viz_bubble.md': '7d05ae500f57beead72007f3d24b906c95353746fbd2d2aaf0c680f924ee13fa',
 'viz_bullet.md': 'db3176d719b132ac3fe3748a227103641569a84bf21788a1467b9812992697f5',
 'viz_category.md': '00efa4ecaf8953a061da6aac927b55f52a8980cafe71481551e6a39d6ba681c6',
 'viz_combo.md': '2cb07ec4749583382501950c9f741091ed4bf6782be728de6dde8ad6c3507449',
 'viz_correlation.md': 'd696e3d80a87509aa8006367e20a7fc1a445739049151d0d87acd0dc4da3a99b',
 'viz_distribution.md': '6b50a3faf75d8ae85bb0ccee2bb3552ee0d22138bed8bfcd9edbed2ab1a21b5e',
 'viz_grouped_bar.md': 'a078d36553add5a94be5e77ed495ab5407338ea1be4f3f047e93eef1e0170c48',
 'viz_radar.md': 'a8fc26ab7f614607cad050395d6028998c4f21dbe641515ed273307f303bf25c',
 'viz_sankey.md': '53774dd077b98572fae59a13f77bad3f56d60244e2811de3d5c5523ead3fa48c',
 'viz_treemap.md': 'd957f82b16722c4689e463be6030e89ffdf8697833659a1e6992bfb7976164a0',
 'viz_trend.md': '489392402ad17d0eaa15d9797359269f93e42527e5f00af17fe288dff918670b',
 'viz_waterfall.md': 'a659617df601bbd157dfb97137c6143323ad83f2eab6e2a55b45ade61ef11add'}


def child():
    # Disable dotenv before importing runtime modules. The parent uses a clean
    # environment, a copied skills tree, temporary memory, and a temporary cwd.
    import dotenv
    dotenv.load_dotenv = lambda *a, **kw: False
    from unittest.mock import patch
    from v3.agents.skill_gen_agent import _validate_skill_md
    from v3.tools.chart_evidence import parse_chart_comment
    from v3.tools.skill_dry_run import dry_run_skill_code, extract_referenced_columns
    from v3.tests.i18n.verify_i18n_T02 import StreamlitStub
    import pandas as pd
    import plotly.express as px
    import plotly.graph_objects as go

    checks = 0
    def check(name, ok):
        nonlocal checks
        if not ok:
            raise AssertionError(name)
        checks += 1

    def offline(*a, **kw):
        raise AssertionError('Offline verification')

    with patch('socket.socket.connect', offline), patch('socket.create_connection', offline):
        for p in sorted((Path(os.environ['SKILLS_DIR']) / 'en').glob('viz_*.md')):
            md = p.read_text(encoding='utf-8')
            with redirect_stdout(io.StringIO()):
                errors = _validate_skill_md(md, p.stem)
            check('actual viz validator: ' + p.name, not errors)
            for i, block in enumerate(python_blocks(md)):
                if not ast.parse(block).body:
                    continue
                # dry-run the actual resource code, without heading conversion.
                ok, error = dry_run_skill_code(block)
                check(f'{p.name}:{i} dry-run: {error}', ok)
                # Inspect real dataframe reads and derived columns via execution.
                frame = pd.DataFrame({
                    'retrieval_bank': ['A','B','A','B'],
                    'payment_direction': ['In','Out','In','Out'],
                    'transaction_amount': [100.,200.,300.,400.],
                    'transaction_balance': [400.,300.,200.,100.],
                    'transaction_time': pd.date_range('2026-01-01', periods=4),
                    'approval_stage': ['A','B','A','B'],
                })
                env = dict(df=frame, pd=pd, px=px, go=go, st=StreamlitStub())
                with redirect_stdout(io.StringIO()):
                    exec(compile(block, f'<T12 {p.name} {i}>', 'exec'), env)
                available = set(frame.columns)
                for value in env.values():
                    if isinstance(value, pd.DataFrame):
                        available.update(map(str, value.columns))
                profile = {'columns': [{'name': name} for name in available]}
                evidence = parse_chart_comment(block, profile)
                check(f'{p.name}:{i} no invented column', not evidence['unknown_values'])
                refs = extract_referenced_columns(block)
                # Free-plan parsing needs a profile, so its fallback may be empty.
                check(f'{p.name}:{i} evidence columns exist', set(evidence['columns']) <= available and set(refs) <= available)
                check(f'{p.name}:{i} useful evidence or dynamic heatmap', bool(evidence['columns']) or (p.stem == 'viz_correlation' and 'select_dtypes' in block))

        # Parameters equal to real column names still must never become evidence.
        profile = {'columns': [{'name': name} for name in ('bank','amount','balance')]}
        for meta in ('strategy','chart_type','chart type','plan','barmode'):
            line = f'# Selected columns: category=bank, value=amount, {meta}=balance'
            evidence = parse_chart_comment(line, profile)
            check('metadata excluded: ' + meta, evidence['columns'] == ['bank','amount'] and evidence['params'] == {meta:'balance'})
            check('dryrun metadata excluded: ' + meta, extract_referenced_columns(line) == ['bank','amount'])
        line = '# Selected columns: hierarchy=[bank, amount], value=balance, chart_type=treemap'
        check('hierarchy', parse_chart_comment(line,profile)['columns'] == ['bank','amount','balance'])
        line = '# Selected plan: scatter (amount vs balance, colored by bank)'
        check('free plan', parse_chart_comment(line,profile)['columns'] == ['amount','balance','bank'])
    print(f"{os.environ['APP_LANG']}: {checks} PASS / 0 FAIL")


def main():
    if '--child' in sys.argv:
        child()
        return
    from v3.tests.i18n.verify_i18n_T10 import clean_env
    from v3.tests.i18n.verify_i18n_T02 import ZH_SHA256 as T02_HASHES
    from v3.tests.i18n.verify_i18n_T03 import ZH_SHA256 as T03_HASHES, chinese_digest
    from v3.tests.i18n.verify_i18n_T04 import SOURCE_HASHES
    from v3.tests.i18n.verify_i18n_T05 import ZH_SHA256 as T05_HASH

    originals = dict(T02_HASHES)
    originals.update({'ml/' + name: digest for name,digest in T03_HASHES.items()})
    originals.update({'general/' + name + '/SKILL.md': digest for name,digest in SOURCE_HASHES.items()})
    originals['script_excel_tool.md'] = T05_HASH
    paths = {p.relative_to(SKILLS / 'en').as_posix():p for p in (SKILLS / 'en').rglob('*.md')}
    assert set(paths) == set(originals) == set(EN_AST_SHA256), 'Static base file set changed'
    checks = 1
    residual = []
    for name,p in sorted(paths.items()):
        source = SKILLS / name
        # Reverse the approved language line and the T13.1 ML terminology edits for the original digest.
        digest = chinese_digest(source) if name.startswith('ml/') else sha256(skill_baseline_bytes(source, 'zh')).hexdigest()
        assert digest == originals[name], 'Unexpected Chinese base change: ' + name
        skill_baseline_bytes(p, 'en')
        zh,en = source.read_text(encoding='utf-8'),p.read_text(encoding='utf-8')
        assert expected_headings(zh) == actual_headings(en), 'Heading loss/order/translation: ' + name
        assert not any(CJK.search(s.title) for s in sections(en)), 'CJK heading: ' + name
        assert ast_digest(en) == EN_AST_SHA256[name], 'English code execution changed: ' + name
        zh_lines=[m[0] for m in MARKER_RE.finditer(zh)]
        en_lines=[m[0] for m in MARKER_RE.finditer(en)]
        assert [english_contract(line) for line in zh_lines] == en_lines, 'Comment/column mismatch: ' + name
        checks += 5
        heading_lines = {en.count('\n',0,s.start)+1 for s in sections(en)}
        inside = False
        for n,line in enumerate(en.splitlines(),1):
            if line.startswith('```'):
                inside = not inside
            if CJK.search(line):
                kind = 'heading' if n in heading_lines else ('comment' if inside and line.lstrip().startswith('#') else 'code string' if inside else 'prose')
                residual.append(f'{p.relative_to(V3).as_posix()}:{n} [{kind}] {line}')
    print(f'static resources: {checks} PASS / 0 FAIL; {len(paths)} bases')
    # This inventory is limited to T12's static base resources. T13.3 owns the
    # all-English-resource scan and the final disposition of legitimate names.
    print('T12 static base residuals:')
    print('\n'.join(residual) if residual else '(none)')
    for lang in ('zh','en'):
        with tempfile.TemporaryDirectory(prefix='i18n_T12_') as temp:
            root=Path(temp)
            shutil.copytree(SKILLS,root/'skills',ignore=shutil.ignore_patterns('generated','mcp','previews','_registry.json','_trials.json'))
            env=clean_env()
            env.update(APP_LANG=lang,SKILLS_DIR=str(root/'skills'),MEMORY_DIR=str(root/'memory'),PYTHONPATH=str(V3.parent))
            run=subprocess.run([sys.executable,'-B','-m','v3.tests.i18n.verify_i18n_T12','--child'],cwd=root,env=env,text=True,encoding='utf-8',capture_output=True)
            if run.returncode:
                print(run.stdout+run.stderr)
                raise SystemExit(run.returncode)
            print(run.stdout.strip().splitlines()[-1])


if __name__ == '__main__':
    main()
