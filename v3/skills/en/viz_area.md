# Visualization Skill - Area trends over time (viz_area)

## Description
Generate a single chart for time-based area trends. Primary chart: an **area chart** with a line, fill below the line, and markers.

## When to use
Use as the second viz substage after dashboard layout. Show the cumulative amount or overall scale of a value over time when both trend direction and magnitude matter.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey direction and scale, such as "Cumulative growth of XX" or "Changes in the scale of XX".
- Consistent colors: use the `#0F4D92` dark blue family for the line and fill, with the low-opacity fill `rgba(15,77,146,0.18)`.
- Reduce clutter: use a white background, hide top/right grid lines, and retain only light gray Y-axis reference lines.
- Clear markers: set `markers=True`, line width 2.5, and fill the area down to the y=0 baseline.

## Column selection strategy (decide before generating code)

Select one time column and one value column **before generating code**, using the following priorities:

1. **Preferred time column**: a datetime64 column, such as "transaction_time", "date", or "created_at".
2. **Preferred value column**: an amount or count, such as "transaction_amount", "transaction_balance", or "quantity".
3. **Fallback 1**: if there is no datetime column but an object column can be parsed as dates (its name contains "date/time"), apply `pd.to_datetime(df[col], errors='coerce')` before aggregation.
4. **Fallback 2**: if there is no date column, use `df.index` for x and the **cumulative values** (`.cumsum()`) of the first value column for y to show a cumulative trend.

**A cumulative series is recommended for area charts**: if daily values fluctuate too much to reveal the overall total, apply `.cumsum()` to the value column to set the area height,
and change the title to "Cumulative trend of XX". **Do not** add a second `st.plotly_chart` call.

**Identifier columns may only be counted when used as values**: record numbers, identity numbers, card numbers, and order numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
In trend charts they may **only be counted**, for example new user IDs registered each day, using `.size()` or `.nunique()`.
**Do not sum or average them.** Adding order numbers produces a meaningless number.

**Explicitly state the selected column names and strategy** in a comment at the beginning of the code:
```python
# Selected columns: time=<column_name>, value=<column_name>, strategy=<preferred/fallback1/fallback2>
```

Then generate the code directly. **Do not use runtime `if` statements to check whether columns exist.**

## Examples (including cumulative area and markers)

```python
# Selected columns: time=transaction_time, value=transaction_amount, strategy=preferred
st.subheader("Cumulative transaction amount (area chart)")

df['_area_date'] = pd.to_datetime(df['transaction_time'], errors='coerce').dt.date
daily = df.dropna(subset=['_area_date']).groupby('_area_date')['transaction_amount'].sum().reset_index()
daily.columns = ['date', 'transaction_amount']
daily = daily.sort_values('date')
daily['cumulative_transaction_amount'] = daily['transaction_amount'].cumsum()

fig = px.area(
    daily,
    x='date',
    y='cumulative_transaction_amount',
    title='Cumulative transaction amount over time',
    markers=True,
)
fig.update_traces(
    line=dict(color='#0F4D92', width=2.5),
    fillcolor='rgba(15,77,146,0.18)',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    xaxis=dict(showgrid=False),
    yaxis=dict(showgrid=True, gridcolor="#EFEFEF"),
    height=420,
    xaxis_title='date',
    yaxis_title='cumulative_transaction_amount',
    hovermode='x unified',
)
st.plotly_chart(fig, use_container_width=True)

print("viz_area: Generated an area chart of cumulative transaction amount")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Use `px.area()` with `markers=True` and fill down to the y=0 baseline.
- The main line must be `#0F4D92` (dark blue), width 2.5; the fill must be `rgba(15,77,146,0.18)`.
- Set `plot_bgcolor="white"` and `xaxis=dict(showgrid=False)` to reduce clutter.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not write runtime conditional branches; **write the code directly** for the selected strategy.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_area: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that a value column has already been used, **prefer a different value column** to avoid repetition.
