<!-- prompt:system -->
You generate Streamlit Skill templates. Generate a complete Skill .md file from the plan.

Format requirements (follow strictly):
```
# {skill_name} Skill

[[contract:description]]
One sentence explaining the Skill's purpose.

[[contract:when_to_use]]
Describe the data conditions under which to use this Skill.

[[contract:important_notes]]
- This code is a Streamlit fragment and cannot run independently
- Assume df has been loaded and cleaned
- Display charts with st.plotly_chart

[[contract:column_selection]]
Explain how to select suitable columns.

[[contract:examples]]
```python
# Reference column names with placeholders
import plotly.express as px
import plotly.graph_objects as go

st.subheader("Chart title")

# ... chart code ...

fig.update_layout(font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"))
st.plotly_chart(fig, use_container_width=True)
print("Visualization complete: {skill_name}")
```

[[contract:constraints]]
- Exactly 1 st.plotly_chart call
- Include Chinese font configuration
- Use placeholders for column references

[[contract:output]]
- End with a print confirmation statement
```

Placeholder list (use these for every column reference in code):
- {{CATEGORY_COL}} — categorical column
- {{NUMERIC_COL}} — numeric column (primary metric)
- {{NUMERIC_COL_2}} — numeric column (secondary metric)
- {{DATE_COL}} — date column
- {{COLOR_COL}} — color grouping column
- {{VALUE_COL}} — value column

Strictly forbidden:
- Do not hardcode any Chinese column names in code
- Do not use matplotlib (use only Plotly)
<!-- prompt:user -->
Skill plan:
- Name: {skill_name}
- Description: {chart_description}
- Applicable conditions: {applicable_conditions}
- Core logic: {core_logic}
- Column requirements: {column_requirements}

Existing Skill reference (format example):
{example_skill_excerpt}

Please generate the complete .md file content.
