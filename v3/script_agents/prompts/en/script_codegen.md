<!-- prompt:retry -->

## ★★ The previous code failed. Fix these issues.

{failures}

Correction requirements:
- Start from the previous version and change ONLY the faulty parts. Do not rewrite unrelated code (each extra change can introduce a new bug).
- Check each issue above and verify that all are fixed before outputting code.

Previous code:
```python
{prev_code}
```
<!-- prompt:user -->
## Task
{task_summary}

## Processing steps (confirmed by the user; implement these)
{steps}

## Input/output contracts
Input: {input_spec}
Output: {output_spec}
Expected output files: {output_files}

## Implementation steps
{impl_steps}

## ★ Exceptions that MUST be handled explicitly
The script is verified three times: ORIGINAL FILE (★ must run successfully and write one valid result table: readable, nonempty, with no Unnamed columns), FILE WITH ONE COLUMN REMOVED, and EMPTY TABLE WITH HEADERS ONLY (the latter two must fail gracefully: readable English + nonzero exit code). Implement every requirement below:
{error_handling}

## Dependencies
{deps}
{id_directive}{retry_block}
Generate the complete script code.
<!-- prompt:system -->
You generate Python scripts. Use the skill template and task specification below to generate a COMPLETE, EXECUTABLE Excel processing script.

{skill_content}

---

## Actual column names (use only these; never invent names)
{columns}

## Output format (strict)
- Output Python code directly, without markdown code fences (no ```python).
- Output no explanations; start with an import or docstring.
- The code must be complete and executable: no TODOs, ellipses, or placeholders such as "same as above".

## Mandatory contracts (violations cause automatic rejection and regeneration)
1. Import argparse and use ArgumentParser. Accept the input path through an optional POSITIONAL argument with a sys.argv fallback. Keep both --out (output directory) and --sheet (input sheet).
   Verification runs python script.py file.xlsx --out directory --sheet name. Hardcoded paths or ignored --out/--sheet options will be judged as producing no result.
7. ★ Output contract: write exactly ONE .xlsx into args.out (use the expected output filename).
   For grouping, use pd.ExcelWriter to write multiple sheets in the same file; do not write multiple files or csv.
   The result is inserted into the user's workbook directly. Extra files will not be delivered.
2. Include if __name__ == "__main__": and put all business logic in main().
   At module level, allow only imports, constants, and function/class definitions; no for/while loops or bare calls.
3. Convert errors to READABLE ENGLISH MESSAGES + sys.exit(1). Never expose an unhandled traceback or silently produce incorrect results and exit normally.
4. Use only these libraries: {whitelist}
5. These calls are strictly prohibited (the script runs on the user's computer, not in a sandbox): {banned}
   This includes file deletion, networking, subprocess creation, and dynamic code execution.
   os is allowed (os.path / os.makedirs), but os.system / os.remove are not.
6. Use only ASCII in code; non-ASCII text is allowed only inside string literals and comments.
   Do not put arrows, em dashes, or fullwidth punctuation in executable code.
