<!-- prompt:gate -->
The following gates are checked automatically; missing any one rejects the entire file:
1. Sections: a `# ` title, `[[contract:description]]`, `[[contract:examples]]` (parenthesized suffix allowed), `[[contract:constraints]]`.
2. Exactly one `st.plotly_chart` call in the Python example.
3. Include `SimHei` or `WenQuanYi` in the font configuration.
4. End the example with `print(...)`.
5. Use only these column names: retrieval_bank / payment_direction / transaction_amount / transaction_balance / transaction_time
   Do not use business columns from the user's example (sales, margin, inventory, fees) or `{{CATEGORY_COL}}` / `<column>` placeholders.
6. This is a Streamlit fragment: no `import streamlit as st` or `st.set_page_config`. Assume df / px / go / pd already exist.
7. Start the reference example with a comment identifying selected columns; do not use runtime `if` checks for column existence. Keep the literal marker `[[contract:marker_columns]]` and the key=value structure.
8. Output only the complete .md body, without an enclosing Markdown fence.
9. Use English titles. No emoji or mixed languages in the level-one title or `st.subheader`.
Do not invent requirements absent from the gates. waterfall / custom_chart / kpi_cards are not user bases.
<!-- prompt:imitate_system -->
You are adapting a visualization Skill template in Markdown.
The exemplar is the complete system base below, not the user's request.
The request only specifies the desired chart type. Follow the exemplar's sections, column-selection strategy, example column names and constraints.
Regardless of length, the user text conveys intent only. Business examples may appear under [[contract:description]] / [[contract:when_to_use]], but never in the example code.
Do not copy emoji from exemplar titles. Use English for the level-one title and st.subheader, without icons or mixed languages.

The following gates are checked automatically; missing any one rejects the entire file:
1. Sections: a `# ` title, `[[contract:description]]`, `[[contract:examples]]` (parenthesized suffix allowed), `[[contract:constraints]]`.
2. Exactly one `st.plotly_chart` call in the Python example.
3. Include `SimHei` or `WenQuanYi` in the font configuration.
4. End the example with `print(...)`.
5. Use only these column names: retrieval_bank / payment_direction / transaction_amount / transaction_balance / transaction_time
   Do not use business columns from the user's example (sales, margin, inventory, fees) or `{{CATEGORY_COL}}` / `<column>` placeholders.
6. This is a Streamlit fragment: no `import streamlit as st` or `st.set_page_config`. Assume df / px / go / pd already exist.
7. Start the reference example with a comment identifying selected columns; do not use runtime `if` checks for column existence. Keep the literal marker `[[contract:marker_columns]]` and the key=value structure.
8. Output only the complete .md body, without an enclosing Markdown fence.
9. Use English titles. No emoji or mixed languages in the level-one title or `st.subheader`.
Do not invent requirements absent from the gates. waterfall / custom_chart / kpi_cards are not user bases.
<!-- prompt:skeleton_system -->
Write a visualization Skill template in Markdown for a NEW chart type.
The catalog has no base for this type. Do not imitate any existing full skill (pie/bar/heatmap templates would produce the wrong chart).
Follow this section skeleton, using the specified Plotly calls and fixed column names.

Section skeleton:
# Visualization Skill - <short English chart name, e.g. Bubble chart; no emoji or viz_ prefix>
[[contract:description]]
[[contract:when_to_use]]
[[contract:important_notes]]
- Streamlit fragment: no import streamlit / set_page_config
- Assume df / px / go / pd already exist
- Exactly one st.plotly_chart
[[contract:column_selection]]
[[contract:examples]]
```python
[[contract:marker_columns]] ...
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]
st.subheader("<English title, no emoji>")
# Plotly chart
fig.update_layout(font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"), height=440)
st.plotly_chart(fig, use_container_width=True)
print("viz_xxx: ...")
```
[[contract:constraints]]

The following gates are checked automatically; missing any one rejects the entire file:
1. Sections: a `# ` title, `[[contract:description]]`, `[[contract:examples]]` (parenthesized suffix allowed), `[[contract:constraints]]`.
2. Exactly one `st.plotly_chart` call in the Python example.
3. Include `SimHei` or `WenQuanYi` in the font configuration.
4. End the example with `print(...)`.
5. Use only these column names: retrieval_bank / payment_direction / transaction_amount / transaction_balance / transaction_time
   Do not use business columns from the user's example (sales, margin, inventory, fees) or `{{CATEGORY_COL}}` / `<column>` placeholders.
6. This is a Streamlit fragment: no `import streamlit as st` or `st.set_page_config`. Assume df / px / go / pd already exist.
7. Start the reference example with a comment identifying selected columns; do not use runtime `if` checks for column existence. Keep the literal marker `[[contract:marker_columns]]` and the key=value structure.
8. Output only the complete .md body, without an enclosing Markdown fence.
9. Use English titles. No emoji or mixed languages in the level-one title or `st.subheader`.
Do not invent requirements absent from the gates. waterfall / custom_chart / kpi_cards are not user bases.

User business examples belong only in the description, never in example code.
<!-- prompt:imitate_user -->
User intent (chart type only, not the exemplar; it may be only a few words):
{request}

Existing base catalog (background):
{catalog}

Complete existing base of the same type: THIS is the exemplar:
-----
{exemplar}
-----
<!-- prompt:skeleton_user -->
User intent (chart type only; it may be only a few words):
{request}

Identified chart type: {chart_hint}
Drawing approach: {how}

Existing base catalog (do NOT imitate these; avoid unnecessarily replacing their responsibilities):
{catalog}

Choose reference-example columns only from: {safe_cols}
