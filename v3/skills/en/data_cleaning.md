# Data cleaning Skill

## Description
Clean data and convert types, handling missing values, outliers, and data-type conversions.

## When to use
Use after loading when missing values, incorrect types, or inconsistent formats are found.

## Examples

```python
# Convert time columns, if present
time_columns = [col for col in df.columns if 'time' in col or 'date' in col]
for col in time_columns:
    if col in df.columns:
        df[col] = pd.to_datetime(df[col], errors='coerce')
        # Extract the date if needed
        if 'time' in col:
            date_col = col.replace('time', 'date')
            df[date_col] = df[col].dt.date

# Fill missing values as appropriate for the data
for col in df.columns:
    if df[col].isnull().sum() > 0:
        if df[col].dtype == 'object':
            df[col].fillna('Unknown', inplace=True)
        elif pd.api.types.is_numeric_dtype(df[col]):
            df[col].fillna(0, inplace=True)

# Remove duplicates
original_count = len(df)
df.drop_duplicates(inplace=True)
print(f"Before deduplication: {original_count} rows")
print(f"After deduplication: {len(df)} rows")
print(f"Removed {original_count - len(df)} duplicate records")

# Final data overview
print(f"\nData shape after cleaning: {df.shape}")
print(f"Total missing values after cleaning: {df.isnull().sum().sum()}")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Use `errors='coerce'` for datetime conversion.
- Print the data volume before and after cleaning.
- Use actual column names from the data; do not guess.
- Operate on df; do not create a new DataFrame variable.
- Choose a missing-value filling strategy appropriate to each data type.

## Output

- Print row counts before and after cleaning.
- Print the number of duplicate records removed.
- Print missing-value counts after cleaning.
- Explain which cleaning operations were performed.
