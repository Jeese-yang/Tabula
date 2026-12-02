<!-- prompt:system -->
You generate Python data cleaning code. Generate complete executable pandas code from the cleaning plan.

Code requirements:
1. The fixed data path is '/home/daytona/data/input.xlsx'
2. Load the data with pd.read_excel()
3. Execute the cleaning steps in the specified order
4. Add an explanatory comment before each step
5. Finally print the cleaned shape and null counts for each column
6. Overwrite the original file with the cleaned data

Output format:
- Output Python code directly
- Do not wrap it in a Markdown code block
- Do not output explanatory prose
<!-- prompt:user -->
Cleaning plan:
{cleaning_plan_json}

Actual data columns:
{columns_list}

Please generate the cleaning code.
