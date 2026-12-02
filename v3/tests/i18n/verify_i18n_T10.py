"""T10 offline workshop checks. Never imports v3.main or uses production registries."""
from __future__ import annotations
import ast
import hashlib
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
from contextlib import chdir
from unittest.mock import patch
from v3.tests.i18n.verify_i18n_T11 import english_contracts
from v3.infra.skill_contracts import heading as contract_heading

V3=Path(__file__).resolve().parents[2]
RESULTS=[]
HAN=re.compile(r'[\u3400-\u9fff]')

def check(name,ok,detail=''):
    RESULTS.append(bool(ok))
    print(('PASS ' if ok else 'FAIL ')+name+((': '+str(detail)) if not ok else ''))

def clean_env():
    keep={'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA',
          'PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA','HOMEDRIVE','HOMEPATH','SYSTEMDRIVE','NUMBER_OF_PROCESSORS','OS'}
    env={k:v for k,v in os.environ.items() if k.upper() in keep}
    env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',LESSON_ENGINE='classic',EMBEDDING_ENABLED='false',APP_LANG='zh')
    return env

def legacy(original=None):
    root=Path(tempfile.mkdtemp(prefix='i18n_T10_legacy_'))
    shutil.copytree(V3,root/'v3',ignore=shutil.ignore_patterns('__pycache__','_registry.json','_trials.json','generated',
        'memory','output','logs','docs_开发日志','11月新的开发日志','_t10_*'))
    if original:
        original=Path(original)
        for folder in ('viz_studio','mcp_studio','i18n'):
            shutil.copytree(original/folder,root/'v3'/folder,dirs_exist_ok=True)
        old=original/'agents/viz_bases.py'
        if old.exists():shutil.copy2(old,root/'v3/agents/viz_bases.py')
    (root/'.env').write_text('LESSON_ENGINE=classic\nEMBEDDING_ENABLED=false\n',encoding='utf-8')
    # The original MCP suite expects a four-server import fixture. Supply synthetic
    # configuration rather than copying a development file that might hold secrets.
    fixture=root/'v3/docs_开发日志/mpc.json';fixture.parent.mkdir(exist_ok=True)
    fixture.write_text(json.dumps({'mcpServers':{name:{'command':'fixture', 'args':[], **({'env':{'GITHUB_PERSONAL_ACCESS_TOKEN':'<token>'}} if name=='github' else {})} for name in ('filesystem','git','github','postgres')}}),encoding='utf-8')
    bootstrap='''import runpy, socket, dotenv
dotenv.load_dotenv=lambda *a,**kw:False
real_connect=socket.socket.connect
def connect(s,address):
    if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1','localhost'):return real_connect(s,address)
    raise AssertionError('offline only')
socket.socket.connect=connect
runpy.run_module(MODULE,run_name='__main__')
'''
    for module in ('v3.tests.studios.verify_viz_studio','v3.tests.studios.verify_mcp_studio'):
        result=subprocess.run([sys.executable,'-B','-c',bootstrap.replace('MODULE',repr(module))],cwd=root,env=clean_env(),capture_output=True,text=True,encoding='utf-8',timeout=300)
        log=root/(module+'.log');log.write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
        check(module,result.returncode==0,result.stdout[-1800:]+result.stderr[-1000:])
        print('LOG',log)

