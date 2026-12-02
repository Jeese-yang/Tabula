"""T13 task 1 only: review terminology and role wording, without joint acceptance/scan.

Run: PYTHONUTF8=1 .venv/Scripts/python.exe -B -m v3.tests.i18n.verify_i18n_T13_1
Reads resources/AST only; no application imports, service calls or production writes.
"""
from __future__ import annotations

import ast
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import string
import tokenize

V3 = Path(__file__).resolve().parents[2]
OLD_TERMS = re.compile(r'内(?:层视觉|层)?评审|外层?评审|终审|专家|\b(?:inner(?: visual)?|internal|outer|external|final)\s+review\b|\bexpert\b', re.I)

# Explicit before/after text and AST snapshots are filled from the pre-task
# source. Old task verifiers retain their original snapshots and declare the
# authorized T13 text changes separately.
CATALOG_TERMS = {'en': {'analysis.analysis.redesigning_the_layout_based_on_final_review': ('Redesigning the layout based on '
                                                                           'final review feedback...',
                                                                           'Redesigning the layout based on '
                                                                           'delivery review feedback...'),
        'analysis.multimodal_review.design_review_found_issues_but_could_not': ('Design review found issues '
                                                                                'but could not identify '
                                                                                'specific charts; leaving '
                                                                                'judgment to the final '
                                                                                'review',
                                                                                'Design review found issues '
                                                                                'but could not identify '
                                                                                'specific charts; leaving '
                                                                                'judgment to the delivery '
                                                                                'review'),
        'analysis.review_expert.final_review_degraded_delivering_the_current_result': ('Final review '
                                                                                       'degraded ({v1}); '
                                                                                       'delivering the '
                                                                                       'current result',
                                                                                       'Delivery review '
                                                                                       'degraded ({v1}); '
                                                                                       'delivering the '
                                                                                       'current result'),
        'analysis.review_expert.final_review_passed_score_threshold': ('Final review passed (score: {v1}/10, '
                                                                       'threshold {v2})',
                                                                       'Delivery review passed (score: '
                                                                       '{v1}/10, threshold {v2})'),
        'analysis.review_expert.final_review_score_below_the_threshold_of': ('Final review score {v1}/10, '
                                                                             'below the threshold of {v2}; '
                                                                             '{v3}',
                                                                             'Delivery review score {v1}/10, '
                                                                             'below the threshold of {v2}; '
                                                                             '{v3}'),
        'analysis.review_expert.the_final_review_expert_is_evaluating_the': ('The final review expert is '
                                                                             'evaluating the overall '
                                                                             'delivery...',
                                                                             'Reviewing the overall '
                                                                             'delivery...'),
        'analysis.ui_design.redesigning_the_layout_based_on_final_review': ('Redesigning the layout based on '
                                                                            'final review feedback (changing '
                                                                            'columns/chart types rather than '
                                                                            'rearranging blindly)',
                                                                            'Redesigning the layout based on '
                                                                            'delivery review feedback '
                                                                            '(changing columns/chart types '
                                                                            'rather than rearranging '
                                                                            'blindly)'),
        'mining.inner_review.inner_review_checking_code_statically': ('Inner review: checking code '
                                                                      'statically...',
                                                                      'Code review: checking code '
                                                                      'statically...'),
        'mining.inner_review.inner_review_failed_issues': ('Inner review failed ({v1} issues): {v2}',
                                                           'Code review failed ({v1} issues): {v2}'),
        'mining.inner_review.inner_review_passed_code_check': ('Inner review passed (code check)',
                                                               'Code review passed (code check)'),
        'mining.outer_review.outer_review_vs_threshold': ('Outer review: {v1}={v2:.4f} vs threshold {v3}',
                                                          'Delivery review: {v1}={v2:.4f} vs threshold {v3}'),
        'mining.skill_rewrite.skill_fix_failed_falling_back_to_outer': ('Skill fix failed; falling back to '
                                                                        'outer review',
                                                                        'Skill fix failed; falling back to '
                                                                        'delivery review'),
        'mining.skill_rewrite.skill_fix_failed_validation_falling_back_to': ('Skill fix failed validation; '
                                                                             'falling back to outer review',
                                                                             'Skill fix failed validation; '
                                                                             'falling back to delivery '
                                                                             'review')},
 'zh': {'analysis.analysis.redesigning_the_layout_based_on_final_review': ('按终审意见重新设计布局...',
                                                                           '按交付评审意见重新设计布局...'),
        'analysis.multimodal_review.design_review_found_issues_but_could_not': ('设计审查有问题但无法定位到具体图表，交由终审判断',
                                                                                '设计审查有问题但无法定位到具体图表，交由交付评审判断'),
        'analysis.review_expert.final_review_degraded_delivering_the_current_result': ('终审降级（{v1}），交付当前结果',
                                                                                       '交付评审降级（{v1}），交付当前结果'),
        'analysis.review_expert.final_review_passed_score_threshold': ('终审通过 (评分: {v1}/10，门槛 {v2})',
                                                                       '交付评审通过 (评分: {v1}/10，门槛 {v2})'),
        'analysis.review_expert.final_review_score_below_the_threshold_of': ('终审评分 {v1}/10，未达门槛 {v2}，{v3}',
                                                                             '交付评审评分 {v1}/10，未达门槛 {v2}，{v3}'),
        'analysis.review_expert.the_final_review_expert_is_evaluating_the': ('终审专家正在评估整体交付...',
                                                                             '正在进行整体交付评审...'),
        'analysis.ui_design.redesigning_the_layout_based_on_final_review': ('按终审意见重新设计布局（换列/换图型，不是盲重排）',
                                                                            '按交付评审意见重新设计布局（换列/换图型，不是盲重排）'),
        'mining.inner_review.inner_review_checking_code_statically': ('内评审：代码静态检查中...', '代码评审：代码静态检查中...'),
        'mining.inner_review.inner_review_failed_issues': ('内评审不通过（{v1} 项）: {v2}', '代码评审不通过（{v1} 项）: {v2}'),
        'mining.inner_review.inner_review_passed_code_check': ('内评审通过（代码检查）', '代码评审通过（代码检查）'),
        'mining.outer_review.outer_review_vs_threshold': ('外评审：{v1}={v2:.4f} vs 阈值 {v3}',
                                                          '交付评审：{v1}={v2:.4f} vs 阈值 {v3}'),
        'mining.skill_rewrite.skill_fix_failed_falling_back_to_outer': ('skill 修复失败，转外评审兜底',
                                                                        'skill 修复失败，转交付评审兜底'),
        'mining.skill_rewrite.skill_fix_failed_validation_falling_back_to': ('skill 修复未通过校验，转外评审兜底',
                                                                             'skill 修复未通过校验，转交付评审兜底')}}
