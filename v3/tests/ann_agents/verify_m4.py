"""M4 验证 —— 外评审指标裁决/诊断 + 优化分派（不调 LLM、不跑沙箱）。

覆盖：指标分流(分类f1/回归r2)、达标判定、规则诊断、优化覆写、跨轮最优、超限accept。
运行：./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_m4
"""
from v3.ann_agents.agents.outer_review import _primary_metric, _rule_diagnose, _diagnose
from v3.ann_agents.agents.optimize_dispatch import _val_metric, create_optimize_dispatch_node
from v3.ann_agents.config import mining_config

_passed, _failed = 0, 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1; print(f"  PASS  {name}")
    else:
        _failed += 1; print(f"  FAIL  {name}")


print("== 指标裁决分流 ==")
# 分类：f1_macro
m_cls = {"task_type": "multi_cls", "f1_macro": 0.85, "recall_macro": 0.80, "accuracy": 0.86}
name, val, thr, passed = _primary_metric(m_cls, "multi_cls")
check("分类默认用 f1_macro", name == "f1_macro" and val == 0.85)
check("f1=0.85 ≥ 0.80 达标", passed)
m_cls_low = {"task_type": "multi_cls", "f1_macro": 0.72}
_, _, _, passed_low = _primary_metric(m_cls_low, "multi_cls")
check("f1=0.72 < 0.80 不达标", not passed_low)
# 回归：r2
m_reg = {"task_type": "regression", "r2": 0.88, "rmse": 12.3}
name_r, val_r, _, passed_r = _primary_metric(m_reg, "regression")
check("回归用 r2", name_r == "r2" and val_r == 0.88)
check("r2=0.88 ≥ 0.80 达标", passed_r)
m_reg_low = {"task_type": "regression", "r2": 0.5}
_, _, _, passed_rl = _primary_metric(m_reg_low, "regression")
check("r2=0.5 < 0.80 不达标", not passed_rl)

print("\n== 规则诊断 ==")
# 欠拟合：train/val 都低
d, ev, acts = _rule_diagnose({"train_metric_final": 0.5, "val_metric_final": 0.48,
                              "loss_history": [1.0, 0.9, 0.85], "val_loss_history": [1.0, 0.92, 0.88]})
check("欠拟合诊断", d == "underfit" and "add_capacity" in acts)
# 过拟合：gap 大
d2, _, acts2 = _rule_diagnose({"train_metric_final": 0.95, "val_metric_final": 0.70,
                               "loss_history": [1.0, 0.5, 0.2], "val_loss_history": [1.0, 0.6, 0.55]})
check("过拟合诊断", d2 == "overfit" and "add_regularization" in acts2)
# 梯度爆炸：NaN
d3, _, acts3 = _rule_diagnose({"loss_history": [1.0, float("nan"), 5.0], "val_loss_history": []})
check("梯度爆炸诊断(NaN)", d3 == "grad_explode")
# 梯度消失：loss 不降
d4, _, _ = _rule_diagnose({"loss_history": [1.0, 1.0, 0.99], "val_loss_history": []})
check("梯度消失诊断(loss不降)", d4 == "grad_vanish")
# ok
d5, _, _ = _rule_diagnose({"train_metric_final": 0.9, "val_metric_final": 0.88,
                           "loss_history": [1.0, 0.5, 0.2], "val_loss_history": [1.0, 0.6, 0.3]})
check("正常诊断=ok", d5 == "ok")

print("\n== _diagnose 无视觉兜底 ==")
diag, ev, acts, hp = _diagnose(None, {}, {"train_metric_final": 0.4, "val_metric_final": 0.4,
                                          "loss_history": [1, 0.9], "val_loss_history": [1, 0.9]})
check("无视觉→规则诊断", diag == "underfit" and isinstance(hp, dict))