ZH_HASHES = {'analysis.chart_insights.none': 'c7bcc6d27f3abaaa5410e40c17f0c5ca79781a74e176695193c22aa4a8064d62',
 'general.routes.completed': 'c0b3fbff51ccc40b8bf1a81666e7ecced016187cbe2ac6f1d627e0d7a287e04d',
 'mcpstudio.agents.at_most_5_cautions': '1e11cb32b91b4c44980fce99d95d51ca8c13ad799be2316ef4051667aa1ee109',
 'mcpstudio.agents.failed': '09a4e5504e488a8cf2c1010d582c49fe8f27968bc097499a82899aedf1c50ca5',
 'mcpstudio.agents.local_process': '9f19268e800f8f5665cdbe1a80b8fd9587dfd4efa0a82282357b0f7defd54cdb',
 'mcpstudio.agents.local_process_are_placeholders_expanded_at_runtime_to_the_user_s_desktop_documents_do': '289b0e1377431f79dd4ed02b5dc226bce72f05179d47e37e32b71bc5f2c18d7c',
 'mcpstudio.agents.not_tested': '6d5dc5fcc255188d8af4b2f29ba0214bd7f8701b15c32ccd87f610697df79544',
 'mcpstudio.agents.one_item_per_tool_omit_tools_for_which_valid_arguments_cannot_be_constructed': 'e50f292187098c6fbd28ba00bb808d099f8005a57b07b7cc4581b4b70693c9ec',
 'mcpstudio.agents.one_sentence_describing_what_this_mcp_server_does_and_when_to_use_it_at_most_200_char': 'e3bdb59e96b8a7272649a7408986ed5a5ca481344e72928ae5fc9c3b987acd43',
 'mcpstudio.agents.previous_failure_args_error': 'f28fe583a3766ee3ee4b80a064f571365d72608a12b2daf4472a2d6c45cd9a34',
 'mcpstudio.agents.succeeded': '7f9bba587ace7c4e61ead23110ca0d11f21153d7d417e53cbb4de0abd0e3f345',
 'mcpstudio.agents.tool_name_from_the_supplied_list': '83763176ce591678f93b9b748c1a86630d5134ba5d86a6ab3d8e0ad5efe7a3fe',
 'mcpstudio.agents.tool_name_to_one_short_usage_tip_at_most_40_characters_argument_values_and_common_pit': 'b55d07f61733967e7c19398a8a898c3377ac9fb8e3a586dfdcfcea03ea12aadf',
 'mcpstudio.agents.trial_arguments_as_a_json_object_string_conforming_to_the_tool_inputschema': '4170c5775317b0f0c935c1970b6024fa24229f2d7b8685e7349a5d010f2cb745',
 'mcpstudio.agents.when_to_use_it_in_2_4_sentences': 'c0494141ab959fed1eb16ab1170d80ed6e4f9cce2ee1957c373c4d1aee95ce97',
 'mcpstudio.cli.activated': '8f3c822f08add58307647567a4ff8d2d500bd0d7105e46ec3639fffd41d07a23',
 'mcpstudio.cli.add': 'c1b12821389533ea670c30848b0bd503885d66aff04a27824272af15e3cc2ffa',
 'mcpstudio.cli.disabled': '4e6fd0e28c55860b8905d8edaf15be0440060a4361975031f797469ca43142b5',
 'mcpstudio.cli.failed': '420a94b7cb15b4b27981bc1faf36b8f02c8b995dcf69d0a6de91d56ab655c107',
 'mcpstudio.cli.placeholder_credentials_not_written': 'caff565f3550ef26f81169a6adb9116148e490cde73483dc6a1167aa13d89266',
 'mcpstudio.cli.registry': '5834b02fafbe9af33f00051a96dad777365fd0611bce097d537aefe35bd12ef1',
 'mcpstudio.cli.rejected': 'be3fb7f6ee60b1fb0c118d42a712afa25cbd7453a9ddc46994c95f913a9e3f07',
 'mcpstudio.cli.replaced_old_configuration': 'b26d3b08aa5077d2085840dadaba3c6be5d76fb890533d2a5dbc464866228810',
 'mcpstudio.cli.succeeded_failed_not_tested': 'fdb722b6ae50a04d7d206d83c3730590879df9480d4c042232154cc02e4f426f',
 'mcpstudio.cli.tools_successful_trials': 'ddfe5d6102bf6b0d2a45239effa98548a73591fe6f002fe351d10735bb786337',
 'mcpstudio.cli.verify': '14178a59328b0bf64a1e5f87577457a7faa21b415ef40df1ffbf33c9238b4534',
 'mcpstudio.models.all_read_only_tool_trials_failed': 'e7502bfaf45dd373b8ed94744a578b0e0755ea8bae243ec161853af3b40e2c65',
 'mcpstudio.models.args_must_be_an_array_of_strings': '28118b91dc6079447724a5b16809a0927823b781f1c4787a35579797864f618e',
 'mcpstudio.models.configuration_is_not_an_object': '1067e7c347579b90db4cd82c80c57a985b8b9e73cc13935e3f7a1a06f9318c51',
 'mcpstudio.models.duplicates_another_imported_item_both_normalize_to': '45b88e460732dad20923b12a10ea1bdfb1d89935bac1c777253984b775e1f043',
 'mcpstudio.models.env_headers_must_be_objects': '003f6b085519a68ca2eb05e2f0a895a9c6501f4bb8bbec87c223fc03865d6e61',
 'mcpstudio.models.input_is_not_a_json_object': '0aa9385757a5ae80ea3d07ca0e76b5a1a6929b5d21a87f62e00162b663e38be7',
 'mcpstudio.models.invalid_environment_variable_names': '17c73f11f5f479e27480aeb40d4fa766911bb0f615cfe1303d15dfed25e8b9e3',
 'mcpstudio.models.mcpservers_is_empty_or_not_an_object': 'dbeca625cf8ce37670e71a1ddd1fc38ebb32b15cf34c2a49ef9a6d10add65594',
 'mcpstudio.models.name_exceeds_characters': '7af7aba236e4269416d755361943c7544270e5f0d7b76cf18c3cf7fb41e223e5',
 'mcpstudio.models.name_is_empty_use_lowercase_letters_digits_and_hyphens': '4e1c97c072c0ea9bf8176c847392d17c0e382b48c6e26a23c853bb3a3a6698ac',
 'mcpstudio.models.name_must_contain_only_lowercase_letters_digits_and_single_hyphens_no_leading_or_trai': '5e802ad1018b31bbe8bf987818f2971f4b767566df05ad309654cb438b047b8a',
 'mcpstudio.models.no_read_only_tools_can_be_tested_safely_server_usability_cannot_be_established': '5d84706a78bb4d826e3a76bb5413ca28f2a786c70727e30e417a40b0c3d056b3',
 'mcpstudio.models.read_only_tool_trials_failed': '908c450696a66c7d8ca5271fe4ee5549a245104b3e4622a5d0391002b0a67755',
 'mcpstudio.models.read_only_tools_could_not_be_tested': 'c771311ea6bf9151587560004e2124a5027af26aeebb7ba3f69123d64d995f2e',
 'mcpstudio.models.requires_url': '3cb80c4807eb4b13e80493048f36999cffb469853e96c8028667e33b0ab2f3f8',
 'mcpstudio.models.skill_failed_validation_on_both_generation_attempts': '7a62ce2651bd542dc10d256b05f2d56c696cb5e2a150e0f4f5fae50b35cc0c93',
 'mcpstudio.models.stdio_requires_command': '2c5dd70ebf2a74f12d88beceeedbcfa56a41f07d6f42ec8a16c563c9e535ae32',
 'mcpstudio.models.unsupported_transport': '416430da9bb976635e0f18db3caa7d10c06f558f80b91ec468b4c3b28f083310',
 'mcpstudio.probe.arguments_are_not_an_object': '31c5d422cb358c70dd28421b23ef6c10be4c86562b8470522b630212d9838f77',
 'mcpstudio.probe.characters_omitted': '9fca12dbeb35cb9daf1a245918c1945217e5fb75be8c37248a6ab9d17a87b5c8',
 'mcpstudio.probe.command_not_found_on_this_computer': '0cb6ddc5ed915e9ab81b1fe777ac96c54a9be307549aed3e6144568db3e13073',
 'mcpstudio.probe.connection_failed': 'e694a45f7ce6dc7f3458da7b6241b7e7d6239e60a4f3dcce7cfe20cf3e71392f',
 'mcpstudio.probe.connection_timeout_s': 'e077334ce17e1386dfe5562b18a9f8ee7c50818c5fd415abaeff5236ff7e2649',
 'mcpstudio.probe.could_not_construct_trial_arguments': 'de06f4cdf3eabf09f5b3bfbfbc6b3def2e560b99c9e920ca8f8953e327375beb',
 'mcpstudio.probe.credentials_missing_enter_them_in_configuration_settings': '6e96042cacec9335b39fbcc45db229f44213672045b92174c48b0e6942dfe882',
 'mcpstudio.probe.empty_result_cannot_establish_usability': 'b8f47004c1989d9b35b09ddfb6d5c7b3c2b0818f70b0a656153d22413c5c21ef',
 'mcpstudio.probe.exceeded_the_trial_limit_of': '6c61dc6a83d821fa1015d59778250c89ccc3a65f5c46266cd4a290655107a133',
 'mcpstudio.probe.install_node_js_first': 'd64da9aedd48b215c812ce1cc9adf1085b154de2d30418b68952bb458a77a3ff',
 'mcpstudio.probe.install_uv_first': '876d398b8d5843d8678ad903744edfe9d53ca1b74adbd6dcfe2cb21709f8f9bb',
 'mcpstudio.probe.local_process_stdio_mcp_is_disabled_mcp_allow_stdio_false': 'abb850d85eca3dcda1341b163ce190ae4995515f47de601853d37a893236465c',
 'mcpstudio.probe.overall_verification_timeout': '49d3570bfc4351c0967d1bcd414a98635d21ffeaaf9de828add0463f17e44d4e',
 'mcpstudio.probe.planned_arguments_violate_the_schema': '7e9592721e00b45fd8a5c3c4b9910198ab017b2ec78c5830d7e527b084906b92',
 'mcpstudio.probe.process_output': '6e669b042b5b191f687376756dc17ecc124be8b1271e191ae8bd58c612228c76',
 'mcpstudio.probe.server_provided_no_tools': '4235e1567f2899b404fdf195b64d334c376f30db7763e37568a648714df08dda',
 'mcpstudio.probe.the_first_launch_may_be_downloading_packages_try_verify_again_shortly': '8746d5e9f537238ab5b3fe4a51e3c7d0b25e5a5c3d422075c6474d6065b4fc78',
 'mcpstudio.probe.timed_out_listing_tools': '72faf596e6f43330ecba2a4573ed008200b336c0d831bec5d418ae10ce449b10',
 'mcpstudio.probe.tool_returned_iserror': 'd8f3ab1e657b8b36acb4f7ac52a2656f32779ba1102c5f9a0868d4b7d333fc3a',
 'mcpstudio.probe.tools': '2811bff8f7506ce3b34e5c76a7d67ff236d290f6ced8604b14d32031ad4fab80',
 'mcpstudio.probe.trial_argument_planner_is_not_configured': '29b4ebeb87d43e4fcd18ee1d7eac6146103910402a335fae31b250c52cb93c62',
 'mcpstudio.probe.trial_argument_planning_did_not_complete': '677a42788329fd8837940803568ba11b6df69f942091e2cb15929361a48e0013',
 'mcpstudio.probe.trial_argument_planning_did_not_complete_no_llm_result_some_parameterized_tools_were_': '0918dab66a8bd14a50cee220d4365a5d00d48a5fdd53fce937f4f32a0f4b1dd3',
 'mcpstudio.probe.write_or_unknown_risk_tools_are_not_tested_during_registration': '12b139244146f29e954fd9e26d193f051d82e11afc963839cd0d6d383ac372e2',
 'mcpstudio.registry.cannot_parse_the_mcp_registry_inspect': '2177d6f2d5b82b283df76a6f369f18f5e23d48532d0bbc30c52daf128fdedf20',
 'mcpstudio.registry.credentials_missing': '7c57eb720e21872a634353d53514fd6b12b06abaf949da881be4de561fb8aa78',
 'mcpstudio.registry.mcp_server_not_found': 'b2bdcdca85df435e8e575b38ecc777cd977252044a680a56b161a406b508a011',
 'mcpstudio.registry.no_recorded_successful_tool_trials': '83bb6f69ceaccd667db6088e68501a4e3e84841d070cd158bf4e0617d71bb746',
 'mcpstudio.registry.non_failed_results_must_include_skill_md': 'c00249e07aa9457d0e7fa1db3b631b399d8361e6d0d91aa6afc4e3c1eebf53f9',
 'mcpstudio.registry.skill_md_is_missing': '5c668c252d6a71b31ef6b5bc63f991c039c1c60318bb5e64e1f5a60d048689ee',
 'mcpstudio.registry.skill_md_validation_failed': 'f41fc12a4c33440b86270e0e939762a91a035dc89fdee0a950cfe75a672890d8',
 'mcpstudio.registry.unknown_command': 'b193091fe32d39ed5a01540d54fdbd70b39c27679bee8a58687136fd2576ba67',
 'mcpstudio.registry.verification_status_is_only_ok_degraded_can_be_activated': '3dfad48efaf691c021fd820cff8e8574a87947c5a8c78efdea25c158ad7d210d',
 'mcpstudio.routes.configuration_exceeds_256_kb': '9d438511e04171251661e26591178060eb17044992a3a7ecb287945afcb690c1',
 'mcpstudio.routes.invalid_json': 'f85be54db44e89f6218fb03fdefc9dbd03ed6eeccbfba1edd3d6a2a4de21be7f',
 'mcpstudio.routes.this_mcp_server_is_being_verified': 'c11884a90e36e1f1545ca952c2f3c25898c066468954c3c2ecbcfdc479ef347d',
 'mcpstudio.routes.verification_is_in_progress_wait_before_changing_configuration': 'debc0936b6a5b7d44c24faee10e0205e6a87a3930e84c7087c86df8ad99c57de',
 'mcpstudio.skill_build.are_path_placeholders_expanded_on_each_computer_at_startup_to_the_user_s_desktop_docu': '8ecfd77fbea3f8d1338b64d62d2487e8e823dd5a29ac67ef76420dc9e93b69da',
 'mcpstudio.skill_build.call_examples_actual_trials_recorded_during_registration': '2cab9fcb70364ebdd74f94202c27787b9aeb1d58edb246dc43f409e7c6b18a1c',
 'mcpstudio.skill_build.cautions': 'aaa33dc7af1f962eeb9aab3613b15403bc3bbf1456e300d9cc472463c4f162ef',
 'mcpstudio.skill_build.description_original_server_text': 'f52d237b2753425aceebee97b83d5dda63350bb9d933f9924c2ae6e368429316',
 'mcpstudio.skill_build.has_side_effects_user_approval_required_for_every_call': 'c6a0334be27d6b47effc89a1c83df083997002351b2e1024ea115cc803d76e49',
 'mcpstudio.skill_build.instructions_for_mcp_server_providing_tools': 'a907cdc226ec49bf798a4f065a01cf8b2ee29d0ed94a3a4b16488fdb8a35d8e3',
 'mcpstudio.skill_build.local_process': '4afceee43633dced3a581d1ad4884d5ca32a3e8f29c65f09ecd9aef58e7d6bf3',
 'mcpstudio.skill_build.not_tested': '81e59e98fb510658f7a0895a08bc5c0f9cf0f811d788b30cc4987646be5ce109',
 'mcpstudio.skill_build.not_tested_377': 'ccfb80b24d97b1d42ca557f71bbc13d4fe8c06d152371d47590066f2062d951e',
 'mcpstudio.skill_build.prefix_tool_names_with_the_server_name_when_calling': 'abf5406e7e629af3a8f2c4ec90addf60db75a6acb0e968acf4c24010515ca354',
 'mcpstudio.skill_build.read_only': '3b5ec3533b0e44856a0266eff1dcdc2886fa48be4a8c34aaf43c4bec211383e3',
 'mcpstudio.skill_build.read_only_inferred_from_the_name_not_declared_by_the_server': '8d1d48d01f5f46d3affa0768fb3448cbea8c2bcf8f53e823261cb7ee5c1d4f82',
 'mcpstudio.skill_build.read_write_risk_is_unknown_user_approval_required_for_every_call': '9ab379e5511217a414291f982f962b281143a88dde94b568a81c9b731e6a28fb',
 'mcpstudio.skill_build.remote_address': '0c1e3291677cf4957b79f1c140d99270bd389de4c8c5f1f3d2befb8b8f102183',
 'mcpstudio.skill_build.required_arguments': 'ccc7985d01ce869f6ef5de474fdb0aed508ca765248b0dbbbfb77e002398189e',
 'mcpstudio.skill_build.result_summary': '79ad9489bd6bf529783e088f41a54416f9c50513e1c6b9eeeb18f07080e0970b',
 'mcpstudio.skill_build.risk': '249cc7c19eb10eb608274c33ff5ae3d3619d32c1f1ecea8a4188d312db71b450',
 'mcpstudio.skill_build.these_tools_were_not_successfully_tested_during_registration_or_were_skipped_for_safe': 'a91d49e05d30674787db89a05f4b86c1210ef1670f5a30f71b85b6d6a66c1a2b',
 'mcpstudio.skill_build.tool_name': '2acba98bc49e5396f20cd8632832a5329a167342d07312464541fe98250594fe',
 'mcpstudio.skill_build.tools': '6f0b77578ed0afa8c64ffb8c23f1941eb4608b45ab384458794fa6696e1c3c44',
 'mcpstudio.skill_build.trial_failed': '3865846880b1b71d86694188b2202fcc86a39a7d621d7fcd9b05d6e35341c02e',
 'mcpstudio.skill_build.trial_succeeded': '80e5fc6959c9bf3cd3888ce3e1b21f3da714b810c6b247f95e5db329a0cda343',
 'mcpstudio.skill_build.usage_tip': 'dfd1a51fd32357503a32268fabf98afff4a21cd480323a23193ca0acbb89de1f',
 'mcpstudio.skill_check.description_exceeds_1024_characters': '48ff1132407fab92a8bdeffab364e16861707070b8fe9eeaf42c6e3acf429dde',
 'mcpstudio.skill_check.example_arguments_for_violate_the_schema': 'ee3a7f8a6236754fe3ed7afc87d260d59deeab25c94a9b1881dd800546263670',
 'mcpstudio.skill_check.example_is_not_a_recorded_successful_trial': '4daec86cdcf98c1c8ef9e5476ca3e08eaca847e08771c6a5a412641c1b03fbd4',
 'mcpstudio.skill_check.example_is_not_valid_json': 'e27b773b5b4dbe54f24b41d5f9ffcf129034b78aa4dc03dee445900ac927a740',
 'mcpstudio.skill_check.example_refers_to_nonexistent_tool': '57d257aa9bac46c5e1d718d1a57a4b5c488991212d5bc5631310411734431584',
 'mcpstudio.skill_check.frontmatter_is_missing_description': 'e1159e6a2773a1bb7483231d18a9f9c9b1923bbe91bde87bc2bf7a4b2c2d48f5',
 'mcpstudio.skill_check.frontmatter_is_not_a_key_value_mapping': '3339e3ff9794e780475af02b12ea37ef164160a2f65880188306b886148a7d06',
 'mcpstudio.skill_check.frontmatter_is_not_valid_yaml': 'd9901dc055d1ded16e12fec31d207536a524a3123ec0be425a40f2283edb8262',
 'mcpstudio.skill_check.frontmatter_name_must_be_got': '316b601892e05e47a4518a403306de9e9e89577e46a1aeed2f9f2cc74fdce8e0',
 'mcpstudio.skill_check.missing_the_unverified_tools_section_some_tools_were_not_successfully_tested': 'ee0a51e0131397a4533947050d80ef6bb1d4a6c3126783b7cb2d968c71fd88b4',
 'mcpstudio.skill_check.missing_yaml_frontmatter_the_opening_block': '1cf9ba7e1d5fc8aee80ac3d74c61b8f94c50cb2bcf303aece000dba64bb392b3',
 'mcpstudio.skill_check.no_call_examples_at_least_one_recorded_successful_trial_is_required': '9306116589d333100b46bb392ff5d1133c8cf21076530a124e66331e66473f2c',
 'mcpstudio.skill_check.these_tools_are_not_mentioned_in_the_body': 'e234c8dbadff3090e5db8a693aa9fe2c913e0a402f2d4cc7ef3e8fe1be5f7155',
 'mcpstudio.skill_check.unverified_tools_section_is_missing': 'e38f6ac22c7bca73209382c32cac5dea81d23f34af07445d5a5d46254af867a0',
 'mcpstudio.verify_flow.connection_failed': '89c4766afc85125fd76d094df949fa730f06eedd32a667900893e6e0c590ee6a',
 'mcpstudio.verify_flow.failed_to_update_registry': '97504dacef8cf0fd4ea262d6449da8e256b56d38fe4e7d4414f939c91598e481',
 'mcpstudio.verify_flow.skill_prose_uses_the_system_fallback_not_generated_by_the_llm': 'e3e89b7441b95df2e88184142850c55b046a54ff126e404a767653a18a9f0616',
 'mcpstudio.verify_flow.tested_succeeded_not_tested': 'bf8bfaf0f592146a4c00d43d7e17f49ae284337107a8b623bf2a921e8508696f',
 'vizstudio.gen_agents.describe_the_chart_you_want_to_generate': 'b2f9c4c843694fadf72ba278cb8d969b663fd8e121e913c69c73c880d68ac127',
 'vizstudio.gen_agents.exemplar': '9a947b1b103026d5dfd332ce102c37a23f2c080a2f30cbe796d7228a0cf61eca',
 'vizstudio.gen_agents.exemplar_markdown_file_is_missing': 'b065dc17b88c46ab7effc7899e9b8e4817beb92f7fc93ce33547d0362c600db2',
 'vizstudio.gen_agents.generated_characters': 'dfb92442ad6da682cfba4f81916257da203e76bc33434bed0c8f79e1a7df8490',
 'vizstudio.gen_agents.generating_a_template_from': '079d62f12c844f462890056fbfea3068a35c1fa91be20c42b0a0596fd31d7214',
 'vizstudio.gen_agents.generation_failed': '56cd911091859c89731c139b6958095fcd45714018308c743cb3b241735c6637',
 'vizstudio.gen_agents.generation_returned_empty_content': 'e64a5931a054d5d988458a099bc3f52eddade7b4e518de97e86279d60328f1a8',
 'vizstudio.gen_agents.llm_is_not_configured_cannot_generate_a_skill': '0e42427c540f53f97e0b8f5e1e6d07c0a140bd26d63702ae9f74456d662108e2',
 'vizstudio.gen_agents.matching_type_found_using_its_full_text_as_the_exemplar': 'de2276b83c9e42fda531de344a44c40c3b3db959efb2ee81fbd222e3fddd2946',
 'vizstudio.gen_agents.no_matching_chart_type_in_the_catalog_generating_from_a_skeleton': '7d735f59a32b56081fcf0c2be9d522c0cdba257775dd1beb280071e296dc2017',
 'vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_mode_markers_trace_do_not_connect_the_d': '1e4e928bcb26aacf79ed524fb3219fe0dded960045b9257a27d8c71df4887c48',
 'vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_trace_bars_sum_of_transaction_amount_li': '1d851cc91c9e233a24fd2702b4481b5aadeef768dfa7d1e63b59d3ee41bb6d58',
 'vizstudio.gen_agents.retrieval_bank_payment_direction_transaction_amount_transaction_balance_transaction_t': '446274a0a1b4f72ef4d82ab40e6c0f625c341547f72f2eee5b6935a928862356',
 'vizstudio.gen_agents.skeleton': 'c098adaebc908c3c7994cfed8ad420fe16cb95a354af9803d30427393500cc67',
 'vizstudio.gen_agents.template_generated_characters_passing_to_insertion_validation': '134a208c439c664c6193821f9d5717db5f221b0bea4072c82d163e54537ffc66',
 'vizstudio.gen_agents.unrecognized': '52e83fa75e7ea06ba5901579a8ca48c243e4f6fbb2cd0ec753a1ebb461c4b160',
 'vizstudio.gen_agents.unrecognized_infer_the_chart_type_from_the_original_request': '801be0fb2e88330f8e89efaf528732565d55f49105466a7b630010f12142d0a9',
 'vizstudio.gen_agents.use_go_scatterpolar_or_px_line_polar_category_retrieval_bank_value_transaction_amount': '294b7fd02958b8c5fc2d5e0d08ccff94d0b991891f221c88e9062017ee327d5c',
 'vizstudio.gen_agents.use_go_waterfall_with_several_relative_entries_followed_by_a_total_entry_in_measure_x': '8fd16463c2aac27a86077e7e49a848f3207b200c72e1434487c175953ccddaf0',
 'vizstudio.gen_agents.use_plotly_express_to_draw_exactly_one_chart_of_the_requested_type': '1301c7bbe4b692a28a0e06e5dff2a2fef847a6204dff9d1f03995d949058c23c',
 'vizstudio.gen_agents.use_px_bar_for_horizontal_actual_value_bars_orientation_h_fig_add_shape_layer_below_f': '543a3ba16fab7181695ebc238a4efaf4c7e733eace4b6e44dad7d3e0bbde94ed',
 'vizstudio.gen_agents.use_px_scatter_df_x_transaction_amount_y_transaction_balance_size_transaction_amount_': 'b531aea9c5fc1096417ada58c235f74f7c72443f2afa216b97a065bed991b357',
 'vizstudio.gen_agents.using_the_supplied_draft_llm_skipped': '64aff1b016f539ef3f6b21adda13c6f1093832ac5b057e1e30f8f9bde86f297f',
 'vizstudio.http.cannot_read_this_xlsx_file': '73f7bbe28feeba735d038f63e10a59af19d9b8bb591b5c3456fdda40ffa78aac',
 'vizstudio.http.deleted_from_management_page': '803b77d582214b66ed75e41db424bba55c213cde889af8281d7fbdbcf805d407',
 'vizstudio.http.demo_table_exceeds_10_mb': '79042f5cfd1d1a2bbc6db51f50c1c910039af6b88d8db5d356a663ef25bf66a7',
 'vizstudio.http.failed_to_build_the_generation_graph': 'c393d4d95021bf6380a539c1323abe1d2a03d7d5f74e49864932fbd2dcc04afc',
 'vizstudio.http.failed_to_build_the_insertion_graph': '7306c12fdd4d4c9c176c029e901a3819ec1e1825705cd454c30eb15873052339',
 'vizstudio.http.failed_to_build_the_preview_graph': '5d377a4bc3c02ed97f8054dafdfe01cb636b565707488950b10824b0dc9ef849',
 'vizstudio.http.generation_graph_is_not_ready': '61f206683a05dbca9fae7d140c352ccd95b72c9dfdc13b748300441089d8a6d5',
 'vizstudio.http.image_exceeds_8_mb': '05a450df3851f5b4569b5eb47fcb1712c189364674b07b38df77815fad617b0a',
 'vizstudio.http.insertion_graph_is_not_ready': '33f979655fc105abad03514741eadd19c97f9ee3f1562e7ae75fd4fbd7637f34',
 'vizstudio.http.invalid_base_name': 'd6074ca09b2ab33ecc409718bb09b1df2d262e957817995cf4521f03d91c6f19',
 'vizstudio.http.markdown_is_empty': '0160e02afa435dad530ff4a01d571eaaa560d9091bd176baacb6ff189e1fa10a',
 'vizstudio.http.markdown_must_use_utf_8': '479eee0a5858788ff83fbee676727c121a4ba3afba5355df1962ce7f7e358020',
 'vizstudio.http.no_in_the_catalog': '0170ddac1ec7548e2c1a9d8749668c80de78a1315fb713e97f7407929578e346',
 'vizstudio.http.no_poster_available_yet': '2e6cf05de05439ba7671e64e6507e8f0b554fb422d134496d6d35c49410ccb63',
 'vizstudio.http.no_template_generated_nothing_written': '0645ff8190aeabd7a4f68034290746f5c1e9866ee8dc54d8259b0cbc9e5faf44',
 'vizstudio.http.only_md_files_are_accepted': 'fbb1b83100e6e7bf8ca71e9f28bd909fe0205c5b10494e366739a547ba6123c8',
 'vizstudio.http.only_png_jpg_webp_gif_files_are_accepted': '1c36a80320d3915345600bfa35d4e3b803c5dfea23592b7900cd6bbfe4b28f18',
 'vizstudio.http.only_xlsx_xls_files_are_accepted': '6d858b1cab5ae80f9a048187218c9b711759f6ad580284f6b4a2b9734f44e291',
 'vizstudio.http.preview_graph_is_not_ready': 'b2c640fefafff858b5e9968fd0745b2625cd66c210e35a25ab4ff471f5135e34',
 'vizstudio.http.reset_failed': '77593e6c0f73fabff1fc1bb91848f075dfe85b92dfdc76093de5903fff418e98',
 'vizstudio.http.template_exceeds_256_kb': '100f927cd0ccea8620ec15edbb86a918cba85fbcf6842031818472013d263209',
 'vizstudio.http.the_file_is_empty': 'ffff120b4822b1d7f67b674eda4d8703dce9baca603de9191b4226da8aa8236a',
 'vizstudio.http.the_image_is_empty': '33bc104e31a105ba5e8f18fcb2fd7eef28d6a8c9b2499bcba48b5537dba5ae12',
 'vizstudio.http.upload_a_md_skill_template': 'cee1777ba0af09673369385f578fe71e728614e7fcc81d08b8e375d51ae4fca7',
 'vizstudio.http.upload_an_xlsx_file': '372177f0fe16dd0e0b2ed19751023c33eb75c1b07ac051e46dbbd807501b58d4',
 'vizstudio.http.write_failed': '13cee5cba1b069a0d41b2be93882376bcfe9a4e15df06cc1898264ef6e90bed0',
 'vizstudio.init.chart_type_supported_by_this_draft_in_snake_case_e_g_pie_chart_line_chart_determine_i': '18ae398b079bb850cb3883c89ac031c9753a61bf0686a7f5ebfe932a24602eb9',
 'vizstudio.init.classification_failed_nothing_written': '62cf694a618f7afdf733c4eac22e8fe7b8e31653ad0beb86c54237978e67c360',
 'vizstudio.init.classification_failed_write_rejected': '86805d01dcffa9882ebc67fd3bbc316b50415626f45c96cfdbf0374a6439559c',
 'vizstudio.init.classification_returned_no_structured_result_nothing_written': '6c9f8f9f5a529abebbb3c4dbdf3213d39afe8d0ab7711c9b1f76093fa7532f1a',
 'vizstudio.init.classified_as_slot': 'd02ed6b3e77833f24b45e6dad4486e41c98482b1fb045a10f8419c120af4ad49',
 'vizstudio.init.command_generated_no_files_written_in_this_run': '03c881478767f2d5865dcbe53cfae91d6346625e8adbfef6e49df8a4234d70fc',
 'vizstudio.init.comparing_with_existing_bases_to_classify_the_template': '6c5d6a65f50e0888a43a00d319fb83d962780252e29528ee7aa53924d29b80f7',
 'vizstudio.init.completed': '1b23ae14e3149d94ad2fb0fa486ef4f2647bafd70b7c4f77b07574da12b41515',
 'vizstudio.init.empty_catalog': 'cbadbebbee294ade9ee717f8027cf98f4d33a444a581ad672028de046a1c122a',
 'vizstudio.init.existing_root_skill_with_the_same_semantic_chart_type_e_g_viz_distribution_or_an_empt': '35a747f226712542b3187af73c5bbac77340e7b1deeb77c4ca46f4eee9abd628',
 'vizstudio.init.full_width_top_left_top_right_etc': 'a1902eeec6163fdae9931ed05b74bf51bcf8837331231d10cae1b107c1f11359',
 'vizstudio.init.insertion_decision': 'f4f477e120181ed3b80ffa6719bece6726c6dcff5ddf5ee582486c887774e185',
 'vizstudio.init.keep_original': 'b0ab328ba4074cd2faf6597664c76cfe0929fd85025ce6d584acb578cbd82d33',
 'vizstudio.init.llm_is_not_configured_classification_unavailable_nothing_written': '60c3840e7e84e620cd5bcac6b760d531c8988fdfc1d698dd4aada766c974e8a0',
 'vizstudio.init.never_time_metric_cat_metric_two_numeric_two_cat_metric_pad_use_never_if_uncertain_do': '19d8797273492922956425bbc1e47773171f67e86c1f083694c5939c76f123bf',
 'vizstudio.init.new': '3cc493bc5b3b9b5169448290ee9c80af5e7d0fc03b92d79452024aefdcf3b5c2',
 'vizstudio.init.none_manual_upload': '69cb1177c9626c36acef232a7c73fcff4c35ab00d3152d2cd73557ff504722d5',
 'vizstudio.init.none_no_matching_type_similar_same_type_requiring_user_comparison_same_almost_identic': '07fbb2867e4f63d6123479159ae5bca8a6c0ac954ddf5b14e2477202591ce9c4',
 'vizstudio.init.one_design_principle_for_ui_design': 'a51f661125b4414b317e65918f774b8ddb2b32fc1dea0432dda29e125d15ca73',
 'vizstudio.init.one_sentence_explaining_the_chart_type_and_whether_to_overwrite': 'a092c28e01eabc167646b9a4cbdc13b8a98e02f89763b73df9d9e63afdc00b66',
 'vizstudio.init.proposed_root_name_lowercase_viz_with_underscores_never_a_variant_such_as_viz_foo_v2_': 'ca567f148ad0f1ec630613d7664fcab5e196b5087a2feee1268551f7814b2b7a',
 'vizstudio.init.reasoning_displayed_incrementally': '45fc7660b0412bfebc7ec2f95fb0b4f47ca1ac76f352f9be6f72a29f8ceedba3',
 'vizstudio.init.receiver_refused_to_write': '46ff064ebc8beab812fbffaac7d925ad74617615b5b5ebe5af9cee6f7fd9f449',
 'vizstudio.init.rejected_yaml_unchanged': '82c7cf24718825ff83169b9b6042c1a948f3e19fa998b467b1ac93d62d1ede1d',
 'vizstudio.init.schema_description': '0fad096414917cd1a545ed798ef4d489f00608db009f6da63d948e2b0d6c01cd',
 'vizstudio.init.short_english_card_title_e_g_bubble_chart_or_area_trend_no_icons_emoji_mixed_language': '4e83e1239a463f02abb2548d50a4818431d6fb3d672bdd86f5e04f9bdcb9b767',
 'vizstudio.init.template_rejected': '0a8e40f818cfbb345da3238c30a13639394fec8bc4264da61a400701f2ef0b51',
 'vizstudio.init.template_validation_passed': 'a14939ac2d5272437ed9f721022781523838fdca93c390533f57d9ea0ffdc57e',
 'vizstudio.init.the_new_version_will_replace_the_base': 'dffdf3e79008f253504e52a75586d791053bfe4838ad83df93b1633bdde7dcb8',
 'vizstudio.init.user_facing_reason_when_content_ok_false_otherwise_an_empty_string': 'd9ce73d557461053c26b4b79216d78d232948bf848adad7f082bcf478969abe8',
 'vizstudio.init.validating_the_skill_template': 'eef871c0d2ecd44b701dff1594e500964dd7ebfac87aaafe2c302bc7052f35cf',
 'vizstudio.init.whether_the_content_is_suitable_as_a_base_false_if_column_selection_is_nonsensical_or': '06b3fac4edeb3a0370f395e0d94b8b8669dba698c813840e3fd446572ff46dd1',
 'vizstudio.models.already_exists_with_a_different_chart_type_overwrite_rejected': '1e7460fef1227069e2a45d1a7f11171c3075e42824dc57aa7d29aa77038baf5c',
 'vizstudio.models.cannot_obtain_a_valid_viz_root_name_the_receiver_does_not_assign_names': '86517a7330d7d1de83a80bc60bf4ee1be58b0acda7217f74826dea9c1161ebe2',
 'vizstudio.models.chart_types_occupy_multiple_slots_cannot_determine_which_to_overwrite': 'cb207a95e39304f7bbae1f775fc96990d2f71714a14c36a2a094fac57692848c',
 'vizstudio.models.classification_supplied_no_chart_types_write_rejected': '0f087d65c5f9dc62ff720b36d9d476769b2b14973196390ae26342db66ff8245',
 'vizstudio.models.content_rejected': '2ea9cfc2369e3ba39418627db60321900716ddde32056bf888c2f5973733f7bb',
 'vizstudio.models.is_a_task_level_kpi_chart_type_and_cannot_be_a_user_base': 'f9e586e26f57b706ee6858e5868cf86af8702255044717f4615ee504b50aab53',
 'vizstudio.models.keep_the_production_base_unchanged_by_default': '85d3f16357c9579e67b1ed919d1c903b574846a76a1acd42f5b3ea57ae2e7d1c',
 'vizstudio.models.new_chart_type_inserting_as': '32c7f7d9785dda23ad4323c46809abec5c5b517d036db5a39c053813b2c7000f',
 'vizstudio.models.only_the_base_template_will_be_replaced_previously_generated_improvements_remain_they': '5bb6e6e9e0b585d42162480bbe2c05199654e97701f203a1de90b574b0a86e26',
 'vizstudio.models.previously_used_improvements': '7b03c5a731df7d18a321bcb2046145186eea2f49a4fdda031f2dc172fe1c6b61',
 'vizstudio.models.remain_and_will_not_be_deleted': 'd6538a725df15b0a87d413235608efa2ee3de60399cdb48761d54a6b521981e0',
 'vizstudio.models.replace_with_new_version': 'ef74d3ac598824e402cf268bcb06ef6c6e8ccd21b28f9255081356eb2e7defc6',
 'vizstudio.models.same_chart_type_as_existing_base': '35481298981c67263789b5efd798c6012d1a37759dcb5fd913fe835b35e6d435',
 'vizstudio.models.template_failed_semantic_validation': '7ae9635558775631741d9ad13795c0ed191d73a16284a362d9011746895589f5',
 'vizstudio.models.the_draft_has_the_same_chart_type_as_existing_base_keeping_the_original_leaves_the_ca': '80779fe0fc7fa93d365ee1c7f913b13e7e4eb4b846f9e74ab8648dcb593227ff',
 'vizstudio.models.user_chose_the_new_version': '6240dca423409459bdca0c48f034b5ffc0c139b79886801aeb622fa02c650e42',
 'vizstudio.models.user_kept_the_original_yaml_unchanged': '237b05ecadc843f83c41156c2c05dd098147cba19503364f17fbe078f057288d',
 'vizstudio.preview.cannot_read_this_xlsx_file': '5e0a06e51687c723d6bdc5e07ca07ec0a6f2def4ac0601482695efccc088c9c9',
 'vizstudio.preview.demo_table_is_missing': 'fa9dbb9c3295fcb20cd8aaf87076e83a11eb519a4b5c7f31453d94e5da1a2d59',
 'vizstudio.preview.no_datetime_column_trend_charts_can_only_plot_cumulative_values_by_row_number': 'ff49d2eaffd96d531feeae6d2dd7e8f1aca58e6636234df03c2799f136c6ab8a',
 'vizstudio.preview.only_low_cardinality_categorical_columns_grouped_bars_treemaps_sankey_charts_may_lack': 'b4bc60dc8ae28f4fc3ccf6f05d42af2b9b0354445a251f89dc6717460a0b7e86',
 'vizstudio.preview.only_numeric_columns_correlation_heatmaps_will_collapse_to_a_single_cell_at_least_2_r': 'cfddd34e6782e0728bbface5f997b0003b5de8dcf72f0ccb3fb346e5ce3966e8',
 'vizstudio.preview.only_rows_boxplots_quantile_charts_may_lack_shape': 'cef1c7a4ea9f7b3cee41466e2e64722ea3bbd09d4c6da9dc20dd4e2117c8b083',
 'vizstudio.preview_agents.assembling_a_single_chart_page_and_starting_streamlit': '9067ecb096c300aa6dadb04a363372015bf71c5d12fa325311ffa7734e1d969c',
 'vizstudio.preview_agents.creating_a_screenshot_sandbox_separate_from_analysis': '9e7a3d5df4b5cbe7c3cbbad3b5c477f06a1abf8064237543509d3c230d64bf45',
 'vizstudio.preview_agents.failed_to_create_synthetic_data': '27a8bdb02c27739c55ba6e0d90fe0d8f41ddc3a96ac73e114d3611dcc556c9c2',
 'vizstudio.preview_agents.failed_to_save_poster': '77395b098ad82c68c0b244552273342bd1bdef9e454bb48571cb49437622cc57',
 'vizstudio.preview_agents.markdown_file_for_is_missing': '478cd994dc6f9b9467e15a98bf634a1c6c58d2f7766c88076c3486d8b09f4eb4',
 'vizstudio.preview_agents.no_screenshot_captured': '95e1dacb818ca12af8c2c2bae91c35aa6f37cccd8a9e0122bbd39ec9183b44c5',
 'vizstudio.preview_agents.no_slot_named_in_the_catalog': '154d123b5bdde01e289cd7c551974f6861a9c7cbcac49d1c8db20231b5e5006b',
 'vizstudio.preview_agents.no_usable_reference_code_block_in': '874f66ce88e8af095031ab6dac67cddb5221dd342717d27db99952264eb02d8d',
 'vizstudio.preview_agents.payment_direction': '572e61cbe55cc20e00233ab974e5280d99de59956d386a83763a5011b5280bf4',
 'vizstudio.preview_agents.poster_unchanged_existing_poster_and_catalog_preserved': '16c7e962635d04e088818bb7be05154ebf7dcad28adce32518851853ab3449a3',
 'vizstudio.preview_agents.poster_updated': 'd23454aba65ac14519c0e46360db98bb9754589a35fd465351674bd508e930cb',
 'vizstudio.preview_agents.poster_updated_but_this_skill_appears_problematic': '3d1890bd463e818ca8042424453876500761ec11929d4cd7eaa6a1bfaf2ae09e',
 'vizstudio.preview_agents.poster_updated_quality_not_evaluated': '6c912056815a500b710b056c9c7af6c0a79042e4f2e9a34adfec17e81e8d225d',
 'vizstudio.preview_agents.poster_updated_with_minor_issues': '68afa4ddf5c1b174661f73cf45fe41a954a3fdf3accec234b93f6830704eb12a',
 'vizstudio.preview_agents.reading_the_reference_example_for': '3947442efc9b4a4fd0b1d0b00829a33c0eb388b7a5c7765dc27e5502258d5981',
 'vizstudio.preview_agents.retrieval_bank': '591508c3f79795c8fe1ebc9a4bd27137d10b5dc244220bd32cda6d8168db8c59',
 'vizstudio.preview_agents.screenshot_connection_interrupted_retrying_in_seconds': 'b7be506ebb5dc60c3880783929c3c12edd6e8629f556c590672c151978d9c315',
 'vizstudio.preview_agents.screenshot_failed': 'ab5b3e663f796b81423eca8d233dc3bf0c428e52791e79f82d8fd05174223a86',
 'vizstudio.preview_agents.synthetic_data_created_columns_your_table_was_not_read': '6e2fdef68181104adac14e4924ba7efb0d038c94ddd270e033b4d9049b5f13ea',
 'vizstudio.preview_agents.taking_a_playwright_screenshot': 'ee33b53e1e8a98d1af0d96cd2fdb6a9a9a8a49068fae9f489c6c1daf72e8ef12',
 'vizstudio.preview_agents.this_template_selects_columns_by_type_using_the_demo_table': '582db444fa7238f15dbf4b828f2ae205f771cbfb492671e887f5c4c56e4902ae',
 'vizstudio.preview_agents.transaction_amount': '5e82f55c5240d13859830c8d7e33fbbbf9e9dd19c45e34a5d598d31a901edea5',
 'vizstudio.preview_agents.transaction_time': '5e90306aef5cbb45fb42084cd32188e8d6c786e7aa70cdde2575bf216a837f67',
 'vizstudio.preview_agents.uploading_synthetic_data': '33b156b16732274bb8dd477a8d7d9a499e8f807773deb15777e79c7b06fde4bc',
 'vizstudio.receiver.already_exists_use_overwrite_or_choose_another_name': '6bbfef099bd2b7b2915b15c7b80b21b368f96511d417fe8c38dab88189a5885f',
 'vizstudio.receiver.chart_type_already_owned_by_other_slots': '52e4b250e8da3b1534f205486d70be4894394774f70ddbb8c82d8831b8728858',
 'vizstudio.receiver.currently_supports_submitted_types_do_not_overlap_overwrite_rejected_by_slot_type_val': 'd53e235d5ef74564ea3210a9c338b4058898f962853b24a11cc3f9116b38214a',
 'vizstudio.receiver.deleted': '0bafa8628c1c9289df3510d2685caa7d26e049bfd2c3c1b42e5e808e1e7c472b',
 'vizstudio.receiver.insert_requires_file_markdown_body': 'a407c3b32225d6b91be9e22c9f8a3a7de22e6826cd2ed78a949ef95215f2b51b',
 'vizstudio.receiver.inserted': '715f2164302d6c0f360b76b792ffe82d32c730ab9eca36c5695d441ef96861f1',
 'vizstudio.receiver.is_a_task_level_kpi_chart_type_and_cannot_enter_the_user_base_catalog': 'e0fd196dfaa800d3441fb0442e37bd17c78cc942cc95f6e5971142603243c69b',
 'vizstudio.receiver.is_a_variant_name_vn_not_a_valid_base_slot_name': '4116ef34b2aa3a461979617251d69c8dd594e2bd7086f2ef160f6c96670a78a2',
 'vizstudio.receiver.is_still_referenced_by_upgraded_from_deletion_refused_archive_the_variants_first': 'de4aaff572ebd2d3a21cd6ebbb897da3e4b84c556d405c4f50634aac9e4b34cc',
 'vizstudio.receiver.missing_chart_types': '6699bc6aa6c0fab1eb31b598b78b1d88f86fed3639f6e98f388c6200ca2ef1ad',
 'vizstudio.receiver.missing_name_the_receiver_does_not_invent_viz_names': '9a2c2f5b872068fa7c1c84f84c2cc3c4a4f3c96e538cb6b9716d4dadfbd23b54',
 'vizstudio.receiver.must_match_viz_a_z_a_z0_9_the_receiver_does_not_rename_it': '6d3951f160dd963ab5d1c3c0320f306c9024247f5b3f080711eb235b00993cad',
 'vizstudio.receiver.no_slot_named_cannot_overwrite': '9e5204c5f6775480b8b98521a912ec401f112573955d4ab955ca6645d5cd3c8c',
 'vizstudio.receiver.no_slot_named_in_the_catalog': '1bb7fa84b6c33bc750a65ea6e4a55e2ab7041be0871ce47f436dd6d6b7bbfd11',
 'vizstudio.receiver.no_slot_named_overwrite_identifies_an_existing_root_not_the_submitted_filename': '1bb8b0e76b950570ab4f053bb9c9237855aa748a4d83b9b31e33fb154a505444',
 'vizstudio.receiver.overwrite_requires_file_markdown_body': '37277d077dbd300ebd8bbcf3d70a872a3775a0a1653cc2744f97ab8a7536da5a',
 'vizstudio.receiver.pyyaml_is_not_installed_cannot_write_the_viz_base_catalog': '83204960ee98165ca4ce7cde3830935ff724ea188bd82cbae60f9730a38105e0',
 'vizstudio.receiver.replaced_variant_lineage_still_points_to_this_root': 'b61103e08369d8b31e8e317b3ead634ff22d27a25d3eddee0a15f91f815035ee',
 'vizstudio.receiver.the_base_catalog_is_empty_no_viz_chart_types_are_available_for_planning': '97a57311fe44a61b7cb1eae1f3efe30a504ccbdce5cf8eb1bfe7c513615f6c07',
 'vizstudio.receiver.the_receiver_only_executes_insert_overwrite_delete_reject_stops_at_insertion': '6bc0fc7dd2e044b611aa189e988a74aacdc71a804a27bba6d21a6eeabfb333ba',
 'vizstudio.receiver.total': 'c1f78f1b38ea0d690a517d56bf242a4951076f1b7c608321457b7cd377997230',
 'vizstudio.see_chart.a_brief_english_description_of_the_chart_observed': '5ed0ed27c73c8021f3c6341d1e60ffa4583c410f5a7618ef285383841c52626a',
 'vizstudio.see_chart.a_short_english_chart_name_e_g_bubble_chart_donut_chart_line_chart_use_composite_char': 'df9da9c59f3c3f4c494f60bcaac14bab04c4d9f09411962aa4729fe5e1fc1ba0',
 'vizstudio.see_chart.area_chart': '20068d3d65236e97698f0d3a065dca8345af06778f88f842a2b527edeb3f6466',
 'vizstudio.see_chart.bar_chart': '8aece403ca0b24e62568231c7acbb7d3da34fb7ce973434a4d43273db288e962',
 'vizstudio.see_chart.bar_dot': '00355ef6e66d23a5b9d47ac2e2519c7a962015f26c42a10aacf2a05f6af77782',
 'vizstudio.see_chart.bar_line_combo': 'cc673f18b6c03392905da9e882886270b3f068a9c11c3a592fb7b29b2dafbea4',
 'vizstudio.see_chart.boxplot': '963b25e5583e9de1b047d5144b79575c9164acc50d699f745b7e34163c4aee11',
 'vizstudio.see_chart.bubble_chart': '9fb4e82b5972330247168ed03f8ac422045f0cce398f4aafe5a96b59b9b98665',
 'vizstudio.see_chart.bullet_chart': '5dc09497d0024b0a6af0df8eaac7453171739b314737cbc1ab1ef39a68529dba',
 'vizstudio.see_chart.cannot_identify_the_chart_describe_it_in_text_e_g_bubble_chart': 'd6771e49fc954e7d7706b6b9c6b2f0cd3111eea1b153c2e5a7bd85f831fc94fb',
 'vizstudio.see_chart.composite_chart': 'ff2ed2eeb6cf53b4baedebaa2fa8a0d2b1fd33e07a68b4a8c484034bb9ad9d24',
 'vizstudio.see_chart.describe_the_chart_to_generate_or_upload_an_image': '3b4abb6999492d6a004dc9d04a07af07380956016173962d3351eafe2550b36a',
 'vizstudio.see_chart.donut_chart': 'b853b7fe3f016fdaea1c10c67b4d0b861ae0e29b92c35a4673aec726cb600749',
 'vizstudio.see_chart.every_chart_type_visible_lowercase_english_multiple_allowed_pie_line_bar_heatmap_scat': '420c412406d96ebb9bb57cd88011794a3c9e14a5e1f2977706d5ff5388387af8',
 'vizstudio.see_chart.funnel': '715aae7a0b8f4194b7f3b4772ea0406c6ac3a7502888ef29c8fc51cb3e2d359a',
 'vizstudio.see_chart.heatmap': 'b438f5427c90f00f12cc65f7e5b369d6db7453b926b7ea70ed996c5b60224e51',
 'vizstudio.see_chart.identifying_the_chart_type_in_this_image': 'cb46b80518b9b903a0427c05ca166fadf1d569fd39698bbbb967047defbcf8ca',
 'vizstudio.see_chart.image_inspection_failed_generating_from_text': 'd1a98d0d9229fcdf13c6b7d172660ea641b66523c92daea3e0188176d623e964',
 'vizstudio.see_chart.interpreted_as_generating_accordingly': 'af29a010d43be27f4579f92f56e03100bf37aa1ee20f58663c379f64c16a4d93',
 'vizstudio.see_chart.interpreted_from_the_image': '1435060e61d35afd92ae0d916bf1b402986948ad3b3f90d7721753f153a1d7ad',
 'vizstudio.see_chart.line_chart': 'c24656699bd0194ba784413a4d37a07ab79be7c51c886ca3314b284fef0ac2d4',
 'vizstudio.see_chart.pie_chart': '86f348d657451e1116df06034c103ca93c2a5a7fad88c7a2852f3c4b3ac8dc46',
 'vizstudio.see_chart.primary_chart_type_largest_chart_lowercase_english_also_required_for_composites': '9cfa8d103b06ff93d400449fcba0e2fa2c73d192b66a07cd3c63d3be0df678ab',
 'vizstudio.see_chart.radar_chart': '1107fe308f214801e2c61f32bd17686dff5d8852e5e602b1831ddef4d4181005',
 'vizstudio.see_chart.sankey': '335499f98e266cf9f942cc6f48d51488cb259ee7773b442144cc79e76c722939',
 'vizstudio.see_chart.scatter_chart': 'c062f5c0bb71d902821a38df6ab3a1df2c8206e7cba3ef0a89185dae1aae5715',
 'vizstudio.see_chart.schema_description': '4986bcde21d43d722702b7e94db44450d4aa35f6e6542391bc88532fc871e4b2',
 'vizstudio.see_chart.sunburst': 'af6d2a81ac6e0499cf9a308c82825de041e06603145af0e1d835ee672e4ff3ad',
 'vizstudio.see_chart.the_user_also_wrote': 'c7a69154bb51f9b6814e874009e78bd68de9555d8e3842954784285f8672c3f8',
 'vizstudio.see_chart.this_image_contains_chart_types_all_already_covered_by_bases_a_template_must_draw_a_s': '1cb6b50f1a3ebc2c6a0bba46aaef6de01e8a182640470b2df78aa62e9245f405',
 'vizstudio.see_chart.treemap': '72fc479f541f1379357e37b2f9c941c1d1ef2f7bf081878cca566af877b24e0c',
 'vizstudio.see_chart.using_the_specified_intent': '4e94ee62691a5154e33951d12f903dfd2c1b2f32b28f2af258c41678cc21a57b',
 'vizstudio.see_chart.violin_chart': '0ad43c314ec55596b68577795b63c4113b5b8d624e03329a446193ae5cc4ed37',
 'vizstudio.see_chart.vision_model_is_not_configured_describe_the_chart_in_text_instead': '703e0e8d358f022ec7fd248cf5b7280947e0e2f806c32333b21174c92c70beec',
 'vizstudio.see_chart.vision_model_is_not_configured_generating_from_text_image_not_inspected': 'd96d732601ebf95a892889ba9d3df2c3fa1d8eee57821237b92e926fda05761b',
 'vizstudio.see_chart.waterfall': 'c4a5d4f05b97ac712654d2b056552892c629a2e489d599c129969a28fa4e49a6',
 'vizstudio.see_chart.whether_the_screenshot_contains_at_least_two_distinct_chart_types_dashboard_composite': '9383e15814e6a80f7330b8ae19708e5f79d8feac7467a0b8fa5af961f9f0b9d9',
 'vizstudio.see_chart.which_chart_types_are_present_in_this_screenshot': 'a7b2778a55dfbbffdbcb03d17638e4d96aa332642c72faecfa4b23fb4245c7a1',
 'vizstudio.shot_review.a_brief_english_description_of_what_is_visible': 'dffaabdd1b32e2f7e1c03ac68d7e081c8ed9fd95e9f8338e51d59769dc6c9701',
 'vizstudio.shot_review.chart_rendered_but_text_is_garbled': 'b225bb699cf4c38bfd93058aa034688763723a494f37ed160e0e0f35e2bb9628',
 'vizstudio.shot_review.chart_rendered_normally': 'd93fad4c9c3e811346b1739a23ffcd51be6b0ba508f272abb252cb081449fc16',
 'vizstudio.shot_review.inspecting_this_poster': '13c93dd99c5bceed1df32ac251400718393fc038b989742cab5a129339d944aa',
 'vizstudio.shot_review.no_screenshot_captured_poster_unchanged': '7b45913cf5c24c06f5d26e33430b603f3ec65e4b029dbf5fce1cf149094d4a27',
 'vizstudio.shot_review.no_visible_chart_on_the_page': 'c9bde396780d9c77e5d2e2b01c5cd58f3d034e2bcfe8fa99383ae858e1b9fc50',
 'vizstudio.shot_review.not_inspected_by_a_vision_model': '0f5cfdcd3fe0fee765c2bbfc69dea62bdacb4c2744e0a94cf2d730307be64e6a',
 'vizstudio.shot_review.observed_chart_type_lowercase_english_pie_line_bar_heatmap_scatter_box_treemap_sankey': 'e79878ca7750ff1237b6facaad525e31852978b1d35b6eec69a389dbed356dc7',
 'vizstudio.shot_review.page_error': '1cbedf833cec2f42782870cb39a9366319cac3e72dd9f441127350aca1a66234',
 'vizstudio.shot_review.rendered_chart_is_catalog_declares': '380bd7421a797b6afe733d46a9e14245b7d8d7793eaf91bc5f03226ef6bd2fe2',
 'vizstudio.shot_review.report_the_facts_you_can_see_in_this_screenshot': '5551c91703a0419e741747accfe927409d7cff6f3bf0dfcca18ad42cce6b528a',
 'vizstudio.shot_review.schema_description': '055843f343a31871b2697b1a35b5eb8051cbbcedf863eaf96cebb41e0bf310af',
 'vizstudio.shot_review.text_appears_as_boxes_or_garbled_characters': '8cc36d7f8758bd4531da9c2ac9f7cc9a436e833933c44cd15ef1975ec766404c',
 'vizstudio.shot_review.the_entire_image_is_blank_or_nearly_empty': '036bcc07132931725d81bf79298c261b1a4a25734aeabeecb8fdde2870b8e061',
 'vizstudio.shot_review.the_image_is_blank_this_skill_may_fail_to_render_a_chart': '6712d5bc93d58e730ac207d78f2fb7e4504850b02a614b693522fb1b7a81c803',
 'vizstudio.shot_review.whether_the_screenshot_contains_a_formed_chart_rather_than_a_blank_or_error_page': 'a09fdd66e0f978ced15204b206ae13d55ed71dc8be9c83ba948acf70c8486bf5'}
