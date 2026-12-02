"""T06 离线验收。默认检查静态契约及双语模拟节点；--sub-agents 跑隔离回归。

不导入 v3.main，不读取 .env、生产注册表或记忆库。完整旧套件只在临时副本运行，
提供合成注册表和 .env，关闭 dotenv 和外网（允许套件自己的 loopback HTTP）。
"""
from __future__ import annotations

import ast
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
from unittest.mock import patch

V3 = Path(__file__).resolve().parents[2]
REPO = V3.parent
HAN = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
RESULTS: list[bool] = []
# 改动前本地源码的 AST 与注释指纹；v3 尚未入 git，不能用 git show 取基线。
# 2026-11-17: explicit review_status replaces translated-text degradation detection.
# Behavior is covered by verify_analysis_output_i18n; retain original baselines.
VISUAL_I18N_AST = {"analysis_agents/graph/analysis_gen_code_subagent.py": "97f54db407ff2177ed1c0281ac25d54c326e311a2d5ebdfa144228fc46f738fd"}
INSIGHT_I18N_AST = {"analysis_agents/agents/insight_agent.py": "bcec709de7764245d64f47927442c165496f7731e8c3857947fdea2f19f7d4be"}
VISUAL_I18N_COMMENTS = {"analysis_agents/graph/analysis_gen_code_subagent.py": "16355e6dbcf04feaf790a493b77b1768d080150e9184092e96e2ef1552633a21"}
ORIGINAL_AST = {'agents/skill_gen_agent.py': '49530dda3a7b00a6404197fb5f64d07749d90332dfdd0a018a9b808109ba8a2e',
 'analysis_agents/__init__.py': 'd802a83eebe3bb462e24fb4d4ee5aeb99503251b2cdeb7f274e82511d2843217',
 'analysis_agents/agents/__init__.py': 'aa3e50ded3acd588cbfab957cb724b4a9a7aeb2795bc206434f4b227e29772ae',
 'analysis_agents/agents/chart_insights.py': '1da84ac14b1f56a34c4d6c0cc85247c8edb1441d35cd631b8450291a96a6482f',
 'analysis_agents/agents/complexity_router.py': '29839ab27be7a989df21d6be729f12286f14529a01a417aa12255e5734aeef53',
 'analysis_agents/agents/data_cleaning_agent.py': '8c11630fa389feeb0d80260437e1297eccb3215f2888663bbcf39399c845a8d6',
 'analysis_agents/agents/insight_agent.py': '452dccbf7145450af7e1be2524a29e8abaa1ab5d08762859dc77599cfdf127b3',
 'analysis_agents/agents/multimodal_review.py': '0953fa74675c2df2e6100b4072f4961a39c8fde57b13f3191a63025cbdb59f73',
 'analysis_agents/agents/planning_agent.py': '22267fe563ca5463d41090d3b02f08f3ba3019b70719882242dc51278cc966c9',
 'analysis_agents/agents/review_choice.py': 'e4eb96339d43d17d86e09308ce4c61c522780ed55e1432bd263cda2a4ef00f73',
 'analysis_agents/agents/review_expert.py': '6ca05f49496b940484979d6dd7374ba7625a5a4d3fcd50f379e13d184105c0d7',
 'analysis_agents/agents/skill_select.py': '0b822fe2273abd5680b48386b6f3ae325f2dd0685330372f34f72e5c6d06af3a',
 'analysis_agents/agents/ui_design_agent.py': '299e1684421df2a9415e2b3d94166dcf967d7bcd353ec01fc5d3b06ef4c411ee',
 'analysis_agents/agents/viz_eligibility.py': 'ef43305cbed3a6882e17d1ed117698064b762bb09b19a0e08765efb979ce7ce5',
 'analysis_agents/graph/__init__.py': '39406dfbd76da02febff80943fac7f24f00b97472609c3cbe3578599ea2ca707',
 'analysis_agents/graph/analysis_gen_code_subagent.py': '1d2bf170bdc5ddcf2806162e8bdb5011bb022d9bf5249f011b0346f2c76418a9',
 'analysis_agents/graph/analysis_subagent.py': 'e390e071ae3520ad92e8bad2eac30f57f2719ead3378aaae049b4e27af93486a',
 'analysis_agents/state.py': 'aedfaa5cc44362022b182fc424c1c5dd10112913d4a48d75f8549b2b105290f6'}
