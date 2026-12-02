"""M1 节点验证 —— 只测纯规则/确定性路径（不调 LLM，无需 API key）。

覆盖：
- mining_insight 的 _rule_based_insight：分类/回归/不可建模 三种判定
- mining_planning 的 build_baseline_plan：基线合法性
- apply_optimize_directive：诊断动作覆写正确性
运行：./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_m1
"""
from v3.ann_agents.agents.mining_insight_agent import _rule_based_insight
from v3.ann_agents.agents.mining_planning_agent import (
    build_baseline_plan, apply_optimize_directive,
)
from v3.ann_agents.models import MINING_TASK_TYPES, LOSS_FUNCTIONS

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    """断言一项。detail 可选：失败时打出实际值，省得再去手动复现。"""
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


# ---- 样例数据画像 ----
def _profile_classification():
    """多分类：手机价格分类（20 数值特征 + 1 标签 price_range 4 类）"""
    cols = [{"name": f"feat_{i}", "dtype": "float64", "null_rate": 0.0,
             "unique_count": 100, "min": 0, "max": 1000, "sample_values": ["1.0"]}
            for i in range(20)]
    cols.append({"name": "price_range", "dtype": "int64", "null_rate": 0.0,
                 "unique_count": 4, "categories": ["0", "1", "2", "3"],
                 "sample_values": ["0", "1"]})
    return {"file_name": "phone.xlsx", "row_count": 2000, "column_count": 21, "columns": cols}


def _profile_regression():
    """回归：房价（数值特征 + 连续标签 price 唯一值多）+ 一个类别列 region"""
    return {"file_name": "house.xlsx", "row_count": 1000, "column_count": 4, "columns": [
        {"name": "area", "dtype": "float64", "null_rate": 0.0, "unique_count": 800,
         "min": 30, "max": 300, "sample_values": ["80.5"]},
        {"name": "rooms", "dtype": "int64", "null_rate": 0.0, "unique_count": 6,
         "sample_values": ["2", "3"]},
        {"name": "region", "dtype": "object", "null_rate": 0.02, "unique_count": 5,
         "categories": ["东", "西", "南", "北", "中"], "sample_values": ["东"]},
        {"name": "price", "dtype": "float64", "null_rate": 0.0, "unique_count": 950,
         "min": 100, "max": 5000, "sample_values": ["320.0"]},
    ]}


def _profile_too_small():
    """样本量不足"""
    return {"file_name": "tiny.xlsx", "row_count": 20, "column_count": 3, "columns": [
        {"name": "a", "dtype": "float64", "null_rate": 0.0, "unique_count": 20, "sample_values": ["1"]},
        {"name": "b", "dtype": "float64", "null_rate": 0.0, "unique_count": 20, "sample_values": ["2"]},
        {"name": "y", "dtype": "int64", "null_rate": 0.0, "unique_count": 2, "sample_values": ["0"]},
    ]}


print("== mining_insight 规则降级 ==")
ins_c = _rule_based_insight(_profile_classification(), None)
check("分类: can_model=True", ins_c["can_model"])
check("分类: task_type=multi_cls", ins_c["task_type"] == "multi_cls")
check("分类: target=price_range", ins_c["target_column"] == "price_range")
check("分类: n_classes=4", ins_c["n_classes"] == 4)
check("分类: 20 数值特征", len(ins_c["numeric_features"]) == 20)
check("分类: task_type 合法", ins_c["task_type"] in MINING_TASK_TYPES)

ins_r = _rule_based_insight(_profile_regression(), None)
check("回归: can_model=True", ins_r["can_model"])
check("回归: task_type=regression", ins_r["task_type"] == "regression")
check("回归: target=price", ins_r["target_column"] == "price")
check("回归: n_classes=None", ins_r["n_classes"] is None)
check("回归: region 归入类别特征", "region" in ins_r["categorical_features"])
check("回归: rooms 低基数整数归类别", "rooms" in ins_r["categorical_features"])
check("回归: 有缺失→needs_preprocessing", ins_r["needs_preprocessing"])

ins_s = _rule_based_insight(_profile_too_small(), None)
check("小样本: can_model=False", not ins_s["can_model"])
check("小样本: 有 block_reason", len(ins_s["block_reason"]) > 0)

# 用户指定标签列覆盖推断
ins_hint = _rule_based_insight(_profile_regression(), "rooms")
check("指定标签: target=rooms", ins_hint["target_column"] == "rooms")

