# Visualization Skill - Time trends (viz_trend)

## Description
Generate a single chart showing time trends. Primary chart: a **line chart** with markers.

## When to use
Use as the second viz substage after dashboard layout. Show a value's trend over time or an ordered sequence.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey trend direction, such as "Growth trend of XX" or "Fluctuations in XX".
- Consistent colors: use `#0F4D92` (dark blue) for the primary line and assign multiple lines from `_COLORS`.
- Reduce clutter: use a white background, hide top/right grid lines, and retain only light gray Y-axis reference lines.
- Clear markers: set `markers=True` to make data points visible, with line width 2.5.

## Column selection strategy (decide before generating code)

Select one time column and one value column **before generating code**, using these priorities:

1. **Preferred time column**: a datetime64 column, such as "transaction_time", "date", or "created_at".
2. **Preferred value column**: an amount or count column, such as "transaction_amount", "sales", or "quantity".
3. **Fallback 1**: if there is no datetime column but an object column can be parsed as dates (its name contains "date/time"), apply `pd.to_datetime(df[col], errors='coerce')` before aggregation.
4. **Fallback 2**: if there is no date column, use `df.index` for x and the **cumulative values** (`.cumsum()`) of the first value column for y to show a cumulative trend.

**Identifier columns may only be counted when used as values**: record numbers, identity numbers, card numbers, and order numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
In trend charts they may **only be counted**, for example new user IDs registered each day, using `.size()` or `.nunique()`.
**Do not sum or average them.** Adding order numbers produces a meaningless number.

**Explicitly state the selected column names and strategy** in a comment at the beginning of the code:
```python
# Selected columns: time=<column_name>, value=<column_name>, strategy=<preferred/fallback1/fallback2>
```

Then generate the code directly. **Do not use runtime `if` statements to check whether columns exist.**

## Examples

```python
# Selected columns: time=transaction_time, value=transaction_amount, strategy=preferred
st.subheader("Transaction amount over time")

df['_trend_date'] = pd.to_datetime(df['transaction_time'], errors='coerce').dt.date
daily = df.dropna(subset=['_trend_date']).groupby('_trend_date')['transaction_amount'].sum().reset_index()
daily.columns = ['date', 'transaction_amount']

fig = px.line(
    daily,
    x='date',
    y='transaction_amount',
    title='Daily transaction amount trend',
    markers=True,
)
fig.update_traces(line=dict(color='#0F4D92', width=2.5))
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=420,
    xaxis_title='date',
    yaxis_title='transaction_amount',
    hovermode='x unified',
)
st.plotly_chart(fig, use_container_width=True)

print("viz_trend: Generated a line chart of daily transaction amount")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.line()` with `markers=True` to generate a line chart.
- The primary line must be `#0F4D92` (dark blue), width 2.5.
- Set `plot_bgcolor="white"` and `xaxis=dict(showgrid=False)` to reduce clutter.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not write runtime conditional branches; **write the code directly** for the selected strategy.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_trend: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a value column has already been used, **prefer a different value column** to avoid repetition.
