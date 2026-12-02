# Statistical analysis Skill

## Description
Perform grouped statistics and aggregation, including cross-analysis and trend analysis.

## When to use
Use after data cleaning when grouped statistics, cross-analysis, or trend analysis are needed.

## Examples

```python
# Identify key fields from the actual column names
# Typical fields include ID, name, date, and categories

# Example 1: summarize by category
categorical_cols = [col for col in df.columns if df[col].dtype == 'object' and df[col].nunique() < 50]
if categorical_cols:
    main_cat = categorical_cols[0]
    cat_stats = df.groupby(main_cat).agg(
        record_count=('index' if 'index' in df.columns else df.columns[0], 'count'),
        unique_count=(df.columns[0], 'nunique')
    ).reset_index()
    print(f"\nSummary by {main_cat}:")
    print(cat_stats.head(10))

# Example 2: summarize by multiple dimensions, if ID and name are present
id_cols = [col for col in df.columns if 'id' in col.lower() or 'number' in col]
name_cols = [col for col in df.columns if 'name' in col or 'name' in col.lower()]

if id_cols and name_cols:
    group_cols = [id_cols[0], name_cols[0]]
    stats = df.groupby(group_cols).agg(
        total_records=(df.columns[0], 'count')
    ).reset_index()

    # Count distinct dates if a date column exists
    date_cols = [col for col in df.columns if 'date' in col or 'date' in col.lower()]
    if date_cols:
        stats['unique_dates'] = df.groupby(group_cols)[date_cols[0]].nunique().values

    print(f"\nStatistical results:")
    print(stats.head(10))
    print(f"\nSummarized {len(stats)} records")

# Example 3: time trend analysis, if a date column exists
if date_cols:
    date_col = date_cols[0]
    daily_stats = df.groupby(date_col).size().reset_index(name='record_count')
    print(f"\nSummary by date:")
    print(daily_stats.head(10))
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- groupby column names must come from the actual data.
- agg column names must come from the actual data.
- Print a preview of results and the number of records summarized.
- Use meaningful result variable names, such as employee_stats or daily_stats.
- Do not hard-code column names; identify them dynamically from the data.
- Check that columns exist before computing statistics.

## Output

- Print the first 10 rows of the statistical results.
- Print the total number of records summarized.
- Explain the dimensions and measures used.
- Present each statistical dimension separately when there are several.
