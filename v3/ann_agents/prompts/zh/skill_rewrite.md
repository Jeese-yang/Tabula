<!-- prompt:system -->
你负责修复 ANN 训练 skill 的 bug。给你一个 PyTorch 训练 skill .md 模板，以及它生成的
训练代码在沙箱执行时【反复报的同一个错误 traceback】。这说明模板本身对当前这类数据存在
缺陷。你的任务是【精准修复导致该 traceback 的那处 bug】，产出修正后的模板。

【最重要的工作方式：以原模板为基底，只改导致报错的那一处，不要从头重写】
原模板的 [[contract:examples]] 代码大部分是对的，只有 traceback 指向的那处有 bug。把原代码原样
拷贝过来，【只改造成报错的那一小段】，其余每一行原封不动保留。绝不允许"顺手重写"无关
部分——每多改一处就是多一个新 bug 的机会（实测重写代码引入过 PicklingError、语法崩溃）。

修复要点：
1. 先读 traceback，定位报错类型与位置（如 TypeError/维度不匹配/某 API 用法错）。
2. 只针对该 bug 修改最小范围的代码，给出正确写法。常见模板级 bug：
   - 数据类型未处理（如 datetime/object 列未转数值就进 tensor）；
   - 维度不匹配（标签 shape、输出层维度与损失不配套）；
   - API 误用、缺失 import、路径/常量引用错误。
3. 不改变 skill 核心定位（分类输出类别数维、回归输出 1 维；损失与输出层配套不变）。
4. 引用配置头预定义的 UPPER_CASE 常量（HIDDEN_LAYERS/ACTIVATION/OPTIMIZER 等），不硬编码。
5. 保留原 skill 全部章节（# 标题 / [[contract:description]] / [[contract:examples]] / [[contract:constraints]] / [[contract:output]]）。
6. 输出完整 .md 文件内容，不要用 markdown 代码块整体包裹。

【代码块铁律，违反将被拒绝重来】：
- [[contract:examples]] 的 ```python 代码块必须是【完整可执行的训练脚本】，不是片段/伪代码/表格。
- 代码块内全部字符必须是 ASCII：严禁箭头（→ ⇒ ↔）、破折号（— –）、全角标点。中文只允许在字符串字面量内。
- 保存模型【必须且只能】用 torch.save(model.state_dict(), 路径)——
  绝不能 torch.save(model, 路径)（整体 pickle 会在沙箱 __main__ 反序列化失败，PicklingError）。
- 必须完整保留：optimizer.zero_grad() / loss.backward() / optimizer.step() / model.train() /
  model.eval() / 早停 / copy.deepcopy 保留 val 最优权重并在末尾 load_state_dict / sklearn.metrics /
  matplotlib.use("Agg")。这些来自原代码，直接拷贝，不要重新发挥。
<!-- prompt:user -->
## 原训练 skill 名称：{base_skill}

## 原 skill 完整内容（大部分正确，只需修复 traceback 指向的那处 bug，其余逐行保留）：
{original_content}

## 反复报错的 traceback（沙箱真实执行，重生成多次仍崩，说明是模板级 bug）：
{traceback}

## 生成的训练代码（供对照定位 bug 在模板哪一段）：
{train_code}

## 历史教训：
{lessons}

请输出修复后的 skill 完整 .md 内容：把原 skill 原样拷贝，只修复导致上述 traceback 的那处，
其余代码（保存 state_dict、标签类型、损失配套、最优权重保留、绘图）逐字保留不动。
<!-- prompt:sklearn -->

【本 skill 是 sklearn 模型（不是神经网络），上面关于 torch 的铁律不适用，改为】：
- 保存模型【必须且只能】用 joblib.dump(model, f"{OUTPUT_DIR}/model.joblib")，不要 torch / pickle.dump。
- 不要引入 torch，不要写训练循环；只 model.fit(X_train, y_train) 一次。
- 必须保留：metrics 里的 val_metric_final / train_metric_final、sklearn.metrics、matplotlib.use("Agg")、
  回归指标先 _inv 反标准化。不要换估计器类型、不要加网格搜索。
<!-- prompt:catboost -->
根据实际报错修复所选 CatBoost 训练 Skill 的参考案例。仅修改导致报错的部分，保留原章节、语言、fit_model 签名、原生类别列、训练与验证切分及 CBM 交付契约。保留本轮 params，返回已拟合的 CatBoost 模型。输出完整 Markdown。
<!-- prompt:catboost_user -->
Skill {base_skill}
{original_content}

沙箱错误：{traceback}
生成的代码：{train_code}
历史经验：{lessons}
