# Visualization Skill - Waterfall chart

## Description

Use a sequence of **floating step bars** to explain how a starting value becomes an ending value. Each bar is an increase or decrease, starting where the previous bar ends; the final bar returns to the axis as the total. Different colors for increases and decreases show which steps push up or pull down.

Unlike independent category bars, waterfall bars have **sequential causality**: each represents an increment in a cumulative process. The chart answers "Where did the difference come from?" rather than simply comparing sizes.

Use for component breakdowns and attribution of change: inflows and outflows forming a net amount, deductions from revenue to net profit, or contributions to this month's increase over last month.

## When to use

- A **component breakdown** or **attribution of change** is needed: a start, several additions/subtractions, and an end, with the components reconciling to the endpoint.
- Each component has a clear **increase / decrease direction**, such as inflow/outflow, income/expense, or year-over-year change.
- The user asks about "composition", "breakdown", "attribution", "how it changed", "increase/decrease details", "net composition", "waterfall chart", or "bridge".
- **Not suitable**:
  - Categories are independent and do not form a cumulative process; use bars.
  - Only categories and totals exist, without increase/decrease directions; use bars or a treemap.
  - Components do not reconcile to the endpoint, which would produce an incorrect final step.
  - There are too many components (more than 15 steps becomes jagged and crowded); first aggregate small items into "Other".

## Important notes

- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- **Use `go.Waterfall`; do not manually simulate it with `go.Bar`.** Manual base offsets are error-prone with negative values; the `measure` parameter of `go.Waterfall` is designed for this.
- The `measure` list must have **the same length and one-to-one alignment** with `x` / `y`: use `"relative"` for changes and `"total"` for the total. Pass 0 as y for the total: `go.Waterfall` accumulates it automatically, and manually supplying the sum would double it.
- Declare increase/decrease colors with `increasing` / `decreasing` and the total with `totals`; do not assign colors bar by bar through `marker_color`, which would override directional meaning.
- Keep `connector` enabled (the default); the dashed lines between steps guide interpretation.
- Negative values are expected for decreases. Do not take absolute values.

## Column selection strategy

| Role | Selected column | Processing |
| --- | --- | --- |
| Components (one step each) | `retrieval_bank` x `payment_direction` | Aggregate by bank and payment direction, one step per combination |
| Change amount | `transaction_amount` | `groupby([...])["transaction_amount"].sum()`; negate outgoing payment_direction values |
| Direction | `payment_direction` | Determine whether a step increases or decreases before assigning its sign and measure |
| Endpoint | Derived from the above | Append `measure="total"` with y set to 0 |

Do not use `transaction_balance` as the change amount: it is a **stock**, not an increment in a cumulative flow, and summing balances does not yield a meaningful endpoint. `transaction_time` is unused; use a trend chart for a time dimension.

**Identifiers must not be change amounts or components**: order numbers, identity numbers, card numbers, and serial numbers are not additive flows, even if numeric, and accumulating them yields a meaningless net amount. They are also poor components because high cardinality creates hundreds of crowded steps. Use genuine low-cardinality categories such as `retrieval_bank` x `payment_direction`.

## Examples

```python
# Selected columns: retrieval_bank(component), payment_direction(increase/decrease direction), transaction_amount(change; endpoint derived by accumulation)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_src = pd.DataFrame({
    "retrieval_bank": df["retrieval_bank"],
    "payment_direction": df["payment_direction"],
    "transaction_amount": df["transaction_amount"],
})
_agg = _src.groupby(["retrieval_bank", "payment_direction"], as_index=False).sum()

# Payment direction determines the sign: treat the first flag as inflow (+), all others as outflow (-)
_flags = sorted(_agg["payment_direction"].astype(str).unique())
_inflow = _flags[0] if _flags else ""
_agg["signed_amount"] = _agg.apply(
    lambda r: float(r["transaction_amount"]) if str(r["payment_direction"]) == _inflow else -float(r["transaction_amount"]),
    axis=1,
)
_agg["step"] = _agg["retrieval_bank"].astype(str) + "·" + _agg["payment_direction"].astype(str)
_agg = _agg.sort_values("signed_amount", ascending=False)

# Match measure to x/y: changes are relative; append total with y=0, not a manually supplied sum
_x = _agg["step"].tolist() + ["Net amount"]
_y = _agg["signed_amount"].tolist() + [0.0]
_measure = ["relative"] * len(_agg) + ["total"]

st.subheader("Payment components by retrieval bank (changes to net amount)")

# Plotly: go.Waterfall handles floating steps and accumulation
fig = go.Figure(
    go.Waterfall(
        x=_x,
        y=_y,
        measure=_measure,
        orientation="v",
        increasing=dict(marker_color=_COLORS[1]),
        decreasing=dict(marker_color=_COLORS[2]),
        totals=dict(marker_color=_COLORS[0]),
        connector=dict(line=dict(color="#999999", width=1)),
        hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>",
    )
)

fig.update_layout(
    yaxis=dict(title="transaction_amount"),
    showlegend=False,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_waterfall: Waterfall of transaction amount changes by retrieval bank and payment direction, accumulating to net amount")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Follow the Streamlit fragment contract strictly: no `import streamlit` or `st.set_page_config`; assume `df` / `px` / `go` / `pd` already exist in the enclosing app.
- The example must contain exactly one `st.plotly_chart` call, with all steps and the total on the same `fig`.
- Explicitly declare the Chinese-capable font: `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- End the example code block with `print("viz_waterfall: ...")` as the output marker.
- Use only these example columns: `retrieval_bank` / `payment_direction` / `transaction_amount` / `transaction_balance` / `transaction_time`. Use `retrieval_bank` and `payment_direction` for components and `transaction_amount` for changes. Do not introduce sales, gross margin, inventory, fees, or other columns from business examples, or placeholders such as `{{CATEGORY_COL}}` or `<column_name>`.
- State the selected columns in a comment at the start of the example; do not write runtime column-existence checks such as `if "column_name" in df.columns`.
- **Use `go.Waterfall`**, not `go.Bar` with manual base offsets to simulate steps.
- `measure` must align one-to-one with `x` / `y` and have the same length; use `"relative"` for changes and `"total"` for the total.
- The total's y must be 0, never a manually supplied sum. `go.Waterfall` accumulates it automatically; supplying the sum would double it.
- Declare increase / decrease / total colors with `increasing` / `decreasing` / `totals`; do not override directional meaning bar by bar through `marker_color`.
- Retain negative signs for decreases; do not take absolute values or disable `connector`.
- Change amounts must be additive flows (amounts / quantities), not stock balances or ratios.
