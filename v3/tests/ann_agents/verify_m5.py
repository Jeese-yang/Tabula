"""M5 验证 —— 主图编译 + 结构完整性（不调 LLM、不建沙箱）。

策略：用假 key 构建图（不 invoke，只编译），检查节点/边齐全、可绘制。
路由逻辑已在 M4 verify 覆盖（optimize_dispatch），此处验证图能编译且节点连通。
运行：./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_m5
"""
from v3.ann_agents.graph import create_ann_trainer_agent

_passed, _failed = 0, 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1; print(f"  PASS  {name}")
    else:
        _failed += 1; print(f"  FAIL  {name}")


print("== 主图编译 ==")
app = create_ann_trainer_agent(
    base_url="http://fake", api_key="fake", daytona_api_key="fake", model="gpt-4.1")
check("create_ann_trainer_agent 返回可用对象", app is not None)

graph = app.get_graph()
node_names = set(graph.nodes.keys())
expected = {"data_profiling", "mining_insight", "confirm_target", "block", "model_select", "mining_planning",
            "skill_select", "preprocessing_codegen", "train_codegen", "inner_review",
            "sandbox_train", "outer_review", "optimize_dispatch", "memory", "finalize"}
print("\n== 节点完整性 ==")
for n in expected:
    check(f"节点存在: {n}", n in node_names)

print("\n== 关键连边（回路/分支）==")
edges = [(e.source, e.target) for e in graph.edges]
edge_set = set(edges)


def has_edge(a, b):
    return (a, b) in edge_set


# 门控分支（可建模 → 确认标签列 → 规划；不可建模 → 终止）
check("mining_insight→confirm_target", has_edge("mining_insight", "confirm_target"))
check("mining_insight→block", has_edge("mining_insight", "block"))
# 10-21：中间插了 model_select（一次任务选一种模型）
check("confirm_target→model_select→mining_planning",
      has_edge("confirm_target", "model_select") and has_edge("model_select", "mining_planning"))
check("confirm_target→block(改列不可建模)", has_edge("confirm_target", "block"))
# 预处理分支
check("skill_select→preprocessing_codegen", has_edge("skill_select", "preprocessing_codegen"))
check("skill_select→train_codegen(跳过预处理)", has_edge("skill_select", "train_codegen"))
check("preprocessing_codegen→train_codegen", has_edge("preprocessing_codegen", "train_codegen"))
# 内评审回路
check("train_codegen→inner_review", has_edge("train_codegen", "inner_review"))
check("inner_review→sandbox_train", has_edge("inner_review", "sandbox_train"))
check("inner_review→train_codegen(重生成回路)", has_edge("inner_review", "train_codegen"))
# 训练报错回路
check("sandbox_train→outer_review", has_edge("sandbox_train", "outer_review"))
check("sandbox_train→train_codegen(报错回路)", has_edge("sandbox_train", "train_codegen"))
# 外评审 + 优化回路
check("outer_review→memory(达标交付)", has_edge("outer_review", "memory"))
check("outer_review→optimize_dispatch(不达标)", has_edge("outer_review", "optimize_dispatch"))
check("optimize_dispatch→train_codegen(重训回路)", has_edge("optimize_dispatch", "train_codegen"))
check("optimize_dispatch→memory(超限交付)", has_edge("optimize_dispatch", "memory"))
# 交付链
check("memory→finalize", has_edge("memory", "finalize"))

print(f"\n{'='*40}\n结果: {_passed} PASS / {_failed} FAIL")
if _failed:
    raise SystemExit(1)