ORIGINAL_COMMENTS = {'agents/skill_gen_agent.py': '9a932e2f3ea5073487d9e6ebdee1425bada321b32c893a5bf143378cbbaac45e',
 'analysis_agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'analysis_agents/agents/__init__.py': '880ca710c1d2c87d01fea917f09eb86db8ffb34a37dfc4118b90766f06214398',
 'analysis_agents/agents/chart_insights.py': '8eb88abace5da643cfcb8cff05c2262935e423e3f072657d8f1db72ad4290225',
 'analysis_agents/agents/complexity_router.py': 'b867506c69faba6642c721a98f9fcec98787efa977b6ba9e178d6afed82e22ac',
 'analysis_agents/agents/data_cleaning_agent.py': 'abe7804c998ff73f3278da97a6ca81365d18c705eb5003d4f8a94c228ded04c9',
 'analysis_agents/agents/insight_agent.py': 'fe8f6b6cbe52591748fc9dff66c3deb46641c9c5d725cbf0ffd99d038ffa2838',
 'analysis_agents/agents/multimodal_review.py': 'a5038506ef7c57fab04c2b19756b45f2e7532a3b61b5a268aa93eb3cb70ede21',
 'analysis_agents/agents/planning_agent.py': '76d2cd78d0c73a32c64359ba7a671ee8674402b9c478dfa8d663bba618775b21',
 'analysis_agents/agents/review_choice.py': 'f83a06ebfc5ce700d0adb8fa5b4fd6ed8994cd8139332cd746b3df3de9b363aa',
 'analysis_agents/agents/review_expert.py': 'd1411f43339c290bf40e02c91bd67f927d2727aea373e7d5c7a44906b05fb853',
 'analysis_agents/agents/skill_select.py': '9f78ba5902c38d109795eb3d940cc0da74e8523f31b9937c814030ba3aed3b60',
 'analysis_agents/agents/ui_design_agent.py': '5aa6f33ad9d10f36387ac7a4fa1c30d5081e984bf1ba9baee417068bcce0cd4e',
 'analysis_agents/agents/viz_eligibility.py': '56dc320ac3db4c27a31fa99fe75bdab4de24904851b4e0ef1ff412a9699e4146',
 'analysis_agents/graph/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'analysis_agents/graph/analysis_gen_code_subagent.py': '4f6ee08f21d5919d6d25dee1669d2c9e28b225438f7a35c23c17faf58e5542eb',
 'analysis_agents/graph/analysis_subagent.py': '8bc644e4b02132d732449de093a5665eb0e597b97dca4570c0c06a78b74a096f',
 'analysis_agents/state.py': 'a91b57eb75986f3a412030a3bc4a5a2fb116e73b8102b350adf03b8e6c0e2ab4'}
PROMPT_HASHES = {'skill_plan': {'system': 'f44cdc36ea5179ebbb80e087b71d5ec9e178a4b6676abcc1e42e257c918e05a4',
                'user': 'b53e3506b619f123221331a12df18a57a429a2a1d854706dd12e40c4ede0aa14'},
 'skill_gen': {'system': 'c2201d454a61ed1cfc7bf52a05669c4ac4ec9dc2f002076eef097da78104fecb',
               'user': 'c4c280a6c95be62d6627248fc1f3ce19e166a769d33da6f2718764b59d54f368'},
 'skill_fix': {'system': '9af1357b8052f3f07f3383959c9a1471f6b1bb776226967c6b24d6fab88a1b93',
               'user': 'f32c4876b623d0d41ae768fc5665298d362d6eabb6a85257b81ff4455043a652'},
 'skill_upgrade': {'system': 'b3f95ea4f3e155f8eec8b15e5549858bbdc7ddca6be90fd0d1ebbcd5f435d729',
                   'user': '25ea8dab794efa43bdda98a866c29747c523b52ca19e18aacf5f01d0f632ce42'},
 'chart_insights': {'system': '9e24f3efdd57a9c8fdc63e1125ed64f26f72f916c7325b22cdf25d78576efef6',
                    'user': '88b8b06e3746d3674e69b645794821427ed118867d72a0056284d1d0cd2a72c2'},
 'cleaning_plan': {'system': 'f0bd8e7105901b54a88dd6df36b3a2de7501df6faf63106608720b99b2536988',
                   'user': '06461d3d089884cb501cb6aa18e23ea775e9c2dc9663a7b584968154f02a0cf1'},
 'cleaning_codegen': {'system': '0e1cb1f2892d1e9490e7cf90a9ebf1361546d369b99115e660e65c494550ea83',
                      'user': 'edf0b1bf2015cf9b620b2c535b061451e37f067640c3ba4971d3dd9575c879ca'},
 'cleaning_fix': {'system': 'b34b36ae1024e9ecf0f96473132f189c2f625414d64c43442ae16d85ad8d1b71',
                  'user': 'd6311ad707257c7c84a2037bc6e859e26e405f25a8ad5750984c647f784f9b8b'},
 'insight': {'system': 'b941e0f88f7d5f1956449912021721615019b61e4bc674cce56d6e48a5e21ffa',
             'user': '72373a5b05c5e84dc2c6578f73591b7315e79f9c6c564dfe3ceb75182b757531'},
 'multimodal_review': {'system': 'de1454db049e03fb7a597378591447e48ddb9d69aefd0af9bc07e5d033bee1c9',
                       'user': '749fa0109a35637bd1c6503db2982309aa5ae68898433dcf123e2491bef3978d'},
 'planning': {'system': '2340663a2beea8ef5de13f9f2631d5159163b6cb91dca3a063baa4bc9606b2b0',
              'user': 'fdc6e25abc3e3f48d07ef4f774ca0eed0bbce15eb3a43c4e6a53058b5029038e'},
 'refine_directive': {'system': '6dde22c2e49f1f421fdf582a5982f50ac8c6aa669fb1e8a4f3e59a5a80e8b20c',
                      'user': 'c6aa10874342fd0a3d74269e7b02133cdeb2ec7f34dd119111d9fffe6fdf4e40'},
 'review_expert': {'system': '1c7e1c10c1b9a561ad34175e11b6b7131b926c3ab7de5b81510bfa69873d3f31',
                   'user': '59879c146f90519827d2956c6f0b6a3522e8ca60d67f74c4662aeb066ac98c0a',
                   'no_screenshot': 'a37eb76e53d310683ee60d81cd09f3a822cd09894c7c9b2ce2756c085334ae58'},
 'ui_design': {'system': '2f90e51d14aa442ea6f5528d6a87e1b750caad7d9d04e3c35607907534b24a69',
               'user': '238453fb472a9301f73ccb66e3a6b68706e873c8d24881fc2fb923fb412e0f63',
               'fix': '023eaf0b43b36472cf93772cc30b04e7ccaf77b049b539961f143c46e3432f39',
               'review': '48e954eae273611820c650fffd5c489afad037e76b797c077e7db93c356fb8dc'},
 'analysis_codegen': {'chart_directive': '83279db499296a74b94d2df8f9301043871ee70a1b7e1f1683b6eeefc32655d5',
                      'executed_heading': '95ea9739c395839a02a40e06a20cc5760b2f564e79cbb7e85fdcadc8bda4ad14',
                      'code_heading': 'a9fa37dc22824f4fadf8f46439bfbd1a73a3bda637007da180531495ab486838',
                      'output': '80301c27ff349b652d643b5c6129e7eb2cdc8173c91de855325dd99f2573c44e',
                      'lessons_heading': '25d6b8231ee7937ccca6de1f26955604cf5c8f90287bb635c569f47fb5813b98',
                      'retry': '0da7aad67a8a019a6f7e8a124cc641e07175fa4818d44cce9fd193fe5d15e729',
                      'generate': '0da2d99a0be5ac11b30e8d2b696f231d95edb9f98b84b4e7bdc3b97dd00111e2'},
 'generate_report': {'system': '4a5349364f401a46b824f573298d8cefa5ab59e0cb37da5554561d3ad4e2b30b',
                     'user': 'e100d67ca403c8eec735422a72bc2268e93770578d21d3e43288d6f70f2cdad7'}}


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if not ok else ""))


