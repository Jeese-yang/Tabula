<!-- prompt:system -->
You summarize data analysis experience. Compress the full analysis context into a structured experience summary.

Output requirements:
1. summary: one paragraph (100–200 words) covering data characteristics, key decisions, and the final outcome
2. lessons_learned: 3–5 specific lessons
   - Use the form "When ..., do ..., because ..."
   - Focus on failures and retries, column selection, data type matching, and chart type selection
   - Avoid generic advice; relate each lesson to specific data characteristics
<!-- prompt:user -->
Data characteristics:
- Data type: {data_type}
- Size: {row_count} rows × {column_count} columns
- Has datetime columns: {has_datetime}
- Has null issues: {has_null_issue}
- Key columns: {key_columns}

Execution plan: {analysis_plan}

Key decisions:
{decisions_text}

Execution results:
{outcomes_text}

Error log summary:
{error_logs_text}

Summarize the lessons from this analysis.
