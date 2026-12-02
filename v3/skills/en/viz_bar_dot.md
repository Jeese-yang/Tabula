# Visualization Skill - Bar and dot comparison

## Description

Overlay two distinct encodings on the same chart and category axis: bars represent one value (actual), and dots represent another (plan, target, or a comparable value for the same period). The dots do not form a trend, so do not connect them with a line. The reader compares whether each category met its goal, rather than how another value changes over time.

Visually this is a combination chart with bars and dots in one coordinate system. It differs from a bar-line combination (bars plus a trend line) and a bullet chart (actual bar, target tick, and ranges).

## When to use

- The horizontal axis is a low-cardinality category with two values to compare: bars show actuals (sum or count), and dots show the plan, quota, or another value for the same period.
- The user asks for "plan versus actual", "target comparison", "dots on bars", or "attainment comparison".
- **Not suitable** when dots should connect into a trend (bar-line combination), only category magnitudes matter (bar chart), ranges are also required on each bar (bullet chart), or the horizontal axis is time and the focus is a trend (line chart).

## Important notes

- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- Use `go.Figure()` with one `go.Bar` and one `go.Scatter(mode="markers")` on the same fig. Do not connect the dots.
- Use the primary axis for both measures when their magnitudes are similar so plan dots and actual bars align vertically. Put dots on the right axis (`yaxis="y2"`) only when the measures differ by more than one order of magnitude.
- Identifier columns (order numbers, identity numbers, card numbers, serial numbers) must not be measures for bars or dots, or the category axis.

## Column selection strategy

| Role | Selected column | Processing |
| --- | --- | --- |
| Horizontal axis (category) | `retrieval_bank` | Aggregate by bank; do not reorder into a cumulative series |
| Bars (actual) | `transaction_amount` | Sum by bank |
| Dots (comparison) | `transaction_balance` | Mean by bank as a comparison level |

`payment_direction` / `transaction_time` are unused in this example. If `retrieval_bank` is absent, use another low-cardinality category for the horizontal axis while retaining the bar and dot aggregation methods.

## Examples

```python
# Selected columns: retrieval_bank(x axis), transaction_amount(bars, sum), transaction_balance(dots, mean)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "retrieval_bank": df["retrieval_bank"].astype(str),
    "transaction_amount": df["transaction_amount"],
    "transaction_balance": df["transaction_balance"],
}).dropna()

_agg = (
    _src.groupby("retrieval_bank", as_index=False)
    .agg(transaction_amount=("transaction_amount", "sum"), transaction_balance=("transaction_balance", "mean"))
    .sort_values("transaction_amount", ascending=False)
)

st.subheader("Transaction amount and balance by retrieval bank (bars + dots)")

fig = go.Figure()
fig.add_trace(
    go.Bar(
        x=_agg["retrieval_bank"],
        y=_agg["transaction_amount"],
        name="Transaction amount (total)",
        marker_color=_COLORS[0],
        opacity=0.85,
    )
)
fig.add_trace(
    go.Scatter(
        x=_agg["retrieval_bank"],
        y=_agg["transaction_balance"],
        name="Transaction balance (mean)",
        mode="markers",
        yaxis="y2",
        marker=dict(color=_COLORS[2], size=12, symbol="diamond",
                    line=dict(color="white", width=1)),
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
print("viz_bar_dot: Bar-dot comparison of total transaction amount and mean balance by retrieval bank")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Follow the Streamlit fragment contract strictly: no `import streamlit` or `st.set_page_config`; assume `df` / `px` / `go` / `pd` already exist in the enclosing app.
- The example must contain exactly one `st.plotly_chart` call; bars and dots must share the same `fig`.
- Explicitly declare the Chinese-capable font: `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- End the example code block with `print("viz_bar_dot: ...")` as the output marker.
- Use only these example columns: `retrieval_bank` / `payment_direction` / `transaction_amount` / `transaction_balance` / `transaction_time`; do not use placeholders or angle-bracket notation such as `<column_name>`.
- State the selected columns in a comment at the start of the example; do not write runtime checks such as `if "column_name" in df.columns`.
- Use one `go.Bar` and one `go.Scatter`; the Scatter `mode` must contain only `markers`, never `lines`.
- Set `yaxis="y2"` for dots only when the measures differ by more than one order of magnitude; use the primary axis for both when magnitudes are similar.
- Identifier columns must not be measures or the category axis.