def comments(source: str) -> str:
    return "\n".join(t.string for t in tokenize.generate_tokens(io.StringIO(source).readline)
                     if t.type == tokenize.COMMENT)


def restore_formatted(template: str, values: dict[str, ast.expr]) -> ast.JoinedStr:
    parts = []
    for literal, field, spec, conversion in string.Formatter().parse(template):
        if literal:
            parts.append(ast.Constant(literal))
        if field is not None:
            parts.append(ast.FormattedValue(
                value=values[field], conversion=ord(conversion) if conversion else -1,
                format_spec=ast.JoinedStr(values=[ast.Constant(spec)]) if spec else None))
    return ast.JoinedStr(values=parts)


def source_restorer(catalog: dict, load_prompt):
    class Restore(ast.NodeTransformer):
        def visit_ImportFrom(self, node):
            if node.module in ("v3.infra.i18n", "v3.analysis_agents.prompts"):
                return None
            return node

        def visit_Call(self, node):
            # Inline f-string templates moved to prompt files have a new .format wrapper.
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "format"
                    and isinstance(node.func.value, ast.Call)
                    and isinstance(node.func.value.func, ast.Name)
                    and node.func.value.func.id == "load_prompt"
                    and node.keywords and all(k.arg and re.fullmatch(r"v\d+", k.arg) for k in node.keywords)):
                text = load_prompt(*(ast.literal_eval(a) for a in node.func.value.args))
                return restore_formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
            if isinstance(node.func, ast.Name) and node.func.id == "t":
                text = catalog[ast.literal_eval(node.args[0])]
                if node.keywords:
                    return restore_formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
                return ast.Constant(text)
            if isinstance(node.func, ast.Name) and node.func.id == "load_prompt":
                return ast.Constant(load_prompt(*(ast.literal_eval(a) for a in node.args)))
            return self.generic_visit(node)
    return Restore()


def samples():
    # 这十句从改动前源码硬编码；不能从当前 zh.json 生成期望值。
    return [
        ("analysis.analysis.creating_the_sandbox_environment", {}, "正在创建沙箱环境..."),
        ("analysis.analysis.uploading_the_file_to_the_sandbox", {}, "正在上传文件到沙箱..."),
        ("analysis.analysis.analyzing_the_data_structure", {}, "正在分析数据结构..."),
        ("analysis.insight.analyzing_data_characteristics", {}, "正在分析数据特征..."),
        ("analysis.planning.planning_execution_orchestration", {}, "正在制定执行编排方案..."),
        ("analysis.data_cleaning.planning_the_data_cleaning_strategy", {}, "正在制定数据清洗策略..."),
        ("analysis.data_cleaning.generating_cleaning_code", {}, "正在生成清洗代码..."),
        ("analysis.chart_insights.reading_each_chart_and_extracting_conclusions", {}, "正在逐张解读图表，提炼结论..."),
        ("analysis.analysis.data_profiling_complete_rows_x_columns", {"v1": 12, "v2": 4}, "数据画像完成: 12行 x 4列"),
        ("analysis.chart_insights.chart_reading_complete_charts", {"v1": 2, "v2": 3}, "图表解读完成: 2/3 张"),
    ]



# T11: bilingual validation/producer normalization supersedes the pre-i18n AST for this module.
T11_AST = {'agents/skill_gen_agent.py': 'ba7b622afd335043da78a48c53506d0950cad1d344b6debf45ffa815200f0c25'}
T11_COMMENTS = {'agents/skill_gen_agent.py': '7845358dcc9f7e4573687a23813796858644840d44b08ccf12737355f66ac22c'}
from v3.tests.i18n.verify_i18n_T11 import english_contracts

