"""T07 offline verification: unchanged Chinese, bilingual resources and mocked nodes.

No production registries/memory or real APIs. --models / --harvest run isolated legacy suites.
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
ORIGINAL_AST = {'ann_agents/__init__.py': 'c18ce1746f106a9e92124437596c12f2ff908f8f7c5e0813ac29fababa922b56',
 'ann_agents/_util.py': '0dfb5c75a03070598028d5af3dca1250c7fb24199c5d9afa9bf27f4b377eb344',
 'ann_agents/agents/__init__.py': 'fc6f8c0a742311a4755794e4cfbce9791100e4d507fe5e79ac45e4bb0c2e1c4b',
 'ann_agents/agents/deliver_check.py': 'e013502cf81652d604e6743a77d78aec466482087aab185bc10727a8c2acbfb1',
 'ann_agents/agents/inner_review.py': 'af69f8d33398e98db54115500f92f7877abe370887cd04c041611e0598a198e0',
 'ann_agents/agents/mining_insight_agent.py': '5d530d29a547eac4778592e4006a9fdf5a5985066028bd07b9e5a46764a832f6',
 'ann_agents/agents/mining_memory.py': '373999a39bee7ef83ece14dba8deb58f43cd602d9360cd351b55571628fe3fff',
 'ann_agents/agents/mining_planning_agent.py': '1e5982c259d1c298272b00e6098d4a44a1c22b2c684657dae249c4b771549433',
 'ann_agents/agents/model_select.py': '93bec3fd9b822664b67e99b826b5a2ddb9a8efd67a7730bb0b57b8de9d049343',
 'ann_agents/agents/optimize_dispatch.py': '9d52274e692170a5c6eb16e2694a6e937315a49910c86c90d9762f198736d99b',
 'ann_agents/agents/outer_review.py': 'e88ba88c05787824fbfe27e445caaeaa01776d46dcd7eca662f31d033bf556d3',
 'ann_agents/agents/sandbox_train.py': '65b4f189a0209e50add31e6c3872018d356bb094ccfcf42cfe6f418748d327d2',
 'ann_agents/agents/skill_rewrite.py': '0c6687b70f14aa17d39bd6b80865caa4d3599ccb304f22e246e9ea3ddc54e062',
 'ann_agents/agents/skill_select.py': 'afd5e09bac8578c5cb1c8788fc1ebe020a74e25e4336c43f6e460df016f36cb2',
 'ann_agents/agents/train_codegen.py': 'a651a36b0da99b1bfc2e919ff01fa3d8bac35c90397a187699e703ca35ba6db1',
 'ann_agents/config.py': '25006ae62c50eaacb0835bc248704de42fa2e4f2923e58e817436a59d63fe26a',
 'ann_agents/graph/__init__.py': '7613f18e41132651d45576ea70a214c1945d46802fba65abac35cc2b7b43d024',
 'ann_agents/graph/trainer_graph.py': '92871cfa200c1c779e81e786d5ab37e7338139e358611f5e4c83bcd4b7f37b07',
 'ann_agents/ml_models.py': '89114668db523c0e518b95a44e74c42b814aec723c75cc3dbac84241598e5c60',
 'ann_agents/models.py': '2a93479a0ef6823e45b76d08af83d630328d23b8d82ae3221ddf06800f74b16e',
 'ann_agents/sk_models.py': '6295559931eaa7e24cd9bee8f3313d437c3c832dc68fa50aa9215a51235996d6',
 'ann_agents/state.py': '7c0b974a979c54b1949fe3f64c8074f868aad53fb22c9ad99a926d22453ceeed',
 'ann_predict/__init__.py': 'dcb0af4b73b46bd40ed36455afd5a5f0dc9222e5e10bc32334b5de121bd68b7f',
 'ann_predict/_util.py': '13fa2d462b1cdc81d1e55816a127da489cad2119d5831a1ef5709c7f7e512f31',
 'ann_predict/agents/__init__.py': '5ce68eeec4d3e02af9133ea5af1aea5ca23eba4165d13c1eba551f1b39810788',
 'ann_predict/agents/run_predict.py': 'ff6fce5392a1196d87ba871e5289658898a97bd913a1cbe2e7c530e3189baaaa',
 'ann_predict/agents/select_model.py': 'dfdad4d213c05acf019f3c04e4e4146c67659b249dba338b3d395ba4ad9b2503',
 'ann_predict/agents/validate_input.py': 'ff8e3d4cda5d9744eda60b708d523be0ede28296a4b5d01ff9363bcbf04dd486',
 'ann_predict/baseline.py': 'd5b355182a8337b6f10e69f3000914209a46a2ab9ae9a9780405dccacde52e4f',
 'ann_predict/config.py': '8f85194ce4fc90b5cc8e7bfa28d4a40d6c6ac7aa7d54987ce1a15c446affdf93',
 'ann_predict/graph/__init__.py': 'f4309910310d0798ece4460e432aca5b715f8101008bbf7dbfd90214bbf36708',
 'ann_predict/graph/predict_graph.py': '4c2e735907dbdf1c3c11cb0a189d659820574b1d69069d831775baadaee34b0f',
 'ann_predict/inference.py': 'bb20c85ac60f5be3271f668e9d1d28c32441ae526a2b211eb50967efe06e0ffa',
 'ann_predict/models.py': '329436991e9e091ba36929f60a131b64909dae3d25d8bcec2ed5170a1994b2af',
 'ann_predict/registry.py': '1ecfe0d9c5219310e4606149ea2f7673490af8add2c4ed0939529a80ea3481ac',
 'ann_predict/state.py': 'f4ca1e810c56bf72eb33a0ac15784675c80aca9f2c5aa25798051e6efbc3bfe0',
 'ann_predict/validate.py': 'f2687bbc5d3d3ac193e42afc67748a2c3b218501beadf9fa8bab79d618b841d3'}
ORIGINAL_COMMENTS = {'ann_agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_agents/_util.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_agents/agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_agents/agents/deliver_check.py': '512b91daa11b6acb49203d9af1d9c0056b1957f48226ea84b580dd2129f3da22',
 'ann_agents/agents/inner_review.py': '332a62c123412b1c1daad218cf04e9b5d3cf77a02da5ead6e6b2c8a53d054320',
 'ann_agents/agents/mining_insight_agent.py': '2ca160c5dd0712cc35117877af99f11018ade6cfe764b90e916b760793d6d8cf',
 'ann_agents/agents/mining_memory.py': 'd2aec984532b4b6bb179dd2652ec4042836c2ae9afa56c224919d0fc519c56ed',
 'ann_agents/agents/mining_planning_agent.py': '322203f8a6ccf53c07c5fd7a8423d288c034e6b3116c08e01d56426c56a9cdd1',
 'ann_agents/agents/model_select.py': '9c044ad4a1320ada25490e8072b9562e21e736d207b39f9e0c69e345f4fc15a5',
 'ann_agents/agents/optimize_dispatch.py': '436982ffcdb43860ca21accf92bdf9fe68014a69558172340d4696111ac89d9d',
 'ann_agents/agents/outer_review.py': '0e93a1353a12bed75a5fa2eddba0f85b1734c948edbc65bce2f27d006c5b7263',
 'ann_agents/agents/sandbox_train.py': 'a31e8205739a4bade2495f309186247b7dd2dc11374685cb846c6d417cf469bc',
 'ann_agents/agents/skill_rewrite.py': '5d9d6f4689762af95c496473335375059fbdc8428ac7ed5a6eed89209707bf24',
 'ann_agents/agents/skill_select.py': 'a81b627c3464f0223ca89699675832344c6e65b79ee3d328995937ad360a9fe6',
 'ann_agents/agents/train_codegen.py': 'c1e4d21c606fe15a3e358779ba64924e17e3439a9184015141aec24a0648de9c',
 'ann_agents/config.py': '9b118eef6c59222c25e50bdfd13c4f7f9ad3f29a43fedda6504f68e953711921',
 'ann_agents/graph/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_agents/graph/trainer_graph.py': '33123b60e1e63cb4d39e7b761dd9c8d1399381a2ac92a4e18bce4590d1fb4a2b',
 'ann_agents/ml_models.py': '526f6b592d0884ff1cc67b8ee5018f57165217589ab6ff10f443442a30105fc6',
 'ann_agents/models.py': 'bed2099be0ee2b8fabe7455bb632446a458f5395143b627953800d001114f6e2',
 'ann_agents/sk_models.py': 'af94e8c2e396d5caf69b6f6eca69b623fbac184e222bfa79e2c87f1abd0b6bc4',
 'ann_agents/state.py': 'c37fd06ff195051b6c98783c7e33bd618f1a2e0453bca8a81d7b420e45cfad60',
 'ann_predict/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_predict/_util.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_predict/agents/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_predict/agents/run_predict.py': 'c85732cf5f14f0bc94800d6b2828e4aa4c8da0952e8459c29988358359364730',
 'ann_predict/agents/select_model.py': 'fa0dc8f78c1e451c9b263da79a67cb09c0989edda65a98dcf13d405a5127cf9c',
 'ann_predict/agents/validate_input.py': '1241cfbf27f09a495931b853035d475f59f4f557709f03ffa73cd4d2ca6be402',
 'ann_predict/baseline.py': '1052e9af0260966ded209e3c5a6b44cf84350b65781e212a0a9885e8e7ab3e2e',
 'ann_predict/config.py': '6d4b00ce60cd3684ccfe1a46da77d99be8173c81bb4cffed4c80eeeea3f58592',
 'ann_predict/graph/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_predict/graph/predict_graph.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'ann_predict/inference.py': '64fd92f22ea44874f9eb021263ba22c9881cc41ce29711e2003381088339488a',
 'ann_predict/models.py': '30a92096ad273a3e8a5a80e7bf12d322687fb7770d7c6acbe70af272ab90daa6',
 'ann_predict/registry.py': '62beeedc603165ce9dcc21d856f74f1d47f6ffb08c14ea259c7392af5d933794',
 'ann_predict/state.py': '8d7060bbea61263d42ca9bd6e856ed17b75e810fbc731437346d46be37e53096',
 'ann_predict/validate.py': 'f4a5fca5a59f789b2049cb4222d23c389ae7c58eeae03c7b9b53bff989435372'}
PROMPT_HASHES = {'mining_insight': {'system': '03082f0fba2207e5e5d1af3d1efe602662a204e34a7c3f20a48caaff93fcf0de',
                    'user': '6862710dd3e0f3e10d239b78cceaace9c16ea2f33a927d6d92cb3ea22103248c'},
 'mining_planning': {'system': '93678c0a86b0a16582952c93ad2fc4d6e34d020966d40cc044444811969e964e',
                     'user': '4f7d33be8f35755e6bc998fc5c437958f1b3cd5e8f24ac3a7ddf97bbc5ee0f78'},
 'optimize_dispatch': {'features': '5e1fb8b6a404b91770fc452bcaae9144c7a93455feac0ebf9e5e8d11b66698d5'},
 'outer_review': {'history': '8ab7240294499baf881f7cfb107c748a5529c85b0064886f44ebda034b2c8a55',
                  'regression': '1e126fb2078a482c1bde6b9be6726b2eea6f7c89d32d51a4c20b20318fa8efc7',
                  'system': '273e7f4a26df481526f40d533c3ffb7a1810b4810660184b738b2eb1bcd7522b',
                  'user': 'cb813c89935cfac4066ae6126a7323930ad211e97b509be87b75456eca41bc3f'},
 'skill_rewrite': {'sklearn': '68ff53c0a3f1b815431e921cc733ca201003fe871c83f06a37e819658eacfb28',
                   'system': 'b72b099de5834dd4737e1d413086c3044b22d5f6128a21a1e3461354e0a4ab62',
                   'user': '7af0037a72ae13a7d9e0bed306a31d938bb73a7a037a006044f9c224d39edf65'},
 'train_codegen': {'config': '175b5ea767eb1fe6e80258ceed8e6d570c8cfcade1f3a5b5fb5ba1a5e93ce7e3',
                   'features': '697d324803a876a8f1a60239c8469ccf59433319ea1616b2f3874a64be84f572',
                   'generate': '8b993dcda751ae83fa8d568fdbb6b6afde29ac9fc6220de520c40246708cd3f6',
                   'lessons': '18ffe8836cd87308d420e571e01dc722a3007331530661be355b3bd8e182681c',
                   'model_hints': '4adcd20149860653c6f5d2226908529145ad396bfe6a16137f40477899ee021c',
                   'prepare': 'f16865e02255e07522735e4f0ae481ee1021a7650ad899568fe8fd69a225e8ff',
                   'preprocessed': '5caa6bd2091d824e16744edb8dd570988d03f9d86b4025c64a585d80880a4480',
                   'retry': '73ee0c98f08d11643a7e51a7379be6bc94a2ac2cf2dcdf81a290263c56cef790',
                   'runtime_error': '6ab3435c27a048234f752b57eedc15e40df4374bcbe82ac9074c91d91eb086dd'}}
NO_FIELD_FSTRINGS = ['mining.outer_review.the_threshold_is_met_and_generalization_is', 'predict.inference.missing_split_data_npz_local_inference_verification']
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
            if node.module in ("v3.infra.i18n", "v3.ann_agents.prompts"):
                return None
            return node

        def visit_FunctionDef(self, node):
            return None if node.name == "_localize_meta" else self.generic_visit(node)

        def visit_Assign(self, node):
            if any(isinstance(t, ast.Name) and t.id == "_MODEL_TEXT_KEYS" for t in node.targets):
                return None
            return self.generic_visit(node)

        def visit_Call(self, node):
            # Inline f-string templates moved to prompt files have a new .format wrapper.
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "format"
                    and isinstance(node.func.value, ast.Call)
                    and isinstance(node.func.value.func, ast.Name)
                    and node.func.value.func.id == "load_prompt"
                    and node.keywords and all(k.arg and re.fullmatch(r"v\d+", k.arg) for k in node.keywords)):
                text = load_prompt(*(ast.literal_eval(a) for a in node.func.value.args))
                return restore_formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
            if isinstance(node.func, ast.Name) and node.func.id in ("t", "_t"):
                key = ast.literal_eval(node.args[0])
                text = catalog[key]
                if node.keywords:
                    return restore_formatted(text, {k.arg: self.visit(k.value) for k in node.keywords})
                return ast.JoinedStr(values=[ast.Constant(text)]) if key in NO_FIELD_FSTRINGS else ast.Constant(text)
            if isinstance(node.func, ast.Name) and node.func.id == "load_prompt":
                return ast.Constant(load_prompt(*(ast.literal_eval(a) for a in node.args)))
            if isinstance(node.func, ast.Name) and node.func.id == "_localize_meta":
                return self.visit(node.args[0])
            return self.generic_visit(node)
    return Restore()



def samples():
    # Literal expectations captured from pre-migration source.
    return [('mining.mining_insight.assessing_whether_the_data_supports_modeling', {}, '正在判断数据可建模性...'),
 ('mining.mining_planning.planning_the_training_configuration', {}, '正在规划训练方案...'),
 ('mining.inner_review.inner_review_checking_code_statically', {}, '代码评审：代码静态检查中...'),
 ('mining.sandbox_train.preparing_the_training_environment_checking_dependencies', {}, '准备训练环境（检查依赖）...'),
 ('mining.sandbox_train.training_the_model_in_the_sandbox_this', {}, '沙箱内训练模型中（可能耗时较久）...'),
 ('predict.run_predict.loading_the_model_and_predicting', {}, '加载模型并预测...'),
 ('predict.validate_input.validating_the_new_data', {}, '校验新数据...'),
 ('mining.train_codegen.generating_the_training_script',
  {'v1': 'ann_regression'},
  '正在生成训练脚本（ann_regression）...'),
 ('mining.mining_insight.confirmed_prediction_target_column', {'v1': 'target'}, '已确认预测目标列：target'),
 ('mining.inner_review.inner_review_failed_issues', {'v1': 2, 'v2': 'fixture'}, '代码评审不通过（2 项）: fixture')]


# T11: bilingual validation/producer normalization supersedes the pre-i18n AST for this module.
T11_AST = {'ann_agents/agents/skill_rewrite.py': 'ff2f3576920ba5557bf9afed74eee196266288b45b840dc132cf300e355a47ba'}
T11_COMMENTS = {'ann_agents/agents/skill_rewrite.py': '5d9d6f4689762af95c496473335375059fbdc8428ac7ed5a6eed89209707bf24'}
from v3.tests.i18n.verify_i18n_T11 import english_contracts

# T13.1: explicit terminology-only snapshots; original baselines remain above.
T13_AST = {'ann_agents/agents/inner_review.py': 'a06464c406e1a26878663ddf22e7a1644eecf6abe88eaf9a429cd6c4715e2d6c',
 'ann_agents/agents/mining_insight_agent.py': 'f1728695eb06ea1729d2e35a2218d021eccee068070dd1fc26a3208c9ee76a7a',
 'ann_agents/agents/mining_planning_agent.py': 'd8dad2b9da882ff1b3c8e6d9b2ce1ffa45f121de166e8e3027f2480bc8ea1924',
 'ann_agents/agents/outer_review.py': '599c5366c8a610a5726f63004c89951f7fc168297ff089f12bd6535c3ce7d2b7',
 'ann_agents/agents/skill_rewrite.py': '019c000378350efb6beb6c4fb535470170a2d74f69e0e1e46a8c210c00603b2a',
 'ann_agents/graph/trainer_graph.py': '893e9635293bd8f24a8580db0c7dad7990a1f992e5eb3857b1d06c240e052a89'}
T13_PROMPT_HASHES = {'mining_insight': {'system': 'b9025fba0c604fbab95d506989844305caf2e622564fccb00f08ec714a228476'},
 'mining_planning': {'system': 'aad74b552f6d9a8b2954feb6369f920a26c1839bde931be5f178fad7023cb160'},
 'outer_review': {'system': '47e4240d8527de2ea6f25f003ac04533511b3995465f46065ce7c0645b98d0d6'},
 'skill_rewrite': {'system': '7cd9003614bf920f483712361501b037fd7c7e022d6c5f9efc5a7d7c69ddc061'}}


# S1 changes only model_select: recognized names, available-model fallback, and the list in its note.
S1_MODEL_SELECT = "ann_agents/agents/model_select.py"
S1_MODEL_SELECT_AST = "227d869ad6fad04670e1907c82ff41b7ad50d1b6243223040f33a56c69b83147"
S1_MODEL_SELECT_COMMENTS = "beef5d484fcf5e64aab056da33793c9e17f5470a0fffe52d6eba4aa6268dc0f7"

# CatBoost graph, delivery and prediction are covered by verify_catboost_*.
CATBOOST_AST = {
    "ann_predict/agents/select_model.py": "bb01603dafdc47e66d77c42f4cb1801a99adad1cf6d962974f8ccead66cdeb9e",
    "ann_predict/agents/validate_input.py": "a134649454a5e7c4465feab89352931eca98f76cbac7e6204841ba2a73238885",
    "ann_predict/agents/run_predict.py": "f3e7dc2424fbda6afdfc0976e16774811a1fdbecc3d68bdd6d1898a1fc23d132",
    "ann_agents/agents/deliver_check.py": "367857a840804da2ad3a918582c99fa2c1dc15a5938884dfb34bf4cb71154faf",
    "ann_agents/agents/inner_review.py": "61458f434d34e3596d71a78150697cbb15f240de5983e67c91b2a1c14d6faa79",
    "ann_agents/agents/mining_memory.py": "89925bb4a309203e0b19c1a32c07923be174cf26897966fa73035d4c4ac06c55",
    "ann_agents/agents/mining_planning_agent.py": "2410a86e7da492a116f06244b2115bf324ec105a8a894bd1ab29ef0b59cb8659",
    "ann_agents/agents/model_select.py": "8a55d4b5854003002e78fe5c76821284ae971f01cc2ecc028677b481268173c6",
    "ann_agents/agents/optimize_dispatch.py": "7664287b849cb5463eaf8f1fb60b5be6e083e6aa02f6be7b64e942506f2c5812",
    "ann_agents/agents/outer_review.py": "bdb7b783ba146c41a7c7a4e87cfd42bd822fe2d3b459fff667d6b48c7ac80ef4",
    "ann_agents/agents/sandbox_train.py": "83413a278273de7ed3f8cf9feb6ce29ecc226e4c62ddbe9bf2b5f8a845b15843",
    "ann_agents/agents/skill_select.py": "51add7aeb815e5a5e954a4862ed07d25f93907b5ce923091eee97da7f6725b90",
    "ann_agents/agents/train_codegen.py": "04b71e6d024ca95e7e47588fe880738c9ad9611f8485e442b14d9d085b0452c4",
    "ann_agents/graph/trainer_graph.py": "12249fc43424551d6096974726a31f8949df5c6fde76177cea0a87a2dce3878b",
    "ann_agents/ml_models.py": "7b945d760a9c1016eb905de4f60794ed82df5b923bd72b0769b2059808a67dad",
    "ann_predict/inference.py": "150b3b067d25e734b80559e92e11d35c15aa5921c7c6536671eb5a026777d9c5",
    "ann_predict/registry.py": "a3f3a25e88e54ebd48db4c8e95ebf704c6554c7a94db26b0146597395648e33e",
    "ann_predict/validate.py": "8aafd1624c24e859dff001b65db47716fc05e484002871f32fda12be4e2770af",
}


CATBOOST_COMMENTS = {
    "ann_predict/models.py": "1bc23c55e3c6521c6fbe58c0911b6c91a8236f1ffd99b19e433a57561217f22b",
    "ann_predict/registry.py": "8dc2c7e2e9dad16ffe97280fe0736315aabdc0e0f3100556c3b3443fb4e4363e",
}


# A1 changes the training state, captures executed rounds, and publishes the winning snapshot.
# Behavioral coverage: verify_training_rounds and verify_training_trajectory_delivery.
TRAJECTORY_AST = {
    "ann_agents/state.py": "fc917a6ba2312a2b3b4a2dc118fe63fd3a199657efe409638910b467b178804f",
    "ann_agents/config.py": "3b91206be405c4d7f2c2d04cb758a1b098967c357d02abb29e14f3f9e464a187",
    "ann_agents/agents/sandbox_train.py": "dcb2f01acb4aa24d1e847255387d03957ea4bf34158aa0369900978a681b262a",
    "ann_agents/agents/mining_memory.py": "bd78a72662e1cf64e3fccdfc001fefd3ad26c1a05aed328d97eb996d7673dce3",
    "ann_agents/agents/optimize_dispatch.py": "80799e6e3785d70d664d66ebdffca423547d241efe79a0488c5ac0ad04e0287a",
    "ann_agents/agents/outer_review.py": "46e2a4a9c7d4527209ffed99392afe63c00e05167207cd6defba89a79e1ff084",
}
TRAJECTORY_COMMENTS = {
    "ann_agents/agents/mining_memory.py": "aa6e00ec5dd0e7cc5464f58dc8bba1b7b030aba5395e91dfc804393344e74000",
    "ann_agents/state.py": "d7bfcd290739d6bd68c8e1bb4de400789694d5d92583a1938af424db47d82a41",
    "ann_agents/agents/sandbox_train.py": "ef3a802526bd519dcf25320472eef73a4cc6503c69a07f9ba6d495dc04c3dfd6",
}


# The bilingual CatBoost Skills now participate in code generation, repair and review.
# verify_catboost_optimization exercises the prompts, real CBMs, reuse and rule fallback.
CATBOOST_SKILL_AST = {
    "ann_agents/agents/inner_review.py": "9546afd38007866c10a1ba2cc1c98a7eb4c4118b40478bcf65a10e33bdd4d4a3",
    "ann_agents/agents/outer_review.py": "c3564b47215931d5e9cff4c48e800661db13b7e08fc31f5e0b644b6edbfdae23",
    "ann_agents/agents/skill_rewrite.py": "94cf88f00f7bea5a3164ce8a100470544378d6e93ac5b84ef0bf64c55b97dfa2",
    "ann_agents/agents/skill_select.py": "b8afeef521b05e16c6927d62d2fb7b7bccbddcf83050f2ee8c0b6aabce4461e9",
    "ann_agents/agents/train_codegen.py": "1a75a440cddff813f683bcbad9f16d6b3b8d9c67d3aa6a7d92f90d6d49ce5aa6",
    "ann_agents/state.py": "19696e83fe5e8b0cf344f9ed0724418850ac0c1078d27cbb4b0e9a40c66f28f9",
}

# A2 uses measured round facts in review, memory and dispatch.
ROUND_EXPERIENCE_AST = {
    "ann_agents/agents/optimize_dispatch.py": "8b419fcedea80e2cbbaf06c2b3607e9ab4cb07a23b9e5a7f9f814f44ec7e0723",
    "ann_agents/agents/outer_review.py": "2b060e58b42050067f6be1996cce9cbf504838a548181b5e4f7fc96d603a82bc",
    "ann_agents/agents/mining_memory.py": "1c7f3f0679e6b71bed82e84894254b465ac131d2a1920dafcd41be6e7c14b506"
}

# S1 renders the bilingual optimization trajectory table in report.md (verify_trajectory_report).
TRAJECTORY_REPORT_AST = {
    "ann_agents/agents/mining_memory.py": "29a77bd40c2f5e0edbd3d11216626685e9e8742edf9b13f8bd45ebfe8212b313",
}

# A2 closeout + A3: ANN split seed/scheduler config header, leakage_warning flag,
# whole-task trajectory snapshot persistence/baseline injection, and baseline_source reporting.
TRAJECTORY_SNAPSHOT_AST = {
    "ann_agents/state.py": "57bfa518de5a838c132933b28a86e01b5e36e12c96cba722e410e8e32c3d1556",
    "ann_agents/agents/train_codegen.py": "cc1c66ca5cf1a45daa822e4b47676e86862dfafa21858ad9d8581f405a3c2643",
    "ann_agents/agents/outer_review.py": "a36b777392aad5c63074b2107131484e643020e88dc60314c5eb12495be5dc07",
    "ann_agents/agents/model_select.py": "8344a1a5cc8a718440e899bf7acc3c81e254966ee3183504441f8d30556cad1e",
    "ann_agents/agents/mining_planning_agent.py": "b5a9d20521a834856f2044798900bfc9d5b3ef15277ea190180c369c5c6328a7",
    "ann_agents/agents/optimize_dispatch.py": "ff19466dfb4e07387c1915c04bf77971b6db381f932d8888bf91391f77d70dba",
    "ann_agents/agents/mining_memory.py": "4b47986734ab3309d8b5eb8677344826e6e454c76c64d71288c633e5a8d7dd9b",
}
TRAJECTORY_SNAPSHOT_COMMENTS = {
    "ann_agents/state.py": "5ff6b8dbe41cc8f42fb67e646225ceeca3b94b0bba96d4bf73ad613b1261144d",
    "ann_agents/agents/model_select.py": "09cbb6f20be271aa4c1154193a6745066b573ae7ab2f34e7379f46ae65c1ee6d",
    "ann_agents/agents/mining_memory.py": "209991be7429a02b94402908a8589675bf2c296909daa9e177ef900b286e9d78",
}
TRAJECTORY_PROMPT_HASHES = {
    "train_codegen": {
        "prepare": "0b439b3182d16281170dfd82eec6f5ad1c9e51e03cabe97b1ee68a6840a9f10c",
    },
}



def static_checks():
    from v3.infra.i18n import reset_cache, t
    with patch.dict(os.environ, {"APP_LANG": "zh"}):
        from v3.ann_agents.prompts import load_prompt
        zh = json.loads((V3 / "i18n/zh.json").read_text(encoding="utf-8"))
        en = json.loads((V3 / "i18n/en.json").read_text(encoding="utf-8"))
        check("catalog key sets agree", zh.keys() == en.keys())
        analysis = {k: v for k, v in zh.items() if k.startswith(("mining.", "predict."))}
        check("all English mining/predict text is translated", all(not HAN.search(en[k]) for k in analysis))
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
            if relative in ['ann_agents/agents/train_codegen.py']:
                for call in ast.walk(tree):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in {"stream", "astream"}:
                        for kw in call.keywords:
                            if kw.arg == "version" and isinstance(kw.value, ast.Constant):
                                check("supported stream protocol: " + relative, kw.value.value == "v2")
                                kw.value.value = "v3"  # Only for comparison with the pre-fix snapshot.
            restored = source_restorer(zh, load_prompt).visit(tree)
            expected_ast = T13_AST.get(relative, T11_AST.get(relative, expected))
            expected_comments = T11_COMMENTS.get(relative, ORIGINAL_COMMENTS[relative])
            if relative == S1_MODEL_SELECT:
                expected_ast = S1_MODEL_SELECT_AST
                expected_comments = S1_MODEL_SELECT_COMMENTS
            expected_ast = TRAJECTORY_AST.get(relative, CATBOOST_AST.get(relative, expected_ast))
            expected_comments = TRAJECTORY_COMMENTS.get(relative, CATBOOST_COMMENTS.get(relative, expected_comments))
            expected_ast = CATBOOST_SKILL_AST.get(relative, expected_ast)
            expected_ast = ROUND_EXPERIENCE_AST.get(relative, expected_ast)
            expected_ast = TRAJECTORY_REPORT_AST.get(relative, expected_ast)
            expected_ast = TRAJECTORY_SNAPSHOT_AST.get(relative, expected_ast)
            if relative == "ann_agents/agents/optimize_dispatch.py":
                expected_comments = "267e67849d21e9f687fb090dba67fad6ea05a7f933e1774347ffbe8e7077e8ef"
            if relative == "ann_agents/state.py":
                expected_comments = "48b9be18c9ac19c95c08466ac53a4ae4bfd457cac5476a4a0d5506583e9e7dc7"
            expected_comments = TRAJECTORY_SNAPSHOT_COMMENTS.get(relative, expected_comments)
            check(f"zh AST baseline (declared changes): {relative}",
                  digest(ast.dump(restored, include_attributes=False)) == expected_ast)
            check(f"comment baseline: {relative}", digest(comments(source)) == expected_comments)

        paths = [
            V3 / relative for relative in ORIGINAL_AST
        ] + [
            V3 / "ann_agents/trajectory_report.py",
            V3 / "ann_agents/trajectory_snapshot.py",
        ]
        keys_used = set()
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            offenders = []
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                if isinstance(call.func, ast.Name) and call.func.id == "writer":
                    offenders += [n.lineno for n in ast.walk(call)
                                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and HAN.search(n.value)]
                if isinstance(call.func, ast.Name) and call.func.id in ("t", "_t"):
                    if not isinstance(call.args[0], ast.Constant):
                        continue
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
        from v3.ann_agents.ml_models import _MODEL_TEXT_KEYS
        keys_used.update(_MODEL_TEXT_KEYS.values())
        check("no unused mining/predict keys", set(analysis) == {k for k in keys_used if k.startswith(("mining.", "predict."))}, str(set(analysis) - keys_used))

        base = V3 / "ann_agents/prompts"
        files = {p.name for p in (base / "zh").glob("*.md")}
        check("paired prompt filenames", files == {p.name for p in (base / "en").glob("*.md")})
        tokens = re.compile(r"(?<!\{)\{([a-zA-Z_]\w*)(?:![rsa])?(?::[^{}]*)?\}(?!\})")
        for name, parts in PROMPT_HASHES.items():
            for part, expected in parts.items():
                original = load_prompt(name, part)
                with patch.dict(os.environ, {"APP_LANG": "en"}):
                    english = load_prompt(name, part)
                expected_prompt = TRAJECTORY_PROMPT_HASHES.get(name, {}).get(
                    part, T13_PROMPT_HASHES.get(name, {}).get(part, expected)
                )
                check(f"prompt zh baseline (T13 wording declared): {name}/{part}", digest(original) == expected_prompt)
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
        import v3.ann_agents.prompts as prompts
        from loguru import logger
        with tempfile.TemporaryDirectory(prefix="i18n_T07_prompt_") as td:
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


def clean_env():
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "USERPROFILE"}
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def fixture_skills(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    for directory in (V3 / "skills", V3 / "skills/en"):
        target = root if directory.name == "skills" else root / "en"
        target.mkdir(exist_ok=True)
        for source in [*directory.glob("*.md"), *directory.glob("*.yaml"),
                       *(directory / "ml").rglob("*.md"), *(directory / "ml").rglob("*.yaml")]:
            dest = target / source.relative_to(directory)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
    (root / "_registry.json").write_text('{"version":1,"skills":{}}', encoding="utf-8")


def models_regression(baseline: Path | None = None, module: str = "v3.tests.ann_agents.verify_models"):
    stage = Path(tempfile.mkdtemp(prefix="i18n_T07_models_"))
    shutil.copytree(V3, stage / "v3", ignore=shutil.ignore_patterns(
        "__pycache__", "_registry.json", "_trials.json", "generated", "memory", "output"))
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
"""
    code += f"runpy.run_module({module!r},run_name='__main__')\n"
    log = stage / f"{module.rsplit('.', 1)[-1]}.log"
    with log.open("w", encoding="utf-8") as out:
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=stage, env=env,
                                stdout=out, stderr=subprocess.STDOUT, timeout=180)
    for line in log.read_text(encoding="utf-8").splitlines():
        if "FAIL" in line or "结果:" in line:
            print(line)
    print(f"Isolated regression: exit={result.returncode}; log={log}")
    return result.returncode