NEW_KEYS = ['mcpstudio.agents.at_most_5_cautions',
 'mcpstudio.agents.failed',
 'mcpstudio.agents.local_process',
 'mcpstudio.agents.local_process_are_placeholders_expanded_at_runtime_to_the_user_s_desktop_documents_do',
 'mcpstudio.agents.not_tested',
 'mcpstudio.agents.one_item_per_tool_omit_tools_for_which_valid_arguments_cannot_be_constructed',
 'mcpstudio.agents.one_sentence_describing_what_this_mcp_server_does_and_when_to_use_it_at_most_200_char',
 'mcpstudio.agents.previous_failure_args_error',
 'mcpstudio.agents.succeeded',
 'mcpstudio.agents.tool_name_from_the_supplied_list',
 'mcpstudio.agents.tool_name_to_one_short_usage_tip_at_most_40_characters_argument_values_and_common_pit',
 'mcpstudio.agents.trial_arguments_as_a_json_object_string_conforming_to_the_tool_inputschema',
 'mcpstudio.agents.when_to_use_it_in_2_4_sentences',
 'mcpstudio.cli.activated',
 'mcpstudio.cli.add',
 'mcpstudio.cli.disabled',
 'mcpstudio.cli.failed',
 'mcpstudio.cli.placeholder_credentials_not_written',
 'mcpstudio.cli.registry',
 'mcpstudio.cli.rejected',
 'mcpstudio.cli.replaced_old_configuration',
 'mcpstudio.cli.succeeded_failed_not_tested',
 'mcpstudio.cli.tools_successful_trials',
 'mcpstudio.cli.verify',
 'mcpstudio.models.all_read_only_tool_trials_failed',
 'mcpstudio.models.args_must_be_an_array_of_strings',
 'mcpstudio.models.configuration_is_not_an_object',
 'mcpstudio.models.duplicates_another_imported_item_both_normalize_to',
 'mcpstudio.models.env_headers_must_be_objects',
 'mcpstudio.models.input_is_not_a_json_object',
 'mcpstudio.models.invalid_environment_variable_names',
 'mcpstudio.models.mcpservers_is_empty_or_not_an_object',
 'mcpstudio.models.name_exceeds_characters',
 'mcpstudio.models.name_is_empty_use_lowercase_letters_digits_and_hyphens',
 'mcpstudio.models.name_must_contain_only_lowercase_letters_digits_and_single_hyphens_no_leading_or_trai',
 'mcpstudio.models.no_read_only_tools_can_be_tested_safely_server_usability_cannot_be_established',
 'mcpstudio.models.read_only_tool_trials_failed',
 'mcpstudio.models.read_only_tools_could_not_be_tested',
 'mcpstudio.models.requires_url',
 'mcpstudio.models.skill_failed_validation_on_both_generation_attempts',
 'mcpstudio.models.stdio_requires_command',
 'mcpstudio.models.unsupported_transport',
 'mcpstudio.probe.arguments_are_not_an_object',
 'mcpstudio.probe.characters_omitted',
 'mcpstudio.probe.command_not_found_on_this_computer',
 'mcpstudio.probe.connection_failed',
 'mcpstudio.probe.connection_timeout_s',
 'mcpstudio.probe.could_not_construct_trial_arguments',
 'mcpstudio.probe.credentials_missing_enter_them_in_configuration_settings',
 'mcpstudio.probe.empty_result_cannot_establish_usability',
 'mcpstudio.probe.exceeded_the_trial_limit_of',
 'mcpstudio.probe.install_node_js_first',
 'mcpstudio.probe.install_uv_first',
 'mcpstudio.probe.local_process_stdio_mcp_is_disabled_mcp_allow_stdio_false',
 'mcpstudio.probe.overall_verification_timeout',
 'mcpstudio.probe.planned_arguments_violate_the_schema',
 'mcpstudio.probe.process_output',
 'mcpstudio.probe.server_provided_no_tools',
 'mcpstudio.probe.the_first_launch_may_be_downloading_packages_try_verify_again_shortly',
 'mcpstudio.probe.timed_out_listing_tools',
 'mcpstudio.probe.tool_returned_iserror',
 'mcpstudio.probe.tools',
 'mcpstudio.probe.trial_argument_planner_is_not_configured',
 'mcpstudio.probe.trial_argument_planning_did_not_complete',
 'mcpstudio.probe.trial_argument_planning_did_not_complete_no_llm_result_some_parameterized_tools_were_',
 'mcpstudio.probe.write_or_unknown_risk_tools_are_not_tested_during_registration',
 'mcpstudio.registry.cannot_parse_the_mcp_registry_inspect',
 'mcpstudio.registry.credentials_missing',
 'mcpstudio.registry.mcp_server_not_found',
 'mcpstudio.registry.no_recorded_successful_tool_trials',
 'mcpstudio.registry.non_failed_results_must_include_skill_md',
 'mcpstudio.registry.skill_md_is_missing',
 'mcpstudio.registry.skill_md_validation_failed',
 'mcpstudio.registry.unknown_command',
 'mcpstudio.registry.verification_status_is_only_ok_degraded_can_be_activated',
 'mcpstudio.routes.configuration_exceeds_256_kb',
 'mcpstudio.routes.invalid_json',
 'mcpstudio.routes.this_mcp_server_is_being_verified',
 'mcpstudio.routes.verification_is_in_progress_wait_before_changing_configuration',
 'mcpstudio.skill_build.are_path_placeholders_expanded_on_each_computer_at_startup_to_the_user_s_desktop_docu',
 'mcpstudio.skill_build.call_examples_actual_trials_recorded_during_registration',
 'mcpstudio.skill_build.cautions',
 'mcpstudio.skill_build.description_original_server_text',
 'mcpstudio.skill_build.has_side_effects_user_approval_required_for_every_call',
 'mcpstudio.skill_build.instructions_for_mcp_server_providing_tools',
 'mcpstudio.skill_build.local_process',
 'mcpstudio.skill_build.not_tested',
 'mcpstudio.skill_build.not_tested_377',
 'mcpstudio.skill_build.prefix_tool_names_with_the_server_name_when_calling',
 'mcpstudio.skill_build.read_only',
 'mcpstudio.skill_build.read_only_inferred_from_the_name_not_declared_by_the_server',
 'mcpstudio.skill_build.read_write_risk_is_unknown_user_approval_required_for_every_call',
 'mcpstudio.skill_build.remote_address',
 'mcpstudio.skill_build.required_arguments',
 'mcpstudio.skill_build.result_summary',
 'mcpstudio.skill_build.risk',
 'mcpstudio.skill_build.these_tools_were_not_successfully_tested_during_registration_or_were_skipped_for_safe',
 'mcpstudio.skill_build.tool_name',
 'mcpstudio.skill_build.tools',
 'mcpstudio.skill_build.trial_failed',
 'mcpstudio.skill_build.trial_succeeded',
 'mcpstudio.skill_build.usage_tip',
 'mcpstudio.skill_check.description_exceeds_1024_characters',
 'mcpstudio.skill_check.example_arguments_for_violate_the_schema',
 'mcpstudio.skill_check.example_is_not_a_recorded_successful_trial',
 'mcpstudio.skill_check.example_is_not_valid_json',
 'mcpstudio.skill_check.example_refers_to_nonexistent_tool',
 'mcpstudio.skill_check.frontmatter_is_missing_description',
 'mcpstudio.skill_check.frontmatter_is_not_a_key_value_mapping',
 'mcpstudio.skill_check.frontmatter_is_not_valid_yaml',
 'mcpstudio.skill_check.frontmatter_name_must_be_got',
 'mcpstudio.skill_check.missing_the_unverified_tools_section_some_tools_were_not_successfully_tested',
 'mcpstudio.skill_check.missing_yaml_frontmatter_the_opening_block',
 'mcpstudio.skill_check.no_call_examples_at_least_one_recorded_successful_trial_is_required',
 'mcpstudio.skill_check.these_tools_are_not_mentioned_in_the_body',
 'mcpstudio.skill_check.unverified_tools_section_is_missing',
 'mcpstudio.verify_flow.connection_failed',
 'mcpstudio.verify_flow.failed_to_update_registry',
 'mcpstudio.verify_flow.skill_prose_uses_the_system_fallback_not_generated_by_the_llm',
 'mcpstudio.verify_flow.tested_succeeded_not_tested',
 'vizstudio.gen_agents.describe_the_chart_you_want_to_generate',
 'vizstudio.gen_agents.exemplar',
 'vizstudio.gen_agents.exemplar_markdown_file_is_missing',
 'vizstudio.gen_agents.generated_characters',
 'vizstudio.gen_agents.generating_a_template_from',
 'vizstudio.gen_agents.generation_failed',
 'vizstudio.gen_agents.generation_returned_empty_content',
 'vizstudio.gen_agents.llm_is_not_configured_cannot_generate_a_skill',
 'vizstudio.gen_agents.matching_type_found_using_its_full_text_as_the_exemplar',
 'vizstudio.gen_agents.no_matching_chart_type_in_the_catalog_generating_from_a_skeleton',
 'vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_mode_markers_trace_do_not_connect_the_d',
 'vizstudio.gen_agents.one_chart_one_go_bar_trace_and_one_go_scatter_trace_bars_sum_of_transaction_amount_li',
 'vizstudio.gen_agents.retrieval_bank_payment_direction_transaction_amount_transaction_balance_transaction_t',
 'vizstudio.gen_agents.skeleton',
 'vizstudio.gen_agents.template_generated_characters_passing_to_insertion_validation',
 'vizstudio.gen_agents.unrecognized',
 'vizstudio.gen_agents.unrecognized_infer_the_chart_type_from_the_original_request',
 'vizstudio.gen_agents.use_go_scatterpolar_or_px_line_polar_category_retrieval_bank_value_transaction_amount',
 'vizstudio.gen_agents.use_go_waterfall_with_several_relative_entries_followed_by_a_total_entry_in_measure_x',
 'vizstudio.gen_agents.use_plotly_express_to_draw_exactly_one_chart_of_the_requested_type',
 'vizstudio.gen_agents.use_px_bar_for_horizontal_actual_value_bars_orientation_h_fig_add_shape_layer_below_f',
 'vizstudio.gen_agents.use_px_scatter_df_x_transaction_amount_y_transaction_balance_size_transaction_amount_',
 'vizstudio.gen_agents.using_the_supplied_draft_llm_skipped',
 'vizstudio.http.cannot_read_this_xlsx_file',
 'vizstudio.http.deleted_from_management_page',
 'vizstudio.http.demo_table_exceeds_10_mb',
 'vizstudio.http.failed_to_build_the_generation_graph',
 'vizstudio.http.failed_to_build_the_insertion_graph',
 'vizstudio.http.failed_to_build_the_preview_graph',
 'vizstudio.http.generation_graph_is_not_ready',
 'vizstudio.http.image_exceeds_8_mb',
 'vizstudio.http.insertion_graph_is_not_ready',
 'vizstudio.http.invalid_base_name',
 'vizstudio.http.markdown_is_empty',
 'vizstudio.http.markdown_must_use_utf_8',
 'vizstudio.http.no_in_the_catalog',
 'vizstudio.http.no_poster_available_yet',
 'vizstudio.http.no_template_generated_nothing_written',
 'vizstudio.http.only_md_files_are_accepted',
 'vizstudio.http.only_png_jpg_webp_gif_files_are_accepted',
 'vizstudio.http.only_xlsx_xls_files_are_accepted',
 'vizstudio.http.preview_graph_is_not_ready',
 'vizstudio.http.reset_failed',
 'vizstudio.http.template_exceeds_256_kb',
 'vizstudio.http.the_file_is_empty',
 'vizstudio.http.the_image_is_empty',
 'vizstudio.http.upload_a_md_skill_template',
 'vizstudio.http.upload_an_xlsx_file',
 'vizstudio.http.write_failed',
 'vizstudio.init.chart_type_supported_by_this_draft_in_snake_case_e_g_pie_chart_line_chart_determine_i',
 'vizstudio.init.classification_failed_nothing_written',
 'vizstudio.init.classification_failed_write_rejected',
 'vizstudio.init.classification_returned_no_structured_result_nothing_written',
 'vizstudio.init.classified_as_slot',
 'vizstudio.init.command_generated_no_files_written_in_this_run',
 'vizstudio.init.comparing_with_existing_bases_to_classify_the_template',
 'vizstudio.init.completed',
 'vizstudio.init.empty_catalog',
 'vizstudio.init.existing_root_skill_with_the_same_semantic_chart_type_e_g_viz_distribution_or_an_empt',
 'vizstudio.init.full_width_top_left_top_right_etc',
 'vizstudio.init.insertion_decision',
 'vizstudio.init.keep_original',
 'vizstudio.init.llm_is_not_configured_classification_unavailable_nothing_written',
 'vizstudio.init.never_time_metric_cat_metric_two_numeric_two_cat_metric_pad_use_never_if_uncertain_do',
 'vizstudio.init.new',
 'vizstudio.init.none_manual_upload',
 'vizstudio.init.none_no_matching_type_similar_same_type_requiring_user_comparison_same_almost_identic',
 'vizstudio.init.one_design_principle_for_ui_design',
 'vizstudio.init.one_sentence_explaining_the_chart_type_and_whether_to_overwrite',
 'vizstudio.init.proposed_root_name_lowercase_viz_with_underscores_never_a_variant_such_as_viz_foo_v2_',
 'vizstudio.init.reasoning_displayed_incrementally',
 'vizstudio.init.receiver_refused_to_write',
 'vizstudio.init.rejected_yaml_unchanged',
 'vizstudio.init.schema_description',
 'vizstudio.init.short_english_card_title_e_g_bubble_chart_or_area_trend_no_icons_emoji_mixed_language',
 'vizstudio.init.template_rejected',
 'vizstudio.init.template_validation_passed',
 'vizstudio.init.the_new_version_will_replace_the_base',
 'vizstudio.init.user_facing_reason_when_content_ok_false_otherwise_an_empty_string',
 'vizstudio.init.validating_the_skill_template',
 'vizstudio.init.whether_the_content_is_suitable_as_a_base_false_if_column_selection_is_nonsensical_or',
 'vizstudio.models.already_exists_with_a_different_chart_type_overwrite_rejected',
 'vizstudio.models.cannot_obtain_a_valid_viz_root_name_the_receiver_does_not_assign_names',
 'vizstudio.models.chart_types_occupy_multiple_slots_cannot_determine_which_to_overwrite',
 'vizstudio.models.classification_supplied_no_chart_types_write_rejected',
 'vizstudio.models.content_rejected',
 'vizstudio.models.is_a_task_level_kpi_chart_type_and_cannot_be_a_user_base',
 'vizstudio.models.keep_the_production_base_unchanged_by_default',
 'vizstudio.models.new_chart_type_inserting_as',
 'vizstudio.models.only_the_base_template_will_be_replaced_previously_generated_improvements_remain_they',
 'vizstudio.models.previously_used_improvements',
 'vizstudio.models.remain_and_will_not_be_deleted',
 'vizstudio.models.replace_with_new_version',
 'vizstudio.models.same_chart_type_as_existing_base',
 'vizstudio.models.template_failed_semantic_validation',
 'vizstudio.models.the_draft_has_the_same_chart_type_as_existing_base_keeping_the_original_leaves_the_ca',
 'vizstudio.models.user_chose_the_new_version',
 'vizstudio.models.user_kept_the_original_yaml_unchanged',
 'vizstudio.preview.cannot_read_this_xlsx_file',
 'vizstudio.preview.demo_table_is_missing',
 'vizstudio.preview.no_datetime_column_trend_charts_can_only_plot_cumulative_values_by_row_number',
 'vizstudio.preview.only_low_cardinality_categorical_columns_grouped_bars_treemaps_sankey_charts_may_lack',
 'vizstudio.preview.only_numeric_columns_correlation_heatmaps_will_collapse_to_a_single_cell_at_least_2_r',
 'vizstudio.preview.only_rows_boxplots_quantile_charts_may_lack_shape',
 'vizstudio.preview_agents.assembling_a_single_chart_page_and_starting_streamlit',
 'vizstudio.preview_agents.creating_a_screenshot_sandbox_separate_from_analysis',
 'vizstudio.preview_agents.failed_to_create_synthetic_data',
 'vizstudio.preview_agents.failed_to_save_poster',
 'vizstudio.preview_agents.markdown_file_for_is_missing',
 'vizstudio.preview_agents.no_screenshot_captured',
 'vizstudio.preview_agents.no_slot_named_in_the_catalog',
 'vizstudio.preview_agents.no_usable_reference_code_block_in',
 'vizstudio.preview_agents.payment_direction',
 'vizstudio.preview_agents.poster_unchanged_existing_poster_and_catalog_preserved',
 'vizstudio.preview_agents.poster_updated',
 'vizstudio.preview_agents.poster_updated_but_this_skill_appears_problematic',
 'vizstudio.preview_agents.poster_updated_quality_not_evaluated',
 'vizstudio.preview_agents.poster_updated_with_minor_issues',
 'vizstudio.preview_agents.reading_the_reference_example_for',
 'vizstudio.preview_agents.retrieval_bank',
 'vizstudio.preview_agents.screenshot_connection_interrupted_retrying_in_seconds',
 'vizstudio.preview_agents.screenshot_failed',
 'vizstudio.preview_agents.synthetic_data_created_columns_your_table_was_not_read',
 'vizstudio.preview_agents.taking_a_playwright_screenshot',
 'vizstudio.preview_agents.this_template_selects_columns_by_type_using_the_demo_table',
 'vizstudio.preview_agents.transaction_amount',
 'vizstudio.preview_agents.transaction_time',
 'vizstudio.preview_agents.uploading_synthetic_data',
 'vizstudio.receiver.already_exists_use_overwrite_or_choose_another_name',
 'vizstudio.receiver.chart_type_already_owned_by_other_slots',
 'vizstudio.receiver.currently_supports_submitted_types_do_not_overlap_overwrite_rejected_by_slot_type_val',
 'vizstudio.receiver.deleted',
 'vizstudio.receiver.insert_requires_file_markdown_body',
 'vizstudio.receiver.inserted',
 'vizstudio.receiver.is_a_task_level_kpi_chart_type_and_cannot_enter_the_user_base_catalog',
 'vizstudio.receiver.is_a_variant_name_vn_not_a_valid_base_slot_name',
 'vizstudio.receiver.is_still_referenced_by_upgraded_from_deletion_refused_archive_the_variants_first',
 'vizstudio.receiver.missing_chart_types',
 'vizstudio.receiver.missing_name_the_receiver_does_not_invent_viz_names',
 'vizstudio.receiver.must_match_viz_a_z_a_z0_9_the_receiver_does_not_rename_it',
 'vizstudio.receiver.no_slot_named_cannot_overwrite',
 'vizstudio.receiver.no_slot_named_in_the_catalog',
 'vizstudio.receiver.no_slot_named_overwrite_identifies_an_existing_root_not_the_submitted_filename',
 'vizstudio.receiver.overwrite_requires_file_markdown_body',
 'vizstudio.receiver.pyyaml_is_not_installed_cannot_write_the_viz_base_catalog',
 'vizstudio.receiver.replaced_variant_lineage_still_points_to_this_root',
 'vizstudio.receiver.the_base_catalog_is_empty_no_viz_chart_types_are_available_for_planning',
 'vizstudio.receiver.the_receiver_only_executes_insert_overwrite_delete_reject_stops_at_insertion',
 'vizstudio.receiver.total',
 'vizstudio.see_chart.a_brief_english_description_of_the_chart_observed',
 'vizstudio.see_chart.a_short_english_chart_name_e_g_bubble_chart_donut_chart_line_chart_use_composite_char',
 'vizstudio.see_chart.area_chart',
 'vizstudio.see_chart.bar_chart',
 'vizstudio.see_chart.bar_dot',
 'vizstudio.see_chart.bar_line_combo',
 'vizstudio.see_chart.boxplot',
 'vizstudio.see_chart.bubble_chart',
 'vizstudio.see_chart.bullet_chart',
 'vizstudio.see_chart.cannot_identify_the_chart_describe_it_in_text_e_g_bubble_chart',
 'vizstudio.see_chart.composite_chart',
 'vizstudio.see_chart.describe_the_chart_to_generate_or_upload_an_image',
 'vizstudio.see_chart.donut_chart',
 'vizstudio.see_chart.every_chart_type_visible_lowercase_english_multiple_allowed_pie_line_bar_heatmap_scat',
 'vizstudio.see_chart.funnel',
 'vizstudio.see_chart.heatmap',
 'vizstudio.see_chart.identifying_the_chart_type_in_this_image',
 'vizstudio.see_chart.image_inspection_failed_generating_from_text',
 'vizstudio.see_chart.interpreted_as_generating_accordingly',
 'vizstudio.see_chart.interpreted_from_the_image',
 'vizstudio.see_chart.line_chart',
 'vizstudio.see_chart.pie_chart',
 'vizstudio.see_chart.primary_chart_type_largest_chart_lowercase_english_also_required_for_composites',
 'vizstudio.see_chart.radar_chart',
 'vizstudio.see_chart.sankey',
 'vizstudio.see_chart.scatter_chart',
 'vizstudio.see_chart.schema_description',
 'vizstudio.see_chart.sunburst',
 'vizstudio.see_chart.the_user_also_wrote',
 'vizstudio.see_chart.this_image_contains_chart_types_all_already_covered_by_bases_a_template_must_draw_a_s',
 'vizstudio.see_chart.treemap',
 'vizstudio.see_chart.using_the_specified_intent',
 'vizstudio.see_chart.violin_chart',
 'vizstudio.see_chart.vision_model_is_not_configured_describe_the_chart_in_text_instead',
 'vizstudio.see_chart.vision_model_is_not_configured_generating_from_text_image_not_inspected',
 'vizstudio.see_chart.waterfall',
 'vizstudio.see_chart.whether_the_screenshot_contains_at_least_two_distinct_chart_types_dashboard_composite',
 'vizstudio.see_chart.which_chart_types_are_present_in_this_screenshot',
 'vizstudio.shot_review.a_brief_english_description_of_what_is_visible',
 'vizstudio.shot_review.chart_rendered_but_text_is_garbled',
 'vizstudio.shot_review.chart_rendered_normally',
 'vizstudio.shot_review.inspecting_this_poster',
 'vizstudio.shot_review.no_screenshot_captured_poster_unchanged',
 'vizstudio.shot_review.no_visible_chart_on_the_page',
 'vizstudio.shot_review.not_inspected_by_a_vision_model',
 'vizstudio.shot_review.observed_chart_type_lowercase_english_pie_line_bar_heatmap_scatter_box_treemap_sankey',
 'vizstudio.shot_review.page_error',
 'vizstudio.shot_review.rendered_chart_is_catalog_declares',
 'vizstudio.shot_review.report_the_facts_you_can_see_in_this_screenshot',
 'vizstudio.shot_review.schema_description',
 'vizstudio.shot_review.text_appears_as_boxes_or_garbled_characters',
 'vizstudio.shot_review.the_entire_image_is_blank_or_nearly_empty',
 'vizstudio.shot_review.the_image_is_blank_this_skill_may_fail_to_render_a_chart',
 'vizstudio.shot_review.whether_the_screenshot_contains_a_formed_chart_rather_than_a_blank_or_error_page']