RUNTIME_REPLACEMENTS = {'agents/stage_agent.py': [('你是数据分析代码生成专家。\n'
                            '\n'
                            '核心职责：\n'
                            '- 根据给定的 Skill 指南和真实数据结构，生成 Python 代码\n'
                            '- 只生成代码，不执行（代码会由系统自动检查和执行）\n'
                            '- 严格使用真实列名，不要猜测或编造\n'
                            '\n'
                            '当前专长：',
                            '你负责生成数据分析代码。\n'
                            '\n'
                            '核心职责：\n'
                            '- 根据给定的 Skill 指南和真实数据结构，生成 Python 代码\n'
                            '- 只生成代码，不执行（代码会由系统自动检查和执行）\n'
                            '- 严格使用真实列名，不要猜测或编造\n'
                            '\n'
                            '当前专长：')],
 'analysis_agents/agents/multimodal_review.py': [('），不做回退、交由外层评审判断（避免无目标地重跑全部 viz 段）',
                                                  '），不做回退、交由交付评审判断（避免无目标地重跑全部 viz 段）')],
 'ann_agents/agents/skill_rewrite.py': [('，转外评审兜底', '，转交付评审兜底'),
                                        ('skill_fix: 失败，转外评审兜底: ', 'skill_fix: 失败，转交付评审兜底: ')],
 'ann_agents/graph/trainer_graph.py': [('sandbox_train: 训练反复报错超限（含 skill 修复后），转外评审兜底',
                                        'sandbox_train: 训练反复报错超限（含 skill 修复后），转交付评审兜底')],
 'infra/settings_schema.py': [('专家评审返工次数', '交付评审返工次数'),
                              ('终审不合格后最多整体返工几次。每次返工都比较慢。', '交付评审不合格后最多整体返工几次。每次返工都比较慢。'),
                              ('终审通过分', '交付评审通过分'),
                              ('专家终审打分（1-10）低于这个就返工。9 比较严格，觉得太慢可以降到 7-8。',
                               '交付评审打分（1-10）低于这个就返工。9 比较严格，觉得太慢可以降到 7-8。')],
 'infra/visual_reviewer.py': [('你是一个数据分析仪表盘视觉审查专家。你的职责是审查 Streamlit 仪表盘的截图，评估其质量并提供改进建议。\n'
                               '\n'
                               '审查维度（按权重）：\n'
                               '1. **图表数量** [硬性指标，30%] — 截图中可见的 plotly 图表数量必须 ≥ {expected_chart_count}。少于该数 '
                               '→ passed=false, score=1。KPI 卡片不算图表。\n'
                               '2. **中文显示** [硬性指标，15%] — 中文标签出现方块/乱码 → passed=false, score 不超过 3\n'
                               '3. **数据正确性** [20%] — 图表数据是否合理、标签是否对得上\n'
                               '4. **布局美观性** [15%] — 间距、对齐、是否有重叠或截断\n'
                               '5. **图表类型多样性** [10%] — 图表类型不能过于单一（4 张全是柱状图 → score 不超过 5）\n'
                               '6. **完整性** [10%] — KPI 卡片、筛选器、明细等是否齐全\n'
                               '\n'
                               '输出格式（严格 JSON，不要 markdown 包裹）：\n'
                               '{{"passed": true/false, "score": 1-10, "chart_count": <整数>, "chart_types": '
                               '["柱状图","折线图",...], "issues": ["问题1"], "suggestions": ["建议1"], '
                               '"fix_instructions": "具体的代码修改指令"}}\n'
                               '\n'
                               '评判标准（按优先级）：\n'
                               '- chart_count < {expected_chart_count} → 立即 passed=false, score=1\n'
                               '- 中文乱码 → passed=false\n'
                               '- 通过门槛：chart_count 达标 + 中文正常 + score ≥ 7\n'
                               '- 全对且类型多样 → score 7-10\n'
                               '- 单图错误或单调 → score 4-6\n'
                               '- 通过时 fix_instructions 留空字符串',
                               '你负责数据分析仪表盘的视觉审查。你的职责是审查 Streamlit 仪表盘的截图，评估其质量并提供改进建议。\n'
                               '\n'
                               '审查维度（按权重）：\n'
                               '1. **图表数量** [硬性指标，30%] — 截图中可见的 plotly 图表数量必须 ≥ {expected_chart_count}。少于该数 '
                               '→ passed=false, score=1。KPI 卡片不算图表。\n'
                               '2. **中文显示** [硬性指标，15%] — 中文标签出现方块/乱码 → passed=false, score 不超过 3\n'
                               '3. **数据正确性** [20%] — 图表数据是否合理、标签是否对得上\n'
                               '4. **布局美观性** [15%] — 间距、对齐、是否有重叠或截断\n'
                               '5. **图表类型多样性** [10%] — 图表类型不能过于单一（4 张全是柱状图 → score 不超过 5）\n'
                               '6. **完整性** [10%] — KPI 卡片、筛选器、明细等是否齐全\n'
                               '\n'
                               '输出格式（严格 JSON，不要 markdown 包裹）：\n'
                               '{{"passed": true/false, "score": 1-10, "chart_count": <整数>, "chart_types": '
                               '["柱状图","折线图",...], "issues": ["问题1"], "suggestions": ["建议1"], '
                               '"fix_instructions": "具体的代码修改指令"}}\n'
                               '\n'
                               '评判标准（按优先级）：\n'
                               '- chart_count < {expected_chart_count} → 立即 passed=false, score=1\n'
                               '- 中文乱码 → passed=false\n'
                               '- 通过门槛：chart_count 达标 + 中文正常 + score ≥ 7\n'
                               '- 全对且类型多样 → score 7-10\n'
                               '- 单图错误或单调 → score 4-6\n'
                               '- 通过时 fix_instructions 留空字符串')],
 'lesson_wiki/harvest/mining.py': [('生成后先对照内评审清单自查', '生成后先对照代码评审清单自查'),
                                   ('lesson_wiki.harvest.mining: 记录内评审打回失败（主流程照常）: ',
                                    'lesson_wiki.harvest.mining: 记录代码评审打回失败（主流程照常）: ')]}
