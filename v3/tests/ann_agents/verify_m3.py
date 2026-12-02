"""M3 内评审验证 —— 测代码维度静态检查（不调 LLM、不跑沙箱）。

覆盖：数据泄露 / 损失配套 / 训练逻辑 / 类别编码 检测，以及"好代码放行"。
运行：./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_m3
"""
from v3.ann_agents.agents.inner_review import (
    _check_data_leakage, _check_loss_output_match,
    _check_training_logic, _check_categorical_encoded,
)

_passed, _failed = 0, 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1; print(f"  PASS  {name}")
    else:
        _failed += 1; print(f"  FAIL  {name}")


print("== 数据泄露检测 ==")
# 泄露：split 前 fit_transform
leak1 = "scaler = StandardScaler()\nX = scaler.fit_transform(X)\nX_train, X_val = train_test_split(X)"
check("抓出 split 前 fit", any("之前" in x for x in _check_data_leakage(leak1)))
# 泄露：验证集 fit
leak2 = "X_train, X_val = train_test_split(X)\nX_val = scaler.fit_transform(X_val)"
check("抓出验证集 fit_transform", any("验证" in x or "测试" in x for x in _check_data_leakage(leak2)))
# 正确：先 split 再只 fit 训练集
ok_code = ("X_train, X_val, y_train, y_val = train_test_split(X, y)\n"
           "scaler = StandardScaler()\nX_train = scaler.fit_transform(X_train)\n"
           "X_val = scaler.transform(X_val)")
check("正确顺序不误报", _check_data_leakage(ok_code) == [])
# 没用标准化 → 无风险
check("无标准化不报", _check_data_leakage("df = pd.read_csv('x')") == [])

print("\n== 损失-输出-标签 配套 ==")
plan_cls = {"task_type": "multi_cls", "loss_function": "cross_entropy"}
plan_reg = {"task_type": "regression", "loss_function": "mse"}
# 分类手动 softmax → 报错
bad_cls = "criterion = nn.CrossEntropyLoss()\nout = torch.softmax(model(x), dim=1)\ny = y.long()"
check("抓出分类手动 softmax", any("softmax" in x for x in _check_loss_output_match(bad_cls, plan_cls)))
# 分类用 BCELoss → 禁止
check("禁用 BCELoss", any("BCELoss" in x for x in _check_loss_output_match("nn.BCELoss()", plan_cls)))
# 分类标签非 int64 → 提示
bad_label = "criterion = nn.CrossEntropyLoss()\nyt = torch.tensor(y, dtype=torch.float32)"
check("抓出分类标签非 int64", any("int64" in x for x in _check_loss_output_match(bad_label, plan_cls)))
# 正确分类
good_cls = "criterion = nn.CrossEntropyLoss()\nyt = torch.tensor(y, dtype=torch.int64)"
check("正确分类不报配套", _check_loss_output_match(good_cls, plan_cls) == [])
# 回归误用 CrossEntropy
check("抓出回归误用 CrossEntropy",
      any("CrossEntropy" in x for x in _check_loss_output_match("nn.CrossEntropyLoss()", plan_reg)))
# 正确回归
good_reg = "criterion = nn.MSELoss()"
check("正确回归不报配套", _check_loss_output_match(good_reg, plan_reg) == [])

print("\n== 训练逻辑完整性 ==")
incomplete = "out = model(x)\nloss = criterion(out, y)"
issues = _check_training_logic(incomplete)
check("抓出缺 zero_grad", any("zero_grad" in x for x in issues))
check("抓出缺 backward", any("backward" in x for x in issues))
check("抓出缺 eval", any("eval" in x for x in issues))
check("抓出缺最优权重机制", any("最优权重" in x for x in issues))
check("抓出缺 torch.save", any("torch.save" in x for x in issues))

complete = ("import copy\nfrom sklearn.metrics import f1_score\n"
            "model.train()\noptimizer.zero_grad()\nloss.backward()\noptimizer.step()\n"
            "model.eval()\nbest=copy.deepcopy(model.state_dict())\nmodel.load_state_dict(best)\n"
            "torch.save(model.state_dict(),'m.pth')")
check("完整训练代码不报逻辑", _check_training_logic(complete) == [])

print("\n== 类别编码检测 ==")
check("有类别特征未编码→报",
      _check_categorical_encoded("X = df.values", ["region"]) != [])
check("有类别特征已编码→不报",
      _check_categorical_encoded("df = pd.get_dummies(df, columns=['region'])", ["region"]) == [])
check("无类别特征→不报", _check_categorical_encoded("X = df.values", []) == [])

print("\n== 全模块导入 ==")
try:
    from v3.ann_agents.agents.inner_review import create_inner_review_node
    from v3.ann_agents.agents.sandbox_train import create_sandbox_train_node
    check("M3 工厂函数导入 OK", True)
except Exception as e:
    check(f"M3 工厂函数导入 OK ({e})", False)

print(f"\n{'='*40}\n结果: {_passed} PASS / {_failed} FAIL")
if _failed:
    raise SystemExit(1)