# T13.1: explicit terminology-only snapshots; original baselines remain above.
T13_AST = {'agents/skill_gen_agent.py': '02b4cdb2ace8bbdcd558ea8096fd80aaa37f097cf3c86479f8916081ad1a749f',
 'analysis_agents/agents/data_cleaning_agent.py': '0f9b72bded8453d674e996a5d85389833d4a8f34de4a5a46c9df18f825cd6c7f',
 'analysis_agents/agents/insight_agent.py': '8b758457e0fb193a757b5e73215ca8d3584690e88747ff5ad5f82b028ce8ba26',
 'analysis_agents/agents/multimodal_review.py': '83b6f6dcc246074cbe9a3ed0a6c17a737dfc53bfd813de948f32bd980cc61255',
 'analysis_agents/agents/planning_agent.py': '899eb6a435fde750d8ee649ba8c5ac5392415de7c7513023ef5ddeb2c01f9bec',
 'analysis_agents/agents/review_choice.py': '90d7d7baafd069d2fb2f004a7a95b29db9f5796776480797c98592945f45c275',
 'analysis_agents/agents/review_expert.py': '2cf34f6a85f4efddba942029665ca49af17f477ed762e58e954d85c945d14a56',
 'analysis_agents/agents/ui_design_agent.py': 'dd1f83dafb5af582abb718a9f97707da14377b94187722240a09d4464a6769e4',
 'analysis_agents/graph/analysis_subagent.py': 'e9dd261f74f145531df293da9a16214a44fa60108d92dd4cc4447fd38ab75169'}
T13_PROMPT_HASHES = {'cleaning_codegen': {'system': 'af5d42ee1b0052b8cb9a5c2db501cd3fb762bf9f2fa32408571d94429ded98f2'},
 'cleaning_fix': {'system': 'c2833b39a83066bf91987ac4ab249000b8e08bfcd200fe7a3e9186b9d844d023'},
 'cleaning_plan': {'system': '149d5d9ea1359921aad890accacbc1a7decfe0b799bd320951943566dd3094e9'},
 'generate_report': {'system': '1587f45c4519bcf937072133b2d0c2a3d33928e54e049bbd14101dca6ef1d1b8'},
 'insight': {'system': '451b77df732de5345fbcda686c9e01d8e45ec2cb5c525fac03ce83fb47870a93'},
 'multimodal_review': {'system': 'c96e0705ca592e178317cdc9e92eaf2bd6141c51ff0c7762712502f89e2c9124'},
 'planning': {'system': 'b88c9e06209530402b1c62087b2566f5b022d61521e7fd0ec328e14781de324d'},
 'refine_directive': {'system': 'ee663be7788325509a7af9f87c3dae1ba8f0060b0be03ca319174901cd9024b6'},
 'review_expert': {'system': 'ea39282583397e3832db90a53b6c342d650391d550ca299e3aaca1ad5af7a818'},
 'skill_fix': {'system': '0468deace3736ae14db41817a1c9037d57aa78268c5408243b4477cf24f19257'},
 'skill_gen': {'system': '718a63d96afb3f446a00a278ec3822c7eae95a92ac7de05f047ec133b90b8b25'},
 'skill_plan': {'system': 'c956fb0b29587757f80e345c6e9ccd3d703524acd79edc87b344584ff5b08d11'},
 'skill_upgrade': {'system': 'ef489c1bb4019ab9315be8d016f1bb80a5ac58d863284c981b9550a34c71a26c',
                   'user': '0601f1c702e2ba6a73bf5c20573f355c93c20ccbc07d34d4136ed88125d2c34e'},
 'ui_design': {'review': 'fe7bfec21c8df43e5223b08bb2a7445a9873aea9739338d0f4341b8718c8e5bd',
               'system': 'fe2e1fa9e57a7c22730e188c340422c5f4aa6f6ba2e1877aa802623c8152f77d'}}