def runtime_checks():
    from contextlib import ExitStack
    original_connect = socket.socket.connect

    def offline_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError("External network forbidden in offline verification")
        return original_connect(sock, address)

    previous = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="i18n_T07_nodes_") as td, ExitStack() as stack:
        work = Path(td)
        fixture_skills(work / "skills")
        stack.enter_context(patch.dict(os.environ, {"SKILLS_DIR": str(work / "skills"), "LESSON_ENGINE": "classic"}))
        stack.enter_context(patch.object(socket.socket, "connect", offline_connect))
        os.chdir(work)
        try:
            _runtime_nodes(stack, work)
        finally:
            os.chdir(previous)


def _model_selection_cases(events):
    import asyncio
    from contextlib import nullcontext
    from v3.ann_agents.agents import model_select as MS
    from v3.ann_agents.ml_models import get_model_meta
    from v3.infra.i18n import get_lang, t

    key = "mining.model_select."
    supported = MS.model_kinds()
    labels = {kind: get_model_meta(kind)["label"] for kind in {*supported, "catboost"}}
    separator = "、" if get_lang() == "zh" else ", "
    small = t(key + "the_dataset_has_rows_a_relatively_small", v1=300)
    node = MS.create_model_select_node()

    def check_event(query, kind, reason, message, *, available=None, named=False, recommended=None):
        start = len(events)
        fixture = nullcontext() if available is None else patch.object(MS, "model_kinds", return_value=available)
        with fixture:
            result = asyncio.run(node({"user_raw": query, "data_profile": {"row_count": 300},
                                       "mining_insight": {"task_type": "regression"}}))
        emitted = events[start:]
        event = next((e for e in emitted if e["type"] == "model_kind_selected"), {})
        check(f"model selection event for {query} with {available or 'default models'}",
              result.get("model_kind") == kind
              and event.get("model_kind") == kind and event.get("label") == labels[kind]
              and event.get("reason") == reason and event.get("message") == message
              and event.get("named_by_user") is named
              and event.get("recommended_kind") == (recommended or kind)
              and any(e["type"] == "think" and e.get("stage") == "model_select"
                      and e.get("content") == message for e in emitted), repr(event))
        return event

    def unavailable_note(name, kind, reason, listed, *, known=False):
        previous = "is_not_available_yet_using_for_now" if known else "is_not_currently_supported_using_for_now"
        return (t(key + previous, v1=name, v2=labels[kind], v3=reason)
                + t(key + "currently_trainable_models", v1=separator.join(labels[k] for k in listed)))

    unavailable = ["XGBoost", "LightGBM", "SVM", "KNN", "decision tree"]
    for name in unavailable:
        query = f"用{name}预测销量" if get_lang() == "zh" else f"Use {name} to predict sales"
        event = check_event(query, "random_forest", small,
                            unavailable_note(name, "random_forest", small, supported))
        if name == "XGBoost":
            print("S1 event " + json.dumps(event, ensure_ascii=False))

    without_catboost = [kind for kind in supported if kind != "catboost"]
    catboost_query = "用CatBoost预测销量" if get_lang() == "zh" else "Use CatBoost to predict sales"
    check_event(catboost_query, "random_forest", small,
                unavailable_note("CatBoost", "random_forest", small, without_catboost, known=True),
                available=without_catboost, named=True)
    catboost_requested = t(key + "using_as_requested", v1=labels["catboost"])
    catboost_note = (catboost_requested + t("analysis.text.full_stop")
                     + t(key + "i_also_recommend_this_run_will_follow", v1=labels["random_forest"], v2=small))
    check_event(catboost_query, "catboost", catboost_requested, catboost_note,
                available=[*without_catboost, "catboost"], named=True, recommended="random_forest")

    requested = t(key + "using_as_requested", v1=labels["random_forest"])
    check_event("Use Random Forest", "random_forest", requested,
                requested + t("analysis.text.full_stop"), named=True)
    generic = t(key + "using_for_this_run", v1=labels["random_forest"], v2=small)
    check_event("Train a model", "random_forest", small, generic)
    check_event("Predict xgboost_score from CatBoostScore and knn_group", "random_forest", small, generic)

    default = t(key + "using_the_default_neural_network")
    check_event("Use Random Forest", "ann", default,
                unavailable_note("Random Forest", "ann", default, ["ann"], known=True),
                available=["ann"], named=True)
    check_event("Use XGBoost", "ann", default,
                unavailable_note("XGBoost", "ann", default, ["ann"]), available=["ann"])
    ordered = ["random_forest", "ann", "linear"]
    check_event("Use XGBoost", "random_forest", small,
                unavailable_note("XGBoost", "random_forest", small, ordered),
                available=[*ordered, "random_forest"])
    fallback = t(key + "recommended_from_the_available_models")
    check_event("Use ANN", "linear", fallback,
                unavailable_note("ANN", "linear", fallback, ["linear"], known=True),
                available=["linear"], named=True)


