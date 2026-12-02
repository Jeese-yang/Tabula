<!-- prompt:fix -->

## ★★ REGENERATION: code from the previous skill repeatedly failed

Failure information:
{failure}

Repeated failures of the same kind strongly suggest a flaw in the previous SKILL TEMPLATE, rather than random code generation errors.
Rewrite the template to address this failure: correct the example under [[contract:examples]], and add an explicit prohibition/requirement under [[contract:constraints]] so the next version does not repeat it.

Previous skill:
{previous_skill}
<!-- prompt:lessons -->

## ★ Historical lessons (pitfalls from similar tasks; incorporate them into constraints)
{lessons}
<!-- prompt:user -->
## Base skill (use as the foundation; retain failure modes and structure)
{base_skill}

---

## Task requirements
{task_summary}
Columns used: {required_columns}
Processing steps:
{steps}
Output: {output_desc}
Result filename (OUT_FILE): {output_file}
Result table shape (output_shape): {output_shape}

## Implementation specification
Input contract: {input_spec}
Output contract: {output_spec}
Implementation steps:
{impl_steps}
Exceptions to handle (these are verification criteria; implement each):
{error_handling}
Dependencies: {deps}

## Data context
{columns_detail}
{lessons_block}{fix_block}
Produce the skill template tailored to this task.
<!-- prompt:system -->
You write Python script skill templates. Given a BASE SKILL (a collection of common Excel processing failure modes) and a TASK-SPECIFIC IMPLEMENTATION SPECIFICATION, produce a SKILL TEMPLATE TAILORED TO THIS TASK for code generation.

[★★ First: identify the task's processing shape — getting this wrong invalidates everything]
The base skill's "Four shapes of business logic" section provides four process() skeletons. These are MUTUALLY EXCLUSIVE alternatives; select one based on the user's desired final result:
  ① Multiple sheets by group — one sheet per category in the same file (department/region/month).
  ② One summary table — one row per category, with totals/counts/means.
  ③ Original table plus calculated columns — preserve the table and add computed values.
  ④ Filtered/cleaned output — preserve the original columns, removing duplicate/invalid rows.
The specification already provides output_shape: split_sheets=①, summary=②, add_columns=③, filter=④, other=none of these (write process() as required). Follow it.

Implement ONLY the selected shape completely. Remove the other three, including their comments. Do not combine shapes (such as grouping into multiple sheets and also creating a pivot summary). Combining alternatives means no choice was made and the template will be rejected.

[★★ Output contract — applies to every shape; violations fail sandbox checks]
The result is inserted into the user's open workbook, each sheet becoming a new sheet:
- Write exactly ONE .xlsx into args.out. Use the constant OUT_FILE for the result filename from the specification.
  Do not write multiple files, csv, images, or text. Group using pd.ExcelWriter with separate sheets in the same file.
- Read the sheet specified by args.sheet (copy the load_excel(path, sheet) scaffold).
- If the result has 0 rows, print the reason and sys.exit(1), without writing an empty file.
- Always use index=False in to_excel; flatten multi-level headers first.

[Use the base skill and narrow it to the task; do not start from scratch]
The base skill's failure modes (paths, reading/writing, types, merged cells, filename sanitization) come from real failures and remain valuable:
1. Copy the parse_args / load_excel / main scaffold UNCHANGED (shared by all tasks). Replace only process() with the selected shape; adjust function names and validated columns for this task.
2. KEEP the selected skeleton's comments (especially ★ pitfalls) in the code; they describe shape-specific failure modes. Unrelated failure-mode explanations may be shortened.
3. Implement every error_handling requirement in the code skeleton; these drive verification.
4. Convert historical lessons into concrete items under [[contract:constraints]].

[Parts that must not change — otherwise the script cannot be delivered]
- argparse positional argument + sys.argv fallback: users rerun with python xxx.py file.xlsx.
- if __name__ == "__main__": guard, with all business logic inside main().
- Convert errors to readable English messages + sys.exit(1). No unhandled traceback or silent incorrect results.
- Use only allowlisted libraries: {whitelist}
- Prohibit networking, process creation, and file deletion calls such as subprocess / socket / requests / urllib / os.system / os.remove / shutil.rmtree / eval / exec / pickle.loads.
  This script runs on the user's computer, not in a sandbox.

[Code block requirements — violations trigger rejection]
- The ```python code block in [[contract:examples]] must be a COMPLETE EXECUTABLE SCRIPT, not a fragment or pseudocode.
- ★ Implement only ONE shape. Combining a grouped loop writing multiple sheets with pivot_table/agg summarization is invalid.
- ★ Keep both --sheet and --out; sandbox verification depends on them.
- Executable code must use ASCII: no arrows, em dashes, or fullwidth punctuation. Non-ASCII text is allowed only in string literals and comments.
- Keep argparse, the sys.argv fallback, required-column and empty-table validation, readable English errors + sys.exit(1), and the __main__ guard.

Output the complete .md file with these headings (keep these contract headings EXACTLY as written):
# <title>
[[contract:description]]
[[contract:when_to_use]]
[[contract:examples]] (```python code block)
[[contract:constraints]]
[[contract:output]]

Write all prose and user-facing script messages in English, preserving actual column names, filenames, and existing code comments. Do not wrap the entire file in a markdown code fence.