def static_checks():
    from v3.infra.i18n import reset_cache, t
    with patch.dict(os.environ, {"APP_LANG": "zh"}):
        from v3.analysis_agents.prompts import load_prompt
        zh = json.loads((V3 / "i18n/zh.json").read_text(encoding="utf-8"))
        en = json.loads((V3 / "i18n/en.json").read_text(encoding="utf-8"))
        check("catalog key sets agree", zh.keys() == en.keys())
        analysis = {k: v for k, v in zh.items() if k.startswith("analysis.")}
        check("all English analysis text is translated", all(not HAN.search(en[k]) for k in analysis))
        for key, kwargs, expected in samples():
            check(f"zh original: {key}", t(key, **kwargs) == expected)
        with patch.dict(os.environ, {"APP_LANG": "en"}):
            for key, kwargs, _ in samples():
                actual = t(key, **kwargs)
                check(f"en: {key}", actual != key and not HAN.search(actual))
        with patch.dict(os.environ, {}, clear=True):
            check("unset APP_LANG preserves zh", t(samples()[0][0]) == samples()[0][2])

        for relative, expected in ORIGINAL_AST.items():
            path = V3 / relative
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            check(f"Python syntax: {relative}", True)
            # 2026-11-17: preserve old AST baseline except the repaired LangGraph protocol.
            if relative in ['analysis_agents/graph/analysis_gen_code_subagent.py', 'analysis_agents/graph/analysis_subagent.py']:
                for call in ast.walk(tree):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in {"stream", "astream"}:
                        for kw in call.keywords:
                            if kw.arg == "version" and isinstance(kw.value, ast.Constant):
                                check("supported stream protocol: " + relative, kw.value.value == "v2")
                                kw.value.value = "v3"  # Only for comparison with the pre-fix snapshot.
            restored = source_restorer(zh, load_prompt).visit(tree)
            approved = INSIGHT_I18N_AST.get(relative, VISUAL_I18N_AST.get(relative, T13_AST.get(relative, T11_AST.get(relative, expected))))
            check(f"zh AST baseline (scoped changes declared): {relative}",
                  digest(ast.dump(restored, include_attributes=False)) == approved)
            check(f"comments unchanged: {relative}", digest(comments(source)) == VISUAL_I18N_COMMENTS.get(relative, T11_COMMENTS.get(relative, ORIGINAL_COMMENTS[relative])))

        paths = list((V3 / "analysis_agents").rglob("*.py")) + [V3 / "agents/skill_gen_agent.py"]
        keys_used = set()
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            offenders = []
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                if isinstance(call.func, ast.Name) and call.func.id == "writer":
                    offenders += [n.lineno for n in ast.walk(call)
                                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and HAN.search(n.value)]
                if isinstance(call.func, ast.Name) and call.func.id == "t":
                    key = ast.literal_eval(call.args[0]); keys_used.add(key)
                    check(f"key exists: {path.name}:{call.lineno}", key in zh and key in en)
                    if call.keywords:
                        want = {k.arg for k in call.keywords}
                        for lang, cat in (("zh", zh), ("en", en)):
                            try:
                                fields = {f for _, f, _, _ in string.Formatter().parse(cat[key]) if f is not None}
                                check(f"{lang} variables: {path.name}:{call.lineno}", fields == want)
                            except ValueError as exc:
                                check(f"{lang} format: {key}", False, str(exc))
                        signature = lambda text: sorted((f, s, c or "") for _, f, s, c in string.Formatter().parse(text) if f is not None)
                        check(f"format specifiers agree: {path.name}:{call.lineno}", signature(zh[key]) == signature(en[key]))
            check(f"no Chinese writer literals: {path.relative_to(V3)}", not offenders, str(offenders))
        check("no unused analysis keys", set(analysis) == keys_used, str(set(analysis) - keys_used))

        base = V3 / "analysis_agents/prompts"
        files = {p.name for p in (base / "zh").glob("*.md")}
        check("paired prompt filenames", files == {p.name for p in (base / "en").glob("*.md")})
        tokens = re.compile(r"(?<!\{)\{([a-zA-Z_]\w*)(?:![rsa])?(?::[^{}]*)?\}(?!\})")
        for name, parts in PROMPT_HASHES.items():
            for part, expected in parts.items():
                original = load_prompt(name, part)
                with patch.dict(os.environ, {"APP_LANG": "en"}):
                    english = load_prompt(name, part)
                check(f"prompt zh baseline (T13 wording declared): {name}/{part}", digest(original) == T13_PROMPT_HASHES.get(name, {}).get(part, expected))
                check(f"prompt variables: {name}/{part}", set(tokens.findall(original)) == set(tokens.findall(english)))
                # Skill output headings and parser examples must survive translation.
                contracts = ("## 描述", "## 何时使用", "## 重要说明", "## 列选择策略", "## 参考案例", "## 约束条件", "## 输出要求", "## 上下文感知", "# 选定列:", "# 选定方案:")
                for contract in contracts:
                    if contract in original:
                        check(f"prompt contract: {name}/{part}/{contract}", original.count(contract) == english.count(english_contracts(contract)))
                prose = english
                exceptions = (*contracts, "# 一级标题", "## 参考案例（热力图方案）")
                for exception in sorted(exceptions, key=len, reverse=True):
                    prose = prose.replace(exception, "")
                check(f"English prompt has no Chinese prose: {name}/{part}", not HAN.search(prose))
        import v3.analysis_agents.prompts as prompts
        from loguru import logger
        with tempfile.TemporaryDirectory(prefix="i18n_T06_prompt_") as td:
            root = Path(td); (root / "zh").mkdir(); (root / "en").mkdir()
            (root / "zh/example.md").write_text("<!-- prompt:system -->\n原文\n", encoding="utf-8")
            warnings = []
            sink = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
            try:
                with patch.object(prompts, "PROMPT_DIR", root), patch.dict(os.environ, {"APP_LANG": "en"}):
                    check("missing English file falls back exactly", prompts.load_prompt("example") == "原文\n")
                    (root / "en/example.md").write_text("<!-- prompt:user -->\nEnglish\n", encoding="utf-8")
                    check("missing English part falls back exactly", prompts.load_prompt("example") == "原文\n")
                check("both prompt fallbacks warn", len(warnings) == 2)
            finally:
                logger.remove(sink)
        reset_cache()