print("\n== _val_metric 跨轮比较 ==")
check("回归取 r2", _val_metric({"task_type": "regression", "r2": 0.7}) == 0.7)
check("分类取 val_metric_final", _val_metric({"task_type": "multi_cls", "val_metric_final": 0.8}) == 0.8)
check("空→极小", _val_metric({}) < -1e8)

print("\n== optimize_dispatch 融合优化循环（决策A）==")
node = create_optimize_dispatch_node()
plan = {"task_type": "multi_cls", "hidden_layers": [128, 256, 128], "learning_rate": 1e-3,
        "activation": "relu", "loss_function": "cross_entropy", "weight_init": "kaiming"}

# 常规 plan 优化首轮：诊断给超参动作(tune_lr)，plan 覆写回 train_codegen
st = {"training_plan": plan, "optimize_iteration": 0, "global_iteration": 0,
      "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.6, "f1_macro": 0.6},
      "model_artifacts": {"model_path": "a.pth"},
      "optimize_directive": {"recommended_actions": ["tune_lr"], "new_hyperparams": {}, "reason": "发散"}}
out = node(st)
check("plan优化: should_retrain=True", out["should_retrain"] is True)
check("plan优化: 回 train_codegen", out["retrain_target"] == "train_codegen")
check("plan优化: lr 减半覆写", out["training_plan"]["learning_rate"] == 5e-4)
check("plan优化: optimize_iteration+1", out["optimize_iteration"] == 1)
check("plan优化: 刷新 global_best 含 config", out["global_best"]["config"]["training_plan"]["learning_rate"] == 1e-3)
check("plan优化: 兼容 best_metrics", out["best_metrics"]["f1_macro"] == 0.6)
check("plan优化: 清空旧训练代码", out["training_code"] == "")

# 结构动作(add_capacity)现在也走 plan 覆写（不再需要 skill_rewrite）
st_struct = {"training_plan": plan, "optimize_iteration": 0, "global_iteration": 0, "no_improve": 0,
             "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.6, "f1_macro": 0.6},
             "model_artifacts": {"model_path": "a.pth"},
             "optimize_directive": {"recommended_actions": ["add_capacity"], "new_hyperparams": {}, "reason": "欠拟合"}}
out_st = node(st_struct)
check("结构动作: 走 plan 覆写(非skill_rewrite)", out_st["retrain_target"] == "train_codegen")
check("结构动作: 网络加宽覆写", out_st["training_plan"]["hidden_layers"] == [256, 256, 256])

# 回归 bug（日志复盘）：诊断 imbalance→balance_data，现走 plan 覆写(use_class_weight=True)，不空转
st_imb = {"training_plan": plan, "optimize_iteration": 0, "global_iteration": 0, "no_improve": 0,
          "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.49, "f1_macro": 0.49},
          "model_artifacts": {"model_path": "a.pth"},
          "optimize_directive": {"recommended_actions": ["balance_data"], "new_hyperparams": {}, "reason": "类不平衡"}}
out_imb = node(st_imb)
check("imbalance: 回 train_codegen plan优化", out_imb["retrain_target"] == "train_codegen")
check("imbalance: 启用 class_weight", out_imb["training_plan"].get("use_class_weight") is True)

# plan 停滞(no_improve≥stall_patience) → 升级特征工程
_sp = mining_config.optimize_stall_patience
st_esc = {"training_plan": plan, "no_improve": _sp, "optimize_iteration": 2, "global_iteration": 2,
          "in_feature_stage": False, "feature_attempts": 0,
          "global_best": {"metric": 0.8, "artifacts": {"model_path": "best.pth"},
                          "config": {"training_plan": plan, "selected_skills": ["ann_classification"],
                                     "preprocessing_code": "pp"}, "stage": "plan", "round": 0},
          "best_metrics": {"task_type": "multi_cls", "val_metric_final": 0.8, "f1_macro": 0.8},
          "preprocessing_code": "old_pp",
          "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.7, "f1_macro": 0.7},
          "model_artifacts": {"model_path": "cur.pth"},
          "optimize_directive": {"recommended_actions": ["add_capacity"], "new_hyperparams": {}, "reason": "结构也治不了"}}
