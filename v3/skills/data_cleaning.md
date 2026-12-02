# 数据清洗 Skill

## 描述
负责数据清洗和类型转换，处理缺失值、异常值、数据类型转换等。

## 何时使用
数据加载后，发现有缺失值、类型错误、格式不统一时使用。

## 参考案例

```python
# 时间列转换（如果有时间相关列）
time_columns = [col for col in df.columns if '时间' in col or '日期' in col]
for col in time_columns:
    if col in df.columns:
        df[col] = pd.to_datetime(df[col], errors='coerce')
        # 如果需要提取日期
        if '时间' in col:
            date_col = col.replace('时间', '日期')
            df[date_col] = df[col].dt.date

# 填充缺失值（根据实际情况）
for col in df.columns:
    if df[col].isnull().sum() > 0:
        if df[col].dtype == 'object':
            df[col].fillna('未知', inplace=True)
        elif pd.api.types.is_numeric_dtype(df[col]):
            df[col].fillna(0, inplace=True)

# 去重
original_count = len(df)
df.drop_duplicates(inplace=True)
print(f"去重前: {original_count} 行")
print(f"去重后: {len(df)} 行")
print(f"删除了 {original_count - len(df)} 条重复记录")

# 最终数据概览
print(f"\n清洗后数据形状: {df.shape}")
print(f"清洗后缺失值总数: {df.isnull().sum().sum()}")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- 时间转换必须用 `errors='coerce'`
- 必须打印清洗前后的数据量对比
- 列名必须来自真实数据，不要猜测
- 操作 df 变量，不要创建新的 DataFrame 变量
- 填充缺失值时要根据数据类型选择合适的策略

## 输出要求

- 打印清洗前后的行数对比
- 打印去重删除的记录数
- 打印清洗后的缺失值统计
- 说明进行了哪些清洗操作
