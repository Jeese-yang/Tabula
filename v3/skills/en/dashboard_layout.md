# Dashboard layout Skill

## Description
Generate the Streamlit dashboard's **page title, sidebar filters, and sidebar KPI metric cards**. This fragment must not produce charts; subsequent viz_* fragments handle them.

## When to use
Build the overall dashboard framework after statistical analysis and before any viz_* charts.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded and cleaned.
- Assume `import pandas as pd` has already been imported.
- **Do not generate charts such as `st.plotly_chart` / `st.altair_chart` / `st.line_chart` in this fragment.** Subsequent viz_* fragments handle charts.
- `st.sidebar.metric` is allowed for KPI cards; KPIs do not count as charts.

## Examples

```python
# ===== Page title =====
st.title("Data analysis dashboard")
st.markdown("---")

# ===== Sidebar filters =====
st.sidebar.header("Data filters")

# Category filters: object columns with at most 30 unique values, up to the first 3
categorical_cols = df.select_dtypes(include=['object']).columns.tolist()
filter_count = 0
for col in categorical_cols:
    if filter_count >= 3:
        break
    options = df[col].dropna().unique().tolist()
    if 1 < len(options) <= 30:
        selected = st.sidebar.multiselect(
            f"Select {col}",
            options=options,
            default=options,
        )
        df = df[df[col].isin(selected)]
        filter_count += 1

# Date range filter, if a date column exists
date_cols = df.select_dtypes(include=['datetime64']).columns.tolist()
if not date_cols and 'transaction_time' in df.columns:
    try:
        df['transaction_time_dt'] = pd.to_datetime(df['transaction_time'])
        date_cols = ['transaction_time_dt']
    except Exception:
        pass

if date_cols:
    date_col = date_cols[0]
    min_date = df[date_col].min()
    max_date = df[date_col].max()
    if pd.notna(min_date) and pd.notna(max_date):
        date_range = st.sidebar.date_input(
            "Date range",
            value=[min_date, max_date],
            min_value=min_date,
            max_value=max_date,
        )
        if len(date_range) == 2:
            df = df[(df[date_col] >= pd.Timestamp(date_range[0])) &
                    (df[date_col] <= pd.Timestamp(date_range[1]))]

# Show the filtered row count
st.sidebar.markdown(f"**Filtered rows:** {len(df)} rows")

# ===== Sidebar KPI cards, below filters in a 2x2 grid =====
st.sidebar.markdown("---")
st.sidebar.subheader("Key KPIs")

# Narrow sidebar: abbreviate large values with _short as "1.2 x10k / 3.4 x100M"; labels at most 6 characters
def _short(v):
    if pd.isna(v):
        return "-"
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:.2f} x100M"
    if a >= 1e4:
        return f"{v / 1e4:.2f} x10k"
    return f"{v:,.2f}" if v != int(v) else f"{int(v):,}"

_kpi_row1 = st.sidebar.columns(2)
_kpi_row1[0].metric("Rows", _short(len(df)))
if 'transaction_amount' in df.columns:
    _kpi_row1[1].metric("Total", _short(df['transaction_amount'].sum()))

_kpi_row2 = st.sidebar.columns(2)
if 'transaction_amount' in df.columns:
    _kpi_row2[0].metric("Mean", _short(df['transaction_amount'].mean()))
if 'transaction_balance' in df.columns:
    _kpi_row2[1].metric("Bal.", _short(df['transaction_balance'].sum()))

print("dashboard_layout: Generated page title, sidebar filters, and sidebar KPI cards (2x2 grid)")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Include a page title with `st.title()`.
- Include `st.sidebar.subheader("Key KPIs")` and KPI cards laid out using at least two `st.sidebar.columns(2)` calls.
- Abbreviate KPI values with `_short()` using 10k / 100M units. Keep labels to at most 6 characters: two sidebar columns are narrow, and long labels can be truncated to "1,...".
- Do not add emoji or icons to titles or subheadings; assembly also strips them.
- Place KPI cards after the sidebar filters in a 2x2 grid using `st.sidebar.columns(2)`.
- Include `st.sidebar.multiselect()` category filters, automatically selecting columns with at most 30 unique values.
- If datetime columns exist, include `st.sidebar.date_input()` date filtering.
- **Do not** call any chart functions, including `st.plotly_chart` / `st.altair_chart` / `st.line_chart` / `st.bar_chart` / `st.area_chart`.
- Do not `import altair as alt`; subsequent viz_* fragments handle all charts.
- Do not call `st.set_page_config()`.
- Pass the filtered df to subsequent viz_* fragments.
- Use actual column names; do not guess.
- End the code with a confirmation message using `print("dashboard_layout: ...")`.

## Output

- Print a confirmation explaining which filters and KPIs were generated.
