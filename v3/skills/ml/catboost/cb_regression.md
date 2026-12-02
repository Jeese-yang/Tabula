# CatBoost 回归训练 Skill

## 描述

在 `regression` 任务中预测连续数值。以原始量纲训练和预测，用固定验证集的 R² 比较各轮。

## 何时使用

Ming 选中 CatBoost 回归训练 Skill 后，生成本轮的拟合函数。公共训练入口负责读取工作簿、切分、评估和交付，函数接收已经切好的数据。

## 参考案例

```python
def fit_model(params, X_train, y_train, X_val, y_val, cat_features):
    from catboost import CatBoostRegressor

    model = CatBoostRegressor(**params)
    model.fit(X_train, y_train, cat_features=cat_features,
              eval_set=(X_val, y_val), early_stopping_rounds=25)
    return model
```

## 约束条件

- 输出语言：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 沿用固定种子的回归切分。保留原始连续标签，类别型输入特征仍通过 `cat_features` 传入。回归参数不含类别权重。
- 原样传递 `params`。树深、迭代上限、学习率、L2 正则与随机种子来自本轮 PLAN。CPU 设置和写入 CBM 的特征元数据由训练入口提供。
- 训练与预测共用原始特征处理。类别缺失值有独立表示，类别交叉产生的新列也在 `cat_features` 中。保留列名、列序和数值缺失值。
- 只在训练集上拟合，以验证集作 `eval_set` 早停。最终交付时才评估留出的测试集。
- 展示说明使用中文。保留原始列名、标签值、文件名和接口标识符。

## 输出要求

仅输出示例签名的 Python 函数，返回已拟合的 `CatBoostRegressor`。公共入口保存 `model.cbm`、`metrics.json`、特征清单、切分记录、验证样本及损失曲线。按验证 R² 比较各轮，负值也要保留。损失曲线用于解释训练过程。公共入口保存与验证原始行对应的预测，供 CBM 重载后按原量纲复算。
