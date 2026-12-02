# Visualization Skill - Bullet chart

## Description

Overlay three layers, one row per category: background ranges, an actual-value bar, and a target marker. Together they show:

- **Actual value**: the length of a solid horizontal bar, representing the category's current completed amount, such as a team's actual revenue of 4.3 million.
- **Target value**: a vertical marker at the target position on the horizontal axis, such as a target of 5 million.
- **Acceptable / warning ranges**: two background bands behind the bar. The acceptable band indicates an acceptable range; the warning band indicates values approaching or reaching a limit that needs attention.

This makes it easy to see who reached the target, how much remains, and who entered the warning range. Use for target completion, quota attainment, or KPI progress: actual versus target versus threshold.

## When to use

- A **low-cardinality category column** provides one row per category, and actual values, targets, and threshold ranges need to be compared in one chart.
- The user asks about "target completion", "attainment rate", "distance to target", "acceptable / warning thresholds", or "bullet chart".
- The business definition naturally includes targets and limits: sales targets and actuals, budget and spending, capacity quota and output, or risk limits and exposure.
- **Not suitable** for high category cardinality (more than 15 rows becomes a wall), simple magnitude comparisons (bar chart), or time trends alone (line chart).

## Important notes

- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- There is no one-call px bullet-chart interface. Use `px.bar` as the **actual-value chart**, add background ranges with `fig.add_shape` (`layer="below"`), and overlay target ticks with `go.Scatter` markers of symbol `line-ns`. Produce only one chart throughout.
- Set `layer="below"` for background ranges so they do not cover the actual bars.
- Fix category ordering with `sort_values(ascending=True)` before plotting so actual bars align with background ranges placed by row index.
- The Y-axis category order must match the range rectangles' row positions: category i corresponds to y0=i-0.38 / y1=i+0.38.

## Column selection strategy

| Role | Selected column | Processing |
| --- | --- | --- |
| Category axis (one per row) | `retrieval_bank` | A low-cardinality category on y; aggregate with groupby, then sort values ascending |
| Actual value | `transaction_amount` | Use `groupby("retrieval_bank")["transaction_amount"].sum()` for horizontal bar length |
| Target value | Derived from `transaction_amount` | Use its 0.9 quantile as the target marker, or replace with a business-specified constant |
| Acceptable range | Derived from `transaction_amount` | 0 to target; light green background |
| Warning range | Derived from `transaction_amount` | Target to maximum value multiplied by 1.15; light red background |

`payment_direction` / `transaction_balance` / `transaction_time` are unused. Using a date or binary flag as the category axis would reduce this to a trend chart or a two-row chart.

**Identifiers cannot be the category axis or actual value**: order numbers, identity numbers, card numbers, and serial numbers are not comparable quantities even when numeric. Identifiers have no actual-versus-target meaning. Columns profiled as identifiers usually have high cardinality, producing hundreds of bullet rows rather than the roughly 15-row limit. Use a genuine low-cardinality category such as `retrieval_bank`.

## Examples

```python
# Selected columns: retrieval_bank(category axis), transaction_amount(actual; target and ranges derived from this column)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_agg = (
    df.groupby("retrieval_bank", as_index=False)["transaction_amount"]
    .sum()
    .sort_values("transaction_amount", ascending=True)
)
_cats = _agg["retrieval_bank"].astype(str).tolist()
_target = float(_agg["transaction_amount"].quantile(0.9))
_warn_hi = float(_agg["transaction_amount"].max()) * 1.15

st.subheader("Transaction amount attainment by retrieval bank (actual / target / warning range)")

# Plotly: draw horizontal actual-value bars with px.bar
fig = px.bar(
    _agg,
    x="transaction_amount",
    y="retrieval_bank",
    orientation="h",
    labels={"transaction_amount": "transaction_amount", "retrieval_bank": ""},
    color_discrete_sequence=[_COLORS[0]],
)

# Background ranges: acceptable from 0 to target, warning from target to upper limit
for _i in range(len(_cats)):
    fig.add_shape(
        type="rect", xref="x", yref="y",
        x0=0, x1=_target, y0=_i - 0.38, y1=_i + 0.38,
        fillcolor=_COLORS[1], opacity=0.45, line_width=0, layer="below",
    )
    fig.add_shape(
        type="rect", xref="x", yref="y",
        x0=_target, x1=_warn_hi, y0=_i - 0.38, y1=_i + 0.38,
        fillcolor=_COLORS[2], opacity=0.20, line_width=0, layer="below",
    )

# Target: vertical tick markers
fig.add_trace(
    go.Scatter(
        x=[_target] * len(_cats),
        y=_cats,
        mode="markers",
        name="Target",
        marker=dict(symbol="line-ns", size=24, line=dict(width=3, color=_COLORS[2])),
    )
)

fig.update_layout(
    barmode="overlay",
    showlegend=True,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_bullet: Bullet chart comparing actual transaction amount, target, and warning range by retrieval bank")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Follow the Streamlit fragment contract strictly: no `import streamlit` or `st.set_page_config`; assume `df` / `px` / `go` / `pd` already exist in the enclosing app.
- The example must contain exactly one `st.plotly_chart` call and output only that chart; background ranges and target markers must share the same `fig`.
- Explicitly declare the Chinese-capable font: `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- End the example code block with `print("viz_bullet: ...")` as the output marker.
- Use only these example columns: `retrieval_bank` / `payment_direction` / `transaction_amount` / `transaction_balance` / `transaction_time`. Use `retrieval_bank` as the category axis and `transaction_amount` as the measure. Do not introduce sales, gross margin, inventory, fees, or other columns from the business examples, or placeholders such as `{{CATEGORY_COL}}` or `<column_name>`.
- State the selected columns in a comment at the start of the example; do not write runtime column-existence checks such as `if "column_name" in df.columns`.
- Range shapes must use `layer="below"`. Use different colors for actual bars and target markers; warning ranges must not visually dominate the actual bars.
