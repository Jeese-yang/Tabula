# Visualization Skill - Treemap/sunburst (viz_treemap)

## Description
Generate a treemap or sunburst chart showing proportions in hierarchical categories. Primary chart: **treemap** (`px.treemap`); alternative: sunburst (`px.sunburst`).

## When to use
Use when the data has **2-3 hierarchical category dimensions** and the proportions at each level matter, such as sales by region -> city -> store or amounts by bank -> account type -> transaction status. It conveys more hierarchical information than a pie chart.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.
- **Do not write conditional checks such as `if categorical_cols` or `if numeric_cols`.**

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey "Hierarchical composition of XX".
- Consistent colors: map value magnitude with `[[0, '#8BCF8B'], [0.5, '#3775BA'], [1, '#0F4D92']]`.
- Reduce clutter: keep the chart clean and avoid excessive borders or decorations.
- Clear hierarchy: order path from broad to detailed so readers can move from the overall structure to finer levels.

## Column selection strategy (decide before generating code)

Select 2-3 category columns (path) and one value column (values) **before generating code**, using these priorities:

1. **Hierarchical category columns (path)**: choose 2-3 object/category columns from broad to detailed, such as region -> city. Prefer combinations whose cardinality increases at deeper levels.
2. **Value column (values)**: an amount or quantity that measures area and share.
3. **Fallback 1**: with only one category column, use a single-level treemap after groupby.
4. **Fallback 2**: if any level's cardinality exceeds 50, first retain that level's top 20.
5. **Chart selection**: if there are 2 levels and fewer than 30 leaves, use `px.sunburst` for compactness; otherwise use `px.treemap`.

**Identifiers are unsuitable hierarchy levels**: record numbers, identity numbers, card numbers, and order numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
- Hierarchy columns (path): each identifier would create its own cell, producing hundreds or thousands of equal-sized boxes without a useful hierarchy. Consider identifiers only when cardinality is at most 30.
- Value column (values): use **counts only**, such as order IDs per region. **Do not sum identifiers**, which would distort area according to identifier magnitude.

**Explicitly state the selected column names** in a comment at the beginning of the code:
```python
# Selected columns: hierarchy=[<column1>, <column2>], value=<column_name>, chart_type=<treemap|sunburst>
```

## Examples

```python
# Selected columns: hierarchy=[retrieval_bank, payment_direction], value=transaction_amount, chart_type=treemap
st.subheader("Hierarchical transaction amount shares by bank and payment direction")

agg_df = df.groupby(['retrieval_bank', 'payment_direction'])['transaction_amount'].sum().reset_index()
# Remove small entries (share < 1%) to avoid fragmentation
total = agg_df['transaction_amount'].sum()
agg_df = agg_df[agg_df['transaction_amount'] >= total * 0.01]

fig = px.treemap(
    agg_df,
    path=['retrieval_bank', 'payment_direction'],
    values='transaction_amount',
    color='transaction_amount',
    color_continuous_scale=[[0, '#8BCF8B'], [0.5, '#3775BA'], [1, '#0F4D92']],
    title='Hierarchical transaction amount shares by bank and payment direction',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=520,
    margin=dict(t=48, b=10, l=10, r=10),
)
fig.update_traces(
    textinfo="label+percent parent",
    textfont_size=12,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_treemap: Generated a treemap of transaction amount shares by bank and payment direction")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.treemap()` or `px.sunburst()`.
- Specify `path=[...]` with at least 2 levels and `values=<value_column>`.
- Use the Nature-style continuous color scale rather than the default Plotly rainbow palette.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not use conditional branches to select columns; the column names are determined during generation.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_treemap: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that some category columns have already been used, **prefer a different hierarchy combination** to offer a new view of composition.