out_esc = node(st_esc)
check("停滞升级: retrain_target=preprocessing_codegen", out_esc["retrain_target"] == "preprocessing_codegen")
check("停滞升级: in_feature_stage=True", out_esc["in_feature_stage"] is True)
check("停滞升级: feature_attempts+1", out_esc["feature_attempts"] == 1)
check("停滞升级: 清空 preprocessing_code", out_esc["preprocessing_code"] == "")
check("停滞升级: 写入 feature_directive", "特征工程" in out_esc.get("feature_directive", ""))
check("停滞升级: no_improve 重置", out_esc["no_improve"] == 0)

# 特征工程也试满 → 交付全局最优
st_final = {"training_plan": plan, "no_improve": _sp, "optimize_iteration": 4, "global_iteration": 4,
            "in_feature_stage": True, "feature_attempts": mining_config.max_feature_attempts,
            "global_best": {"metric": 0.8, "config": {"training_plan": plan}, "stage": "plan", "round": 0},
            "best_metrics": {"task_type": "multi_cls", "val_metric_final": 0.8, "f1_macro": 0.8},
            "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.7, "f1_macro": 0.7},
            "model_artifacts": {"model_path": "d.pth"},
            "optimize_directive": {"recommended_actions": ["balance_data"], "new_hyperparams": {}, "reason": "x"}}
out_final = node(st_final)
check("特征用尽: 交付不重训", out_final["should_retrain"] is False and out_final["passed"] is True)

# 全局超限：应 accept 交付
st_limit = {"training_plan": plan,
            "optimize_iteration": mining_config.max_optimize_iteration, "global_iteration": 1,
            "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.7, "f1_macro": 0.7},
            "model_artifacts": {"model_path": "b.pth"},
            "optimize_directive": {"recommended_actions": ["add_capacity"], "new_hyperparams": {}, "reason": "x"}}
out2 = node(st_limit)
check("超限: should_retrain=False", out2["should_retrain"] is False)
check("超限: passed强制True交付", out2["passed"] is True)
check("超限: directive=accept", out2["optimize_directive"]["recommended_actions"] == ["accept"])

# 跨轮最优保留：本轮更差时不覆盖 best
st_worse = {"training_plan": plan, "no_improve": 0,
            "optimize_iteration": 1, "global_iteration": 1,
            "global_best": {"metric": 0.8, "config": {"training_plan": plan}, "stage": "plan", "round": 0},
            "best_metrics": {"task_type": "multi_cls", "val_metric_final": 0.8, "f1_macro": 0.8},
            "best_artifacts": {"model_path": "best.pth"},
            "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.6, "f1_macro": 0.6},
            "model_artifacts": {"model_path": "worse.pth"},
            "optimize_directive": {"recommended_actions": ["tune_lr"], "new_hyperparams": {}, "reason": "x"}}
out3 = node(st_worse)
check("跨轮: 本轮更差→不覆盖 best", "best_metrics" not in out3 or out3.get("best_metrics", {}).get("f1_macro") == 0.8)

# 无动作 → 交付
st_noact = {"training_plan": plan, "optimize_iteration": 1, "global_iteration": 1,
            "train_metrics": {"task_type": "multi_cls", "val_metric_final": 0.7, "f1_macro": 0.7},
            "optimize_directive": {"recommended_actions": [], "new_hyperparams": {}, "reason": "ok但未达标"}}
out4 = node(st_noact)
check("无动作: 交付不重训", out4["should_retrain"] is False and out4["passed"] is True)

print("\n== 全模块导入 ==")
try:
    from v3.ann_agents.agents.outer_review import create_outer_review_node
    check("M4 工厂函数导入 OK", True)
except Exception as e:
    check(f"M4 工厂函数导入 OK ({e})", False)

print(f"\n{'='*40}\n结果: {_passed} PASS / {_failed} FAIL")
if _failed:
    raise SystemExit(1)
