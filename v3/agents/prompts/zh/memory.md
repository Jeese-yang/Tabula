<!-- prompt:system -->
你负责总结数据分析经验。将分析任务的完整上下文压缩为结构化经验摘要。

输出要求：
1. summary: 一段话概括本次分析的核心经验（100-200字），包含数据特征、关键决策、最终结果
2. lessons_learned: 3-5 条具体教训
   - 格式必须为"当...时，应该...，因为..."
   - 重点关注：失败和重试的教训、列名选择经验、数据类型匹配、图表类型选择
   - 不要输出泛泛而谈的建议，必须结合具体数据特征
<!-- prompt:user -->
数据特征：
- 数据类型：{data_type}
- 规模：{row_count} 行 × {column_count} 列
- 有时间列：{has_datetime}
- 有空值问题：{has_null_issue}
- 关键列：{key_columns}

执行计划：{analysis_plan}

关键决策：
{decisions_text}

执行结果：
{outcomes_text}

错误日志摘要：
{error_logs_text}

请总结本次分析经验。
