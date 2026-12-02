# Visualization Skill - Bubble chart

## Description
A bubble chart encodes two value dimensions as point position, a third magnitude as point size, and category membership as color. It is useful for seeing clusters, dispersion, and outliers in a plane such as amount versus balance, as well as differences between categories.

## When to use
- Two value columns, such as transaction amount and transaction balance, need to be compared by their relationship rather than merely ranked.
- A low-cardinality category column, such as payment direction, is available for color grouping.
- A third value column can control point size, adding magnitude information for each observation.
- Use a bar chart for a single measure's magnitude, a line or area chart for time trends, or a correlation heatmap when the focus is the linear correlation between two value columns.

## Important notes
- This is a Streamlit fragment; do not import streamlit or call set_page_config.
- Assume df / px / go / pd already exist.
- There must be exactly one st.plotly_chart call.
- Use px.scatter; do not use a heatmap or add hover_data.
- size must reference a value column. Do not negate it in code: do not use -df[...] or reverse signs before or after abs.

## Column selection strategy
- x: select transaction_amount as the primary measure to spread observations horizontally.
- y: select transaction_balance as the second value column to form the coordinate plane with x.
- size: select transaction_amount (or transaction_balance), reference the original value column directly, and keep it nonnegative; do not negate or reverse signs in code.
- color: select payment_direction, a low-cardinality column that distinguishes direction categories.
- If the size column contains negative values, handle them during data preparation; do not add runtime checks in this fragment.
- **Identifier columns cannot be x / y / size**: record numbers, identity numbers, card numbers, and order numbers are **identifiers**, not measures;
  even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
  Bubble position and size encode magnitude. The distribution of identifiers has no business meaning; identifiers may only be used for color, with low cardinality.

## Examples
```python
# Selected columns: transaction_amount(x) / transaction_balance(y) / transaction_amount(size) / payment_direction(color)
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]
st.subheader("Transaction amount versus transaction balance (bubble chart)")
fig = px.scatter(
    df,
    x="transaction_amount",
    y="transaction_balance",
    size="transaction_amount",
    color="payment_direction",
    color_discrete_sequence=_COLORS,
    opacity=0.8,
)
fig.update_layout(font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"), height=440)
st.plotly_chart(fig, use_container_width=True)
print("viz_bubble: Transaction amount on x, transaction balance on y, size by transaction amount, color by payment direction")
```

## Constraints
- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- The chart must be a scatter bubble chart: px.scatter with size referencing a value column. Do not replace it with a heatmap, bar chart, or line chart.
- The example must contain exactly one st.plotly_chart call; apply other chart details through fig.update_layout.
- Use only these example column names: retrieval_bank / payment_direction / transaction_amount / transaction_balance / transaction_time; do not introduce other business columns or placeholders.
- The size column must be numeric, with no negation or sign reversal in code.
- Do not use the hover_data parameter.
- The font setting must include SimHei or WenQuanYi Zen Hei, and height must be 440.
- End with one print("viz_bubble: ...") message explaining the chart's contents.
- State the selected columns in a comment at the start of the example; do not add runtime if statements to check column existence.