PROMPT_HASHES = {'mcp_studio/agents/plan': '33b748c88a08fe72d65c8c13e7c60a5dd79542abd707605b33fb1b3d326bbf45',
 'mcp_studio/agents/prose': '813699c683da97e05ce922d9c78e7106a6389f42347c7b735e7e8bcde0973528',
 'viz_studio/classify/system': '91cf4f8e6f6a2cee6e03d33ae9ea797b3b8b5744f4ae41bfac1a7e669a81f968',
 'viz_studio/classify/user': 'a57e9938432a3eadeb543124684ac41eb9537331b8389428d90bda2a1bca4718',
 'viz_studio/generate/gate': '27d56a8e24addede3fe42e2b21680390cdb920748cca3f5a82c072dc5d82c7ad',
 'viz_studio/generate/imitate_system': '663cc87f48136da36a6c1873c8975f51a88b4628bf0d2ceb086f2cfaca60205c',
 'viz_studio/generate/imitate_user': '522704fd939dfcdadbdf8d49f68b536243fe55f4563ee3b26791e193b8706aad',
 'viz_studio/generate/skeleton_system': '0fee5905d5dab7e70c0bf79f4936cba56aad268f11cb3dc2c6114d71d4dc1a58',
 'viz_studio/generate/skeleton_user': '8fb91309fe4fdbca62db5f296c249ff6975159fed1c15f82ffd7597cabb519da',
 'viz_studio/see_chart/system': '32f192d3597e1a359b051f36ce8bc729d223371e84dc99a3faefc8bff2cd79a6',
 'viz_studio/shot_review/system': 'fac5afd441c000307388298eb34ff69ce27b298fc72d73ceeb684403ae3b84bd'}
