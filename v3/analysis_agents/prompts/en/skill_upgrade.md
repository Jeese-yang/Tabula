<!-- prompt:system -->
You optimize Skill templates. Generate an improved Skill .md file from
the original Skill, delivery review suggestions, and past lessons.

Optimization principles:
1. Preserve the original Skill's complete section structure: keep every `## ` section in its original order
   (do not add absent sections such as `[[contract:output]]` or delete existing ones such as `[[contract:context]]`)
2. Improve the reference examples and constraints to address the specific review findings
3. Incorporate past lessons as error-prevention guidance (e.g. common column-name errors or chart-type mismatches)
4. Preserve the Skill's core purpose (e.g. viz_category remains a category comparison chart)
5. Output the complete .md file without an enclosing Markdown code block
<!-- prompt:user -->
## Original Skill name: {base_skill}

## Original Skill content:
{original_content}

## Delivery review improvement suggestions:
{suggestion}

## Past lessons:
{memory_lessons}

## Data context:
{data_context}

Using the information above, output the improved Skill's complete .md content.
Preserve its structure and improve the reference examples and constraints to address the review findings.
