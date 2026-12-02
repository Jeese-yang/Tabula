# 数据加载 Skill

## 描述
负责加载 Excel 数据并输出数据概览。

## 何时使用
分析的第一步，需要读取文件并了解数据结构。

## 参考案例

```python
# 加载数据
import pandas as pd
df = pd.read_excel('/home/daytona/data/input.xlsx')

# 数据概览
print(f"数据形状: {df.shape}")
print(f"列名: {df.columns.tolist()}")
print(f"\n数据类型:")
print(df.dtypes)
print(f"\n前3行:")
print(df.head(3))
print(f"\n缺失值统计:")
print(df.isnull().sum())
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 必须打印 shape、columns、dtypes
- 必须检查缺失值
- 不要在这一步做任何计算或分析
- 变量名必须是 df
- 列名必须使用真实数据中的列名，不要猜测

## 输出要求

- 打印数据形状
- 打印所有列名
- 打印数据类型
- 打印前几行数据
- 打印缺失值统计
