# Visualization Skill - Relationships among dimensions (viz_correlation)

## Description
Generate a single chart showing relationships among dimensions. Primary chart: a **correlation heatmap**.

## When to use
Use as the fourth viz substage after dashboard layout. Show correlations among value columns or the relationship between two numeric variables.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the approach before writing code, then generate the chart directly.

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey "Relationships among XX".
- Meaningful colors: retain the `RdBu_r` diverging scale for the heatmap, with positive correlations in blue and negative correlations in red.
- Reduce clutter: use a white scatter-plot background and low opacity (0.6) to reduce overplotting.
- Consistent colors: use the `_COLORS` palette for scatter-plot groups.

## Column selection strategy (decide before generating code)

**Key rule: correlation heatmaps may use only numeric columns. Identity numbers, IP addresses, MAC addresses, serial numbers, bank names, remarks, and summaries are not value columns merely because their names look numeric. Determine numeric types strictly from `df.dtypes`.**

**Identifiers such as record numbers, identity numbers, and card numbers must also be excluded**, even with int64 dtype: an all-digit identity number can load as int64 and be selected by `select_dtypes`, but still does not belong in a correlation matrix.
Correlation coefficients between identifiers have no business meaning. After selecting numeric columns, remove columns whose names indicate record numbers, identity numbers, card numbers, document numbers, or IDs.

Select the approach **before generating code**, using the following priorities:

1. **Preferred approach (heatmap)**: if at least 3 columns remain after `df.select_dtypes(include='number')`, compute correlations and draw a heatmap. **Use only the select_dtypes result**; do not manually enter column names.
2. **Fallback 1 (scatter plot)**: if select_dtypes('number') yields exactly 2 columns, use `px.scatter()` to show their relationship, colored by a category column.
3. **Fallback 2 (grouped stacked bars)**: if there are fewer than 2 value columns, choose 2 category columns, each with cardinality at most 10, cross-tabulate counts, and draw stacked bars.
4. **Fallback 3 (count bars)**: if no suitable combination exists, choose one category column, compute value_counts, and draw a bar chart.

**Use `df.select_dtypes(include='number')` in code to obtain value columns dynamically.** Do not manually list column names: that can cause the LLM to treat identity numbers, IP addresses, or bank names as numeric and crash.

**Explicitly state the selected approach** in a comment at the beginning of the code:
```python
# Selected plan: <heatmap/scatter/stacked bars/count bars>
```

Then generate the code directly. **Do not use runtime `if` statements to check whether columns exist.**

## Examples (heatmap — select_dtypes required)

```python
# Selected plan: heatmap
st.subheader("Correlations among value columns")

# Select numeric columns automatically with select_dtypes; do not enter names manually
numeric_df = df.select_dtypes(include='number')
# Exclude all-null columns and columns with only one distinct non-null value (correlation is undefined)
numeric_df = numeric_df.loc[:, numeric_df.nunique() > 1]
corr = numeric_df.corr()

fig = px.imshow(
    corr,
    text_auto='.2f',
    title='Correlation heatmap of value columns',
    color_continuous_scale='RdBu_r',
    zmin=-1,
    zmax=1,
    aspect='auto',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print(f"viz_correlation: Generated a correlation heatmap ({corr.shape[0]} value columns)")
```

## Examples (scatter plot fallback)

```python
# Selected plan: scatter (transaction_amount vs transaction_balance, colored by payment_direction)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Transaction amount vs transaction balance")

fig = px.scatter(
    df,
    x='transaction_amount',
    y='transaction_balance',
    color='payment_direction',
    title='Relationship between transaction amount and balance',
    opacity=0.6,
    color_discrete_sequence=_COLORS,
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_correlation: Generated a scatter plot (amount vs balance)")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- For a heatmap, **use `df.select_dtypes(include='number')`** to select columns automatically; manually entered column names are prohibited.
- Retain the semantically specified diverging scale `color_continuous_scale='RdBu_r'` for heatmaps.
- Scatter plots must use `color_discrete_sequence=_COLORS` and `opacity=0.6`.
- Do not treat identity numbers, IP addresses, serial numbers, bank names, remarks, or summaries as value columns.
- Use one of `px.imshow()` / `px.scatter()` / `px.bar()` according to the selected approach.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Set `plot_bgcolor="white"` to reduce clutter.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not write runtime conditional branches.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_correlation: ...")`.

## Context awareness
This is the last of the four viz fragments. If the context lists previously used columns, prefer unused columns for relationship analysis.
