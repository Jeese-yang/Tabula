# Visualization Skill - Sankey/funnel (viz_sankey)

## Description
Generate a Sankey or funnel chart to show flows or stage conversion. Primary chart: **Sankey** (`go.Sankey`); alternative: funnel (`px.funnel`).

## When to use
Use when the data has **flow or conversion relationships**, such as payer-to-payee fund flows or channel-to-status-to-result conversion paths. A funnel suits a single decreasing sequence of ordered stages, such as application -> review -> approval -> disbursement.

## Important notes
- The generated code is a Streamlit app fragment that will be embedded in the complete app.py.
- Do not write `import streamlit as st` or `st.set_page_config`; the system adds them automatically.
- Assume `df` already exists and has been loaded, cleaned, and filtered through the sidebar.
- Assume `import plotly.express as px`, `import plotly.graph_objects as go`, and `import pandas as pd` have already been imported.
- **This fragment must contain exactly one `st.plotly_chart` call, neither more nor fewer.**
- **Do not wrap chart generation in an `if` statement.** Select the columns before writing code, then generate the chart directly.
- **Do not write conditional checks such as `if categorical_cols` or `if numeric_cols`.**

## Design philosophy (adapted to Nature style)
- One chart, one finding: the title should convey "Flow / conversion of XX".
- Consistent colors: cycle through `_COLORS` for Sankey nodes; use `color_discrete_sequence` for funnels.
- Reduce clutter: keep the chart clean and use low-opacity Sankey links (opacity=0.4).
- Focus attention: show only the top N links by flow and remove fragmented small flows.

## Column selection strategy (decide before generating code)

**Sankey (flow)**:
1. **Source column**: a category column representing the flow's origin, such as "payer_bank" or "source_channel".
2. **Target column**: another category column representing the destination, such as "payee_bank" or "target_status".
3. **Value column**: a value column controlling link thickness, such as "transaction_amount" or "transaction_count".
4. **Fallback**: if source or target cardinality exceeds 15, retain the top 10 links first.

**Funnel (stages, alternative)**:
1. **Stage column**: an ordered category column, such as "approval_stage" or "status".
2. **Value column**: the value for each stage, such as "transaction_count" or "amount".
3. **Trigger**: choose a funnel if only one suitable category column exists and its stages have a clear order.

**Identifiers cannot be node columns**: record numbers, identity numbers, card numbers, and order numbers are **identifiers**, not measures.
Even an int64 dtype does not make them value columns: an all-digit identity number may be loaded as int64.
- Source / target / stage columns: identifiers usually make each number a separate node, yielding thousands of nodes and flows of 1, which is unreadable. Consider them only if cardinality is at most 30.
- Value column: use **counts only**, such as orders on a link. **Do not sum identifiers**, which would distort link thickness according to identifier magnitude.

**Explicitly state the selected column names** in a comment at the beginning of the code:
```python
# Selected plan: sankey, source=<column_name>, target=<column_name>, value=<column_name>
# Or: funnel, stage=<column_name>, value=<column_name>
```

## Examples (Sankey chart)

```python
# Selected plan: sankey, source=retrieval_bank, target=payment_direction, value=transaction_amount
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Fund flows from bank to payment direction")

# Aggregate and retain the top links
flow_df = df.groupby(['retrieval_bank', 'payment_direction'])['transaction_amount'].sum().reset_index()
flow_df = flow_df.nlargest(20, 'transaction_amount')

# Build Sankey data
sources = flow_df['retrieval_bank'].tolist()
targets = flow_df['payment_direction'].tolist()
values = flow_df['transaction_amount'].tolist()

# Create the deduplicated node list
all_nodes = list(dict.fromkeys(sources + targets))
node_indices = {name: i for i, name in enumerate(all_nodes)}

# Cycle through node colors
node_colors = [_COLORS[i % len(_COLORS)] for i in range(len(all_nodes))]

fig = go.Figure(go.Sankey(
    node=dict(
        pad=20,
        thickness=20,
        label=all_nodes,
        color=node_colors,
    ),
    link=dict(
        source=[node_indices[s] for s in sources],
        target=[node_indices[t] for t in targets],
        value=values,
        color='rgba(15, 77, 146, 0.3)',
    ),
))
fig.update_layout(
    title='Fund flows from bank to payment direction (Top 20)',
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    height=520,
    margin=dict(t=48, b=10, l=10, r=10),
)
st.plotly_chart(fig, use_container_width=True)

print("viz_sankey: Generated a Sankey chart of fund flows from bank to payment direction")
```

## Examples (funnel chart — alternative)

```python
# Selected plan: funnel, stage=approval_stage, value=transaction_count
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]

st.subheader("Conversion across approval stages")

funnel_df = df.groupby('approval_stage').size().reset_index(name='transaction_count')
# Sort in business order if a clear order exists
# funnel_df = funnel_df.sort_values('transaction_count', ascending=False)

fig = px.funnel(
    funnel_df,
    x='transaction_count',
    y='approval_stage',
    color_discrete_sequence=_COLORS,
    title='Conversion across approval stages',
)
fig.update_layout(
    font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"),
    plot_bgcolor="white",
    height=440,
)
st.plotly_chart(fig, use_container_width=True)

print("viz_sankey: Generated a funnel chart of conversion across approval stages")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- There must be **exactly one** `st.plotly_chart` call.
- Sankey charts must use `go.Sankey()`; funnel charts must use `px.funnel()`.
- Use the `_COLORS` palette: cycle through it for Sankey nodes and use color_discrete_sequence for funnels.
- Sankey link opacity must be at most 0.4 to avoid visual clutter.
- Include one `st.subheader()` heading.
- Include the Chinese-capable font setting `font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif")`.
- If source/target cardinality exceeds 15, truncate to the top links.
- Do not call `st.set_page_config()`.
- Do not write `if __name__ == "__main__"`.
- Do not use conditional branches to select columns; the column names are determined during generation.
- Use actual column names from the real data schema supplied below; do not guess.
- End the code with a confirmation message using `print("viz_sankey: ...")`.

## Context awareness
If the context's summary of generated viz fragments shows that some category columns were used for category comparisons, **choose a column combination that expresses flows** to provide a different perspective from bars or pies. The main value of a Sankey is showing where flows come from and where they go.
