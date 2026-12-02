"""M2 节点验证 —— 只测确定性路径（不调 LLM）。

覆盖：
- skill_select.select_ml_skills：分类/回归/需预处理 的 skill 集合
- train_codegen.build_config_header：超参落成常量、可被 Python 解析执行
- 全模块导入
运行：./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_m2
"""
from v3.ann_agents.agents.skill_select import select_ml_skills
from v3.ann_agents.agents.train_codegen import build_config_header, _strip_code_fences
from v3.ann_agents.agents.mining_planning_agent import build_baseline_plan
from v3.ann_agents.agents.mining_insight_agent import _rule_based_insight

_passed, _failed = 0, 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1; print(f"  PASS  {name}")
    else:
        _failed += 1; print(f"  FAIL  {name}")


# 样例 insight
ins_cls = {"task_type": "multi_cls", "target_column": "price_range",
           "numeric_features": [f"f{i}" for i in range(20)], "categorical_features": [],
           "needs_preprocessing": False, "n_samples": 2000}
ins_cls_prep = {**ins_cls, "categorical_features": ["region"], "needs_preprocessing": True}
ins_reg = {"task_type": "regression", "target_column": "price",
           "numeric_features": ["area"], "categorical_features": ["region"],
           "needs_preprocessing": True, "n_samples": 1000}

print("== skill_select ==")
s1 = select_ml_skills(ins_cls)
check("分类无预处理: [ann_classification, ml_optimization]", s1 == ["ann_classification", "ml_optimization"])
s2 = select_ml_skills(ins_cls_prep)
check("分类需预处理: 含 ml_preprocessing 且在最前", s2[0] == "ml_preprocessing" and "ann_classification" in s2)
s3 = select_ml_skills(ins_reg)
check("回归: 用 ann_regression", "ann_regression" in s3 and "ann_classification" not in s3)
check("恒附带 ml_optimization", all("ml_optimization" in select_ml_skills(i) for i in [ins_cls, ins_reg]))
check("无重复", len(s3) == len(set(s3)))

print("\n== build_config_header ==")
plan = build_baseline_plan(ins_reg)
header = build_config_header(plan, ins_reg, "data/house.xlsx", "output/t1/model")
check("含 DATA_PATH", "DATA_PATH = 'data/house.xlsx'" in header)
check("含 TASK_TYPE=regression", "TASK_TYPE = 'regression'" in header)
check("含 LOSS_FUNCTION=mse", "LOSS_FUNCTION = 'mse'" in header)
check("含 HIDDEN_LAYERS", "HIDDEN_LAYERS = [128, 256, 128]" in header)
check("含 TARGET_COLUMN", "TARGET_COLUMN = 'price'" in header)
check("含 CATEGORICAL_FEATURES", "CATEGORICAL_FEATURES = ['region']" in header)
check("含 WEIGHT_INIT=kaiming", "WEIGHT_INIT = 'kaiming'" in header)

# 配置头必须是合法 Python，能执行且常量可用
ns = {}
try:
    exec(header, ns)
    header_ok = (ns["TASK_TYPE"] == "regression" and ns["HIDDEN_LAYERS"] == [128, 256, 128]
                 and ns["LEARNING_RATE"] == plan["learning_rate"] and ns["GRAD_CLIP"] is None)
except Exception as e:
    header_ok = False
    print(f"    exec 失败: {e}")
check("配置头是合法可执行 Python", header_ok)

# 分类基线的 dropout 关闭时 DROPOUT_P 应为 0
plan_cls = build_baseline_plan(ins_cls)
header_cls = build_config_header(plan_cls, ins_cls, "d.xlsx", "o")
ns2 = {}; exec(header_cls, ns2)
check("大样本分类: USE_DROPOUT=False → DROPOUT_P=0", ns2["USE_DROPOUT"] is False and ns2["DROPOUT_P"] == 0.0)
check("分类: LOSS_FUNCTION=cross_entropy", ns2["LOSS_FUNCTION"] == "cross_entropy")

print("\n== _strip_code_fences ==")
check("去 ```python 围栏", _strip_code_fences("```python\nimport torch\n```") == "import torch")
check("去裸 ``` 围栏", _strip_code_fences("```\nx=1\n```") == "x=1")
check("无围栏原样", _strip_code_fences("y=2") == "y=2")

print("\n== 全模块导入 ==")
try:
    from v3.ann_agents.agents.skill_select import create_skill_select_node
    from v3.ann_agents.agents.train_codegen import (
        create_preprocessing_codegen_node, create_train_codegen_node)
    check("M2 工厂函数导入 OK", True)
except Exception as e:
    check(f"M2 工厂函数导入 OK ({e})", False)

print(f"\n{'='*40}\n结果: {_passed} PASS / {_failed} FAIL")
if _failed:
    raise SystemExit(1)