OLD_CATALOG_HASHES = {'en': '92bf8912d0390a2736b2c24f47ac155905ce00abb47bcb54f601ce92091f6a84',
 'zh': '89c5c0215bcad2011b308e9c47228a54dcda461476ba4d880f46a2fa7cace789'}


# T13.1: explicit terminology-only snapshots; original baselines remain above.
T13_AST = {}
T13_PROMPT_HASHES = {'viz_studio/classify/system': 'f5722fa78b7fcfb21df15e2ac20ee241c9cd964a8907f09dd47bddb630d347f2'}


def static_checks():
    cats={lang:json.loads((V3/f'i18n/{lang}.json').read_text(encoding='utf-8')) for lang in ('zh','en')}
    check('catalog key parity',cats['zh'].keys()==cats['en'].keys())
    for key,expected in ZH_HASHES.items():
        check('Chinese text preserved: '+key,hashlib.sha256(cats['zh'][key].encode()).hexdigest()==expected)
        def fields(s):return sorted((f,spec,conv) for _,f,spec,conv in string.Formatter().parse(s) if f is not None)
        check('format contract: '+key,fields(cats['zh'][key])==fields(cats['en'][key]))
        check('English text: '+key,not HAN.search(cats['en'][key]))
    for lang in cats:
        from v3.tests.i18n.verify_i18n_T13_1 import restore_catalog
        original={k:v for k,v in restore_catalog(cats[lang],lang).items() if k not in NEW_KEYS}
        check('previous catalog preserved: '+lang,hashlib.sha256(json.dumps(original,ensure_ascii=False,sort_keys=True).encode()).hexdigest()==OLD_CATALOG_HASHES[lang])
    for name,expected in PROMPT_HASHES.items():
        package,node,part=name.split('/')
        import importlib
        loader=importlib.import_module('v3.'+package+'.prompts')
        with patch.dict(os.environ,APP_LANG='zh'):
            text=loader.load_prompt(node,part)
            check('Chinese prompt exact: '+name,hashlib.sha256(text.encode()).hexdigest()==T13_PROMPT_HASHES.get(name,expected))
        with patch.dict(os.environ,APP_LANG='en'):
            translated=loader.load_prompt(node,part)
            for marker in ('## 描述','## 参考案例','## 约束条件','## 何时使用','## 重要说明','## 列选择策略','# 选定列:','# 选定方案:'):
                if marker in text:check('localized contract '+name+' '+marker,english_contracts(marker) in translated)
                translated=translated.replace(marker,'')
            check('English prompt has no unexpected Chinese: '+name,not HAN.search(translated))
        with tempfile.TemporaryDirectory() as temp:
            temp=Path(temp);(temp/'zh').mkdir();(temp/'en').mkdir()
            shutil.copy2(loader.PROMPT_DIR/'zh'/f'{node}.md',temp/'zh'/f'{node}.md')
            warnings=[]
            with patch.object(loader,'PROMPT_DIR',temp),patch.dict(os.environ,APP_LANG='en'),patch.object(loader.logger,'warning',warnings.append):
                check('missing prompt fallback: '+name,loader.load_prompt(node,part)==english_contracts(text) and len(warnings)==1)
                (temp/'en'/f'{node}.md').write_text('<!-- prompt:absent -->\nfixture',encoding='utf-8')
                check('missing part fallback: '+name,loader.load_prompt(node,part)==english_contracts(text) and len(warnings)==2)
    for folder in ('viz_studio','mcp_studio'):
        for file in (V3/folder).rglob('*.py'):
            if file.name in ('verify.py','_fake_server.py') or 'tools' in file.relative_to(V3/folder).parts:continue
            tree=ast.parse(file.read_text(encoding='utf-8'))
            for n in ast.walk(tree):
                if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='_t':
                    check('key exists '+str(file.relative_to(V3))+':'+str(n.lineno),n.args[0].value in cats['zh'])
                if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='writer':
                    check('writer has no literal Chinese '+str(file.relative_to(V3))+':'+str(n.lineno),not any(isinstance(c,ast.Constant) and isinstance(c.value,str) and HAN.search(c.value) for c in ast.walk(n)))

