# Visualization Skill - Category comparison (viz_category)

## Description
Generate a single chart comparing categories. Primary chart: a **horizontal bar chart**, sorted by top N.

## When to use
Use as the first viz substage after dashboard layout. Compare aggregated values across categories within a category column.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.
- **Do not write conditional checks such as `if categorical_cols` or `if numeric_cols`.**

## Design philosophy (adapted to Nature style)
- One chart, one finding: each chart must serve a clear analytical purpose, with a title that conveys the direction of the finding.
- Consistent colors: use the fixed `_COLORS` palette rather than the default Plotly rainbow palette.
- Reduce clutter: use a white background, hide top/right grid lines, and retain only the necessary Y-axis grid lines.
- Prefer direct labels over legends: annotate bar values with `text_auto` and hide redundant legends.

## Column selection strategy (decide before generating code)

Select one category column and one value column **before generating code**, using these priorities:

1. **Preferred category column**: an object/category column with cardinality (unique count) in [2, 30]. Prefer clear business meaning, such as "retrieval_bank", "payment_direction", "department", or "type".
2. **Preferred value column**: amounts or quantities, such as "transaction_amount", "sales", or "quantity". Prefer a wide value range and meaningful aggregation.
3. **Fallback 1**: if every category column has cardinality above 30, choose the one with the lowest cardinality, then keep the top 15.
4. **Fallback 2**: if no value columns exist, use `df.groupby(cat_col).size()` as the count measure.

**Restrictions on identifier columns**: record numbers, identity numbers, card numbers, order numbers, and phone numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
- As a category column, use only when cardinality is at most 30, such as a product code with 8 values. Thousands of order numbers would produce thousands of bars, and the top 15 would merely be arbitrary identifiers.
- As a value column, use **counts only** (`.size()` / `.nunique()`), such as customer IDs per region. **Do not sum or average identifiers.**

**Explicitly state the selected column names** in a comment at the beginning of the code:
```python
# Selected columns: category=<column_name>, value=<column_name>, strategy=<preferred/fallback1/fallback2>
```

Then generate code directly using those two column names. **Do not check column existence at runtime.**

## Examples

```python
# Selected columns: category=retrieval_bank, value=transaction_amount, strategy=preferred
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Transaction amount by retrieval bank")

stats_df = df.groupby('retrieval_bank')['transaction_amount'].sum().reset_index()
stats_df = stats_df.nlargest(15, 'transaction_amount').sort_values('transaction_amount', ascending=True)

fig = px.bar(
    stats_df,
    x='transaction_amount',
    y='retrieval_bank',
    orientation='h',
    title='Transaction amount by retrieval bank (Top 15)',
    color='transaction_amount',
    color_continuous_scale=[[0, '#8BCF8B'], [1, '#0F4D92']],
    text_auto='.2s',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=False, categoryorder='total ascending'),
    showlegend=False,
    height=480,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_category: Generated a horizontal bar chart of transaction amount by retrieval bank")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.bar()` with `orientation='h'` for a horizontal bar chart, keeping the top 15.
- Use the Nature palette: `color_continuous_scale=[[0, '#8BCF8B'], [1, '#0F4D92']]` or `color_discrete_sequence=_COLORS`.
- Set `plot_bgcolor="white"` and `xaxis=dict(showgrid=False)` to reduce clutter.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not write branches such as `if categorical_cols` or `if numeric_cols`; the column names are determined during generation.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_category: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a category or value column has already been used, **prefer different columns** to avoid repeating other viz fragments.
