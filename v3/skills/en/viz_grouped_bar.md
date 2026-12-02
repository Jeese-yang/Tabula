# Visualization Skill - Grouped/stacked bars (viz_grouped_bar)

## Description
Generate grouped or stacked bar charts to compare values across two category dimensions. Primary chart: **grouped bars** (`barmode='group'`); alternative: stacked bars (`barmode='stack'`).

## When to use
Use to compare the cross-relationship between **two category dimensions**, such as transaction amounts by bank and payment direction, or performance by department and quarter.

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
- Prefer direct labels over legends: consider text_auto to label values directly when there are at most 4 groups.

## Column selection strategy (decide before generating code)

Select one primary category column (X), one grouping category column (color), and one value column (Y) **before generating code**, using these priorities:

1. **Primary category column (X)**: an object/category column with cardinality (unique count) in [2, 15]. Prefer clear business meaning, such as "retrieval_bank", "department", or "region".
2. **Grouping category column (color)**: another object/category column with cardinality in [2, 8]. Prefer a dimension orthogonal to X, such as "payment_direction", "quarter", or "type".
3. **Value column (Y)**: an amount or quantity column, such as "transaction_amount" or "sales".
4. **Fallback**: if the primary category cardinality exceeds 15, groupby and keep the top 10 before plotting.
5. **barmode selection**: at most 4 groups and at most 10 primary categories -> `'group'`; otherwise -> `'stack'`.

**Restrictions on identifier columns**: record numbers, identity numbers, card numbers, order numbers, and phone numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
- Primary category column (X) / grouping column (color): identifiers may be used only when cardinality is at most 30. Thousands of order numbers would turn the chart into densely packed stripes.
- Value column (Y): use **counts only**, such as customer IDs per region and channel. **Do not sum or average identifiers.**

**Explicitly state the selected column names** in a comment at the beginning of the code:
```python
# Selected columns: category=<column_name>, group=<column_name>, value=<column_name>, barmode=<group|stack>
```

## Examples

```python
# Selected columns: category=retrieval_bank, group=payment_direction, value=transaction_amount, barmode=group
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Transaction amount by bank and payment direction")

agg_df = df.groupby(['retrieval_bank', 'payment_direction'])['transaction_amount'].sum().reset_index()
# Keep the top 10 primary categories
top_cats = df.groupby('retrieval_bank')['transaction_amount'].sum().nlargest(10).index.tolist()
agg_df = agg_df[agg_df['retrieval_bank'].isin(top_cats)]

fig = px.bar(
    agg_df,
    x='retrieval_bank',
    y='transaction_amount',
    color='payment_direction',
    barmode='group',
    title='Transaction amount by bank and payment direction (Top 10)',
    color_discrete_sequence=_COLORS,
    text_auto='.2s',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False, categoryorder='total descending'),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=480,
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
)
st.plotly_chart(fig, use_container_width=True)

print("viz_grouped_bar: Generated grouped bars of transaction amount by bank and payment direction")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.bar()` with `color=<grouping_column>` and either `barmode='group'` or `barmode='stack'`.
- Use `color_discrete_sequence=_COLORS` for consistent colors.
- Include one `st.subheader()` heading.
- Set `plot_bgcolor="white"` and `xaxis=dict(showgrid=False)` to reduce clutter.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- If primary category cardinality exceeds 15, truncate to the top 10 / top 15.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not use conditional branches to select columns; the column names are determined during generation.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_grouped_bar: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a category column has already been used, **prefer different columns** to avoid repetition. If the primary category matches viz_category, choose a different grouping dimension or aggregation method.