def _runtime_nodes(stack, work: Path):
    import asyncio
    from types import SimpleNamespace as NS
    import numpy as np
    import pandas as pd
    from langchain_core.messages import AIMessageChunk
    from v3.infra.i18n import get_lang, t
    from v3.infra.sandbox import CodeResult
    from v3.ann_agents import ml_models as MM, sk_models as SK
    from v3.ann_agents.agents import mining_insight_agent as MI, mining_planning_agent as MP
    from v3.ann_agents.agents import model_select as MS, skill_select as SS, train_codegen as CG
    from v3.ann_agents.agents import inner_review as IR, outer_review as OR, optimize_dispatch as OD
    from v3.ann_agents.agents import sandbox_train as ST, skill_rewrite as SR, mining_memory as MEM
    from v3.ann_agents.agents import deliver_check as DC
    from v3.ann_agents.graph import trainer_graph as TG
    from v3.ann_predict.agents import select_model as PS, validate_input as PV, run_predict as PR
    from v3.ann_predict import registry as REG, validate as VAL, baseline as BASE
    from v3.ann_predict.graph import predict_graph as PG
    from v3.lesson_wiki.harvest import mining as HARVEST
    from v3.agents import stage_agent, memory_agent
    from v3.lesson_wiki import consult as CONSULT

    events, prompts, questions, lessons = [], [], [], []

    class LLM:
        response = RuntimeError("offline fixture")

        def __init__(self, *args, **kwargs):
            pass

        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, messages):
            prompts.extend(str(message.content) for message in messages)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

    async def think(writer, content, stage):
        writer({"type": "think", "stage": stage, "content": content})

    class Agent:
        def stream(self, state, **kwargs):
            prompts.append(state["messages"][0].content)
            yield {"type": "messages", "data": (AIMessageChunk(content="print('fixture')"), {})}

    class Sandbox:
        def __init__(self, *args, **kwargs):
            pass

        def run_code(self, *args, **kwargs):
            return CodeResult(stdout="DEPS_OK", stderr="", success=True)

        def cleanup(self):
            pass

    for module in (MI, MP, MS, SS, IR, OR, OD, ST, SR, MEM, TG, PS, PV, PR):
        for attr in ("get_stream_writer", "safe_stream_writer"):
            if hasattr(module, attr):
                stack.enter_context(patch.object(module, attr, lambda: events.append))
        if hasattr(module, "ChatOpenAI"):
            stack.enter_context(patch.object(module, "ChatOpenAI", LLM))
        if hasattr(module, "stream_think"):
            stack.enter_context(patch.object(module, "stream_think", think))
    import v3.infra.streaming as STREAMING
    stack.enter_context(patch.object(STREAMING, "stream_think", think))
    stack.enter_context(patch.object(CONSULT, "consult", lambda *a, **kw: ("", [])))
    stack.enter_context(patch.object(memory_agent, "get_lessons_for_stage", lambda *a, **kw: []))
    stack.enter_context(patch.object(stage_agent, "create_stage_agent", lambda *a, **kw: Agent()))
    stack.enter_context(patch.object(TG, "DaytonaSandboxManager", Sandbox))
    MM.reload()

    columns = [
        {"name": "age", "dtype": "float64", "unique_count": 40, "null_rate": 0.0},
        {"name": "region", "dtype": "object", "unique_count": 3, "null_rate": 0.0},
        {"name": "target", "dtype": "int64", "unique_count": 2, "null_rate": 0.0},
    ]
    profile = {"row_count": 300, "column_count": 3, "columns": columns, "file_name": "fixture.xlsx"}
    insight_node = MI.create_mining_insight_node("http://fixture", "fake")
    fallback = asyncio.run(insight_node({"data_profile": profile}))
    insight = fallback["mining_insight"]
    check("modeling fallback retains task and selected features", fallback["can_model"] and fallback["task_type"] == "binary_cls" and insight["numeric_features"] == ["age"])
    blocked = asyncio.run(insight_node({"data_profile": {"row_count": 1, "columns": columns}}))
    check("modeling gate still blocks too few samples", not blocked["can_model"] and bool(blocked["block_reason"]))
    LLM.response = MI.MiningInsightModel(can_model=True, task_type="binary_cls", target_column="target",
        numeric_features=["age"], categorical_features=["region"], n_classes=2, is_imbalanced=False,
        has_null_issue=False, needs_preprocessing=True, block_reason="", notes="Fixture notes")
    actual = asyncio.run(insight_node({"data_profile": profile, "target_column": "target"}))
    check("structured modeling result still works", actual["mining_insight"]["n_classes"] == 2)

    def confirm(payload):
        questions.append(payload)
        return {"action": "edit", "column": "age"}
    stack.enter_context(patch.object(MI, "interrupt", confirm))
    confirmed = MI.create_confirm_target_node()({**actual, "data_profile": profile})
    check("target edit recomputes task without changing interrupt protocol", confirmed["task_type"] == "regression" and confirmed["target_column"] == "age" and questions[-1]["kind"] == "missing_target")
    check("leakage matching keeps Chinese input semantics", MI._detect_leakage_columns({"columns": [{"name": "退货金额"}, {"name": "年龄"}]}, "是否退货") == ["退货金额"])

    LLM.response = RuntimeError("offline fixture")
    planning = MP.create_mining_planning_node("http://fixture", "fake")
    plan = planning({"mining_insight": insight})["training_plan"]
    check("ANN planning fallback keeps loss and architecture", plan["loss_function"] == "cross_entropy" and plan["hidden_layers"] == [128, 256, 128])
    rf = planning({"mining_insight": insight, "model_kind": "random_forest"})["training_plan"]
    check("sklearn planning remains deterministic", rf["n_estimators"] == 200 and rf["model_kind"] == "random_forest")
    meta = MM.get_model_meta("linear")
    original_meta = {"kind": "custom", "label": "Custom Label", "feature_hints": "Custom hints", "tasks": {"regression": "custom_skill"}}
    check("custom metadata is preserved", MM._localize_meta(original_meta) == original_meta)
    choice = MS.decide("use RF", 300, "binary_cls", ["ann", "linear", "random_forest"])
    check("named model choice stays authoritative", choice["model_kind"] == "random_forest" and choice["named_by_user"])
    _model_selection_cases(events)
    selected = SS.create_skill_select_node()({"mining_insight": insight})
    check("skill selection preserves names and empty-history event", selected["selected_skills"] == ["ml_preprocessing", "ann_classification", "ml_optimization"] and any(e.get("type") == "lessons_consulted" and e["total"] == 0 for e in events))
    state = {"mining_insight": insight, "training_plan": plan, "data_profile": profile,
             "selected_skills": selected["selected_skills"], "task_type": "binary_cls"}
    stack.enter_context(patch.object(CG, "get_stream_writer", lambda: events.append))
    code = CG.create_train_codegen_node("http://fixture", "fake")(state)
    prep = CG.create_preprocessing_codegen_node("http://fixture", "fake")({**state, "feature_directive": "Improve features"})
    check("both code generators preserve streamed code and events", code["training_code"] == "print('fixture')" and prep["preprocessing_code"] == "print('fixture')" and {e.get("stage") for e in events if e.get("type") == "code_done"} == {"training", "preprocessing"})
    graph = TG.create_ann_trainer_agent("http://fixture", "fake", "fake")
    router = graph.builder.branches["inner_review"]["after_inner_review_router"].path.func
    reviewed = IR.create_inner_review_node()({**state, "preprocessing_code": "MIN_SAMPLES_LEAF = 4\n", "training_code": "print('fixture')", "model_kind": "random_forest", "training_plan": rf})
    check("localized preprocessing issues still route to preprocessing", router({**reviewed, "code_retry": 1}) == "retry_prep")
    check("header reassign diagnosis keeps role and category", any(HARVEST.classify_issue(i, has_prep=True) == ("prep", "header_reassign") for i in reviewed["inner_review_issues"]))
    # Exercise actual localized wrappers, not hand-written English aliases.
    leakage_review = IR.create_inner_review_node()({**state, "preprocessing_code": "scaler = StandardScaler()\nscaler.fit(X_val)", "training_code": "print('x')"})
    check("localized issue tags keep harvesting categories", any(HARVEST.classify_issue(i, has_prep=True) == ("prep", "leakage") for i in leakage_review["inner_review_issues"]))
    check("historical Chinese issue tags still classify", HARVEST.classify_issue("[预处理代码] 配置头常量", has_prep=True) == ("prep", "header_reassign"))
    categories = {HARVEST.classify_issue(issue, has_prep=True)[1]
                  for result in (reviewed, leakage_review) for issue in result["inner_review_issues"]}
    check("all translated review categories survive harvesting", {"leakage", "encoding", "model_contract", "loss_output", "train_logic", "header_reassign"} <= categories)
    for key, args in [
        ("mining.sandbox_train.sandbox_torch_sklearn_installation_failed_unable_to", {}),
        ("mining.sandbox_train.failed_to_prepare_the_training_environment", {"v1": "fixture"}),
        ("mining.sandbox_train.failed_to_retrieve_the_model_file", {}),
    ]:
        check(f"environment error remains excluded: {key}", HARVEST.runtime_category(t(key, **args)) is None)
    check("historical Chinese environment errors remain excluded", all(HARVEST.runtime_category(s) is None for s in ("沙箱 torch/sklearn 安装失败", "训练环境准备失败", "模型文件取回失败")))
    check("missing metrics retains runtime category", HARVEST.runtime_category(t("mining.sandbox_train.training_ended_but_metrics_json_was_not")) == ("no_metrics", ""))

    review = OR.create_outer_review_node("http://fixture", "fake")
    failed = asyncio.run(review({"task_type": "binary_cls", "train_metrics": {"f1_macro": 0.4, "train_metric_final": 0.5, "val_metric_final": 0.4}}))
    passed = asyncio.run(review({"task_type": "binary_cls", "train_metrics": {"f1_macro": 0.9, "train_metric_final": 0.92, "val_metric_final": 0.9}}))
    suspicious = asyncio.run(review({"task_type": "binary_cls", "train_metrics": {"f1_macro": 1.0, "best_epoch": 2}}))
    check("metric threshold and leakage warning behavior unchanged", not failed["passed"] and passed["passed"] and suspicious["passed"] and any(e.get("type") == "leakage_warning" for e in events))
    LLM.response = OR.VisionDiagnosisModel(diagnosis="imbalance", diagnosis_evidence="Fixture evidence", recommended_actions=["balance_data"], new_hyperparams={})
    diagnosis = OR._diagnose(LLM(), {"loss_curve": "fixture"}, {}, "regression")
    check("regression vision filter still removes classification actions", diagnosis[0] == "underfit" and diagnosis[2] == ["tune_lr"])
    optimized = OD.create_optimize_dispatch_node()({**state, "model_kind": "linear", "training_plan": SK.build_sklearn_plan("linear", insight), "train_metrics": {"val_metric_final": 0.4}, "optimize_directive": {"recommended_actions": ["add_capacity"]}})
    check("unavailable linear action still escalates feature engineering", optimized["retrain_target"] == "preprocessing_codegen")
    check("skill fix validator keeps required headings", len(SR._lightweight_validate("")) == 5)
    fixed = SR.create_skill_fix_node("http://fixture", "fake")(state)
    check("invalid skill fix still degrades without registering a variant", fixed == {"skill_fixed": True} and not (work / "skills/generated").exists())

    stack.enter_context(patch.object(ST, "_ensure_torch", lambda *a, **kw: True))
    stack.enter_context(patch.object(ST, "_fetch_file_b64", lambda *a, **kw: None))
    missing = ST.create_sandbox_train_node(Sandbox())({**state, "thread_id": "fixture"})
    check("missing artifacts keep retry semantics", missing["code_retry"] == 1 and "metrics.json" in missing["train_error"])
    dead = ST.SandboxUnresponsive("fixture")
    with patch.object(ST, "_ensure_torch", side_effect=dead):
        unresponsive = ST.create_sandbox_train_node(Sandbox())(state)
    check("unresponsive sandbox avoids code retry", unresponsive["sandbox_dead"] and "code_retry" not in unresponsive)
    check("delivery without weights remains a failed smoke test", not DC.run_delivery_checks({}, state, {}, {}, "usable")["smoke"]["passed"])
    stack.enter_context(patch.object(MEM, "build_lesson_meta", lambda **kw: {}))
    stack.enter_context(patch.object(MEM, "write_lesson", lambda directory, prefix, record: lessons.append(record) or work / "lessons/fixture.jsonl"))
    stack.enter_context(patch.object(MEM, "_write_optimize_events", lambda *a: None))
    stack.enter_context(patch.object(MEM, "_write_codegen_events", lambda *a: None))
    memory = MEM.create_mining_memory_node()({**state, "thread_id": "report_fixture", "model_kind": "random_forest", "training_plan": rf,
        "selected_skills": ["ml_preprocessing", "rf_classification", "rf_optimization"],
        "train_metrics": {"f1_macro": 0.7, "val_metric_final": 0.7},
        "outer_review": {"passed": False, "primary_metric_name": "f1_macro", "primary_metric_value": 0.7, "threshold": 0.85, "diagnosis": "underfit"}})
    report = Path(memory["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
    check("training report and new lessons are produced in temporary storage", "f1_macro" in report and len(lessons) == 1 and lessons[0]["skill"] == "rf_classification")

    stack.enter_context(patch.object(PS, "get_model", lambda model_id: {"model_id": model_id, "target_column": "target", "metrics": {}}))
    ps = PS.create_select_model_node()({"model_id": "fixture", "data_profile": profile})
    check("explicit prediction model preserves event fields", ps["selected_model"]["model_id"] == "fixture" and any(e.get("type") == "model_selected" and e.get("column_overlap") is None for e in events))
    record = {"model_id": "fixture", "raw_numeric": ["age"], "raw_categorical": ["region"], "feature_cols": ["age", "region_A"], "target_column": "target"}
    validation = VAL.validate_input(pd.DataFrame({"age": [1, 2], "region": ["A", "A"]}), record)
    check("valid prediction input remains accepted", validation["ok"])
    bad_data = pd.DataFrame({"other": [1, 2]})
    bad_data.to_excel(work / "input.xlsx", index=False)
    def force(payload):
        questions.append(payload)
        return {"value": "force"}
    stack.enter_context(patch.object(PV, "interrupt", force))
    invalid = PV.create_validate_node()({"file_path": str(work / "input.xlsx"), "selected_model": record})
    check("invalid-input force choice preserves protocol and validation codes", invalid["force_predict"] and questions[-1]["kind"] == "invalid_input" and invalid["validation"]["issues"][0]["code"] == "missing_columns")
    raw = pd.DataFrame({"age": [1, 2], "region": ["A", "A"]})
    raw.to_excel(work / "predict.xlsx", index=False)
    stack.enter_context(patch.object(PR, "load_bundle", lambda *a, **kw: {}))
    stack.enter_context(patch.object(PR, "predict", lambda *a, **kw: {"task": "classification", "labels": np.array(["yes", "yes"]), "confidence": np.array([0.4, 0.8]), "align": {"dummy_filled": ["region_B"]}, "remapped": True}))
    prediction = PR.create_run_predict_node()({"thread_id": "prediction_fixture", "file_path": str(work / "predict.xlsx"), "selected_model": record, **invalid})
    excel = pd.read_excel(prediction["result_path"])
    result_text = [str(c) for c in excel.columns] + [str(v) for v in excel.iloc[0]]
    check("prediction workbook keeps rows and fixed output path", len(excel) == 2 and Path(prediction["result_path"]).as_posix() == "output/prediction_fixture/predict/result.xlsx")
    check("force-prediction notes remain in exported workbook", any("known issues" in str(v) or "已知问题" in str(v) for v in excel.iloc[0]))
    check("prediction graph still compiles", {e.target for e in PG.create_predict_agent().get_graph().edges} >= {"select_model", "validate", "run_predict"})
    note = BASE._conclude("r2", 0.8, 0.0, 0.5)
    with patch.object(REG, "list_models", lambda: [{**record, "raw_input_columns": ["age", "region"], "metrics": {"f1_macro": 0.7}}]):
        candidates = REG.match_models(["age", "region"])
    own_text = [e.get("message", "") for e in events] + [e.get("content", "") for e in events if e.get("type") == "think"]
    own_text += [q.get("question", "") for q in questions] + [report, insight["notes"], plan["planner_reasoning"], meta["feature_hints"], choice["note"], note, candidates[0]["reason"]]
    own_text += [r["lesson"] for r in lessons] + prediction["result_summary"]["warnings"] + result_text
    if get_lang() == "en":
        check("English nodes, reports, lessons and Excel labels have no Chinese", all(not HAN.search(s) for s in own_text), repr([s for s in own_text if HAN.search(s)]))
        check("English metadata names and hints are localized", meta["label"] == "Linear model" and SK.model_label("linear", "regression") == "Linear regression")
    else:
        check("Chinese metadata and report title stay exact", meta["label"] == "线性模型" and report.startswith("# 随机森林模型训练报告"))
        check("Chinese prediction column names stay exact", list(excel.columns)[-3:] == ["预测_target", "预测置信度", "数据校验备注"])
    check("training graph keeps critical edges", ("confirm_target", "model_select") in {(e.source, e.target) for e in graph.get_graph().edges})


def main():
    if "--harvest" in sys.argv:
        return models_regression(module="v3.tests.lesson_wiki.verify_lesson_wiki_T12b")
    if "--models" in sys.argv:
        baseline = Path(sys.argv[sys.argv.index("--baseline-source") + 1]) if "--baseline-source" in sys.argv else None
        return models_regression(baseline)
    if "--runtime" in sys.argv:
        runtime_checks()
    else:
        static_checks()
        for lang in ("zh", "en"):
            env = clean_env()
            env.update(APP_LANG=lang, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(REPO),
                       EMBEDDING_ENABLED="false", LESSON_ENGINE="classic")
            result = subprocess.run([sys.executable, "-B", "-m", "v3.tests.i18n.verify_i18n_T07", "--runtime"],
                                    cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
            for line in result.stdout.splitlines():
                print(f"{lang}: {line}")
            check(f"{lang} mocked runtime nodes", result.returncode == 0, result.stderr[-3000:])
    print(f"T07: {sum(RESULTS)} PASS / {len(RESULTS) - sum(RESULTS)} FAIL")
    return int(not all(RESULTS))


if __name__ == "__main__":
    raise SystemExit(main())