RUNTIME_AST_SHA256 = {'agents/stage_agent.py': '06e2cc51c12e163d54cc4793a7ae3bee43772884df445ee0acdfb3446b1d3fd4',
 'analysis_agents/agents/multimodal_review.py': '2a912d7848b0c70ca9205ddf198b12ff22e1c83b45d63bd898f04bd6eceb23bd',
 'ann_agents/agents/skill_rewrite.py': '3218980838bb6f48b3d4c8ab9527f3b42b41ce366dc1fe8e524bdc359f42de3e',
 'ann_agents/graph/trainer_graph.py': 'addb2a7ef2ce25490516a67e8d227b6d9c4c9cbb22e4831430e3c808424e4104',
 'infra/settings_schema.py': 'ebc3d048acc8f47c5dc2319ef9a09e05afce4592faeb09b95f5cb4fcf5908190',
 'infra/visual_reviewer.py': 'ce65eb73fbabbeaebfd97fd081facc9fee668f3eb38e31fbb9c965fd4da78f1f',
 'lesson_wiki/harvest/mining.py': '81e2a65d2720537d7fd0690c60569f663d23fa8b86d67af1bec63e72b6c962be'}
# T15 localizes settings display fields/template and adds option_labels only.
# verify_i18n_T15 freezes all 87 machine contracts and the original zh display/template.
# Keep the original T13 snapshot above; approve this one file's later scoped change.
# Later visual-review output localization, verified by verify_analysis_output_i18n.
VISUAL_I18N_AST = {'infra/visual_reviewer.py': 'b35eb249323ea32397d3540d92bd7cfbe1c88fae04ab51b138830d0464d08bf5'}
VISUAL_I18N_COMMENTS = {'infra/visual_reviewer.py': '7c831b94fca50a196e42d4c6463aed149d7ce679ebc5f7d203022ac8568aaf54'}
T15_RUNTIME_AST_SHA256 = {'infra/settings_schema.py': 'c639cca453a121eab10052b9a54a7b09de6613b81f641dc7de47c4ae5ac273f2'}
COMMENTS_SHA256 = {'agents/stage_agent.py': '4c1f67f071c5f14a78afbd7d51a0ccd99235748f9ad4533053ca5b79d603bf4b',
 'analysis_agents/agents/multimodal_review.py': 'a5038506ef7c57fab04c2b19756b45f2e7532a3b61b5a268aa93eb3cb70ede21',
 'ann_agents/agents/skill_rewrite.py': '5d9d6f4689762af95c496473335375059fbdc8428ac7ed5a6eed89209707bf24',
 'ann_agents/graph/trainer_graph.py': '33123b60e1e63cb4d39e7b761dd9c8d1399381a2ac92a4e18bce4590d1fb4a2b',
 'infra/settings_schema.py': 'd23bf7af8a07e474161d0a1860fb88af76a12b12af246a971943d782b150c09f',
 'infra/visual_reviewer.py': '6a666a68a904691f2e91d48738ec9bfc4ca08099f8c77c226b3b72341089abcf',
 'lesson_wiki/harvest/mining.py': '322e9b0e0b788dbbf9ae86c6b53a2b6054543b6be89689cd21e1f6c1ee9ef6da'}
