"""T09 offline checks: Chinese source equivalence, resources, routing and general tools.

No real LLM, web search, remote MCP or production memory/registries are used.
--legacy runs the unchanged general-agent suite in an isolated repository copy.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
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

V3 = Path(__file__).resolve().parents[2]
REPO = V3.parent
HAN = re.compile(r'[\u3400-\u9fff]')
RESULTS = []

# BASELINE_CONSTANTS
ORIGINAL_AST = {'agents/memory_agent.py': '9cfa7988a11339135838c96ad2f41c322258323b3b04488f3c59234039525090',
 'agents/router_agent.py': '9e6911b556f4fce5aeb8af2e4ecf2f34398e86de9949e6407e2ab1cfafcace59',
 'general_agents/__init__.py': 'eaae6bf71b13b3334ef5391638aa2b8e53781fd06149f0fb0e79bab39bb8163f',
 'general_agents/agent.py': '9b9bb8972c9047714c59a41071722af925efa4538cf849494555e42cced96ef5',
 'general_agents/backends.py': 'd3ecab071e01dc66f19ce36201edbe44685b0bd7bc8605d21b28a8f25b382b89',
 'general_agents/code_check.py': 'bf7be72e4806582260413933fe5de27b3ed906531afe3bc009a6dd50971c4f9b',
 'general_agents/config.py': '7816bb46a9fed0e4d47b230a4edc8bd6ab4c32a44ccaef4913ac72d3c6fa3391',
 'general_agents/documents.py': '9cb27f7f2f96a3f4434e4c18cbe6e55d4cd68c05434bed5a81a1f51bd5d88b37',
 'general_agents/gates.py': 'c14c13c536f7bfeeedc2bb81914bf11fcde28baa7a956b2fae71dd378a965870',
 'general_agents/mcp_tools.py': 'cab99ae7fa519f1ddb82bfd28903cbb1da6d496d807c22129c56f85a65114faf',
 'general_agents/memory.py': '0d313e1b91ee80670869e7efa21e1c7105e9118e12c3966f3f0515e46d4abd4d',
 'general_agents/prompts.py': 'c078e7b2aa17294aea993a4dbc17152d67476254b8c73f0f63ae297dfb854ed3',
 'general_agents/routes.py': '999257789faddd51fb21fcf32e24a4a7d7edc22b6567e4b200b867a9a592451c',
 'general_agents/run_cli.py': 'b6502226f9bfddced452366cb49a13fbfe8546f42589bdb2742655336bd2f712',
 'general_agents/runner.py': '39a188103993f4b34c095c7c7461afcaa67ff7251694418fc3246672416967f1',
 'general_agents/web_search.py': 'f23c6bbb544f43e8696e83e0e544cd8fa8348b804f752d4d633a4127d9c3051b',
 'graph/supervisor.py': '8ff7172c7d5e0c2f22ddbbfb2e686331f84c62683ee066933ed1d6550178b815'}
ORIGINAL_COMMENTS = {'agents/memory_agent.py': '5622aeb20213dba067d47a92db2d171831568502217a475258edc8897529d3c7',
 'agents/router_agent.py': '68d5703f959807538881ba15737c826ce9bc23cb5562710d4a9be6d752b81dcc',
 'general_agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'general_agents/agent.py': '75949d9fb19445607a48b5e96b3d0994d8694396ca8d92d4e080c074a203110e',
 'general_agents/backends.py': '016e92ab3be38538ce3f082a34afa78b1a6f68dd55e68305d2c7a912436e921b',
 'general_agents/code_check.py': '848838975e8cd94ef720a0681012243917a492a4087a0030a2a8d0a777699c93',
 'general_agents/config.py': 'abc0af434cba529653896cb7acbe67a6fcdc68ff1a1c0c768f88a1497e8165bf',
 'general_agents/documents.py': '527a3c7c417887c7be1fc304e8970e515506101fee98ebb569ffd013fb888ed4',
 'general_agents/gates.py': 'edcb2a953d51c1095b97eb71f55ae81a265ec4ac2f707a9d3715b871dc7833ab',
 'general_agents/mcp_tools.py': 'd51417b7fa481d9fcd574585ad5b19b3db5dee75b80b4ec68a886edc45ba8a09',
 'general_agents/memory.py': '7abca4e28152c527a2c6bc76b52b03acdf39d1cbdec83b5d53cdd1fd46364be5',
 'general_agents/prompts.py': '4854cfe975ee2d22608861f0416111d491108e31f638713e00143befa525b9c7',
 'general_agents/routes.py': '67bc57b328c4e7e831f9f57195c30408f2206eb994b40b3254516108af64168b',
 'general_agents/run_cli.py': '8bf6823dc479e47668362533ea0405486cb1c4bb8dfc89d7b076839ecb475094',
 'general_agents/runner.py': '598d69f084736ad07856ecc5596948f9022311b1a64c22d0489c910f1f3256f1',
 'general_agents/web_search.py': '3ea34f9c62554055842b5144736c46254b286ba854e4f7fb70f095446bd3343d',
 'graph/supervisor.py': 'e63dd9179ca3a4cff35145916231deff30bdc88c9f3d60d5a38fb6bc892ab488'}
PROMPT_HASHES = {'agents/memory': {'system': '434a0502fd9edd3f1650f8740f5e8060db3ef41bb0d247b016e902ffc3b32f09',
                   'user': 'fbd733d37407b12dfd148b1c6e570f60e8e5c7424167e3391e9deb9899ad5681'},
 'agents/router': {'system': 'e86ad9f3228f56318f98321cfaeadea9568b2379c7de9fe525079c483bf320aa',
                   'user': 'e91efedb110d00d168c487bad95c6a6b38d951d9dd3e90211d3dc9463b0f945b'},
 'general_agents/assistant': {'gate': '21afae15bf9ab7c6ab3ef21248bbd6f4ff459cdcdc24f02aaf979426763a76dd',
                              'memory': '4b5a8ed05a873655cf8c9973891d11a8f1905a192c79756206b6fe8494b86773',
                              'reviewer': '15887fc96739d7621e6bb58b6032f2b43f604be0b3ec0e6d0e6dd7a7132b37bf',
                              'search_off': '7425163ad49096b40f5dcc74b41cca75c4e3cebf801fcfc43a9585ad86ed8a3e',
                              'shell_local': 'a43b9c0312bfa1de9a33836a53ad703b7f53984f96d436e699c50f37a43a728e',
                              'shell_off': '0e49e40fb2957c9ff870d8b0487159f477afc993fdac9148f0c874fd8560d53c',
                              'system': '244992098d7ed8f0f9818153c294a445a3e157afaba8c91dd75d38b5dcdf96e4'},
 'general_agents/memory': {'extract': '4abf11583d43c3b751e1b4b36bf2ab9c419d7b48520154148731f3dd727afd97',
                           'summary': 'e30bb9e45a6df1887c3991e4a4601553210720bd99178b9fb9ad54af7463741c',
                           'summary_update': '68dd836cdd36502ccd32ff336f2e1e29f87d950e0941503661ecd147444b3e11'},
 'graph/supervisor': {'chat': '5875a07e50ef1ef7b45cdbe7e35717fede6db0c2b589d9ad42b14046ad93bdba'}}
KEYWORDS = {'_ANALYSIS_KWS': {'english': ['analyze',
                               'analyse',
                               'analysis',
                               'visualization',
                               'visualisation',
                               'chart',
                               'trend',
                               'report',
                               'dashboard',
                               'look at',
                               'pattern',
                               'statistics',
                               'overview'],
                   'key': 'route.router_keywords.analyze_analyse_analysis_visualization_visualisation_chart_trend_report_dashboard_look',
                   'original': ['分析', '可视化', '图表', '趋势', '报告', '仪表盘', '看看', '规律', '统计', '概览']},
 '_MINING_KWS': {'english': ['train',
                             'training',
                             'modeling',
                             'modelling',
                             'predict',
                             'classification',
                             'regression',
                             'machine learning',
                             'model',
                             'neural network',
                             'deep learning',
                             'random forest'],
                 'key': 'route.router_keywords.ann_train_training_modeling_modelling_predict_classification_regression_machine_learning',
                 'original': ['训练', '建模', '预测', '分类', '回归', '机器学习', '模型', 'ann', '神经网络', '深度学习', '随机森林']},
 '_PREDICT_KWS': {'english': ['existing model',
                              'pretrained',
                              'pre-trained',
                              'previously trained',
                              'trained model',
                              'apply the model',
                              'use the model',
                              'batch prediction',
                              'score',
                              'inference'],
                  'key': 'route.router_keywords.existing_model_pretrained_pre_trained_previously_trained_trained_model_apply',
                  'original': ['已有模型', '现成模型', '之前训好', '之前训练', '训好的模型', '已训练', '套用模型', '用模型算', '批量预测', '打分', '推理']},
 '_SCRIPT_KWS': {'english': ['script',
                             'tool',
                             'program',
                             'code',
                             'automation',
                             'automate',
                             'later',
                             'every time',
                             'every month',
                             'every week',
                             'regularly',
                             'run it myself',
                             'split sheet',
                             'split table',
                             'merge',
                             'split by column',
                             'aggregate',
                             'pivot',
                             'group by',
                             'sum',
                             'count',
                             'sort',
                             'add a column',
                             'calculated column',
                             'new column',
                             'deduplicate',
                             'clean',
                             'fill missing',
                             'fill blanks',
                             'replace',
                             'remove blank',
                             'convert format',
                             'split column',
                             'combine column',
                             'batch'],
                 'key': 'route.router_keywords.exe_script_tool_program_code_automation_automate_later_every_time',
                 'original': ['脚本',
                              '工具',
                              '程序',
                              '代码',
                              'exe',
                              '自动化',
                              '以后',
                              '每次',
                              '每个月',
                              '每周',
                              '定期',
                              '我自己',
                              '拆表',
                              '拆分',
                              '合并',
                              '分表',
                              '按列分',
                              '汇总',
                              '透视',
                              '分组统计',
                              '求和',
                              '计数',
                              '排序',
                              '加一列',
                              '算一列',
                              '新增列',
                              '计算列',
                              '增加列',
                              '补一列',
                              '去重',
                              '清洗',
                              '补全',
                              '填充',
                              '替换',
                              '去空',
                              '格式转换',
                              '拆列',
                              '合列',
                              '批量']}}
NO_FIELD_FSTRINGS = []
SAMPLES = [('route.supervisor.data_analysis_agent_is_not_ready', {}, '数据分析智能体未就绪'),
 ('memory.memory_agent.saving_analysis_experience', {}, '正在沉淀分析经验...'),
 ('memory.memory_agent.experience_saved_v_lessons', {'v1': 3}, '经验沉淀完成（教训 3 条）'),
 ('general.runner.expected_v_decisions_received_v', {'v1': 2, 'v2': 1}, '需要 2 个决定，收到 1 个'),
 ('general.mcp_tools.connection_exceeded_v_g_s', {'v1': 3.5}, '连接超过 3.5s'),
 ('general.gates.tool_call_limit_reached_v', {'v1': 60}, '工具调用已达 60 次')]
ORIGINAL_VERIFY = '512b09342c2297d0ae68b4c5c9774a53a5522797e266d8f933bbc4fffe8a48b8'
CHINESE_EXCEPTIONS = ['route.router_agent.rewrite_the_original_input_as_a_clear_task_description_removing']

def check(name, condition, detail=''):
    RESULTS.append(bool(condition))
    print(('PASS ' if condition else 'FAIL ') + name + ((' — '+str(detail)) if not condition else ''))


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def comments(source):
    return '\n'.join(t.string for t in tokenize.generate_tokens(io.StringIO(source).readline)
                     if t.type == tokenize.COMMENT)


def formatted(template, values):
    parts = []
    for literal, field, spec, conv in string.Formatter().parse(template):
        if literal:
            if parts and isinstance(parts[-1], ast.Constant): parts[-1].value += literal
            else: parts.append(ast.Constant(literal))
        if field is not None:
            parts.append(ast.FormattedValue(values[field], ord(conv) if conv else -1,
                         ast.JoinedStr([ast.Constant(spec)]) if spec else None))
    return ast.JoinedStr(parts)


def restorer(catalog, loader, relative):
    class Restore(ast.NodeTransformer):
        def visit_Import(self, node):
            return None if relative=='agents/router_agent.py' and ast.unparse(node)=='import re' else node

        def visit_FunctionDef(self, node):
            return None if node.name=='_keyword_hit' else self.generic_visit(node)

        def visit_Assign(self, node):
            if any(isinstance(n,ast.Name) and n.id in ('__doc__','_ORIGINAL_ROUTE_KEYWORDS') for n in node.targets): return None
            return self.generic_visit(node)

        def visit_ImportFrom(self, node):
            if node.module in ('v3.infra.i18n', 'v3.agents.prompts', 'v3.graph.prompts', 'v3.general_agents.prompts'):
                return None
            return node

        def visit_AugAssign(self, node):
            if isinstance(node.target, ast.Name) and node.target.id in KEYWORDS: return None
            return self.generic_visit(node)

        def visit_Call(self, node):
            if isinstance(node.func, ast.Name):
                if node.func.id=='_keyword_hit':
                    return ast.parse(f'any(k in {ast.unparse(node.args[0])} for k in {ast.unparse(node.args[1])})',mode='eval').body
                if node.func.id == 'load_prompt':
                    return ast.Constant(loader(*(ast.literal_eval(a) for a in node.args)))
                if node.func.id == '_t':
                    key = ast.literal_eval(node.args[0])
                    if node.keywords: return formatted(catalog[key], {k.arg:self.visit(k.value) for k in node.keywords})
                    return ast.JoinedStr([ast.Constant(catalog[key])]) if key in NO_FIELD_FSTRINGS else ast.Constant(catalog[key])
                if node.func.id == 'tool' and len(node.keywords) == 1 and node.keywords[0].arg == 'description':
                    return ast.Name('tool', ast.Load())
            return self.generic_visit(node)
    return Restore()


# T13.1: explicit terminology-only snapshots; original baselines remain above.
T13_AST = {'agents/memory_agent.py': 'bf3db677e39b92f236b7b7dbd131558d7e18fb9f2f2fe52c51435356a1c36e18'}
# T14: only get_lessons_for_stage changed: carry literal metadata, adapt selected
# classic bodies and reattach localized provenance. Original/T13 baselines stay
# above; verify_i18n_T14 tests both sources, failure fallback and identity safety.
T14_AST = {'agents/memory_agent.py': '91f80f5a002462864d2c718ada27bdc056800386347bf1d27e73b72c60f9d064'}
T13_PROMPT_HASHES = {'agents/memory': {'system': '10ae22b95eb74104a355102fe9921f30afdd012de675fa2600fc709dd962bc4b'}}


def static_checks():
    from v3.infra.i18n import t
    catalogs={l:json.loads((V3/f'i18n/{l}.json').read_text(encoding='utf-8')) for l in ('zh','en')}
    zh,en=catalogs['zh'],catalogs['en']
    check('catalog key parity',zh.keys()==en.keys())
    check('no duplicate Chinese values',len(zh)==len(set(zh.values())))
    own={k for k in zh if k.startswith(('route.','general.','memory.'))}
    fields=lambda s: sorted((f,sp,c or '') for _,f,sp,c in string.Formatter().parse(s) if f is not None)
    loaders={folder:importlib.import_module(f'v3.{folder}.prompts') for folder in ('agents','graph','general_agents')}
    used=set()
    with patch.dict(os.environ,{'APP_LANG':'zh'}):
        for relative, expected in ORIGINAL_AST.items():
            source=(V3/relative).read_text(encoding='utf-8'); tree=ast.parse(source)
            folder=relative.split('/')[0]
            if relative=='general_agents/prompts.py':
                # Remove only the resource loader added before the original assignments.
                tree.body=[n for n in tree.body if not (
                    isinstance(n,(ast.Import,ast.ImportFrom)) and n.lineno>2 or
                    isinstance(n,ast.FunctionDef) and n.name=='load_prompt' or
                    isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('PROMPT_DIR','_MARKER'))]
            # 2026-11-17: preserve old AST baseline except the repaired LangGraph protocol.
            if relative in ['graph/supervisor.py']:
                for call in ast.walk(tree):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in {"stream", "astream"}:
                        for kw in call.keywords:
                            if kw.arg == "version" and isinstance(kw.value, ast.Constant):
                                check("supported stream protocol: " + relative, kw.value.value == "v2")
                                kw.value.value = "v3"  # Only for comparison with the pre-fix snapshot.
            restored=restorer(zh,loaders[folder].load_prompt,relative).visit(tree)
            check('zh AST baseline (T13 wording / T14 output adaptation declared): '+relative,
                  digest(ast.dump(restored,include_attributes=False))==T14_AST.get(relative,T13_AST.get(relative,expected)))
            check('original comments: '+relative,digest(comments(source))==ORIGINAL_COMMENTS[relative])
            writer_calls=[n for n in ast.walk(ast.parse(source)) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='writer']
            check('no Chinese writer literals: '+relative,not any(isinstance(n,ast.Constant) and isinstance(n.value,str) and HAN.search(n.value) for call in writer_calls for n in ast.walk(call)))
            for n in ast.walk(ast.parse(source)):
                if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='_t':
                    key=ast.literal_eval(n.args[0]); used.add(key)
                    check(f'key exists: {relative}:{n.lineno}',key in zh and key in en)
                    check('placeholder/precision parity: '+key,fields(zh[key])==fields(en[key]))
                    if n.keywords:
                        check('format arguments: '+key,{k.arg for k in n.keywords}=={f for f,_,_ in fields(zh[key])})
        check('every new key has a consumer',own<=used,own-used)
        for key in own:
            if key not in {v['key'] for v in KEYWORDS.values()} and key not in CHINESE_EXCEPTIONS:
                check('English catalog prose: '+key,not HAN.search(en[key]))
        for name,parts in PROMPT_HASHES.items():
            folder,node=name.split('/'); loader=loaders[folder].load_prompt
            for part,expected in parts.items():
                original=loader(node,part)
                with patch.dict(os.environ,{'APP_LANG':'en'}): english=loader(node,part)
                check('prompt zh baseline (T13 wording declared): '+name+'/'+part,digest(original)==T13_PROMPT_HASHES.get(name,{}).get(part,expected))
                check('prompt placeholders: '+name+'/'+part,fields(original)==fields(english))
                if name!='agents/router': check('English prompt prose: '+name+'/'+part,not HAN.search(english))
        from v3.agents import router_agent as router
        check('locked routing labels (general has a separate entry)',router.ROUTE_INTENTS=={'analysis','mining','predict','script','chat'})
        for name,data in KEYWORDS.items():
            check('original zh keyword tuple: '+name,getattr(router,name)==tuple(data['original']))
            check('resource retains Chinese triggers: '+name,en[data['key']].split('|')[:len(data['original'])]==list(data['original']))
            check('English trigger aliases: '+name,en[data['key']].split('|')[len(data['original']):]==data['english'])
            with patch.dict(os.environ,{'APP_LANG':'en'}): prompt=loaders['agents'].load_prompt('router')
            check('English router prompt retains every original trigger: '+name,all(word in prompt for word in data['original']))
        # Missing APP_LANG must keep the original Chinese output.
        with patch.dict(os.environ,{},clear=True):
            check('unset APP_LANG preserves Chinese',t(SAMPLES[0][0],**SAMPLES[0][1])==SAMPLES[0][2])
        for key,args,want in SAMPLES: check('literal Chinese sample: '+key,t(key,**args)==want)
    verify=V3/'tests/studios/verify_general_agents.py'
    check('original general verifier unchanged',hashlib.sha256(verify.read_bytes()).hexdigest()==ORIGINAL_VERIFY)
    for folder,module in loaders.items():
        base=V3/folder/'prompts'
        check('paired filenames: '+folder,{p.name for p in (base/'zh').glob('*.md')}=={p.name for p in (base/'en').glob('*.md')})
        with tempfile.TemporaryDirectory(prefix='T09_prompt_') as td:
            root=Path(td); (root/'zh').mkdir(); (root/'en').mkdir()
            (root/'zh/test.md').write_text('<!-- prompt:system -->\n原文\n',encoding='utf-8')
            warnings=[]
            from loguru import logger
            sink=logger.add(lambda msg:warnings.append(str(msg)),level='WARNING')
            try:
                with patch.object(module,'PROMPT_DIR',root),patch.dict(os.environ,{'APP_LANG':'en'}):
                    check('missing file fallback: '+folder,module.load_prompt('test')=='原文\n')
                    (root/'en/test.md').write_text('<!-- prompt:other -->\nother',encoding='utf-8')
                    check('missing part fallback: '+folder,module.load_prompt('test')=='原文\n')
                    check('fallback warns: '+folder,len(warnings)==2)
            finally: logger.remove(sink)


def clean_env():
    keep={'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA',
          'PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA','HOMEDRIVE','HOMEPATH','SYSTEMDRIVE','NUMBER_OF_PROCESSORS','OS'}
    return {k:v for k,v in os.environ.items() if k.upper() in keep}


def legacy_checks(original=None):
    stage=Path(tempfile.mkdtemp(prefix='i18n_T09_legacy_'))
    shutil.copytree(V3,stage/'v3',ignore=shutil.ignore_patterns('__pycache__','_registry.json','_trials.json','generated',
        'memory','output','logs','docs_开发日志','11月新的开发日志','_t09_*'))
    if original:
        for relative in ORIGINAL_AST:
            shutil.copy2(Path(original)/relative,stage/'v3'/relative)
    (stage/'.env').write_text('LESSON_ENGINE=classic\nEMBEDDING_ENABLED=false\n',encoding='utf-8')
    env=clean_env(); env.update(APP_LANG='zh',PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',LESSON_ENGINE='classic',EMBEDDING_ENABLED='false')
    code='''import runpy, socket, dotenv
dotenv.load_dotenv=lambda *a,**kw:False
real_connect=socket.socket.connect
def connect(s,address):
    if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1','localhost'): return real_connect(s,address)
    raise AssertionError('offline only')
socket.socket.connect=connect
runpy.run_module('v3.tests.studios.verify_general_agents',run_name='__main__')
'''
    result=subprocess.run([sys.executable,'-B','-c',code],cwd=stage,env=env,capture_output=True,text=True,encoding='utf-8',timeout=240)
    log=stage/'general_verify.log'; log.write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
    check('original isolated general-agent suite',result.returncode==0,result.stdout[-2000:]+result.stderr[-1000:])
    print('LOG',log)


def runtime_checks():
    with ExitStack() as stack:
        root=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='i18n_T09_runtime_')))
        old_cwd=os.getcwd(); os.chdir(root); stack.callback(os.chdir,old_cwd)
        skills=root/'skills'; skills.mkdir(); (skills/'mcp').mkdir()
        shutil.copy2(V3/'skills/_viz_bases.yaml',skills/'_viz_bases.yaml')
        (skills/'_registry.json').write_text('{"skills": []}',encoding='utf-8')
        for lang in ('zh','en'):
            source=V3/'skills'/('en' if lang=='en' else '')/'general'
            dest=skills/('en' if lang=='en' else '')/'general'
            shutil.copytree(source,dest)
        stack.enter_context(patch.dict(os.environ,{'SKILLS_DIR':str(skills),'GENERAL_MEMORY':'false','LESSON_ENGINE':'classic','GENERAL_SHELL_BACKEND':'off'}))
        import dotenv
        stack.enter_context(patch.object(dotenv,'load_dotenv',lambda *a,**kw:False))
        connect=socket.socket.connect
        def offline_connect(s,address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1','localhost'): return connect(s,address)
            raise AssertionError('offline test attempted external connection')
        stack.enter_context(patch.object(socket.socket,'connect',offline_connect))
        asyncio.run(runtime_async(root,skills,stack))


async def runtime_async(root,skills,stack):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.types import Command
    from v3.infra.i18n import get_lang, t
    from v3.agents import router_agent as R, memory_agent as M
    from v3.graph import supervisor as S
    from v3.ann_predict import registry
    from v3.general_agents import gates as G, documents as D, code_check as C, web_search as W
    from v3.general_agents import routes as H, runner, memory as GM, backends as B, prompts as P, mcp_tools as MT
    from v3.general_agents.agent import create_general_agent, subagent_specs
    import v3.lesson_wiki.general as wiki
    lang=get_lang(); visible=[]; llm_messages=[]
    models=[]
    stack.enter_context(patch.object(registry,'list_models',lambda:list(models)))
    stack.enter_context(patch.object(wiki,'prompt_section',lambda *a:('',[])))
    stack.enter_context(patch.object(GM,'DB_PATH',root/'memory/general.db'))
    check('route labels remain fixed at runtime',R.ROUTE_INTENTS=={'analysis','mining','predict','script','chat'})
    from langchain_core.utils.function_calling import convert_to_openai_tool
    for cls in (R.RouteDecision,M.MemorySummaryModel,GM.MemoryItem,GM.MemoryUpdate):
        schema=convert_to_openai_tool(cls)['function']
        prose=json.dumps(schema,ensure_ascii=False)
        if lang=='en':
            # The original filler examples in cleaned_query are retained as quoted input.
            prose=prose.replace('那个啥、帮我看看、随便','<input examples>')
            check('English structured schema: '+cls.__name__,not HAN.search(prose),prose)
    for name,data in KEYWORDS.items():
        expected=tuple(data['original'])+tuple(k for k in data['english'] if k not in data['original']) if lang=='en' else tuple(data['original'])
        check('runtime bilingual trigger tuple: '+name,getattr(R,name)==expected)
        corpus=['fixture','',*(prefix+k+suffix for k in data['original'] for prefix,suffix in (('',''),('before','after')))]
        original=tuple(data['original'])
        check('original substring semantics retained: '+name,all(R._keyword_hit(msg,original)==any(k in msg for k in original) for msg in corpus))
    for msg,has_file,intent,clarify in [('你好',False,'chat',False),('分析数据',False,'chat',True),('训练模型',True,'mining',False),
        ('写个脚本分析这表',True,'script',False),('按部门汇总',True,'script',False),('看看数据趋势',True,'analysis',False),('',True,'analysis',False)]:
        got=R._rule_based_route(msg,has_file)
        check('Chinese deterministic routing: '+repr(msg),(got.intent,got.needs_clarify)==(intent,clarify))
        visible += [got.reasoning,got.clarify_question]+([got.cleaned_query] if not msg else [])
    if lang=='en':
        for msg,intent in [('train a model','mining'),('write a script to analyze the table','script'),('merge the sheets','script'),
                           ('deduplicate rows','script'),('report trends','analysis'),('show a dashboard','analysis')]:
            check('English deterministic routing: '+msg,R._rule_based_route(msg,True).intent==intent)
        check('English missing-file clarification',R._rule_based_route('train a model',False).needs_clarify)
        for msg in ('give me a summary report','report account trends','chart discounted revenue','provide an overview of consumer data'):
            check('English word boundaries avoid false script route: '+msg,R._rule_based_route(msg,True).intent=='analysis')
        check('English plural triggers supported',R._rule_based_route('create reusable scripts',True).intent=='script')
        check('English plural analysis triggers without file ask for upload',R._rule_based_route('charts',False).needs_clarify)
    model={'target_column':'target','raw_input_columns':['feature']}; models.append(model)
    for msg in (['用已有模型预测']+(['use the existing model'] if lang=='en' else [])):
        check('existing-model routing: '+msg,R._rule_based_route(msg,True).intent=='predict')
    missing={'columns':[{'name':'feature'}]}; labeled={'columns':[{'name':'feature'},{'name':'target'}]}
    check('target absent suggests prediction',R._rule_based_route('预测target',True,missing).intent=='predict')
    check('target present suggests training',R._rule_based_route('预测target',True,labeled).intent=='mining')
    visible += [R._format_file_brief(None),R._format_file_brief(labeled),R._format_model_brief()]
    models.clear(); visible.append(R._format_model_brief())
    with patch.object(registry,'list_models',side_effect=ValueError('fixture registry error')):
        visible.append(R._format_model_brief())
        check('registry failure safely falls back',not R._has_usable_model() and not R._looks_like_predict_data(missing))

    class FakeStructured:
        result=None
        error=False
        def __init__(self,*a,**kw): pass
        def with_structured_output(self,*a,**kw): return self
        def invoke(self,messages):
            llm_messages.extend(str(m.content) for m in messages)
            if self.error: raise RuntimeError('fixture unavailable')
            return self.result
    stack.enter_context(patch.object(R,'ChatOpenAI',FakeStructured))
    def decision(intent='analysis',confidence=.95,needs_clarify=False,**kw):
        return R.RouteDecision(intent=intent,cleaned_query='fixture request',target_column='',confidence=confidence,
            needs_clarify=needs_clarify,clarify_question='',reasoning='fixture reason',**kw)
    route=R.create_router('http://fixture','dummy')
    FakeStructured.result=decision('chat'); got=route('写个脚本',True,labeled)
    check('LLM chat corrected by script signal',got['intent']=='script' and not got['needs_clarify'])
    FakeStructured.result=decision('chat'); got=route('模型分析',True,labeled)
    check('model-analysis ambiguity asks user',got['intent']=='analysis' and got['needs_clarify'])
    FakeStructured.result=decision('mining',needs_clarify=True); got=route('训练模型',True,labeled)
    check('high-confidence mining defers target confirmation downstream',got['intent']=='mining' and not got['needs_clarify'])
    FakeStructured.result=decision('analysis'); got=route('按部门汇总',True,labeled)
    check('analysis-script disagreement asks user',got['needs_clarify'])
    FakeStructured.result=decision('predict'); got=route('预测target',True,missing)
    check('prediction without any model corrected to mining',got['intent']=='mining')
    FakeStructured.result=decision('general'); got=route('hello',False)
    check('invented general route label rejected',got['intent']=='chat')
    FakeStructured.result=decision(confidence=.2); got=route('',False)
    check('low confidence keeps localized clarification',got['needs_clarify'] and bool(got['clarify_question']))
    visible.append(got['clarify_question'])
    FakeStructured.error=True; got=route('训练模型',False)
    check('LLM failure falls back without changing protocol',got['intent']=='chat' and got['needs_clarify'] and set(got)=={'intent','cleaned_query','target_column','confidence','needs_clarify','clarify_question','reasoning'})
    visible += [got['reasoning'],got['clarify_question']]

    events=[]; stack.enter_context(patch.object(S,'get_stream_writer',lambda:events.append))
    async def no_think(writer,text,**kw): writer({'type':'think','content':text,'stage':kw['stage']})
    stack.enter_context(patch.object(S,'_stream_think',no_think))
    def fixed_router(intent,clarify=False):
        return lambda *a,**kw:dict(intent=intent,cleaned_query='',target_column='',confidence=.9,needs_clarify=clarify,clarify_question='fixture question',reasoning='fixture reason')
    async def invoke_graph(graph,state):
        return await graph.ainvoke(state,{'configurable':{'thread_id':state['thread_id']}})
    for intent in ('analysis','mining','predict','script','chat'):
        graph=S.create_supervisor_agent(fixed_router(intent),None,None)
        out=await invoke_graph(graph,{'has_file':True,'file_path':str(root/'input.xlsx'),'thread_id':intent})
        check('supervisor missing '+intent+' emits error',out['sub_result']=={'intent':intent,'handled':False} and events[-1]['type']=='error')
        visible.append(events[-1]['message'])
    graph=S.create_supervisor_agent(fixed_router('analysis',True),None,None)
    out=await invoke_graph(graph,{'has_file':False,'thread_id':'missing_file'})
    check('missing file uses clarify event',events[-1]['type']=='clarify' and out['sub_result']['intent']=='clarify')
    class FakeSubgraph:
        seen=None
        async def astream(self,inp,**kw):
            self.seen=inp
            yield ('custom',{'type':'progress','message':'fixture subgraph event'})
            yield ('updates',{'done':{}})
    sub=FakeSubgraph()
    graph=S.create_supervisor_agent(fixed_router('analysis',True),sub,None,script_agent=sub,predict_agent=sub)
    models.append(model)
    config={'configurable':{'thread_id':'ambiguous'}}
    await graph.ainvoke({'has_file':True,'file_path':'input.xlsx','file_name':'input.xlsx','thread_id':'ambiguous'},config)
    snapshot=await graph.aget_state(config); payload=snapshot.tasks[0].interrupts[0].value
    check('ambiguity interrupt preserves labels and option values',payload['kind']=='ambiguous_intent' and {o['value'] for o in payload['options']}=={'analysis','mining','predict','script'})
    visible += [payload['question']]+[o['label'] for o in payload['options']]
    out=await graph.ainvoke(Command(resume={'action':'pick','intent':'script'}),config)
    check('selected script resumes with original file',out['sub_result']['intent']=='script' and sub.seen['file_path']=='input.xlsx' and out['sub_result']['nodes_run']==1)
    visible += [str(sub.seen['messages'][0].content),sub.seen['user_intent']]
    models.clear()
    graph=S.create_supervisor_agent(fixed_router('analysis',True),sub,None,script_agent=sub,predict_agent=sub)
    config={'configurable':{'thread_id':'no_model'}}
    await graph.ainvoke({'has_file':True,'thread_id':'no_model'},config)
    snapshot=await graph.aget_state(config); payload=snapshot.tasks[0].interrupts[0].value
    check('no unusable predict choice without a model','predict' not in {o['value'] for o in payload['options']})
    class FakeChat:
        async def astream(self,messages):
            llm_messages.extend(str(m.content) for m in messages)
            yield SimpleNamespace(content='fixture chat')
    graph=S.create_supervisor_agent(fixed_router('chat'),None,None,chat_llm=FakeChat())
    await invoke_graph(graph,{'thread_id':'chat'})
    check('chat streaming preserves token/done events',[e['type'] for e in events[-2:]]==['chat_token','chat_done'])

    # Real on-disk documents and syntax checks, in the temporary workspace only.
    workspace=root/'workspace'; workspace.mkdir()
    (workspace/'ok.py').write_text('print(1)\n',encoding='utf-8')
    (workspace/'bad.py').write_text('def broken(:\n',encoding='utf-8')
    (workspace/'never.py').write_text("open('should_not_exist.txt','w').write('x')",encoding='utf-8')
    (workspace/'data.json').write_text('{"amount": 12}',encoding='utf-8')
    (workspace/'empty.txt').write_bytes(b'')
    (workspace/'binary.txt').write_bytes(b'a\x00b')
    from openpyxl import Workbook
    wb=Workbook(); wb.active.title='Data'; wb.active.append(['id','amount']); wb.active.append(['001',12]); wb.save(workspace/'data.xlsx'); wb.close()
    import fitz
    pdf=fitz.open(); page=pdf.new_page(); page.insert_text((72,72),'fixture PDF'); pdf.save(workspace/'data.pdf'); pdf.close()
    import docx
    doc=docx.Document(); doc.add_paragraph('fixture Word'); doc.save(workspace/'data.docx')
    from pptx import Presentation
    ppt=Presentation(); slide=ppt.slides.add_slide(ppt.slide_layouts[1]); slide.shapes.title.text='fixture PPT'; ppt.save(workspace/'data.pptx')
    check_tool=C.make_check_code_tool(workspace,G._ws_file); doc_tool=D.make_read_document_tool(workspace,G._ws_file)
    for path,ok in [('/ok.py',True),('/bad.py',False),('/missing.py',False),('/never.py',True)]:
        text=check_tool.invoke({'file_path':path}); visible.append(text)
        check('syntax tool '+path,text.startswith('Error:')!=ok)
    check('syntax checks never run the script',not (workspace/'should_not_exist.txt').exists())
    for name,marker in [('data.xlsx','001'),('data.pdf','fixture PDF'),('data.docx','fixture Word'),('data.pptx','fixture PPT'),('data.json','amount')]:
        text=doc_tool.invoke({'file_path':'/'+name}); visible.append(text)
        check('real document read: '+name,marker in text and not text.startswith('Error:'))
    for args in ({'file_path':'/missing.txt'},{'file_path':'/data.xlsx','sheet':'Missing'}, {'file_path':'/data.pdf','pages':'bad'}, {'file_path':'/binary.txt'}):
        text=doc_tool.invoke(args); visible.append(text); check('document failure retains Error prefix',text.startswith('Error:'))
    visible += [doc_tool.invoke({'file_path':'/empty.txt'}),D._cut('x'*(D.MAX_CHARS+1),'fixture hint')]
    outside=(root/'outside.txt').resolve().as_posix()
    visible += [B.ReadOnlyBackend(None)._deny(),B.to_virtual(outside,workspace)[1],B.WorkDirBackend(workspace).execute('').output]
    check('absolute path outside working directory remains blocked',bool(B.to_virtual(outside,workspace)[1]))
    search=W.make_web_search_tool(lambda query,n:[{'title':'fixture','content':'fixture result','url':'https://example.test'}])
    text=await search.ainvoke({'query':'fixture'}); visible.append(text)
    check('web search uses injected fixture and keeps links','https://example.test' in text)
    visible.append(await search.ainvoke({'query':''}))
    with patch.object(W,'enabled',lambda:False):
        text=await W.make_web_search_tool().ainvoke({'query':'fixture'}); visible.append(text)
        check('unconfigured search gives settings guidance',text==W.NOT_CONFIGURED and 'Tavily' in text)

    # Real gate tools: failed evidence, absent/empty files, valid delivery and review.
    gate=G.GateState(); emitted=[]
    verify,submit=G.make_gate_tools(gate,workspace,emit=emitted.append)
    for ids in ([],['missing']):
        text=verify.invoke({'method':'fixture readback','evidence_call_ids':ids,'passed':True}); visible.append(text)
        check('invalid evidence rejected',text.startswith(G.VERIFY_REJECT) and not G.result_ok('record_verification',ToolMessage(content=text,tool_call_id='v')))
    gate.record_rejected('r','execute',{})
    text=verify.invoke({'method':'fixture','evidence_call_ids':['r'],'passed':True}); visible.append(text)
    check('rejected operation cannot be evidence',not gate.passed_verifications())
    text=submit.invoke({'files':['/data.xlsx'],'summary':'fixture'}); visible.append(text)
    check('delivery requires verified evidence',text.startswith(G.DELIVER_REJECT) and gate.delivered is None)
    gate.calls['read']=G.CallRecord('read_document',True,'fixture readback')
    text=verify.invoke({'method':'fixture readback','evidence_call_ids':['read'],'passed':True}); visible.append(text)
    check('real successful evidence accepted',bool(gate.passed_verifications()))
    for filename in ('missing.xlsx','empty.txt'):
        text=submit.invoke({'files':['/'+filename],'summary':'fixture'}); visible.append(text)
        check('bad delivery file rejected: '+filename,text.startswith(G.DELIVER_REJECT))
    gate.reviewed,gate.concerns=G.parse_concerns('None')
    check('English no-concern result retains parser contract',gate.reviewed and not gate.concerns)
    for marker in ('无','没有','无疑点','none','None'):
        check('existing review marker: '+marker,G.parse_concerns(marker)==(True,[]))
    text=submit.invoke({'files':['/data.xlsx'],'summary':'fixture delivered'}); visible.append(text)
    check('verified delivery accepted',gate.delivered['files']==['data.xlsx'])
    for text in (G.REJECT_MSG,G.BUDGET_MSG,G.VERIFY_REJECT+': fixture',G.DELIVER_REJECT+': fixture'):
        check('localized failure prefixes remain failures',not G.result_ok('fixture',ToolMessage(content=text,tool_call_id='f')))
    check('binary model feedback is localized',all(c['type']=='text' for c in G.text_only(ToolMessage(content=[{'type':'image','base64':'QUJD','mime_type':'image/png'}],tool_call_id='i')).content))

    # Actual DeepAgents workflow with a scripted model; no external MCP or LLM.
    class ScriptModel(BaseChatModel):
        steps:list=[]
        reviewer:list=[]
        @property
        def _llm_type(self): return 'T09-fixture'
        def bind_tools(self,tools,**kw): return self
        def _generate(self,messages,stop=None,run_manager=None,**kw):
            q=self.reviewer if P.REVIEWER_PROMPT.splitlines()[0] in str(messages[0].content) else self.steps
            llm_messages.append(str(messages[0].content))
            step=q.pop(0) if q else 'fixture finished'
            msg=AIMessage(content=step) if isinstance(step,str) else AIMessage(content='',tool_calls=[{'name':n,'args':args,'id':cid,'type':'tool_call'} for n,args,cid in step])
            return ChatResult(generations=[ChatGeneration(message=msg)])
    def tool(name,args,cid): return [(name,args,cid)]
    model_llm=ScriptModel(steps=[tool('write_file',{'file_path':'/delivered.txt','content':'fixture output'},'w'),
        tool('read_file',{'file_path':'/delivered.txt'},'rd'),
        tool('record_verification',{'method':'fixture readback','evidence_call_ids':['rd'],'passed':True},'v'),
        tool('task',{'subagent_type':'reviewer','description':'Inspect /delivered.txt'},'rev'),
        tool('submit_deliverable',{'files':['/delivered.txt'],'summary':'fixture summary'},'deliver'),'fixture final'],reviewer=['None'])
    h=await create_general_agent(thread_id='fixture',llm=model_llm,shell_backend='off',entries=[],work_dir=workspace,search_fn=lambda q,n:[])
    try:
        rec=await runner.drive(h,'fixture task',lambda *a:True,emitted.append)
        check('scripted full agent verifies, reviews, delivers',rec['delivered'] and rec['verified'] and rec['reviewed'] and not rec['concerns'],rec)
        check('scripted artifact exists and matches actual output',(workspace/'delivered.txt').read_text()=='fixture output')
        llm_messages.append(h.system_prompt)
        for item in h.gate.calls.values(): visible.append(item.digest)
    finally: h.close()
    # Reject a command, then try a different command: second attempt never asks again.
    decisions=[]
    rejected_model=ScriptModel(steps=[tool('execute',{'command':'Write-Output fixture'},'x1'),
        tool('execute',{'command':'Write-Output changed'},'x2'),'fixture stopped'])
    h=await create_general_agent(thread_id='reject',llm=rejected_model,shell_backend='local',entries=[],work_dir=workspace)
    try:
        def reject(*args): decisions.append(args); return False
        rec=await runner.drive(h,'fixture rejection',reject,emitted.append)
        check('user rejection blocks retries without new approval',len(decisions)==1 and rec['rejected']==['execute'] and not rec['delivered'])
        check('rejected commands never execute',h.gate.calls['x1'].rejected and h.gate.calls['x2'].rejected)
        visible.extend(c.digest for c in h.gate.calls.values())
    finally: h.close()

    session=H.Session(handle=SimpleNamespace(toolset=SimpleNamespace(risk={})),run=runner.RunState(task='fixture'))
    for event in emitted:
        mapped=H.to_route_sse(session,event)
        visible.extend(data.get('message','') for _,data in mapped)
        check('SSE wrapper uses existing event names',all(name in {'progress','interrupt','chat_token','chat_done','error'} for name,_ in mapped))
    rejected=H.to_route_sse(session,{'type':'tool_result','tool':'execute','ok':False,'digest':t('general.gates.user_rejected')})
    check('localized rejection consumer preserves think category',rejected[0][1]['kind']=='think')
    visible.append(rejected[0][1]['message'])
    visible.append(H._question(session,{'action_requests':[{'name':'execute','args':{'command':'fixture'}},{'name':'edit_file','args':{'file_path':'/ok.py','old_string':'x','new_string':'y','replace_all':True}}]}))
    check('approval option values remain unchanged',{o['value'] for o in H.OPTIONS}=={'approve','reject'} and H.KIND=='general_tool_approve' and H.INTENT=='general')
    check('unknown approval defaults to reject',not H.parse_answer({'action':'pick','value':'unknown'}))
    visible += [H._final_text({'thread_id':'fixture','calls':{'x':{'tool':'execute'}},'files':['delivered.txt'],'concerns':['fixture concern']}),
        H._final_text({'thread_id':'fixture','calls':{},'files':[]}),
        H._describe({'name':'edit_file','args':{'file_path':'/ok.py','old_string':'x','new_string':'y'}})]

    # Temporary SQLite memory, summary templates and extracted memories.
    visible += [GM.add_memory('bad','fixture preference'),GM.add_memory('preference','x'),GM.add_memory('preference','password=fixture')]
    remember=GM.make_remember_tool('fixture'); text=remember.invoke({'content':'Always prefer CSV output'}); visible.append(text)
    check('remember writes only temporary SQLite',GM.DB_PATH.is_file() and any(m['content']=='Always prefer CSV output' for m in GM.list_memories()))
    GM.add_turn('session','turn1','fixture original request','fixture result')
    import langmem.short_term as short
    async def summarize(msgs,**kwargs):
        llm_messages.append(str(kwargs['initial_summary_prompt'].invoke({'messages':msgs}).to_messages()[-1].content))
        return SimpleNamespace(running_summary=None)
    class SummaryModel:
        def bind(self,**kw): return self
    with patch.object(short,'asummarize_messages',summarize):
        visible.append(await GM.prompt_block(session_id='session',servers=[],llm=SummaryModel()))
    extraction=[]
    async def extract(prompt):
        extraction.append(prompt)
        return GM.MemoryUpdate(add=[GM.MemoryItem(kind='preference',content='Prefer Markdown output')],obsolete=[])
    record={'thread_id':'memory_task','task':'fixture request','summary':'fixture summary','delivered':True,'verified':True,'calls':{'c':{'tool':'read_file','ok':True,'digest':'fixture'}}}
    result=await GM.after_task(record,session_id='memory_session',extractor=extract)
    check('verified delivery extracts memory with fixture model',bool(result['added']) and bool(extraction))
    llm_messages += extraction
    check('unverified task never extracts memory',bool((await GM.after_task({**record,'verified':False},session_id='',extractor=extract))['skipped']))
    for spec in subagent_specs(None,workspace): visible.extend([spec['description'],spec['system_prompt']])
    for tool_obj in (check_tool,doc_tool,search,remember,verify,submit): visible.append(tool_obj.description)
    visible.append(MT.skill_index([]))

    # The shared analysis-memory node also runs with fake summaries and temporary files.
    stack.enter_context(patch.object(M,'MEMORY_DIR',root/'analysis_memory'))
    stack.enter_context(patch.object(M,'ENTRIES_DIR',root/'analysis_memory/entries'))
    stack.enter_context(patch.object(M,'INDEX_FILE',root/'analysis_memory/index.jsonl'))
    stack.enter_context(patch.object(M,'get_stream_writer',lambda:events.append))
    stack.enter_context(patch.object(M,'ChatOpenAI',FakeStructured))
    from v3 import log_config
    stack.enter_context(patch.object(log_config,'read_thread_errors',lambda *a:[]))
    FakeStructured.error=False
    FakeStructured.result=M.MemorySummaryModel(summary='fixture summary',lessons_learned=['fixture lesson'])
    mem_node=M.create_memory_node('http://fixture','dummy')
    state={'thread_id':'fixture_mem','data_profile':{'row_count':2,'column_count':2,'columns':[{'name':'amount','dtype':'int64'}]},
           'analysis_plan':['viz_category'],'cleaning_summary':'fixture cleaning','executed_code':[{'stage':'viz_category','success':False,'error':'fixture error'}]}
    result=mem_node(state)
    check('analysis memory writes to temporary location',Path(result['memory_file_path']).is_file() and result['memory_entry']['summary']=='fixture summary')
    FakeStructured.error=True; result=mem_node({**state,'thread_id':'fallback'})
    check('analysis memory outage preserves fallback',bool(result['memory_entry']['summary']) and result['memory_entry']['lessons_learned']==[])
    visible += [result['memory_entry']['summary']]+[e.get('message','') for e in events]
    visible += [M._format_decisions(M._extract_decisions(state)),M._format_outcomes(M._extract_outcomes(state)),M._format_error_logs([])]
    if lang=='en':
        check('English user/tool feedback has no Chinese prose',all(not HAN.search(s) for s in visible),[s for s in visible if HAN.search(s)])
        # Chinese routing triggers and quoted input examples are deliberately retained only here.
        normalized=[m.replace(R._SYSTEM_PROMPT,'<router triggers>') for m in llm_messages]
        for value in ('写个脚本','模型分析','训练模型','按部门汇总','预测target'):
            normalized=[m.replace(value,'<original user input>') for m in normalized]
        check('English LLM prompts have no unexpected Chinese prose',all(not HAN.search(m) for m in normalized),[re.findall(r'.{0,12}[\u3400-\u9fff].{0,25}',m) for m in normalized if HAN.search(m)])
    else:
        check('Chinese reviewer prompt remains exact',P.REVIEWER_PROMPT.startswith('你是交付前的评审。'))


def main():
    if '--legacy' in sys.argv: legacy_checks()
    elif '--runtime' in sys.argv: runtime_checks()
    else:
        static_checks()
        for lang in ('zh','en'):
            env=clean_env(); env.update(APP_LANG=lang,PYTHONPATH=str(REPO),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',LESSON_ENGINE='classic',EMBEDDING_ENABLED='false')
            result=subprocess.run([sys.executable,'-B','-m','v3.tests.i18n.verify_i18n_T09','--runtime'],cwd=REPO,env=env,capture_output=True,text=True,encoding='utf-8',timeout=120)
            print('\n'.join(lang+': '+line for line in result.stdout.splitlines()))
            check(lang+' mocked runtime',result.returncode==0,result.stderr[-4000:])
    print(f'T09: {sum(RESULTS)} PASS / {len(RESULTS)-sum(RESULTS)} FAIL')
    return int(not all(RESULTS))


if __name__=='__main__':
    raise SystemExit(main())
