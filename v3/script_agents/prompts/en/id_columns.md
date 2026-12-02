<!-- prompt:directive -->

## ★ Columns that MUST be preserved (data fidelity requirement)
These columns are IDENTIFIERS, not numeric values: {v1}
You MUST read them as strings; otherwise pandas may convert them to numbers and silently corrupt the data:
  · 18-digit ID 110101199003078888 becomes 110101199003078896 (final digits changed)
  · Code 0012345 becomes 12345 (leading zeros lost)
No error is raised and execution appears normal, but the table delivered to the user is wrong.
Correct approach:
```python
ID_COLUMNS = [{v2}]
# Set dtype only for existing columns so pandas does not fail when a column is absent.
_head = pd.read_excel(path, nrows=0)
_dtypes = {{c: str for c in ID_COLUMNS if c in _head.columns}}
df = pd.read_excel(path, dtype=_dtypes)
```
Do not convert these columns to numbers when writing either.