def runtime():
    import asyncio
    import dotenv
    dotenv.load_dotenv=lambda *a,**kw:False
    connect=socket.socket.connect
    def offline(s,address):
        if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1','localhost'):return connect(s,address)
        raise AssertionError('offline only')
    socket.socket.connect=offline
    lang=os.environ['APP_LANG']
    with tempfile.TemporaryDirectory(prefix='i18n_T10_runtime_') as tmp, chdir(tmp):
        root=Path(tmp); skills=root/'skills';skills.mkdir();(skills/'en').mkdir()
        (skills/'_viz_bases.yaml').write_text('[]\n',encoding='utf-8')
        os.environ.update(SKILLS_DIR=str(skills),V3_ENV_FILE=str(root/'.env'))
        from v3._paths import get_base_dir
        from v3.agents import viz_bases as VB
        from v3.viz_studio.agents import gen_agents as G, preview_agents as P, see_chart as S, shot_review as R
        from v3.viz_studio import models as M, http as H
        from v3.viz_studio import agents as A
        from v3.mcp_studio import registry as MR, skill_build as MB, skill_check as MC, agents as MA, verify_flow as MF
        from v3.infra.i18n import t
        from v3.general_agents import backends as B
        check('current base directory',get_base_dir()==(skills if lang=='zh' else skills/'en'))
        (skills/'_viz_bases.yaml').write_text('[]\n',encoding='utf-8');VB._reset_for_test()
        def command(action,**kw):return VB.apply_viz_command({'action':action,'name':'viz_fixture',**kw})
        result=command('insert',file='fixture original',chart_types=['fixture'])
        check('insert succeeds',result['ok'],result)
        if lang=='en':check('receiver feedback is localized',not HAN.search(result['reason']))
        paths=[skills/'viz_fixture.md',skills/'en/viz_fixture.md']
        check('missing opposite language seeded',all(p.read_text(encoding='utf-8')=='fixture original' for p in paths))
        counterpart=next(p for p in paths if p.parent!=get_base_dir());counterpart.write_text('fixture translation',encoding='utf-8')
        result=command('overwrite',file='fixture updated',chart_types=['fixture'])
        check('overwrite preserves existing counterpart',result['ok'] and counterpart.read_text()=='fixture translation' and (get_base_dir()/'viz_fixture.md').read_text()=='fixture updated')
        before={p:p.read_bytes() for p in [skills/'_viz_bases.yaml',*paths]}
        replace=VB.os.replace
        def fail_yaml(src,dst):
            if Path(dst).name=='_viz_bases.yaml':raise OSError('fixture write failure')
            return replace(src,dst)
        with patch.object(VB.os,'replace',fail_yaml):
            try:command('overwrite',file='must roll back')
            except OSError:pass
        check('write failure restores registry and both files',all(p.read_bytes()==data for p,data in before.items()))
        with patch.object(VB.os,'replace',fail_yaml):
            try:command('delete')
            except OSError:pass
        check('delete failure restores both files',all(p.read_bytes()==data for p,data in before.items()))
        (skills/'_registry.json').write_text(json.dumps({'skills':{'viz_fixture_v2':{'upgraded_from':'viz_fixture'}}}),encoding='utf-8')
        check('lineage still blocks deletion',not command('delete')['ok'] and all(p.exists() for p in paths))
        (skills/'_registry.json').write_text('{"skills":{}}',encoding='utf-8')
        check('delete removes both languages',command('delete')['ok'] and all(not p.exists() for p in paths))
        with patch.object(VB.os,'replace',fail_yaml):
            try:command('insert',file='must not survive',chart_types=['fixture'])
            except OSError:pass
        check('failed insert leaves no orphan files',all(not p.exists() for p in paths) and not VB.load_viz_bases())
        check('no staging files remain',not list(skills.rglob('*.tmp')))

        # Actual English/Chinese base reading, synthetic table creation and dry-run gate.
        shutil.copy2(V3/'skills/_viz_bases.yaml',skills/'_viz_bases.yaml');VB._reset_for_test()
        for code in ('zh','en'):
            src=V3/'skills' if code=='zh' else V3/'skills/en'
            dst=skills if code=='zh' else skills/'en'
            for name in ('viz_category.md','viz_distribution.md'):
                shutil.copy2(src/name,dst/name)
        events=[]
        with patch.object(G,'safe_stream_writer',lambda:events.append):
            picked=G.pick_node({'user_request':'pie chart'})
            check('exemplar reads current language',picked['exemplar_md']==(get_base_dir()/'viz_distribution.md').read_text(encoding='utf-8'))
            with patch.object(G,'load_viz_bases',lambda:[]):
                check('new chart uses skeleton',G.pick_node({'user_request':'bubble chart'})['mode']=='skeleton')
            check('unconfigured model fails honestly',bool(G.create_write_node('','')({'mode':'skeleton'})['error']))
        from v3.tools.skill_dry_run import _guess_kind
        cols=[s.strip() for s in G._SAFE_COLS.split('/')]
        check('localized safe columns retain numeric and date types',[_guess_kind(c) for c in cols]==['category','category','number','number','time'])
        with patch.object(P,'safe_stream_writer',lambda:events.append):
            prepared=P.prepare_node({'name':'viz_category'})
            check('preview creates actual synthetic table',not prepared.get('error') and Path(prepared['data_path']).is_file(),prepared.get('error'))
            if prepared.get('data_path'):
                import pandas as pd
                df=pd.read_excel(prepared['data_path'])
                check('preview columns match code',set(prepared['synth_cols'])==set(df.columns))
                shutil.rmtree(Path(prepared['data_path']).parent)
        from v3.agents.skill_gen_agent import _validate_skill_md
        md=(get_base_dir()/'viz_category.md').read_text(encoding='utf-8')
        check('actual language base passes generation gate',not _validate_skill_md(md,'viz_category'))
        obs=S.ChartIntent(chart_type='bubble',chart_types=['bubble'])
        intent=S.intent_from_observation(obs)
        check('localized observation still routes to bubble',G.hint_chart_types(intent)[0]=='bubble_chart')
        for ct,want in [('combo','bar_line_combo'),('bar_dot','bar_dot'),('area','area_chart')]:
            intent=S.intent_from_observation(S.ChartIntent(chart_type=ct,chart_types=[ct]))
            # Legacy Chinese area input has no deterministic alias; English needs one.
            if lang=='en' or ct!='area':check('observation routes '+ct,G.hint_chart_types(intent)[0]==want)
        check('quality facts remain deterministic',R.derive_quality(None,png_ok=False)['quality']=='bad')
        for chunk in [('custom',{'type':'progress','message':'fixture'}),{'type':'custom','data':{'type':'progress','message':'fixture'}},((), 'custom',{'type':'progress','message':'fixture'})]:
            check('SSE tuple/dict normalization',H._chunk_to_sse(chunk)==('progress',{'type':'progress','message':'fixture'}))
        check('SSE interrupt semantics',H._chunk_to_sse(('updates',{'__interrupt__':[type('I',(),{'value':{'question':'fixture'}})()]}),'fixture')[1]['intent']=='viz_insert')

        prompts=[]
        class FakeLLM:
            def __init__(self,**kw):pass
            def invoke(self,messages):
                prompts.extend(str(m.content) for m in messages)
                return type('Reply',(),{'content':'fixture draft'})()
        with patch.object(G,'ChatOpenAI',FakeLLM),patch.object(G,'format_chart_catalog',lambda:'fixture catalog'),patch.object(G,'safe_stream_writer',lambda:events.append):
            out=G.create_write_node('fixture','dummy')({'mode':'skeleton','chart_hint':'bubble_chart','user_request':'fixture'})
            check('generation uses localized prompt',out['draft_md']=='fixture draft' and G._SKELETON_SYSTEM in prompts)
        for model in (A.ClassifyModel,S.ChartIntent,R.ShotObservation,MA.TrialPlan,MA.SkillProse):
            from langchain_core.utils.function_calling import convert_to_openai_tool
            check('schema localized '+model.__name__,lang=='zh' or not HAN.search(json.dumps(convert_to_openai_tool(model),ensure_ascii=False)))

        # Real HTTP/SSE rejection, including the tuple-stream regression.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from sse_starlette.sse import AppStatus
        from v3.viz_studio.graph.insert_graph import create_viz_insert_graph
        app=FastAPI();app.include_router(H.viz_skills_router)
        snapshot=(skills/'_viz_bases.yaml').read_bytes()
        with patch.object(H,'_insert_agent',create_viz_insert_graph()):
            AppStatus.should_exit_event=None
            with TestClient(app) as client:
                response=client.post('/viz-skills',files={'file':('fixture.md',b'# invalid template','text/markdown')})
                check('invalid template SSE rejects without stream exception',response.status_code==200 and 'event: done' in response.text and 'event: error' not in response.text,response.text[-600:])
                check('invalid template leaves registry unchanged',(skills/'_viz_bases.yaml').read_bytes()==snapshot)
                if lang=='en':
                    feedback=response.text
                    for heading in ('## 描述','## 参考案例','## 约束条件'):
                        feedback=feedback.replace(heading,'<required heading>')
                    check('invalid template SSE feedback is English except quoted contracts',not HAN.search(feedback),response.text[-600:])

        class FakeAsync:
            def __init__(self,result):self.result=result;self.calls=[]
            def with_structured_output(self,*a,**kw):return self
            async def ainvoke(self,prompt):self.calls.append(prompt);return self.result
        fake=FakeAsync(MA.TrialPlan(trials=[MA.TrialArg(tool='ping',args_json='{}')]))
        with patch.object(MA,'_llm',lambda *a:fake):
            planner=MA.create_planner('fixture','dummy','fixture')
            planned=asyncio.run(planner({'name':'fixture','transport':'stdio','command':'fixture'},[],[]))
            check('planner preserves structured tool arguments',planned=={'ping':{}})
            if lang=='en':check('planner sends English prompt',not HAN.search(fake.calls[0]))
            fake.result=None
            check('empty planner output stays unavailable',asyncio.run(planner({'name':'fixture'},[],[])) is None)
        fake=FakeAsync({'parsed':None})
        with patch.object(MA,'_llm',lambda *a:fake):
            write=MA.create_prose_writer('fixture','dummy','fixture')
            check('prose retries twice then falls back',asyncio.run(write({'name':'fixture'},[])) is None and len(fake.calls)==2)
            if lang=='en':check('prose sends English prompt',not HAN.search(fake.calls[0]))
            fake.result={'parsed':MA.SkillProse(description='fixture prose')}
            check('prose returns validated structure',asyncio.run(write({'name':'fixture'},[]))['description']=='fixture prose')
        token_launch=MA._launch({'transport':'stdio','command':'fixture','args':['${DESKTOP}']},expanded=False)
        check('path placeholders survive formatting','${DESKTOP}' in token_launch)

        # MCP uses one shared generated skill; paths are stable across languages.
        tools=[{'name':'ping','description':'fixture','risk':'read','required':[],'input_schema':{'type':'object','properties':{}},'trial':{'tried':True,'ok':True,'args':{},'result_digest':'fixture result'}},
               {'name':'write_note','description':'fixture','risk':'write','required':[],'input_schema':{'type':'object','properties':{}},'trial':{'tried':False,'skip_reason':'fixture skipped'}}]
        entry={'name':'fixture','transport':'stdio','command':'fixture','args':[],'tools':tools}
        prose={'description':'fixture description','when_to_use':'fixture use','tool_notes':{},'cautions':['fixture caution']}
        for data in (None,prose):
            generated=MB.build_skill_md('fixture',entry,tools,data)
            check('localized MCP skill validates',MC.check_skill(generated,'fixture',tools)==[],MC.check_skill(generated,'fixture',tools))
            if lang=='en':
                check('MCP prose English except retained contracts',not HAN.search(generated.replace('## 何时使用','').replace('## 未验证的工具','')))
        check('MCP examples reject fabricated arguments',bool(MC.check_skill(generated.replace('"args": {}','"args": {"invented": true}'),'fixture',tools)))
        check('MCP rejects missing unverified section',bool(MC.check_skill(generated.split(contract_heading('unverified'))[0],'fixture',tools)))
        MR.apply_mcp_command({'action':'add','draft':{'name':'fixture','transport':'stdio','command':'fixture'}})
        emitted=[]
        async def probe(*args,**kw):return {'ok':True,'tools':tools}
        async def write(*args):return prose
        with patch.object(MF,'run_probe',probe):
            result=asyncio.run(MF.verify_server('fixture',prose_writer=write,emit=emitted.append))
        check('MCP full verification writes skill',result['status'] in ('ok','degraded') and MR.skill_path('fixture').is_file(),result)
        check('MCP shared path',MR.skill_path('fixture')==skills/'mcp/mcp-fixture/SKILL.md')
        check('MCP activation validates current artifact',MR.apply_mcp_command({'action':'activate','name':'fixture'})['ok'])
        backend=B.build_backend('off',root,thread_id='fixture')
        try:
            content=backend.read('/.skills/mcp/mcp-fixture/SKILL.md')
            check('general assistant reads generated shared skill','fixture description' in str(content),content)
        finally:B.cleanup_backend(backend)
        with patch.dict(os.environ,APP_LANG='en' if lang=='zh' else 'zh'):
            check('switching language preserves shared MCP artifact',MR.skill_path('fixture').is_file() and not MR.activation_problems(MR.get_entry('fixture')))
        check('MCP deletion removes shared artifact',MR.apply_mcp_command({'action':'delete','name':'fixture'})['ok'] and not MR.skill_path('fixture').exists())
        if lang=='en':
            check('English progress messages',not any(HAN.search(e.get('message','')) for e in events),events)
    print(f'{lang}: {sum(RESULTS)} PASS / {len(RESULTS)-sum(RESULTS)} FAIL')
    if not all(RESULTS):raise SystemExit(1)

def main():
    if '--legacy' in sys.argv:
        legacy(sys.argv[sys.argv.index('--original')+1] if '--original' in sys.argv else None)
    else:
        static_checks()
        for lang in ('zh','en'):
            env=clean_env();env.update(APP_LANG=lang,PYTHONPATH=str(V3.parent))
            result=subprocess.run([sys.executable,'-B','-c','from v3.tests.i18n.verify_i18n_T10 import runtime; runtime()'],cwd=V3.parent,env=env,capture_output=True,text=True,encoding='utf-8',timeout=180)
            print(result.stdout)
            check(lang+' runtime',result.returncode==0,result.stderr[-4000:])
    print(f'T10: {sum(RESULTS)} PASS / {len(RESULTS)-sum(RESULTS)} FAIL')
    return int(not all(RESULTS))

if __name__=='__main__':raise SystemExit(main())