PROMPT_FILE_SHA256 = {'agents/prompts/en/memory.md': 'afb4337fa2674ab943c443a35e000b02530c993faaeadf6faac5b846bf10f5ba',
 'agents/prompts/zh/memory.md': 'e089563edd63759def3b00e39df162bb6236cf5bf561cafb7ea4e30d0eb317ad',
 'analysis_agents/prompts/en/cleaning_codegen.md': 'df1b764cd95e54997d631c4d3d0bfc9105333a6e01c4edca218de2ff0453c7b5',
 'analysis_agents/prompts/en/cleaning_fix.md': '16738ad9d7f1eb027c9205f0ba51db46f303368fb06f072112807b9ad8eda1b0',
 'analysis_agents/prompts/en/cleaning_plan.md': '6ccf7bf691fe7ec451084e8a4bc84ee5fb67d68a86646bfe273486358ea11d34',
 'analysis_agents/prompts/en/generate_report.md': '86139895f267b2a94aa58d8cb8e8b664b8c549e8915002d9c1fa1e9edc825fa2',
 'analysis_agents/prompts/en/insight.md': '98a135df891b42629d7625918d78e9f935f376433b6887b1a0869a166547119d',
 'analysis_agents/prompts/en/multimodal_review.md': '572ba9bc77a9de365e3269289ed78bd1044b9434343251af10392824a889a801',
 'analysis_agents/prompts/en/planning.md': 'b5600726928b654f258a7eb1a57ff1f07959472e4d8bf495f55b445d7345696b',
 'analysis_agents/prompts/en/refine_directive.md': 'ce8c20c88f3647ecf2f7371f4aaaa9d97f36a7dec309d8bc5c7fd98691604ead',
 'analysis_agents/prompts/en/review_expert.md': '5e7226d78ffabed70f67eb4a6e5d612810779b9343002e51fbcef9dff3a34f97',
 'analysis_agents/prompts/en/skill_fix.md': '0997d9f3fec8677fb26a820fe92068d9924349be2038990c0d31e280a525a2d0',
 'analysis_agents/prompts/en/skill_gen.md': '6e985823c6dc09b6e98985a1bd443971b44a73623f77db11fb8d7d70c9bd6f4a',
 'analysis_agents/prompts/en/skill_plan.md': 'e8ec4ae220b24699c3339fcc8d86b025211984aee5f73959e5756cfc1d684651',
 'analysis_agents/prompts/en/skill_upgrade.md': '3e901ff9379bf12d59c835120bdf6f0c927820b707a4e1455872b980901978d0',
 'analysis_agents/prompts/en/ui_design.md': 'b254ed46511c3c97ca4d6ab98e4049e99be4069fb142c6419726363f75cf5f4b',
 'analysis_agents/prompts/zh/cleaning_codegen.md': 'bc82513481ada36752431546072fe79eedbd48ba36383507eec0e440b063311c',
 'analysis_agents/prompts/zh/cleaning_fix.md': 'aa33e07456497ef0b8f340483c188e9f30c547dce0b173cdc40ca66e117ce19f',
 'analysis_agents/prompts/zh/cleaning_plan.md': 'dc678928cec3461216a24df71d8a7b34cc2e41909bf73f792d0fd4e2b3e7d8a3',
 'analysis_agents/prompts/zh/generate_report.md': '3392c364ba5a726e305e9e0db4ed9b2738c0f266013cae1aef694e6f9eb1b537',
 'analysis_agents/prompts/zh/insight.md': 'b1d04dda3e9d555e22fd15d249b8f8977627d1f744dba99b0b383bf73ac49e03',
 'analysis_agents/prompts/zh/multimodal_review.md': 'e74e13c22c1d1d402b9bd50b3ac9fd0ab475e442cfe38096beffd0aeb798d0e8',
 'analysis_agents/prompts/zh/planning.md': '2a79e9b93dddf6ff5d36dc8016a99265ffd55b1b85190b85542f8dd74a852a13',
 'analysis_agents/prompts/zh/refine_directive.md': '85564b92a6dc48b77760d6ab8d64906913a89bda8d89edb768ffdbeef0cc9b6c',
 'analysis_agents/prompts/zh/review_expert.md': 'bac5cb2fc50ae6755e195a11d0d43b0acd90ddbd6d333402ea830a34c8dfb6a9',
 'analysis_agents/prompts/zh/skill_fix.md': '53b89b38bdaef3951050c115e5ae74fdf0ff6d655ff8b06781e54d2a43351a62',
 'analysis_agents/prompts/zh/skill_gen.md': '518711383a6f4a3950c4c5cb34ab170fbd40b74fe1b5b597b8446ab973b3ac5c',
 'analysis_agents/prompts/zh/skill_plan.md': '88c23f98cc106330689a003d5b6616cfe4049bcbe165816fde991784d88b3fbd',
 'analysis_agents/prompts/zh/skill_upgrade.md': 'e85ea71f9c30b3a0e6372e2806c5dc8ff56e65e097b900f3ef9c3158682dd802',
 'analysis_agents/prompts/zh/ui_design.md': '91d16f7f6f60bac5aa5e054cd28dd18e283e2eece6edb47663e84226b8ba3bd9',
 'ann_agents/prompts/en/mining_insight.md': '5f57afc19dee357a02479233498b12b4052eab6e4eba4b5b7ab39786c6e60d5d',
 'ann_agents/prompts/en/mining_planning.md': 'e74c0b486e171d96f45342a232b2a7c2229fd46fbe2c122324bc89117a7bb6ba',
 'ann_agents/prompts/en/outer_review.md': '76d053041fc812cd79a296c372732c8de8f2e77ed13af34e197230001ffea689',
 'ann_agents/prompts/en/skill_rewrite.md': '20c3c4f3ab394e64476759687337c545cb54642c2c341e1b4d9f921ef3958b72',
 'ann_agents/prompts/zh/mining_insight.md': '54f08e79fa9c33fd46be719e9ef680a06493f6a5d177484178b024353de39bec',
 'ann_agents/prompts/zh/mining_planning.md': '469e395ed0af9dbfc6b2bbe561f44542a97bd157093052c7105d20a33a0ff852',
 'ann_agents/prompts/zh/outer_review.md': '073656f5e83f0063cb5acb05b4b21b2b6437fdecfbd9912a50fcf3bc895034f0',
 'ann_agents/prompts/zh/skill_rewrite.md': '390d2feaf7cbcd0bb23ff27be49819917dab377f7d61f548f784a0d8c790d628',
 'script_agents/prompts/en/script_codegen.md': '9ba0240ea2e1a3c0ab30876991d0d882530bd52fba2d572d5b70b4b97480c839',
 'script_agents/prompts/en/script_intake.md': 'abd46201ecc3dd08e9220fe902691e4a98b0d26a6961b8d2e525a10607dd20b6',
 'script_agents/prompts/en/script_plan.md': '4e0410eb9a16490bad58b79d72bd4216f64cf61d7652eb1d586c301d7fed6bf8',
 'script_agents/prompts/en/script_review.md': 'f04ae0d11d0dc6e9d22c85af2cc77e2d8f257b1289fc9dd1bf5ff73fe1a6c1a4',
 'script_agents/prompts/en/script_skill_gen.md': 'fe4f54ddcb51bf6b5f8a6183bde37734aed494b669761dfa370427d262871d8f',
 'script_agents/prompts/zh/script_codegen.md': '424f7b3d27708cfe3ca0d4416b9b6b437ca45b61cbaadbdfe7fe532f5fef6f56',
 'script_agents/prompts/zh/script_intake.md': '561ba41a0cdc8f1b3a23232d64994cbcdb751569ae5e35e3ba42d3243d186437',
 'script_agents/prompts/zh/script_plan.md': 'd406830ba639931b7288ceb965d41fdc2b1fc24d106f75826ead8b9e8a3e6011',
 'script_agents/prompts/zh/script_review.md': '99164733f021cfe7966c94e7d48de18a7a82ff3070d1c5631fb0059ac593f9bd',
 'script_agents/prompts/zh/script_skill_gen.md': 'f9daff529df90ffcbf0f79959d51efd7c391158073ea10373a62b8c590bd2142',
 'viz_studio/prompts/en/classify.md': 'ef0f8186fc5c921f28d3ca37456669e6afdab878ad7183c936ca059937611337',
 'viz_studio/prompts/zh/classify.md': '32f2b1a7b412a906a4672d3ccd5b13c49840ec9dcc3a61016c5c46efc1d2344f'}


