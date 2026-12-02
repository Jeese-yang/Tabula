# 统计分析 Skill

## 描述
负责分组统计和聚合分析，进行交叉分析、趋势分析等。

## 何时使用
数据清洗完成后，需要做分组统计、交叉分析、趋势分析时使用。

## 参考案例

```python
# 识别关键字段（根据实际列名）
# 通常包含：ID、姓名、日期、分类等字段

# 示例1：按分类字段统计
categorical_cols = [col for col in df.columns if df[col].dtype == 'object' and df[col].nunique() < 50]
if categorical_cols:
    main_cat = categorical_cols[0]
    cat_stats = df.groupby(main_cat).agg(
        记录数=('index' if 'index' in df.columns else df.columns[0], 'count'),
        唯一值数=(df.columns[0], 'nunique')
    ).reset_index()
    print(f"\n按 {main_cat} 统计:")
    print(cat_stats.head(10))

# 示例2：按多个维度统计（如果有ID和姓名）
id_cols = [col for col in df.columns if 'id' in col.lower() or '编号' in col]
name_cols = [col for col in df.columns if '姓名' in col or 'name' in col.lower()]

if id_cols and name_cols:
    group_cols = [id_cols[0], name_cols[0]]
    stats = df.groupby(group_cols).agg(
        记录总数=(df.columns[0], 'count')
    ).reset_index()

    # 如果有日期列，统计唯一日期数
    date_cols = [col for col in df.columns if '日期' in col or 'date' in col.lower()]
    if date_cols:
        stats['唯一日期数'] = df.groupby(group_cols)[date_cols[0]].nunique().values

    print(f"\n统计结果:")
    print(stats.head(10))
    print(f"\n共统计了 {len(stats)} 条记录")

# 示例3：时间趋势分析（如果有日期列）
if date_cols:
    date_col = date_cols[0]
    daily_stats = df.groupby(date_col).size().reset_index(name='记录数')
    print(f"\n按日期统计:")
    print(daily_stats.head(10))
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- groupby 的列名必须来自真实数据的列名
- agg 的列名必须来自真实数据的列名
- 必须打印结果预览和统计数量
- 结果变量命名要有意义（如 employee_stats, daily_stats）
- 不要硬编码列名，要根据实际数据动态识别
- 统计前要检查列是否存在

## 输出要求

- 打印统计结果的前10行
- 打印统计的总记录数
- 说明统计的维度和指标
- 如果有多个统计维度，分别展示