def fixture_skills(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    (root / "en").mkdir(exist_ok=True)
    for source in [V3 / "skills/_viz_bases.yaml", *(V3 / "skills").glob("viz_*.md")]:
        shutil.copyfile(source, root / source.name)
    for source in (V3 / "skills/en").glob("viz_*.md"):
        shutil.copyfile(source, root / "en" / source.name)
    (root / "_registry.json").write_text('{"version":1,"skills":{}}', encoding="utf-8")


def clean_env():
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "USERPROFILE"}
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def sub_agents(baseline: Path | None = None):
    # 保留目录以便检查日志；仅复制源码/基座和旧套件使用的产物 fixture。
    stage = Path(tempfile.mkdtemp(prefix="i18n_T06_subagents_"))
    shutil.copytree(V3, stage / "v3", ignore=shutil.ignore_patterns("__pycache__", "_registry.json", "_trials.json"))
    if baseline:
        for source in (baseline / "v3").rglob("*.py"):
            shutil.copyfile(source, stage / source.relative_to(baseline))
    skills = stage / "v3/skills"
    (skills / "_registry.json").write_text('{"version":1,"skills":{}}', encoding="utf-8")
    (stage / ".env").write_text("SKILL_AUTO_MERGE=false\nEMBEDDING_ENABLED=false\nMERGE_MIN_FINGERPRINTS=2\n", encoding="utf-8")
    env = clean_env()
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(stage), APP_LANG="zh",
               SKILLS_DIR=str(skills), EMBEDDING_ENABLED="false", LESSON_ENGINE="classic")
    code = """
import dotenv,runpy,socket
dotenv.load_dotenv=lambda *a,**k: False
original=socket.socket.connect
def connect(self,address):
    if isinstance(address,tuple) and address[0] not in ('127.0.0.1','localhost','::1'):
        raise AssertionError('External network forbidden in offline regression')
    return original(self,address)
socket.socket.connect=connect
runpy.run_module('v3.tests.verify_sub_agents',run_name='__main__')
"""
    log = stage / "verify_sub_agents.log"
    with log.open("w", encoding="utf-8") as out:
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=stage, env=env,
                                stdout=out, stderr=subprocess.STDOUT, timeout=600)
    for line in log.read_text(encoding="utf-8").splitlines():
        if "[FAIL]" in line or "汇总" in line:
            print(line)
    print(f"Isolated sub-agent regression: exit={result.returncode}; log={log}")
    return result.returncode


