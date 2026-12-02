"""T08 offline checks: original Chinese bytes/logic, bilingual prompts, mocked nodes.

Uses synthetic workbooks and temporary skills/memory only. Never imports v3.main.
--legacy runs the original S1/S2 and sandbox/skill self-tests in isolated copies.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import tokenize
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from v3.infra.skill_contracts import localize_headings
import zipfile

V3 = Path(__file__).resolve().parents[2]
REPO = V3.parent
HAN = re.compile(r"[\u3400-\u9fff]")
RESULTS = []

# BASELINE_CONSTANTS
ORIGINAL_AST = {'script_agents/__init__.py': '25124f29e318c8c305b28284d34a2155b2552dee679be17ecdb13045eadba10f',
 'script_agents/_util.py': 'c98176f6abe8efc3dc8812cbedea5a8dd5da596ad11f9ae86738b16f6f227990',
 'script_agents/agents/__init__.py': '462d6999e533381f8795dd3e8aff23fc54a1df5ce3039111f17f894ffaef9a46',
 'script_agents/agents/deliver.py': '043146a91c5774ebcc4b9203c2c7a0efdb8b6ba3c7b872b2b11701a3ffcb05f6',
 'script_agents/agents/sandbox_verify.py': 'c472e243e2ae6671e0fad1ac4477970599c30c9577049d8d95fb9da510654934',
 'script_agents/agents/script_codegen.py': '12cd53e15832a9389bbf6d444923532c7c33946ddd87983657569ac9144bd822',
 'script_agents/agents/script_intake.py': '7e4822d384bd87fbfe862f0d0a8faedf9581c60e1912ac6882a1c2b467e7119d',
 'script_agents/agents/script_memory.py': '56c9b12fa59757f727ad69c03e740def7ee32497bc9f034e0465ca19f099ddd4',
 'script_agents/agents/script_plan.py': '59c3a9344a0b522a1c283553644b5738cda6e5917652496a107162cc3dfe8c95',
 'script_agents/agents/script_review.py': 'cdfeda37b1658581f100e49a4d4ef148d28328b47d668d1ba79298bed217ce0a',
 'script_agents/agents/script_skill_gen.py': '1d6e688c30f7c295f81abf19d228e2c9c8f449af51dacd041f597029b9be58f2',
 'script_agents/agents/static_review.py': 'd3d50e4edd08cdd59f0c395185088d6f1f9e49f6e1c323bab5528acb4eba4718',
 'script_agents/config.py': '1330710c01f265ff0b9812545bc22aa52e9be1503c7e2977f1265eb95e82705b',
 'script_agents/graph/__init__.py': '3867a7c0f0c044b9da9460f971f74000face3071fcbe372f31032ea64c298021',
 'script_agents/graph/script_graph.py': '60b2b33ed4da7145f62f0480320c149e38c728df41be1502e6e063b3ce14fe3f',
 'script_agents/id_columns.py': 'b21a3032bf9a99235b9c3fbcc0a01e380a66bad92884704bfca4b277b7f7d79f',
 'script_agents/models.py': '91733af8c7ddbfada864b2f77d8a0fc98f7a60df98d91c99ad57aa0ede3267fa',
 'script_agents/sheet_pick.py': 'bd0c8611672425dc0278814b1913ac69c909a67af65556de676cf2def80ccd51',
 'script_agents/state.py': '0c550f8aecdca4aa22d36d514b11c507b2c467890237587616f2d0421c8a94f0'}
ORIGINAL_COMMENTS = {'script_agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'script_agents/_util.py': 'a1af97df09a14156f2754f7639805b740de121d7bdeef72cb1cc64202baf9546',
 'script_agents/agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'script_agents/agents/deliver.py': '35add8d5af0d820811a2c54fafddc3c17e9ec768109aa80367728bb5630ffb03',
 'script_agents/agents/sandbox_verify.py': 'afe9fc6cd54c2633ba751f61d332eb2a8709094bcd0dd89ca459845339c6fac5',
 'script_agents/agents/script_codegen.py': 'afd0a5a0ebf1ebe989d2c89290284a23ceb4321085f59c5f9066ce5860636428',
 'script_agents/agents/script_intake.py': '728018ec553a2061c6e0620de17454a4d55c7375e9bb2fd181c0014708ce8b08',
 'script_agents/agents/script_memory.py': '328238a70cb5069b81acd2bc1c881b2b0d6d5dfff2437abb1b0e369c41bddee0',
 'script_agents/agents/script_plan.py': '870467606804748a99d2f15ac62bd1c27f0c88cf5c06d53853bb8a5bc200e3f9',
 'script_agents/agents/script_review.py': 'a85b1471a3f2e6221f4df965571e91c98045f6a0b6aca20f5f6940675383418d',
 'script_agents/agents/script_skill_gen.py': 'd8d078ed95160bef6a998108f3711df17d179470a6bb1a2b5c40a724613ddaa6',
 'script_agents/agents/static_review.py': 'a5054bd2a0b8f3896a3f372f95af3d064ffdcaebeab893206ae8d214c6a29294',
 'script_agents/config.py': '573e20077b5db5e309f12bfc2b90f580299dac180a269894d75971a76bf0bd15',
 'script_agents/graph/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'script_agents/graph/script_graph.py': '887b6e3f8eb513cd217e2348782cb75b00f9b2a8faa83b4c6f5499d0904a6bdb',
 'script_agents/id_columns.py': 'b0c8bd6e3bff0f023608ffb7a5b2b4fd33a9454ea162550c91e3440094e9da99',
 'script_agents/models.py': '8e2104e7e6a90b46b181851bef88cc440c18b3e5d63086e35ccf0de0cbb2fe36',
 'script_agents/sheet_pick.py': '8704d87cf4f52ed9ab909a25b7f4a20ef4a119b18010bbe23ac06afd22091f61',
 'script_agents/state.py': 'e15469024d3793ec9d8e142534a4ce1e6559fc457c2a57a01375206935551d6d'}
PROMPT_HASHES = {'id_columns': {'directive': '454a723d5a6ba72bb39328fb47a531a88443a878c35b4fdc7697c27a62a8c00e'},
 'script_codegen': {'retry': 'a1f11de0c317e869c6672d7edba770a7641b968c7ba59ba3461918ac0cc88135',
                    'system': '6934c861bb1b991817e3d9873920a35d9f80bd6aabc400087c20118f443381c9',
                    'user': '7fce6e5e5ae6b24c980194e2136fa60e14336bb1b92d14bc0a0446e6e7a89b42'},
 'script_intake': {'revise': '8e8b70887ead29d3d0079f000f9bbf6e3c281058e95acc8a60676c9b2cfee81a',
                   'system': '820b42ac87fe9d098770a953346b2fc88ddd936d306a56693d4ec25bf1f7c96c',
                   'user': '0fc17d550b2053f9a3475a7bca5df2faf16bb1d87c3e669666d609bf9a11e5a6'},
 'script_plan': {'system': '0d85cf15a017733cc11407d54c961cee0cd5b98785bb366df1505f08ebc39cbd',
                 'user': '8eb9b2c51f423dd0d889a551b870bd5721a1c47e469084d03a82ba365dd5579a'},
 'script_review': {'system': 'd3e86b860c8515355a3a6194e7f717c76079931485b601fda143f4b66162f948',
                   'user': 'd64baaa95400b31755159d13584f22f91ec15af1777e143dff8ea3d4785c6309'},
 'script_skill_gen': {'fix': 'b4f3bc4d0f2808690de745d88eee6f5361ebd5532ff4ac33a00b33cde55398fe',
                      'lessons': 'bffe94cb36521f3699886272ee1240843996b9b3f74e8f12e54421bf31547d15',
                      'system': '85604d7ec0a6d279012ade2b744a76c1d962c488a21eb58f8073767201edf671',
                      'user': '57c6a4fef283b5574a4eb685d701ae9d4995a82335491c6892e4067eb344a0ab'}}
NO_FIELD_FSTRINGS = []
ORIGINAL_SAMPLES = [('script.deliver.assembling_the_deliverables', {}, '正在组装交付物...'),
 ('script.script_intake.understanding_your_request', {}, '正在理解你的需求...'),
 ('script.script_plan.planning_the_script_implementation', {}, '正在规划脚本实现方案...'),
 ('script.script_codegen.generating_script_code', {}, '正在生成脚本代码...'),
 ('script.static_review.static_checks_passed_syntax_safety_dependencies_cli_contracts',
  {},
  '静态检查通过（语法/安全/依赖/CLI 契约）'),
 ('script.sandbox_verify.sandbox_verification_original_file_missing_column_empty_table',
  {},
  '沙箱验证：真实文件 / 缺列 / 空表 三遍...'),
 ('script.script_review.reviewing_the_script_and_execution_results', {}, '正在评审脚本与运行结果...'),
 ('script.script_codegen.task_stopped_v', {'v1': 'fixture'}, '任务终止：fixture'),
 ('script.script_intake.the_request_has_been_organized_into_v_processing_steps', {'v1': 3}, '需求已整理为 3 个处理步骤'),
 ('script.util.the_service_is_temporarily_unavailable_retrying_in_v_f',
  {'v1': 2.0, 'v2': 1, 'v3': 2},
  '服务暂时不可用，2 秒后重试（第 1/2 次）...')]


def check(name, condition, detail=""):
    RESULTS.append(bool(condition))
    print(f"{'PASS' if condition else 'FAIL'} {name}" + (f" — {detail}" if not condition else ""))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def comments(source):
    return "\n".join(tok.string for tok in tokenize.generate_tokens(io.StringIO(source).readline)
                     if tok.type == tokenize.COMMENT)


def formatted(template, values):
    parts = []
    for literal, field, spec, conv in string.Formatter().parse(template):
        if literal:
            if parts and isinstance(parts[-1], ast.Constant):
                parts[-1] = ast.Constant(parts[-1].value + literal)
            else:
                parts.append(ast.Constant(literal))
        if field is not None:
            parts.append(ast.FormattedValue(values[field], ord(conv) if conv else -1,
                ast.JoinedStr([ast.Constant(spec)]) if spec else None))
    return ast.JoinedStr(parts)


class FoldStrings(ast.NodeTransformer):
    """Normalize equivalent concatenations used to localize generated-code messages."""
    def visit_BinOp(self, node):
        node = self.generic_visit(node)
        if isinstance(node.op, ast.Add):
            def parts(n):
                if isinstance(n, ast.JoinedStr): return n.values
                if isinstance(n, ast.Constant) and isinstance(n.value, str): return [n]
            left, right = parts(node.left), parts(node.right)
            if left is not None and right is not None:
                out = []
                for p in left + right:
                    if out and isinstance(p, ast.Constant) and isinstance(out[-1], ast.Constant):
                        out[-1] = ast.Constant(out[-1].value + p.value)
                    else: out.append(p)
                return ast.JoinedStr(out) if any(isinstance(p, ast.FormattedValue) for p in out) else out[0]
        return node


def restorer(catalog, load_prompt):
    class Restore(ast.NodeTransformer):
        def visit_ImportFrom(self, node):
            return None if node.module in ("v3.infra.i18n", "v3.script_agents.prompts") else node

        def visit_Import(self, node):
            # The one added import supports the localized error-language regex.
            return None if RESTORING == "script_agents/agents/sandbox_verify.py" and ast.unparse(node) == "import re" else node

        def visit_Assign(self, node):
            if any(isinstance(n, ast.Name) and n.id in ("_SHAPE_LABELS", "_LANG_SPECIFIC_HINTS") for n in node.targets):
                return None
            # Additional aliases are language-specific consumers, not new static rules.
            if any(isinstance(n, ast.Name) and n.id in ("_BASELINE_ERRORS", "_VERIFY_LESSON") for n in node.targets):
                for pair in node.value.elts:
                    keywords = pair.elts[0]
                    if keywords.elts and isinstance(keywords.elts[-1], ast.Call):
                        keywords.elts.pop()
            if any(isinstance(n, ast.Name) and n.id == "_ID_DTYPE_HINTS" for n in node.targets):
                node.value.elts.pop()
            return self.generic_visit(node)

        def visit_BoolOp(self, node):
            if any(isinstance(n, ast.Name) and n.id == "_LANG_SPECIFIC_HINTS" for n in ast.walk(node)):
                return self.visit(node.values[0])
            return self.generic_visit(node)

        def visit_Call(self, node):
            if (isinstance(node.func, ast.Name) and node.func.id == "load_prompt"):
                return ast.Constant(load_prompt(*(ast.literal_eval(a) for a in node.args)))
            if isinstance(node.func, ast.Name) and node.func.id == "_t":
                key = ast.literal_eval(node.args[0]); text = catalog[key]
                if node.keywords:
                    return formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
                return ast.JoinedStr([ast.Constant(text)]) if key in NO_FIELD_FSTRINGS else ast.Constant(text)
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "format"
                    and isinstance(node.func.value, ast.Call)
                    and isinstance(node.func.value.func, ast.Name) and node.func.value.func.id == "load_prompt"):
                text = load_prompt(*(ast.literal_eval(a) for a in node.func.value.args))
                return formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "search"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
                    and node.args and isinstance(node.args[0], ast.Call)
                    and any(isinstance(n, ast.Constant) and n.value == "script.sandbox_verify.error_language_pattern" for n in ast.walk(node.args[0]))):
                return ast.Call(ast.Name("_has_cjk", ast.Load()), [node.args[1]], [])
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "join" and node.args
                    and isinstance(node.args[0], ast.GeneratorExp)
                    and any(isinstance(n, ast.Name) and n.id == "_SHAPE_LABELS" for n in ast.walk(node.args[0]))):
                node.args[0] = ast.Name("mixed", ast.Load())
            return self.generic_visit(node)
    return Restore()


RESTORING = ""



# T11: bilingual validation/producer normalization supersedes the pre-i18n AST for this module.
T11_AST = {'script_agents/agents/script_skill_gen.py': '3ac95c7230b299d4ea13c9f13c0e3422e11dcaaaa8963a7ce121a9f56591242d'}
T11_COMMENTS = {'script_agents/agents/script_skill_gen.py': 'd8d078ed95160bef6a998108f3711df17d179470a6bb1a2b5c40a724613ddaa6'}
from v3.tests.i18n.verify_i18n_T11 import english_contracts

# T13.1: explicit terminology-only snapshots; original baselines remain above.
T13_AST = {'script_agents/agents/script_codegen.py': '48b6425c1cc8892a8953bb6f9aaf975d4950bf7e84dac32195eea89f9dcea57f',
 'script_agents/agents/script_intake.py': '732b1779f864bf81546ca7ec43af2750951c0e13857f6c5356c3054a27fcffa3',
 'script_agents/agents/script_plan.py': 'cfc05bf25d52eee42482b9818a4d5388492295b8758fa000a555b1166e8ce1d0',
 'script_agents/agents/script_review.py': 'dab9cb451a75962020d24d1bdac0c798c4ca930266300caf711af763116933b8',
 'script_agents/agents/script_skill_gen.py': '056850e80e3320cd11bdf2fb7e118bd70799b14dfa9b401457596dd2cbb99fa6'}
T13_PROMPT_HASHES = {'script_codegen': {'system': '82423d626c072b8858aedd6f5148ba592ea75911ff677c5e11dfe3810860340f'},
 'script_intake': {'system': '40a6031527056d318ca9518119efb536b49ba3cc02689b505693103f94968908'},
 'script_plan': {'system': 'f450778ba118b1460414c9f74d7caad60ecf02451f2e1dd400632be2f3cc051e'},
 'script_review': {'system': '86dc7d293ff6d5943f645c29b3a0c9e4c538b4651739a4407dd0daece23588be'},
 'script_skill_gen': {'system': '6fd15ead98e8127c8a2d1d874bf40afb05744ff26ed6cb627368698b6ac17436'}}


def static_checks():
    global RESTORING
    from v3.infra.i18n import t, reset_cache
    from v3.script_agents.prompts import load_prompt
    zh = json.loads((V3 / "i18n/zh.json").read_text(encoding="utf-8"))
    en = json.loads((V3 / "i18n/en.json").read_text(encoding="utf-8"))
    check("catalog keys agree", zh.keys() == en.keys())
    check("no duplicate Chinese resources", len(set(zh.values())) == len(zh))
    own = {k for k in zh if k.startswith("script.")}
    check("English resources contain no Chinese prose", all(not HAN.search(en[k].replace("各部门汇总.xlsx", "").replace("输出结果", ""))
        for k in own if not k.endswith("specific_hints_pattern")))
    with patch.dict(os.environ, {"APP_LANG": "zh"}):
        for key, kwargs, expected in ORIGINAL_SAMPLES:
            check("original zh text: " + key, t(key, **kwargs) == expected)
        with patch.dict(os.environ, {}, clear=True):
            check("unset APP_LANG retains Chinese", t(ORIGINAL_SAMPLES[0][0]) == ORIGINAL_SAMPLES[0][2])
        used = set()
        for relative, expected in ORIGINAL_AST.items():
            source = (V3 / relative).read_text(encoding="utf-8"); tree = ast.parse(source)
            RESTORING = relative
            restored = FoldStrings().visit(restorer(zh, load_prompt).visit(ast.parse(source)))
            check("zh AST baseline (T11/T13 changes declared): " + relative,
                  digest(ast.dump(restored, include_attributes=False)) == T13_AST.get(relative, T11_AST.get(relative, expected)))
            check("original comments: " + relative, digest(comments(source)) == T11_COMMENTS.get(relative, ORIGINAL_COMMENTS[relative]))
            offenders = []
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                if isinstance(call.func, ast.Name) and call.func.id == "writer":
                    offenders.extend(n.lineno for n in ast.walk(call) if isinstance(n, ast.Constant)
                                     and isinstance(n.value, str) and HAN.search(n.value))
                if isinstance(call.func, ast.Name) and call.func.id == "_t":
                    key = ast.literal_eval(call.args[0]); used.add(key)
                    check(f"key exists: {relative}:{call.lineno}", key in zh and key in en)
                    if call.keywords:
                        sig = lambda value: sorted((f, s, c or "") for _,f,s,c in string.Formatter().parse(value) if f is not None)
                        want = {k.arg for k in call.keywords}
                        check(f"placeholder names: {relative}:{call.lineno}",
                              {f for f,_,_ in sig(zh[key])} == want == {f for f,_,_ in sig(en[key])})
                        check(f"precision/conversion: {relative}:{call.lineno}", sig(zh[key]) == sig(en[key]))
            check("no Chinese writer literals: " + relative, not offenders, str(offenders))
        check("all script keys are used", own <= used, str(own - used))
        pattern=re.compile(t('script.sandbox_verify.error_language_pattern'))
        check('Chinese language predicate keeps original range',all(bool(pattern.search(chr(i))) == (0x4e00 <= i <= 0x9fff) for i in range(0x10000)))
        base = V3 / "script_agents/prompts"
        check("paired prompt filenames", {p.name for p in (base/'zh').glob('*.md')} == {p.name for p in (base/'en').glob('*.md')})
        fields = lambda text: sorted((f, s, c or "") for _,f,s,c in string.Formatter().parse(text) if f is not None)
        for name, parts in PROMPT_HASHES.items():
            for part, expected in parts.items():
                original = load_prompt(name, part)
                with patch.dict(os.environ, {"APP_LANG":"en"}): english = load_prompt(name, part)
                check(f"original prompt bytes: {name}/{part}", digest(original) == T13_PROMPT_HASHES.get(name, {}).get(part, expected))
                check(f"prompt placeholders: {name}/{part}", fields(original) == fields(english))
                for heading in ("## 描述", "## 参考案例", "## 约束条件", "## 输出要求", "## 何时使用"):
                    expected_heading = english_contracts(heading) if heading in original else heading
                    check(f"heading contract: {name}/{part}/{heading}", original.count(heading) == english.count(expected_heading))
                prose = re.sub(r"(?m)^# (?!#).*", "", english)  # existing code comments
                for value in ("## 描述", "## 参考案例", "## 约束条件", "## 输出要求", "## 何时使用", "各部门汇总.xlsx"):
                    prose = prose.replace(value, "")
                check(f"English prompt prose: {name}/{part}", not HAN.search(prose))
        import v3.script_agents.prompts as prompts
        from loguru import logger
        with tempfile.TemporaryDirectory(prefix="i18n_T08_fallback_") as td:
            root = Path(td); (root/'zh').mkdir(); (root/'en').mkdir()
            (root/'zh/example.md').write_text("<!-- prompt:system -->\n原文\n",encoding="utf-8")
            warnings=[]; sink=logger.add(lambda m:warnings.append(str(m)),level="WARNING")
            try:
                with patch.object(prompts,"PROMPT_DIR",root),patch.dict(os.environ,{"APP_LANG":"en"}):
                    check("missing English file falls back exactly",load_prompt("example")=="原文\n")
                    (root/'en/example.md').write_text("<!-- prompt:user -->\nEnglish\n",encoding="utf-8")
                    check("missing English part falls back exactly",load_prompt("example")=="原文\n")
                check("both prompt fallbacks warn",len(warnings)==2)
            finally: logger.remove(sink)
        # Test the actual endpoint expression without importing main or dotenv.
        main_tree=ast.parse((V3/'main.py').read_text(encoding='utf-8'))
        assignment=next(n for n in ast.walk(main_tree) if isinstance(n,ast.Assign)
                        and any(isinstance(x,ast.Name) and x.id=='degraded' for x in n.targets))
        expression=compile(ast.Expression(assignment.value),'<artifact degraded>','eval')
        for lang in ('zh','en'):
            with patch.dict(os.environ,{'APP_LANG':lang}):
                from importlib import reload
                from v3.script_agents.agents import deliver
                reload(deliver)
                text=deliver._DEGRADED_BLOCK.format(issues='fixture')
                check(f"endpoint recognizes {lang} degraded readme",eval(expression,{'readme_text':text}))
                check(f"endpoint accepts normal {lang} readme",not eval(expression,{'readme_text':'normal result'}))
    reset_cache()


def clean_env():
    keep={'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','PATHEXT','APPDATA','LOCALAPPDATA','USERPROFILE'}
    return {k:v for k,v in os.environ.items() if k.upper() in keep}


def fixture_skills(root):
    root.mkdir(parents=True,exist_ok=True)
    for lang in ('zh','en'):
        dest=root if lang=='zh' else root/'en'; dest.mkdir(exist_ok=True)
        source=V3/'skills'/('' if lang=='zh' else 'en')/'script_excel_tool.md'
        shutil.copyfile(source,dest/source.name)
    (root/'_registry.json').write_text('{"version":1,"skills":{}}',encoding='utf-8')


def forbid_external(original):
    def connect(sock,address):
        if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1','localhost'):
            return original(sock,address)
        raise AssertionError('External network forbidden in offline verification')
    return connect


def runtime_checks():
    from v3.infra.i18n import get_lang
    with tempfile.TemporaryDirectory(prefix='i18n_T08_runtime_') as td, ExitStack() as stack:
        work=Path(td); fixture_skills(work/'skills')
        previous=Path.cwd(); os.chdir(work); stack.callback(os.chdir,previous)
        stack.enter_context(patch.dict(os.environ,{'SKILLS_DIR':str(work/'skills'),'LESSON_ENGINE':'classic','EMBEDDING_ENABLED':'false'}))
        stack.enter_context(patch('socket.socket.connect',forbid_external(socket.socket.connect)))
        import dotenv
        stack.enter_context(patch.object(dotenv,'load_dotenv',lambda *a,**kw:False))
        runtime_nodes(work,stack,get_lang())


def runtime_nodes(work, stack, lang):
    import pandas as pd
    from langchain_core.messages import AIMessageChunk
    from v3.script_agents.agents import script_intake as I,script_plan as P,script_skill_gen as S,script_codegen as C
    from v3.script_agents.agents import sandbox_verify as V,static_review as T,script_review as R,deliver as D,script_memory as M
    from v3.script_agents import id_columns as ID,sheet_pick as SP,_util as U
    from v3.script_agents.graph import script_graph as G
    import v3.lesson_wiki.consult as consult
    events=[]; questions=[]; messages=[]; lessons=[]
    for module in (I,P,S,C,V,T,R,D,M,G):
        if hasattr(module,'safe_stream_writer'): stack.enter_context(patch.object(module,'safe_stream_writer',lambda:events.append))
    # static_review imports this function at factory creation time.
    stack.enter_context(patch.object(U,'safe_stream_writer',lambda:events.append))
    async def think(writer,text,stage):
        writer({'type':'think','stage':stage,'content':text}); writer({'type':'think_done','stage':stage})
    for module in (I,R): stack.enter_context(patch.object(module,'stream_think',think))
    stack.enter_context(patch.object(consult,'append_block',lambda text,state:text))
    stack.enter_context(patch.object(S,'_load_lessons',lambda **kw:[]))
    stack.enter_context(patch.object(U.time,'sleep',lambda *a:None))
    script='import argparse\nimport sys\n\ndef main():\n    parser = argparse.ArgumentParser()\n    parser.add_argument("--out")\n    parser.add_argument("--sheet")\n    _ = sys.argv\n\nif __name__ == "__main__":\n    main()\n'
    class FakeLLM:
        def __init__(self,value=None,error=False): self.value=value; self.error=error
        def with_structured_output(self,*a,**kw): return self
        def invoke(self,items):
            messages.extend(m.content for m in items)
            if self.error: raise ValueError('fixture failure')
            return self.value
        async def ainvoke(self,items): return self.invoke(items)
        def stream(self,items):
            self.invoke(items)
            yield AIMessageChunk(content=script[:30]); yield AIMessageChunk(content=script[30:])
    def use(module,value=None,error=False):
        stack.enter_context(patch.object(module,'ChatOpenAI',lambda **kw:FakeLLM(value,error)))
    attempts=[]
    def transient():
        attempts.append(1)
        if len(attempts)==1: raise RuntimeError('Connection error.')
        return 'recovered'
    recovered,error=U.call_llm_with_retry(transient,stage='script_codegen',writer=events.append)
    check('transient retry emits localized progress and recovers',recovered=='recovered' and error is None and len(attempts)==2)
    profile={'file_name':'input.xlsx','active_sheet':'Data','row_count':2,'column_count':2,
             'columns':[{'name':'id','dtype':'object','unique_count':2,'sample_values':['001','002']},
                        {'name':'value','dtype':'int64','null_rate':0.1,'unique_count':2}],
             'sample_rows':[{'id':'001','value':10}]}
    spec={'task_summary':'Process data','required_columns':['id','value'],'steps':['Read','Process','Save'],
          'output_desc':'One workbook','output_files':['result.xlsx'],'output_shape':'add_columns','deps':['pandas','openpyxl'],'script_name':'process_excel','notes':''}
    state={'thread_id':'fixture','file_path':str(work/'input.xlsx'),'source_sheet':'Data','data_profile':profile,
           'user_intent':'Process data','script_spec':spec,'script_code':script}
    pd.DataFrame({'id':['001','002'],'value':[10,20]}).to_excel(work/'input.xlsx',sheet_name='Data',index=False)
    result=I.ScriptSpecModel(**{**spec,'required_columns':['id','invented'],'deps':['requests'],'reasoning':'Confirmed steps'})
    use(I,result)
    intake=asyncio.run(I.create_script_intake_node('http://fixture','dummy')(state))
    check('intake removes invented columns and off-list dependencies',intake['script_spec']['required_columns']==['id'] and intake['script_spec']['deps']==['pandas','openpyxl'])
    revise=asyncio.run(I.create_script_intake_node('http://fixture','dummy')({**state,'revise_feedback':'Keep all rows'}))
    check('intake revision clears feedback and uses revised prompt',revise['revise_feedback']=='' and any('Keep all rows' in m for m in messages))
    use(I,error=True)
    fallback=asyncio.run(I.create_script_intake_node('http://fixture','dummy')(state))
    check('intake failure preserves fixed result filename',fallback['script_spec']['output_files']==['处理结果.xlsx'])
    def answer(payload): questions.append(payload); return {'action':'revise','feedback':'Keep all rows'}
    stack.enter_context(patch.object(I,'interrupt',answer))
    confirmed=I.create_confirm_spec_node()(state)
    check('confirmation keeps kind/summary and revise state',questions[-1]['kind']=='confirm_requirement' and not confirmed['spec_confirmed'] and confirmed['confirm_rounds']==1)
    with patch.object(I,'interrupt',lambda payload:None):
        check('confirmation accepts default answer',I.create_confirm_spec_node()(state)['spec_confirmed'])
    check('confirmation upper bound does not re-interrupt',I.create_confirm_spec_node()({**state,'confirm_rounds':100})['spec_confirmed'])
    use(P,P.ScriptPlanModel(input_spec='Input path',output_spec='One xlsx',impl_steps=['Read','Save'],error_handling=[],deps=['requests'],planner_reasoning='Use a simple pipeline'))
    planned=P.create_script_plan_node('http://fixture','dummy')(state)
    check('plan fills baseline exceptions and preserves allowlist',len(planned['script_plan']['error_handling'])==7 and planned['script_plan']['deps']==['pandas','openpyxl'])
    baseline=P._ensure_baseline_errors([],['id'])
    check('baseline exception matching avoids duplicate requirements',len(P._ensure_baseline_errors(baseline,['id']))==6)
    dtype_requirement='标识符必须按字符串读' if lang=='zh' else 'Read identifier columns as strings'
    check('existing identifier directive is recognized',len(P._ensure_baseline_errors(baseline+[dtype_requirement],['id'],['id']))==7)
    use(P,error=True)
    ruleplan=P.create_script_plan_node('http://fixture','dummy')(state)
    check('plan fallback preserves file references', 'result.xlsx' in ruleplan['script_plan']['output_spec'])
    base=S._read_base_skill(); use(S,SimpleNamespace(content=base))
    generated=S.create_script_skill_gen_node('http://fixture','dummy')({**state,**planned})
    check('skill generated under temporary shared root',Path(generated['skill_file_path']).is_relative_to(work/'skills/generated/script'))
    check('zero historical lessons still emits event',any(e.get('type')=='lessons_consulted' and e['total']==0 for e in events))
    use(S,SimpleNamespace(content='invalid template'))
    revised=S.create_script_skill_gen_node('http://fixture','dummy')({**state,**planned,**generated,'static_errors':['fixture']})
    check('invalid regenerated skill falls back and resets counters',revised['skill_revised'] and revised['code_retry']==0 and revised['review_retry']==0 and revised['skill_content']==localize_headings(base))
    use(C)
    code=C.create_script_codegen_node('http://fixture','dummy')({**state,**planned,**generated,'static_errors':['fixture']})
    check('streamed code keeps protocol and clears prior errors',code['script_code']==script.strip() and code['code_retry']==1 and code['static_errors']==[] and any(e.get('type')=='code_done' and e['stage']=='script' for e in events))
    use(C,error=True)
    blocked=C.create_script_codegen_node('http://fixture','dummy')(state)
    check('generation service failure terminates without a code retry',blocked['blocked'] and 'code_retry' not in blocked and G.after_codegen_router(blocked)=='block')
    with patch.object(C,'call_llm_with_retry',lambda *a,**kw:('',RuntimeError('Connection error.'))):
        network=C.create_script_codegen_node('http://fixture','dummy')(state)
    check('transient service failure is reported without code retry',network['blocked'] and 'code_retry' not in network)
    good=T.create_static_review_node()(state)
    dangerous=T.create_static_review_node()({**state,'script_code':script.replace('    _ = sys.argv','    _ = sys.argv\n    eval("1")')})
    check('localized static messages preserve acceptance and blocking rules',good['static_passed'] and dangerous['static_result']['has_dangerous'])
    mixed=S._validate('## 描述\n## 参考案例\n```python\nimport argparse, sys\nif __name__ == "__main__":\n    sys.argv\n    sys.exit(1)\nfor x, sub in df.groupby("key"):\n    sub.to_excel("a.xlsx")\nagg = df.agg("sum")\n```\n## 约束条件\n## 输出要求\n')
    check('mixed-shape rejection still reports both shapes',len(mixed)==1 and ('2' in mixed[0]))
    graceful='缺少必需的列：value，请补齐后重试' if lang=='zh' else 'Missing required column: value. Add it and retry.'
    bad_language='Missing required column' if lang=='zh' else '缺少必需列'
    check('current-language graceful errors pass',V._looks_graceful({'exit_code':1,'stdout':graceful})[0])
    check('wrong-language graceful errors fail',not V._looks_graceful({'exit_code':1,'stdout':bad_language})[0])
    check('progress-only output is never a graceful error',not V._looks_graceful({'exit_code':1,'stdout':'正在读取 Excel' if lang=='zh' else 'Reading Excel'})[0])
    for rec in ({'exit_code':0,'stdout':graceful},{'exit_code':1,'stdout':''},{'exit_code':1,'stdout':graceful,'stderr':'Traceback (most recent call last)'},{'exit_code':1,'timed_out':True}):
        check('invalid error behavior rejected',not V._looks_graceful(rec)[0])
    result_info={'xlsx':['result.xlsx'],'sheets':[{'name':'Data','rows':2,'cols':2,'columns':['id','value']}],'src_rows':2,'src_columns':['id','value']}
    check('valid output shape passes',V._judge_result(result_info,'add_columns')[0])
    for change in ({'xlsx':[]},{'xlsx':['a.xlsx','b.xlsx']},{'open_error':'bad zip'},{'sheets':[]},{'sheets':[{'name':'Data','rows':0}]},{'sheets':[{'name':'Data','rows':2,'columns':['Unnamed: 0']}]},{'sheets':[{'name':'Data','rows':3,'columns':['id','value']}]},{'sheets':[{'name':'Data','rows':2,'columns':['id']}]}):
        shape='summary' if change.get('sheets',[{}])[0:1] and change.get('sheets',[{}])[0].get('rows')==3 else 'add_columns'
        check('invalid output shape rejected',not V._judge_result({**result_info,**change},shape)[0])
    buffer=io.BytesIO(); pd.DataFrame({'id':['001','002'],'value':[10,20]}).to_excel(buffer,sheet_name='Data',index=False)
    encoded=base64.b64encode(buffer.getvalue()).decode()
    cases=[{'case':'real','exit_code':0,'result':result_info,'output_files':['result.xlsx']},
           {'case':'missing_col','exit_code':1,'stdout':graceful},{'case':'empty','exit_code':1,'stdout':graceful}]
    def sandbox_payload(rows,files): return V._MARK+json.dumps({'cases':rows,'result_files':files})
    class Sandbox:
        stdout=sandbox_payload(cases,{'result.xlsx':encoded})
        def run_code(self,*a,**kw): return SimpleNamespace(stdout=self.stdout,stderr='')
        def cleanup(self): pass
    mgr=Sandbox(); stack.enter_context(patch.object(V,'_prepare_sandbox',lambda *a:str(work/'input.xlsx')))
    verified=V.create_sandbox_verify_node(mgr)(state)
    check('three verification cases and event fields preserved',verified['verify_passed'] and verified['verify_result']['all_passed'] and any(e.get('type')=='script_verified' and e['cases'][0]['blocking'] for e in events))
    mgr.stdout=sandbox_payload([cases[0],{'case':'empty','exit_code':0}],{'result.xlsx':encoded})
    soft=V.create_sandbox_verify_node(mgr)(state)
    check('soft robustness failure still permits valid result delivery',soft['verify_passed'] and not soft['verify_result']['all_passed'] and 'code_retry' not in soft)
    mgr.stdout=sandbox_payload(cases,{})
    no_result=V.create_sandbox_verify_node(mgr)(state)
    check('missing retrieved result cannot pass verification',not no_result['verify_passed'] and no_result['result_files']=={})
    with patch.object(V,'_prepare_sandbox',side_effect=RuntimeError('connection closed')):
        infra=V.create_sandbox_verify_node(mgr)(state)
    check('sandbox infrastructure failure blocks without retrying code',infra['blocked'] and 'code_retry' not in infra and G.after_verify_router(infra)=='block')
    use(R,R.ScriptReviewModel(passed=False,correctness='Wrong grouping',fulfillment='Step omitted',robustness='Clear',issues=['Use the requested grouping key'],suggestion='Fix the group key',reasoning=''))
    rejected=asyncio.run(R.create_script_review_node('http://fixture','dummy')({**state,**verified}))
    check('review rejection increments only review counter',not rejected['review_passed'] and rejected['review_retry']==1)
    use(R,error=True)
    reviewed=asyncio.run(R.create_script_review_node('http://fixture','dummy')({**state,**verified}))
    check('review outage retains fallback advice',reviewed['review_passed'] and reviewed['script_review']['suggestion'])
    delivered=D.create_deliver_node()({**state,**verified,'review_passed':False,'script_review':rejected['script_review']})
    artifact=delivered['deliver_result']; readme=Path(artifact['readme_path']).read_text(encoding='utf-8-sig')
    with zipfile.ZipFile(artifact['zip_path']) as archive:
        check('ZIP keeps fixed delivery filenames',set(archive.namelist())=={'process_excel.py','说明.txt','result/result.xlsx'})
        check('ZIP workbook really opens and preserves IDs',pd.read_excel(io.BytesIO(archive.read('result/result.xlsx')),dtype=str)['id'].tolist()==['001','002'])
    check('degraded warning leads the readme',readme.startswith('========================================\n') and artifact['degraded'])
    missing=D.create_deliver_node()({**state,'thread_id':'missing','review_passed':True,'result_files':{}})
    check('delivery blocks when no workbook exists',missing['blocked'] and not missing['deliver_result']['result_xlsx'])
    with patch.object(D.zipfile,'ZipFile',side_effect=OSError('fixture ZIP failure')):
        zip_failed=D.create_deliver_node()({**state,**verified,'thread_id':'zip_failure','review_passed':True})
    check('ZIP failure retains script and workbook',zip_failed['deliver_result']['zip_failed'] and Path(zip_failed['deliver_result']['result_xlsx']).is_file())
    stack.enter_context(patch.object(M,'ENTRIES_DIR',work/'entries'))
    stack.enter_context(patch.object(M,'LESSONS_DIR',work/'lessons'))
    stack.enter_context(patch.object(M,'build_lesson_meta',lambda **kw:{}))
    stack.enter_context(patch.object(M,'write_lesson',lambda folder,prefix,record:lessons.append(record)))
    stack.enter_context(patch.object(M,'_write_wiki_events',lambda *a:None))
    memory=M.create_script_memory_node()({**state,**dangerous,**rejected})
    check('localized lessons use same stage and temporary memory',lessons and lessons[0]['skill']=='script_codegen' and list((work/'entries').rglob('*.json')))
    for category, rec in (
        ('exit',{'exit_code':0,'stdout':graceful}),('traceback',{'exit_code':1,'stdout':graceful,'stderr':'Traceback (most recent call last)'}),
        ('language',{'exit_code':1,'stdout':bad_language}),('message',{'exit_code':1,'stdout':''}),
        ('output',{'case':'real','exit_code':0,'output_files':[]}),('timeout',{'exit_code':1,'timed_out':True})):
        reason=V._judge({'case':'empty',**rec})[1]
        tips=M._lessons_from_state({'verify_result':{'cases':[{'passed':False,'verdict_reason':reason}]}})
        check('localized failure yields lesson: '+category,bool(tips),reason)
    check('generic lessons retained',M._is_transferable('Catch errors and tell users which input columns are missing.'))
    if lang=='en': check('English task-specific details excluded from learning',not M._is_transferable('The current script produced 3 sheets for this task.'))
    # Exercise generated fidelity code itself with a corrupted ID workbook.
    output=work/'fidelity'; output.mkdir(); pd.DataFrame({'id':['1'],'value':[10]}).to_excel(output/'bad.xlsx',index=False)
    scope={'pd':pd,'os':os,'SRC_SHEET':'Data'}
    exec(ID.fidelity_check_snippet(['id']),scope)
    fidelity=scope['_check_fidelity'](str(work/'input.xlsx'),str(output))
    check('generated fidelity checker actually catches altered IDs',fidelity['checked'] and not fidelity['ok'])
    sheets=SP.scan_sheets(str(work/'input.xlsx')); selected,reason,need_pick=SP.recommend_sheet(sheets)
    payload=SP.build_pick_payload(sheets,selected,reason)
    check('sheet choice retains kind, values and time limit',payload['kind']=='pick_sheet' and payload['options'][0]['value']=='Data' and payload['auto_confirm_seconds']==20)
    questions.append(payload)
    # Compile graph with stub factories; no API or sandbox constructor runs.
    stack.enter_context(patch.object(G,'DaytonaSandboxManager',lambda *a:mgr))
    graph=G.create_script_agent('http://fixture','dummy','dummy').get_graph()
    check('graph preserves confirmation/retry/delivery edges', {('script_intake','confirm_spec'),('deliver','script_memory'),('deliver','block')} <= {(e.source,e.target) for e in graph.edges})
    own=[e.get('message','') for e in events]+[e.get('content','') for e in events if e.get('type')=='think']
    own += [q['question'] for q in questions]+[readme,fidelity['detail'],mixed[0],memory['memory_entry']['lessons_learned'][0]]
    own += [fallback['script_spec']['notes'],ruleplan['script_plan']['planner_reasoning']]+[l['lesson'] for l in lessons]
    if lang=='en':
        check('English events/readme/lessons/diagnostics have no Chinese prose',all(not HAN.search(s.replace('输出结果','').replace('处理结果.xlsx','')) for s in own),repr([s for s in own if HAN.search(s)]))
        # T05 base is a separately verified resource with preserved headings/path examples.
        normalized = [re.sub(r'(?m)^# (?!#).*','',m.replace(base,'<T05 base>').replace(localize_headings(base),'<T05 base>')).replace('各部门汇总.xlsx','').replace('## 描述','').replace('## 何时使用','').replace('## 参考案例','').replace('## 约束条件','').replace('## 输出要求','') for m in messages]
        # Filename/path examples copied from the T05 base remain contractual.
        preserved=('各部门数据.xlsx','数据.xlsx','新文件.xlsx','文件.xlsx','脚本名.py','脚本.py','输出结果')
        for value in preserved: normalized=[m.replace(value,'') for m in normalized]
        check('English prompts reaching LLM have no Chinese prose',all(not HAN.search(m) for m in normalized),repr([re.findall(r'.{0,15}[\u3400-\u9fff].{0,30}',m) for m in normalized if HAN.search(m)]))
    else:
        check('Chinese delivery warning stays exact','⚠️ 本结果未通过完整评审，请先核对' in readme)
        check('Chinese transferability retains original case sensitivity',M._is_transferable('The result is in FILE.XLSX and should be checked.'))


def legacy_checks():
    stage=Path(tempfile.mkdtemp(prefix='i18n_T08_legacy_'))
    shutil.copytree(V3,stage/'v3',ignore=shutil.ignore_patterns('__pycache__','_registry.json','_trials.json','generated','memory','output','_t08_*'))
    fixture_skills(stage/'skills')
    (stage/'.env').write_text('EMBEDDING_ENABLED=false\nSKILL_AUTO_MERGE=false\n',encoding='utf-8')
    env=clean_env(); env.update(APP_LANG='zh',SKILLS_DIR=str(stage/'skills'),LESSON_ENGINE='classic',PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',EMBEDDING_ENABLED='false')
    for module in ('verify_s1','verify_s2','_verify_selftest','_skill_selftest'):
        code='import runpy,socket,dotenv\ndotenv.load_dotenv=lambda *a,**kw:False\n'+\
             'socket.socket.connect=lambda *a,**kw:(_ for _ in ()).throw(AssertionError("offline only"))\n'+\
             f'runpy.run_module("v3.script_agents.{module}",run_name="__main__")\n'
        result=subprocess.run([sys.executable,'-B','-c',code],cwd=stage,env=env,capture_output=True,text=True,encoding='utf-8',timeout=180)
        (stage/(module+'.log')).write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
        check('original isolated '+module,result.returncode==0,result.stdout[-1500:]+result.stderr[-1000:])
        print('LOG',stage/(module+'.log'))


def main():
    if '--legacy' in sys.argv:
        legacy_checks()
    elif '--runtime' in sys.argv:
        runtime_checks()
    else:
        static_checks()
        for lang in ('zh','en'):
            env=clean_env(); env.update(APP_LANG=lang,PYTHONPATH=str(REPO),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',LESSON_ENGINE='classic',EMBEDDING_ENABLED='false')
            result=subprocess.run([sys.executable,'-B','-m','v3.tests.i18n.verify_i18n_T08','--runtime'],cwd=REPO,env=env,capture_output=True,text=True,encoding='utf-8',timeout=90)
            print('\n'.join(lang+': '+line for line in result.stdout.splitlines()))
            check(lang+' mocked runtime',result.returncode==0,result.stderr[-3500:])
    print(f'T08: {sum(RESULTS)} PASS / {len(RESULTS)-sum(RESULTS)} FAIL')
    return int(not all(RESULTS))


if __name__=='__main__':
    raise SystemExit(main())
