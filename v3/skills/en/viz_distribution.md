# Visualization Skill - Distribution and proportions (viz_distribution)

## Description
Generate a single chart showing distribution or composition. Primary chart: a **pie chart** (top 10) or **box plot**.

## When to use
Use as the third viz substage after dashboard layout. Show a dimension's composition or a value column's distribution.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey "Composition of XX" or "Distribution of XX".
- Consistent colors: use `color_discrete_sequence=_COLORS` for pie charts and the primary color `#0F4D92` for box plots.
- Reduce clutter: use a donut chart with `hole=0.4` to reduce central visual density; use a white background without grid lines for box plots.
- Focus attention: keep the top 10 and combine the rest into "Other" to avoid fragmentation.

## Column selection strategy (decide before generating code)

Select the approach **before generating code**, using the following priorities:

1. **Preferred approach (pie chart)**: a category column with cardinality in [2, 10] plus one value column yields a composition pie chart.
2. **Fallback 1 (top-10 pie chart)**: for category cardinality in (10, 30], keep the top 10 and combine the rest into "Other".
3. **Fallback 2 (box plot)**: if there is no suitable category column and only value columns exist, use `px.box()` to show the first value column's distribution.
4. **Fallback 3 (histogram)**: if there is only one value column and no category column, use `px.histogram()` to show its distribution.

**Restrictions on identifier columns**: record numbers, identity numbers, card numbers, order numbers, and phone numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
- Box plots / histograms: **do not** use identifiers as value columns, since their distributions have no business meaning.
- Pie charts: identifiers may be categories only when cardinality is at most 30. In the value role, use **counts only**, such as identifiers per category, never sums.

**Explicitly state the selected approach and column names** in a comment at the beginning of the code:
```python
# Selected plan: <pie/top10 pie/box/histogram>, column=<column_name>
```

Then generate the code directly. **Do not use runtime `if` statements to check whether columns exist.**

## Examples (pie chart)

```python
# Selected plan: pie, category=payment_direction, value=transaction_amount
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Transaction amount share by payment direction")

pie_df = df.groupby('payment_direction')['transaction_amount'].sum().reset_index()
pie_df = pie_df.nlargest(10, 'transaction_amount')

fig = px.pie(
    pie_df,
    names='payment_direction',
    values='transaction_amount',
    title='Transaction amount share by payment direction',
    hole=0.4,
    color_discrete_sequence=_COLORS,
)
fig.update_traces(
    textposition='inside',
    textinfo='percent+label',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
    showlegend=True,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_distribution: Generated a pie chart of transaction amount share by payment direction")
```

## Examples (box plot fallback)

```python
# Selected plan: box, column=transaction_amount
st.subheader("Transaction amount distribution")

fig = px.box(
    df,
    y='transaction_amount',
    title='Transaction amount distribution (box plot)',
    points='outliers',
)
fig.update_traces(marker_color='#0F4D92')
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=420,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_distribution: Generated a box plot of transaction amount distribution")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use one of `px.pie()` / `px.box()` / `px.histogram()` according to the selected approach.
- Pie charts must use `color_discrete_sequence=_COLORS` for consistent colors.
- Box plots / histograms must set `plot_bgcolor="white"` to reduce clutter.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not write runtime conditional branches.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_distribution: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a category column has already been used in a pie or bar chart, **prefer a different column** or switch to the box-plot approach.