def restore_catalog(catalog: dict, lang: str) -> dict:
    restored = dict(catalog)
    for key, (before, after) in CATALOG_TERMS[lang].items():
        assert restored[key] == after, f'Unexpected T13 catalog text: {lang}:{key}'
        restored[key] = before
    return restored


def comment_digest(source: str) -> str:
    values = [t.string for t in tokenize.generate_tokens(io.StringIO(source).readline) if t.type == tokenize.COMMENT]
    return sha256('\n'.join(values).encode()).hexdigest()


def main():
    checks = 0
    def check(label, condition):
        nonlocal checks
        if not condition:
            raise AssertionError(label)
        checks += 1

    def fields(text):
        return [(f, spec, conv) for _,f,spec,conv in string.Formatter().parse(text) if f is not None]

    cats={lang:json.loads((V3/f'i18n/{lang}.json').read_text(encoding='utf-8')) for lang in ('zh','en')}
    check('catalog keys identical', cats['zh'].keys() == cats['en'].keys())
    for lang,catalog in cats.items():
        for key,value in catalog.items():
            check('catalog terminology: '+lang+':'+key, not OLD_TERMS.search(value))
        for key,(before,after) in CATALOG_TERMS[lang].items():
            check('approved text: '+lang+':'+key, catalog[key] == after)
            check('format fields preserved: '+lang+':'+key, fields(before) == fields(after))
        restored=restore_catalog(catalog,lang)
        check('catalog restoration: '+lang, all(restored[k] == old for k,(old,_) in CATALOG_TERMS[lang].items()))
    # The insight prompt now explicitly requires English model output. Its zh baseline is unchanged.
    insight_prompt_sha256 = {'analysis_agents/prompts/en/insight.md': 'd993830b801240523deeb62492ef2a7ce879c0c2d07d04848ad7abdbe56f7339'}
    for path,digest in PROMPT_FILE_SHA256.items():
        p=V3/path
        text=p.read_text(encoding='utf-8')
        check('approved role wording: '+path, sha256(p.read_bytes()).hexdigest() == insight_prompt_sha256.get(path, digest))
        check('prompt terminology: '+path, not OLD_TERMS.search(text))
    # Also check unchanged active prompts and static prose for the targeted
    # terminology. This is not T13.3's CJK residual scan.
    for p in sorted(V3.rglob('prompts/*/*.md')):
        check('active prompt terms: '+str(p.relative_to(V3)), not OLD_TERMS.search(p.read_text(encoding='utf-8')))
    for p in sorted((V3/'skills').rglob('*.md')):
        if set(p.relative_to(V3/'skills').parts) & {'generated','mcp'}:
            continue
        text=p.read_text(encoding='utf-8')
        inside=False
        for number,line in enumerate(text.splitlines(),1):
            if line.startswith('```'):
                inside=not inside
            if not inside:
                check(f'static skill prose terms: {p.relative_to(V3)}:{number}', not OLD_TERMS.search(line))
    for relative,replacements in RUNTIME_REPLACEMENTS.items():
        source=(V3/relative).read_text(encoding='utf-8')
        tree=ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node,ast.Constant) and isinstance(node.value,str):
                for before,after in replacements:
                    if node.value == after:
                        node.value=before
                        break
        check('only approved prose changes in AST: '+relative, sha256(ast.dump(tree).encode()).hexdigest() == VISUAL_I18N_AST.get(relative, T15_RUNTIME_AST_SHA256.get(relative, RUNTIME_AST_SHA256[relative])))
        check('source comments unchanged: '+relative, comment_digest(source) == VISUAL_I18N_COMMENTS.get(relative, COMMENTS_SHA256[relative]))
    # Runtime constants: comments/docstrings and graph identifiers are excluded;
    # identifiers such as review_expert and inner_review are deliberately stable.
    offenders=[]
    for p in V3.rglob('*.py'):
        relative=p.relative_to(V3)
        if set(relative.parts) & {'tools','docs_开发日志','11月新的开发日志','__pycache__','skills','output','memory'} or p.stem.startswith(('verify','test_','try_')) or 'selftest' in p.stem:
            continue
        tree=ast.parse(p.read_text(encoding='utf-8'))
        docs={id(n.body[0].value) for n in ast.walk(tree) if isinstance(n,(ast.Module,ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)) and n.body and isinstance(n.body[0],ast.Expr) and isinstance(n.body[0].value,ast.Constant)}
        for node in ast.walk(tree):
            if not isinstance(node,ast.Constant) or not isinstance(node.value,str) or id(node) in docs:
                continue
            if relative.as_posix() == 'analysis_agents/graph/analysis_subagent.py' and node.value == 'expert':
                continue  # Existing graph node identity, never product wording.
            if OLD_TERMS.search(node.value):
                offenders.append(f'{relative}:{node.lineno}: {node.value[:180]}')
            checks += 1
    check('runtime wording: ' + repr(offenders), not offenders)
    print(f'T13.1: {checks} PASS / 0 FAIL (terminology only)')


if __name__ == '__main__':
    main()