print("\n== mining_planning 基线 ==")
plan_c = build_baseline_plan(ins_c)
check("分类基线: loss=cross_entropy", plan_c["loss_function"] == "cross_entropy")
check("分类基线: init=kaiming(配relu)", plan_c["weight_init"] == "kaiming")
check("分类基线: optimizer=adam", plan_c["optimizer"] == "adam")
check("分类基线: 早停常开", plan_c["use_early_stopping"])
check("分类基线: loss 合法", plan_c["loss_function"] in LOSS_FUNCTIONS)
check("分类基线: 大样本用大网络", plan_c["hidden_layers"] == [128, 256, 128])

plan_r = build_baseline_plan(ins_r)
check("回归基线: loss=mse", plan_r["loss_function"] == "mse")

plan_small = build_baseline_plan(_rule_based_insight(
    {"file_name": "x", "row_count": 150, "column_count": 3, "columns": [
        {"name": "a", "dtype": "float64", "null_rate": 0, "unique_count": 150, "sample_values": ["1"]},
        {"name": "b", "dtype": "float64", "null_rate": 0, "unique_count": 150, "sample_values": ["2"]},
        {"name": "y", "dtype": "int64", "null_rate": 0, "unique_count": 3, "sample_values": ["0"]}]}, None))
check("小样本基线: 小网络+dropout", plan_small["use_dropout"] and plan_small["hidden_layers"] == [64, 128, 64])

print("\n== apply_optimize_directive 诊断覆写 ==")
# 过拟合 → 加正则
p_over = apply_optimize_directive(plan_c, {
    "recommended_actions": ["add_regularization"], "new_hyperparams": {}, "reason": "gap大"})
check("过拟合: 开 dropout", p_over["use_dropout"])
check("过拟合: 开 batchnorm", p_over["use_batchnorm"])
check("过拟合: 加 weight_decay", p_over["weight_decay"] > 0)

# 欠拟合 → 加容量（每层翻倍，但受 min(h*2, 256) 单层上限约束）
# 断言修正（2026-07-31）：原来写死期望 [256, 512, 256]，但 apply_optimize_directive 里
# 有刻意的单层上限 256（注释：沙箱 CPU 限流严重，[512,1024,512] 会超时），512 物理上
# 不可能出现 —— 断言与实现脱节已久，是陈旧断言而非功能回归。
p_under = apply_optimize_directive(plan_c, {
    "recommended_actions": ["add_capacity"], "new_hyperparams": {}, "reason": "都低"})
_expect_under = [min(h * 2, 256) for h in plan_c["hidden_layers"]]
check("欠拟合: 网络翻倍（封顶 256）",
      p_under["hidden_layers"] == _expect_under,
      f"得到 {p_under['hidden_layers']}，期望 {_expect_under}")
check("欠拟合: 单层不超过 256（沙箱 CPU 限流）",
      all(h <= 256 for h in p_under["hidden_layers"]),
      str(p_under["hidden_layers"]))

# 精确覆写优先
p_hp = apply_optimize_directive(plan_c, {
    "recommended_actions": ["tune_lr"], "new_hyperparams": {"learning_rate": 0.0005}, "reason": "x"})
check("精确覆写: lr=0.0005", p_hp["learning_rate"] == 0.0005)

# 梯度爆炸(回归) → 换 smooth_l1
p_loss = apply_optimize_directive(plan_r, {
    "recommended_actions": ["change_loss"], "new_hyperparams": {}, "reason": "爆炸"})
check("回归梯度爆炸: loss=smooth_l1", p_loss["loss_function"] == "smooth_l1")

# 分类任务不允许被换成回归损失
p_noloss = apply_optimize_directive(plan_c, {
    "recommended_actions": [], "new_hyperparams": {"loss_function": "mse"}, "reason": "x"})
check("分类: 拒绝回归损失覆写", p_noloss["loss_function"] == "cross_entropy")

# tanh → 联动 xavier
p_tanh = apply_optimize_directive(plan_c, {
    "recommended_actions": ["fix_init"], "new_hyperparams": {"activation": "tanh"}, "reason": "x"})
check("激活换tanh: init联动xavier", p_tanh["weight_init"] == "xavier")

print(f"\n{'='*40}\n结果: {_passed} PASS / {_failed} FAIL")
if _failed:
    raise SystemExit(1)
