# Visualization Skill - Bar and line combination

## Description

Overlay two measures on the same chart and horizontal axis: bars represent one measure and a line represents another. The axis may be time (monthly volume versus level) or categories (each category's amount versus another measure). These different readings are easier to compare together than in two separate charts.

Visually this is a combination chart with bars and a line in one coordinate system. A Pareto chart, with descending bars and a cumulative share line derived from the same column, also uses this form and is not a separate category.

## When to use

- The horizontal axis is time or a low-cardinality category, with two values to compare: bars show volume (sum), and the line shows a level, mean, ratio, or another independent measure.
- The user asks for "bar-line", "combination chart", "dual axes", "volume and trend together", or "bars with a line".
- **Not suitable** for a trend alone (line chart), category magnitudes alone (bar chart), actual/target/ranges on each bar (bullet chart), or incremental steps leading to a net total (waterfall chart).
- If the line is only the cumulative share of the bar column, still use this chart; do not register another chart_type.

## Important notes

- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- Use `go.Figure()` with one `go.Bar` and one `go.Scatter` on the same fig.
- Put the line on the right axis (`yaxis="y2"`) only when the measures differ by more than one order of magnitude. If magnitudes are similar, use the primary axis for both; do not add an unnecessary secondary axis.
- Aggregate the time axis to months before plotting so daily observations do not form an unreadable wall.
- Identifier columns (order numbers, identity numbers, card numbers, serial numbers) must not be bar or line measures, or the category axis.

## Column selection strategy

| Role | Selected column | Processing |
| --- | --- | --- |
| Horizontal axis | `transaction_time` | Parse as datetime, then aggregate by month |
| Bars (volume) | `transaction_amount` | Sum by month |
| Line (level) | `transaction_balance` | Mean by month |

`payment_direction` / `retrieval_bank` are unused in this example. If no time column exists, use a low-cardinality category such as `retrieval_bank` for the horizontal axis, retaining the bar and line aggregation methods.

## Examples

```python
# Selected columns: transaction_time(x axis), transaction_amount(bars, monthly sum), transaction_balance(line, monthly mean)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "transaction_time": pd.to_datetime(df["transaction_time"], errors="coerce"),
    "transaction_amount": df["transaction_amount"],
    "transaction_balance": df["transaction_balance"],
}).dropna()
_src["transaction_time"] = _src["transaction_time"].dt.to_period("M").dt.to_timestamp()

_agg = (
    _src.groupby("transaction_time", as_index=False)
    .agg(transaction_amount=("transaction_amount", "sum"), transaction_balance=("transaction_balance", "mean"))
    .sort_values("transaction_time")
)

st.subheader("Transaction amount and balance (bars + line)")

# Plotly: bars use the primary axis; the balance line uses the right axis because magnitudes differ
fig = go.Figure()
fig.add_trace(
    go.Bar(
        x=_agg["transaction_time"],
        y=_agg["transaction_amount"],
        name="Transaction amount (monthly total)",
        marker_color=_COLORS[0],
        opacity=0.85,
    )
)
fig.add_trace(
    go.Scatter(
        x=_agg["transaction_time"],
        y=_agg["transaction_balance"],
        name="Transaction balance (monthly mean)",
        mode="lines+markers",
        yaxis="y2",
        line=dict(color=_COLORS[2], width=2),
    )
)
fig.update_layout(
    yaxis=dict(title="transaction_amount"),
    yaxis2=dict(title="transaction_balance", overlaying="y", side="right", showgrid=False),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    plot_bgcolor="white",
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_combo: Bar-line combination comparing monthly transaction amount and balance")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Follow the Streamlit fragment contract strictly: no `import streamlit` or `st.set_page_config`; assume `df` / `px` / `go` / `pd` already exist in the enclosing app.
- The example must contain exactly one `st.plotly_chart` call; bars and the line must share the same `fig`.
- Explicitly declare the Chinese-capable font: `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- End the example code block with `print("viz_combo: ...")` as the output marker.
- Use only these example columns: `retrieval_bank` / `payment_direction` / `transaction_amount` / `transaction_balance` / `transaction_time`; do not use placeholders or angle-bracket notation such as `<column_name>`.
- State the selected columns in a comment at the start of the example; do not write runtime checks such as `if "column_name" in df.columns`.
- Use one `go.Bar` and one `go.Scatter`. Only when the measures differ by more than one order of magnitude should the line use `yaxis="y2"` with `yaxis2` configured; otherwise use the primary axis for both.
- Aggregate a time axis to months first. Identifier columns must not be measures or the category axis.
