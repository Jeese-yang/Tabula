# CatBoost 分类训练 Skill

## 描述

在 `binary_cls` 或 `multi_cls` 任务中训练原生类别模型。类别列由 `cat_features` 按列名传入，标签沿用工作簿中的原值。

## 何时使用

Ming 选中 CatBoost 分类训练 Skill 后，生成本轮的拟合函数。公共训练入口负责读取工作簿、切分、评估和交付，函数接收已经切好的数据。

## 参考案例

```python
def fit_model(params, X_train, y_train, X_val, y_val, cat_features):
    from catboost import CatBoostClassifier

    model = CatBoostClassifier(**params)
    model.fit(X_train, y_train, cat_features=cat_features,
              eval_set=(X_val, y_val), early_stopping_rounds=25)
    return model
```

## 约束条件

- 输出语言：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 固定种子按标签分层切分。沿用 `params` 中按 PLAN 转换的类别权重；二分类和多分类均由训练标签确定类别顺序。
- 原样传递 `params`。树深、迭代上限、学习率、L2 正则与随机种子来自本轮 PLAN。CPU 设置和写入 CBM 的特征元数据由训练入口提供。
- 训练与预测共用原始特征处理。类别缺失值有独立表示，类别交叉产生的新列也在 `cat_features` 中。保留列名、列序和数值缺失值。
- 只在训练集上拟合，以验证集作 `eval_set` 早停。最终交付时才评估留出的测试集。
- 展示说明使用中文。保留原始列名、标签值、文件名和接口标识符。

## 输出要求

仅输出示例签名的 Python 函数，返回已拟合的 `CatBoostClassifier`。公共入口保存 `model.cbm`、`metrics.json`、特征清单、切分记录、验证样本及损失曲线。按 PLAN 的 `primary_metric` 比较验证集上的 `f1_macro`、`recall_macro` 或 `accuracy`。混淆矩阵的行是真值、列是预测值，顺序与 `model.classes_` 一致。公共入口按相同顺序保存验证概率，供 CBM 重载后逐行核对。
