# Visualization Skill - Radar chart

## Description

Plot several measures for the same entity on equally spaced radial axes, connecting their ends into a closed polygon. Each ray is a measure; a vertex farther from the center indicates a stronger value.

Overlay several entities to compare **shapes** rather than single numbers: fuller polygons indicate greater overall strength, inward dents reveal weaknesses, and similar shapes reveal similar imbalances. This differs from bar charts, which compare magnitudes but do not show the same profile structure.

Use for capability profiles, multi-metric assessments, or overall comparisons of a few entities.

## When to use

- There are **at least 3 comparable measures**, and the goal is their overall structure rather than a single value's magnitude.
- Only a few entities are compared (2-6), each represented by a polygon; more would become unreadable.
- The user asks for "profiles", "multidimensional comparison", "overall assessment", "capability model", "weaknesses / strengths", "radar chart", or "spider chart".
- **Not suitable**:
  - Only 1-2 measures exist; the rays cannot form a polygon. Use bars.
  - Measures have **incomparable units** and have not been normalized. Plotting an amount of 30 million alongside a satisfaction score of 8.5 leaves the smaller value at the center and produces a misleading chart.
  - Measures lack semantic comparability: treating sales and return rate as the same kind of strength has no meaningful interpretation.
  - There are many entities (more than 6) or precise readings matter. Radar charts are poor for precise readings; use a table or bars.

## Important notes

- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- **Normalization is required for a correct chart, not optional**: scale measures with different units to a common range first (min-max to 0-100 in this example). Otherwise larger magnitudes compress smaller measures to a point. Preserve raw values with `customdata` and `hovertemplate` after normalization.
- **Append the first point to the end** of both `theta` and `r` to close the polygon; otherwise one edge will be missing.
- Use `go.Scatterpolar` with `fill="toself"`; multiple entities are multiple traces on the same `fig`.
- Each trace's fill must be semitransparent, using `opacity` or rgba, so later traces do not completely hide earlier ones.

## Column selection strategy

| Role | Selected column | Processing |
| --- | --- | --- |
| Entities (one polygon each) | `retrieval_bank` | A low-cardinality category; retain the top 5 by total to avoid overlapping polygons |
| Measure 1 (volume) | `transaction_amount` | `groupby("retrieval_bank")["transaction_amount"].sum()`, min-max normalized to 0-100 |
| Measure 2 (stock) | `transaction_balance` | **Mean** by bank, since summing stock has no business meaning; min-max normalized to 0-100 |
| Measure 3 (activity) | Derived from `transaction_amount` | Count transactions with `groupby("retrieval_bank").size()`, min-max normalized to 0-100 |

The three measures have different units (amount / balance / count), so **normalization is mandatory**, illustrating how to address the incomparable-unit restriction above. `payment_direction` / `transaction_time` are unused: the flag is binary rather than a strength measure, and a time dimension calls for a trend chart.

**Identifiers must not be measures**: order numbers, identity numbers, card numbers, and serial numbers encode **identity**, not **quantity**, even if numeric. Normalizing them does not give a radar polygon business meaning. Columns profiled as identifiers must not be measure rays and are also poor entity axes because high cardinality would produce too many overlapping polygons. Use a genuine low-cardinality category such as `retrieval_bank`.

## Examples

```python
# Selected columns: retrieval_bank(entity), transaction_amount(measure 1; measure 3 count derived from it), transaction_balance(measure 2)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

_amt = pd.DataFrame({"retrieval_bank": df["retrieval_bank"], "transaction_amount": df["transaction_amount"]})
_bal = pd.DataFrame({"retrieval_bank": df["retrieval_bank"], "transaction_balance": df["transaction_balance"]})

# Amount is a flow: sum it; balance is a stock: use its mean (summing stocks has no business meaning)
_agg = _amt.groupby("retrieval_bank", as_index=False).sum()
_agg = _agg.merge(_bal.groupby("retrieval_bank", as_index=False).mean(), on="retrieval_bank")
_agg = _agg.merge(
    _amt.groupby("retrieval_bank", as_index=False).size().rename(columns={"size": "transaction_count"}),
    on="retrieval_bank",
)

# Too many entities obscure a radar chart: keep the top 5 by volume
_agg = _agg.sort_values("transaction_amount", ascending=False).head(5).reset_index(drop=True)

_metrics = ["transaction_amount", "transaction_balance", "transaction_count"]

# Normalize: different units would otherwise compress balance and count to the center
_norm = _agg.copy()
for _m in _metrics:
    _lo = float(_agg[_m].min())
    _hi = float(_agg[_m].max())
    _span = _hi - _lo
    # Use the middle height when all values are equal; do not divide by 0
    _norm[_m] = 50.0 if _span == 0 else (_agg[_m] - _lo) / _span * 100.0

st.subheader("Multidimensional profiles by retrieval bank (normalized to 0-100)")

# Plotly: one closed polygon per bank
fig = go.Figure()
for _i, _row in _norm.iterrows():
    _raw = _agg.loc[_i]
    # Append the first point to close the polygon
    _theta = _metrics + [_metrics[0]]
    _r = [float(_row[_m]) for _m in _metrics]
    _r.append(_r[0])
    _hover = [float(_raw[_m]) for _m in _metrics]
    _hover.append(_hover[0])
    fig.add_trace(
        go.Scatterpolar(
            r=_r,
            theta=_theta,
            fill="toself",
            name=str(_row["retrieval_bank"]),
            line=dict(color=_COLORS[_i % len(_COLORS)], width=2),
            opacity=0.55,
            customdata=_hover,
            hovertemplate="%{theta}<br>Normalized %{r:.1f}<br>Raw value %{customdata:,.2f}<extra></extra>",
        )
    )

fig.update_layout(
    polar=dict(radialaxis=dict(visible=True, range=[0, 100])),
    showlegend=True,
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=440,
)
st.plotly_chart(fig, use_container_width=True)
print("viz_radar: Radar chart of transaction amount / balance / count by retrieval bank (normalized)")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Follow the Streamlit fragment contract strictly: no `import streamlit` or `st.set_page_config`; assume `df` / `px` / `go` / `pd` already exist in the enclosing app.
- The example must contain exactly one `st.plotly_chart` call. Multiple entities must be traces on the same `fig`, not separate charts.
- Explicitly declare the Chinese-capable font: `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- End the example code block with `print("viz_radar: ...")` as the output marker.
- Use only these example columns: `retrieval_bank` / `payment_direction` / `transaction_amount` / `transaction_balance` / `transaction_time`. Use `retrieval_bank` as the entity axis, with `transaction_amount`, `transaction_balance`, and a count derived from `transaction_time` as measures. Do not introduce sales, gross margin, inventory, fees, or other columns from business examples, or placeholders such as `{{METRIC_COL}}` or `<column_name>`.
- State the selected columns in a comment at the start of the example; do not write runtime column-existence checks such as `if "column_name" in df.columns`.
- **At least 3 measures are required**: with fewer than 3, do not draw a radar chart because the polygon degenerates to a line; use bars instead.
- **Normalize measures with different units before plotting**, fixing the radial range at `[0, 100]`. Preserve raw readings through `customdata` and `hovertemplate`; do not discard them and show only normalized values.
- If the normalization denominator is 0 because all entities have the same value, assign a fixed value; do not divide by zero.
- Append the first point to both `theta` and `r` to close the polygon. Trace fills must be semitransparent so later traces do not fully hide earlier ones.
- Limit the number of entities to 6; if there are more, first select the top N by the primary measure.
