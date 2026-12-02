# Data loading Skill

## Description
Load Excel data and print an overview.

## When to use
Use as the first analysis step to read the file and understand its structure.

## Examples

```python
# Load data
import pandas as pd
df = pd.read_excel('/home/daytona/data/input.xlsx')

# Data overview
print(f"Data shape: {df.shape}")
print(f"Columns: {df.columns.tolist()}")
print(f"\nData types:")
print(df.dtypes)
print(f"\nFirst 3 rows:")
print(df.head(3))
print(f"\nMissing-value counts:")
print(df.isnull().sum())
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Print shape, columns, and dtypes.
- Check for missing values.
- Do not perform calculations or analysis at this step.
- The DataFrame variable must be named df.
- Use actual column names from the data; do not guess.

## Output

- Print the data shape.
- Print all column names.
- Print data types.
- Print the first few rows.
- Print missing-value counts.
