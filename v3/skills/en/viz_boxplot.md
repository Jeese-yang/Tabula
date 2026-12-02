# Visualization Skill - Box/violin plots (viz_boxplot)

## Description
Generate a box plot or violin plot to show the distribution, median, and outliers of values across categories. Primary chart: **box plot** (`px.box`); alternative: violin plot (`px.violin`).

## When to use
Use to show a value column's **distribution** (median, interquartile range, outliers), especially for comparing distributions across categories and identifying outliers.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.
- **Do not write conditional checks such as `if categorical_cols` or `if numeric_cols`.**

## Design philosophy (adapted to Nature style)
- One chart, one finding: each chart must serve a clear analytical purpose, with a title that conveys the finding, such as "Differences in the distribution of XX".
- Consistent colors: use the fixed `_COLORS` palette rather than the default Plotly rainbow palette.
- Reduce clutter: use a white background, hide top/right grid lines, and retain only the necessary Y-axis grid lines.
- Highlight outliers: use `points='outliers'`, or `points='all'` when there are fewer than 100 observations.

## Column selection strategy (decide before generating code)

Select one value column (Y) and optionally one category column (X) **before generating code**, using these priorities:

1. **Value column (Y)**: amounts, quantities, or ratios. Prefer columns with a wide range and a meaningful distribution.
2. **Category column (X)**: an object/category column with cardinality in [2, 10], providing the grouping dimension.
3. **Fallback 1**: if no suitable category column exists, draw a single box plot without X-axis grouping.
4. **Fallback 2**: if category cardinality exceeds 10, retain the top 8 categories by frequency.
5. **Chart selection**: if there are at most 5 categories and more than 500 observations, use `px.violin` for more detail; otherwise use `px.box`.

**Identifiers cannot be the value column (Y)**: record numbers, identity numbers, card numbers, order numbers, and phone numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
Box plots and violin plots show the **distribution of raw values**. The quartiles of a collection of identifiers have no business meaning.
Identifiers are also unsuitable for the category column (X) unless cardinality is at most 30.

**Explicitly state the selected column names** in a comment at the beginning of the code:
```python
# Selected columns: value=<column_name>, category=<column_name|none>, chart_type=<box|violin>
```

## Examples

```python
# Selected columns: value=transaction_amount, category=retrieval_bank, chart_type=box
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Transaction amount distributions by bank")

# Keep the top 8 categories
top_cats = df['retrieval_bank'].value_counts().nlargest(8).index.tolist()
plot_df = df[df['retrieval_bank'].isin(top_cats)]

fig = px.box(
    plot_df,
    x='retrieval_bank',
    y='transaction_amount',
    color='retrieval_bank',
    title='Comparison of transaction amount distributions by bank (Top 8)',
    color_discrete_sequence=_COLORS,
    points='outliers',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=480,
    showlegend=False,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_boxplot: Generated a box plot comparing transaction amount distributions by bank")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.box()` or `px.violin()`.
- Use `color_discrete_sequence=_COLORS` for consistent colors.
- Include one `st.subheader()` heading.
- Set `plot_bgcolor="white"` and `xaxis=dict(showgrid=False)` to reduce clutter.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- If category cardinality exceeds 10, keep only the top 8.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not use conditional branches to select columns; the column names are determined during generation.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_boxplot: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a value or category column has already been used, **prefer a different column combination** to avoid repeating other viz fragments.