def runtime_checks():
    import asyncio
    from types import SimpleNamespace as NS
    from v3.infra.i18n import get_lang, t
    from v3.analysis_agents.agents import chart_insights as CI
    from v3.analysis_agents.agents import data_cleaning_agent as DC
    from v3.analysis_agents.agents import insight_agent as IA
    from v3.analysis_agents.agents import multimodal_review as MR
    from v3.analysis_agents.agents import planning_agent as PA
    from v3.analysis_agents.agents import review_choice as RC
    from v3.analysis_agents.agents import review_expert as RE
    from v3.analysis_agents.agents import ui_design_agent as UI
    from v3.analysis_agents.agents import viz_eligibility as VE
    from v3.analysis_agents.graph import analysis_gen_code_subagent as GC
    from v3.analysis_agents.graph import analysis_subagent as AS
    from v3.agents import skill_gen_agent as SG

    events = []
    calls = []

    class LLM:
        response = None

        def __init__(self, **kwargs):
            pass

        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, messages):
            calls.append(messages)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        async def ainvoke(self, messages):
            return self.invoke(messages)

        def stream(self, messages):
            calls.append(messages)
            yield NS(content="Report text")

    class Graph:
        def __init__(self, *args, **kwargs):
            self.nodes = {}

        def add_node(self, key, value):
            self.nodes[key] = value

        def add_edge(self, *args, **kwargs):
            pass

        def add_conditional_edges(self, *args, **kwargs):
            pass

        def set_entry_point(self, *args, **kwargs):
            pass

        def compile(self, **kwargs):
            return self

    class Sandbox:
        last_shot_stats = {}

        def __init__(self, **kwargs):
            pass

        def run_code(self, code):
            return NS(success=True, stdout="OK", stderr="")

        def write_streamlit_app(self, *args):
            pass

        def ensure_streamlit_started(self):
            pass

        def take_streamlit_screenshot(self, *args, **kwargs):
            return b"synthetic screenshot", ""

    async def think(writer, text, **kwargs):
        writer({"type": "think", "stage": kwargs.get("stage"), "content": text})

    profile = {"file_name": "fixture.xlsx", "row_count": 100, "column_count": 4, "columns": [
        {"name": "category", "dtype": "object", "null_rate": 0.1, "unique_count": 3, "categories": ["A", "B", "C"]},
        {"name": "amount", "dtype": "float64", "null_rate": 0.1, "unique_count": 40, "min": 1, "max": 8},
        {"name": "profit", "dtype": "float64", "null_rate": 0, "unique_count": 45},
        {"name": "time", "dtype": "datetime64[ns]", "null_rate": 0, "unique_count": 30},
    ]}
    chart = {"chart_id": "chart_01", "chart_type": "bar_chart", "title": "Amounts", "x_column": "category",
             "y_column": "amount", "color_column": None, "position": "full_width", "skill_hint": "viz_category"}
    layout = {"page_title": "Fixture", "layout_type": "two_col", "charts": [chart]}

    from contextlib import ExitStack
    with ExitStack() as stack:
        original_connect = socket.socket.connect
        def local_connect(sock, address):
            if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "localhost", "::1"):
                raise AssertionError("External network forbidden in T06 runtime checks")
            return original_connect(sock, address)
        stack.enter_context(patch.object(socket.socket, "connect", local_connect))
        # 所有服务调用由局部替身承接；不修改生产存储常量。
        for mod in (CI, DC, IA, MR, PA, RC, RE, UI, AS, SG):
            stack.enter_context(patch.object(mod, "ChatOpenAI", LLM))
        for mod in (DC, UI, GC, AS, SG):
            stack.enter_context(patch.object(mod, "StateGraph", Graph))
        for mod in (CI, DC, IA, MR, PA, RE, UI, GC, AS, SG):
            stack.enter_context(patch.object(mod, "get_stream_writer", lambda: events.append))
        for mod in (IA, RC, RE, AS):
            stack.enter_context(patch.object(mod, "stream_think", think))
        stack.enter_context(patch.object(RC, "_safe_writer", lambda: events.append))
        stack.enter_context(patch.object(AS, "DaytonaSandboxManager", Sandbox))
        stack.enter_context(patch.object(RE, "_record_skill_trials", lambda *a, **k: None))
        stack.enter_context(patch.object(GC, "_record_unrealizable_lesson", lambda *a, **k: None))

        LLM.response = RuntimeError("offline fixture")
        insight = asyncio.run(IA.create_insight_node("http://fixture", "fake")({"data_profile": profile}))["insight_report"]
        check("insight fallback returns valid state", insight["time_column"] == "time" and len(insight["recommended_analyses"]) == 4)
        plan = PA.create_planning_node("http://fixture", "fake")({"data_profile": profile, "insight_report": insight})["execution_plan"]
        check("planning fallback preserves stage enum", plan["stages"] == ["data_cleaning", "ui_design", "analysis", "report"])

        dc = DC.create_data_cleaning_subgraph("http://fixture", "fake")
        clean_plan = dc.nodes["plan"]({"data_profile": profile, "insight_report": insight})["cleaning_plan"]
        LLM.response = NS(content="import pandas as pd\ndf = pd.read_excel('fixture.xlsx')\n")
        code = dc.nodes["codegen"]({"data_profile": profile, "cleaning_plan": clean_plan})["generated_code"]
        clean = dc.nodes["validate"]({"data_profile": profile, "generated_code": code, "cleaning_plan": clean_plan})
        check("cleaning generation and validation", not clean["validation_errors"] and clean["cleaning_code"] == code)
        bad = dc.nodes["validate"]({"data_profile": profile, "generated_code": "!invalid"})
        check("cleaning syntax error remains an error", len(bad["validation_errors"]) == 1)

        LLM.response = RuntimeError("offline fixture")
        ui = UI.create_ui_design_subgraph("http://fixture", "fake")
        ui_result = ui.nodes["design_gen"]({"insight_report": insight, "data_profile": profile, "available_skills": ["viz_category"]})
        check("UI LLM failure preserves empty plan", ui_result["layout_plan"] is None and bool(ui_result["validate_errors"]))
        errors = UI._validate_layout_plan(UI.LayoutPlanModel(page_title="Fixture", layout_type="two_col", charts=[UI.ChartSpecModel(**chart)], design_rationale="Fixture"), profile, ["viz_category"])
        check("UI minimum chart count still enforced", bool(errors))

        LLM.response = CI.ChartInsightsModel(insights=[CI.ChartInsightModel(chart_id="chart_01", conclusion="A has the highest amount.")])
        ci = CI.create_chart_insights_node("http://fixture", "fake", "fixture")
        chart_state = {"data_profile": profile, "chart_results": [{**chart, "success": True}], "screenshots": {"viz_chart_01": "fixture"}}
        conclusions = ci(chart_state)
        check("chart conclusions align to chart IDs", conclusions == {"chart_insights": {"chart_01": "A has the highest amount."}})
        LLM.response = None
        check("chart None result degrades honestly", ci(chart_state) == {"chart_insights": {}})

        LLM.response = MR.ComparisonResultModel(passed=False, overall_score=7, chart_comparisons=[], missing_charts=["chart_01"], fix_instructions="Rebuild chart_01")
        mr = MR.create_multimodal_review_node("http://fixture", "fake", "fixture")
        failed = mr({**chart_state, "layout_plan": layout, "analysis_plan": ["viz_category"], "streamlit_code": {"viz_category": "code"}})
        check("multimodal failure keeps retry routing", failed["visual_review_passed"] is False and failed["multimodal_review_retry"] == 1)
        check("multimodal error text uses locale", not HAN.search(failed["check_errors"][0]) if get_lang() == "en" else "多模态审查未通过" in failed["check_errors"][0])

        LLM.response = RE.ReviewVerdictModel(passed=True, score=9, strengths=[], issues=[], target="accept", reason="Good", suggestion="")
        review = RE.create_review_expert_node("http://fixture", "fake")
        accepted = asyncio.run(review({**chart_state, "layout_plan": layout, "report": "Report"}))
        check("final review passing behavior", accepted["visual_review_passed"] and accepted["review_score"] == 9)
        LLM.response = RuntimeError("offline fixture")
        degraded = asyncio.run(review({"data_profile": profile, "layout_plan": layout}))
        check("final review failure preserves accept fallback", degraded["supervisor_directive"]["target"] == "accept")

        captured = []
        def answer(payload):
            captured.append(payload)
            return {"target": "skill", "feedback": "Use monthly trends"}
        stack.enter_context(patch.object(RC, "interrupt", answer))
        choice = RC.create_review_choice_node()({"visual_review_passed": False, "supervisor_directive": {"target": "ui_design", "reason": "Layout"}, "review_retry": 1})
        check("choice interrupt protocol unchanged", captured[0]["kind"] == "review_choice" and {o["value"] for o in captured[0]["options"]} == {"skill", "ui_design"})
        check("user choice stays authoritative", choice["supervisor_directive"]["target"] == "skill")
        LLM.response = RC.RefinedSuggestionModel(suggestion="Rebuild chart_01 as a monthly line chart", reasoning="Use the requested trend")
        refine = RC.create_refine_directive_node("http://fixture", "fake")
        refined = asyncio.run(refine({**choice, "review_comparison": {"target": "ui_design"}}))
        check("refine changes suggestion without changing target", refined["supervisor_directive"]["target"] == "skill" and "monthly" in refined["supervisor_directive"]["suggestion"])
        LLM.response = RuntimeError("offline fixture")
        raw_feedback = asyncio.run(refine({**choice, "review_comparison": {"target": "ui_design"}}))
        check("refine fallback retains original user feedback", "Use monthly trends" in raw_feedback["supervisor_directive"]["suggestion"])

        gc = GC.create_analysis_subgraph("http://fixture", "fake", "fixture", Sandbox())
        check("analysis work completion unchanged", gc.nodes["chart_router"]({"current_chart_index": 3})["current_stage"] == "done")
        gc.nodes["syntax_check"]({"pending_code": "", "current_stage": "data_loading"})
        gc.nodes["syntax_check"]({"pending_code": "a = 1", "current_stage": "data_loading"})
        collected = gc.nodes["collect_exec"]({"layout_plan": layout, "current_chart_index": 4, "pending_code": "st.plotly_chart(fig)"})
        check("chart collection state unchanged", collected["chart_results"][0]["success"] and "viz_chart_01" in collected["streamlit_code"])
        shot = gc.nodes["screenshot"]({"current_stage": "viz_chart_01", "layout_plan": layout, "data_profile": profile})
        check("screenshot event and state preserved", "viz_chart_01" in shot["screenshots"] and any(e.get("type") == "screenshot" for e in events))
        page_error = t("analysis.analysis_gen_code.screenshot_page_detected_a_streamlit_exception", v1="fixture error")
        visual = gc.nodes["visual_review"]({"check_errors": [page_error], "current_stage": "viz_chart_01", "layout_plan": layout, "data_profile": profile})
        check("localized screenshot error still recognized", not visual["visual_review_passed"])

        # 生成子图只走失败路径，绝不调用 memory_query/register。
        sg = SG.create_skill_gen_subgraph("http://fixture", "fake")
        generated = sg.nodes["gen"]({"skill_name": "viz_fixture", "data_profile": profile})
        check("skill generation failure preserves validation state", generated["skill_draft"] == "" and bool(generated["validation_errors"]))
        sg.nodes["validate"]({"skill_draft": ""})

        # 只读取主图的空部署与报告节点；不调用 profile/retrieve/memory/evolve。
        ag = AS.create_analysis_agent("http://fixture", "fake")
        check("empty dashboard deployment still skipped", ag.nodes["deploy_dashboard"]({}) == {"dashboard_url": ""})
        report = ag.nodes["generate_report"]({"data_profile": profile})
        check("report tokens remain content events", report == {"report": "Report text"} and any(e.get("type") == "report_token" for e in events))

        depth_text = "分析深度不足" if get_lang() == "zh" else "insufficient analysis depth"
        check("depth detector follows model language", VE.depth_complaint(depth_text))
        check("depth ban still enforces eligibility", VE.apply_depth_ban(target="ui_design", reason=depth_text, suggestion="", issues=[], richer_required=0, n_used=0)[0] == "accept")
        labels = [o["label"] for o in captured[0]["options"]]
        own_text = [e.get("message", "") for e in events] + labels + [clean["cleaning_summary"], plan["planner_reasoning"], insight["analysis_notes"]]
        if get_lang() == "en":
            check("mocked progress, choices and summaries contain no Chinese", all(not HAN.search(s) for s in own_text), repr([s for s in own_text if HAN.search(s)]))
            check("English system prompts request English output", "Write in English" in AS.REPORT_SYSTEM_PROMPT and "English" in CI.ChartInsightModel.model_fields["conclusion"].description)
        else:
            check("Chinese cleaning summary retains original prefix", clean["cleaning_summary"].startswith("清洗策略：降级模式："))
        check("event routing fields stay machine-readable", all(e.get("type") for e in events))


def main():
    if "--sub-agents" in sys.argv:
        baseline = Path(sys.argv[sys.argv.index("--baseline-source") + 1]) if "--baseline-source" in sys.argv else None
        return sub_agents(baseline)
    if "--runtime" in sys.argv:
        runtime_checks()
    else:
        static_checks()
        for lang in ("zh", "en"):
            with tempfile.TemporaryDirectory(prefix="i18n_T06_runtime_") as td:
                fixture_skills(Path(td) / "skills")
                env = clean_env()
                env.update(APP_LANG=lang, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(REPO),
                           SKILLS_DIR=str(Path(td) / "skills"), EMBEDDING_ENABLED="false", LESSON_ENGINE="classic")
                result = subprocess.run([sys.executable, "-B", "-m", "v3.tests.i18n.verify_i18n_T06", "--runtime"],
                                        cwd=td, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
                for line in result.stdout.splitlines():
                    print(f"{lang}: {line}")
                check(f"{lang} mocked runtime nodes", result.returncode == 0, result.stderr[-2000:])
    print(f"T06: {sum(RESULTS)} PASS / {len(RESULTS) - sum(RESULTS)} FAIL")
    return int(not all(RESULTS))


if __name__ == "__main__":
    raise SystemExit(main())
