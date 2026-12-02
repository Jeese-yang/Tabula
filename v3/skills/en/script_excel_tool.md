# Excel processing script Skill (base)

## Description
Perform statistical analysis, clean data, or reshape a user-uploaded table, producing **one result Excel file** (inserted into the user's current workbook as new sheets).
The script itself is an accompanying deliverable: an argparse command line lets users rerun it on another file with the same format; invalid data produces readable English messages rather than a raw traceback.

## When to use
Use this as the base reference whenever the `script_agents` subsystem generates an Excel processing script.
This file is a **collection of common failure modes**; `script_skill_gen` uses it to generate a task-specific skill.

## Examples

```python
"""Split a table by department: one sheet per department in a single Excel file.

Usage:
    python split_by_dept.py 数据.xlsx
    python split_by_dept.py 数据.xlsx --out output_dir --sheet source_data
"""
import argparse
import os
import sys

import pandas as pd


REQUIRED_COLUMNS = ["department"]
DEFAULT_OUT_DIR = "输出结果"
# Write exactly ONE xlsx file under --out (delivery contract; see the output contract below).
OUT_FILE = "各部门数据.xlsx"

# Columns that MUST be read as STRINGS: national ID numbers, other identifiers, card numbers, phone numbers, postal codes.
# Otherwise, SILENT DATA CORRUPTION occurs: no error, everything appears normal, but the table is already wrong:
#   18-digit national ID 110101199003078888 -> 110101199003078896 (float precision changes the last digit)
#   Identifier with leading zeros 0012345  -> 12345 (zeros lost)
# Decide by meaning: is this column used to identify/match, or to calculate? All identifiers belong in this list.
# Conversely, never include calculation columns (amount/quantity/score), or summation will concatenate strings.
ID_COLUMNS = ["customer_id_number", "order_number"]


def parse_args():
    """Command-line arguments with an argv fallback.

    path must be an OPTIONAL POSITIONAL argument so python 脚本.py 文件.xlsx works,
    and running without arguments gives a readable hint instead of argparse's English error.
    """
    parser = argparse.ArgumentParser(
        description="Split an Excel file by department",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example: python split_by_dept.py 数据.xlsx --out output_dir",
    )
    parser.add_argument("path", nargs="?", help="Path to the Excel file to process")
    parser.add_argument("--out", default=DEFAULT_OUT_DIR, help="Output directory")
    # Select a sheet in a workbook with multiple sheets; default to the first sheet.
    parser.add_argument("--sheet", default=None, help="Name of the sheet to process")
    args = parser.parse_args()

    # Check argv again if no path was parsed (argparse may miss positional arguments in some environments).
    if not args.path and len(sys.argv) > 1:
        args.path = sys.argv[1]
    return args


def load_excel(path, sheet=None):
    """Read Excel (the specified sheet, or the first by default), converting file problems into readable messages."""
    if not path:
        print("Error: no input file was specified.")
        print("Usage: python 脚本名.py 文件.xlsx [--sheet sheet_name] [--out output_dir]")
        sys.exit(1)
    if not os.path.exists(path):
        print(f"Error: file not found: {path}")
        sys.exit(1)

    try:
        book = pd.ExcelFile(path)
        if sheet is not None and sheet not in book.sheet_names:
            print(f"Error: no sheet named '{sheet}' in the file")
            print(f"Available sheets: {', '.join(book.sheet_names)}")
            sys.exit(1)
        target = sheet if sheet is not None else 0
        # Read identifier columns as strings to prevent silent corruption (see the ID_COLUMNS explanation).
        # Specify dtype only for columns actually present, so pandas does not fail on absent columns.
        head = pd.read_excel(book, sheet_name=target, nrows=0)
        dtypes = {c: str for c in ID_COLUMNS if c in head.columns}
        df = pd.read_excel(book, sheet_name=target, dtype=dtypes)
    except Exception as e:
        print(f"Error: unable to read Excel file: {path}")
        print(f"Reason: {e}")
        print("Check that the file is in .xlsx/.xls format and is not locked by an open Excel window.")
        sys.exit(1)

    # Normalize header whitespace before validation, or "department " will be reported as missing.
    df.columns = [str(c).strip() for c in df.columns]

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        print(f"Error: required columns are missing: {', '.join(missing)}")
        print(f"Actual columns in the file: {', '.join(df.columns)}")
        sys.exit(1)

    if df.empty:
        print("Error: the file contains no data (headers only).")
        sys.exit(1)

    return df


def process(df, out_dir):
    """Business logic. Return the number of processed rows for progress output."""
    os.makedirs(out_dir, exist_ok=True)

    # Merged cells are read as NaN: only the first row of a department has a value. Forward-fill before grouping,
    # or an unwanted blank department group will appear.
    df["department"] = df["department"].ffill()

    out_path = os.path.join(out_dir, OUT_FILE)
    count = 0
    used = set()
    # One file, one sheet per group (delivery contract: exactly one xlsx).
    with pd.ExcelWriter(out_path) as writer:
        for dept, sub in df.groupby("department", dropna=True):
            # Sheet names allow at most 31 characters and cannot contain \ / : * ? [ ]; violations cause write failures.
            name = "".join(ch for ch in str(dept) if ch not in "\\/:*?[]").strip()[:31]
            if not name:
                name = "Unnamed"
            # Truncation can cause collisions (two long names share the first 31 characters); append a number.
            base, k = name, 2
            while name in used:
                suffix = f"_{k}"
                name = base[:31 - len(suffix)] + suffix
                k += 1
            used.add(name)
            sub.to_excel(writer, sheet_name=name, index=False)
            print(f"  Wrote sheet: {name} ({len(sub)} rows)")
            count += len(sub)
    print(f"  Result file: {out_path}")
    return count


def main():
    args = parse_args()
    df = load_excel(args.path, args.sheet)
    print(f"Read successfully: {len(df)} rows, {len(df.columns)} columns")

    n = process(df, args.out)

    print(f"Processing complete: {n} rows in total; result at '{os.path.join(args.out, OUT_FILE)}'.")


if __name__ == "__main__":
    main()
```

## Four business logic patterns (★ choose one; do not copy all)

The reference example's `parse_args` / `load_excel` / `main` are scaffolding that is **the same for every task**;
copy them as-is. Only `process()` varies by task. The four common shapes are below.

**First decide which shape fits this task, then write only that shape**: expand the chosen skeleton into a complete implementation,
and remove the other three, including their comments. These shapes are **mutually exclusive options**, not modules to combine.
Choose based on "what the user ultimately wants":

| What the user wants | Shape |
|---|---|
| One sheet per category (split by department/region/month) | ① Write multiple sheets by group |
| One summary table (one row per category, with totals/counts) | ② Aggregate into one table |
| The original table with additional calculated columns | ③ Add calculated columns to the original table |
| The original table with duplicate/invalid rows removed | ④ Output after filtering and cleaning |

## Output contract (★ required for every pattern; violations fail validation)

The result is **inserted directly into the user's current workbook** (each sheet in the result file becomes a new sheet in that workbook). Therefore:

- **Write exactly one `.xlsx` file** under `args.out` (`os.path.join(out_dir, OUT_FILE)`).
  Do not write multiple files, CSV, images, or text. For groups, use separate sheets in the same file.
- Do not write empty tables: if processing leaves 0 rows, `print` the reason and `sys.exit(1)`; do not deliver an empty file.
- For `to_excel`, always use `index=False`; flatten multi-level headers first. Otherwise, unwanted columns such as `Unnamed: 0` appear.
- Sheet names must be <=31 characters, contain none of `\ / : * ? [ ]`, and be unique across sheets.
- Read the sheet specified by `--sheet` (the scaffolding's `load_excel(path, sheet)` already handles this).

### Pattern 1: Write multiple sheets by group

Use the reference example's `process()` directly. Key points: `ffill()` before grouping (merged cells),
clean and truncate sheet names, append a number after truncation collisions, and use "Unnamed" for a blank group name.

### Pattern 2: Aggregate into one table

```python
def process(df, out_dir):
    """Aggregate by the grouping columns into one table (one row per group)."""
    os.makedirs(out_dir, exist_ok=True)

    GROUP_COLS = ["department"]
    VALUE_COL = "amount"

    # Merged cells: forward-fill grouping columns, or only the department's first row has a value and the rest fall into a NaN group.
    for c in GROUP_COLS:
        df[c] = df[c].ffill()

    # IMPORTANT: convert aggregation columns to numbers first. Excel values such as "1,234", "12%", or numbers with spaces are read as text.
    #   Calling sum() directly does not raise an error: it concatenates strings ("12" + "34" = "1234"),
    #   producing something that looks numeric but is entirely wrong. errors="coerce" converts unparseable values to NaN.
    df[VALUE_COL] = pd.to_numeric(df[VALUE_COL], errors="coerce")

    # IMPORTANT: use dict-style agg (not named aggregation): keyword arguments in named aggregation must be valid Python identifiers,
    #   and Chinese column names as keyword arguments cause a syntax error.
    agg = df.groupby(GROUP_COLS, dropna=True).agg({VALUE_COL: ["sum", "count"]})

    # IMPORTANT: multiple aggregation functions create a MULTI-LEVEL INDEX (tuples such as ("amount","sum")).
    #   Without flattening before to_excel, an odd extra header row appears and users may think the file is corrupt.
    agg.columns = ["_".join(str(p) for p in col if p) for col in agg.columns]
    agg = agg.reset_index()   # Restore grouping keys as regular columns, or index=False will discard them.

    out_path = os.path.join(out_dir, OUT_FILE)
    agg.to_excel(out_path, index=False)
    print(f"  Wrote: {out_path} ({len(agg)} groups)")
    return len(df)
```

### Pattern 3: Add calculated columns to the source table

```python
def process(df, out_dir):
    """Add a calculated column to the original table, leaving all other columns unchanged."""
    os.makedirs(out_dir, exist_ok=True)

    NEW_COL = "profit_margin"
    num = pd.to_numeric(df["profit"], errors="coerce")
    den = pd.to_numeric(df["amount"], errors="coerce")

    # IMPORTANT: replace zero denominators with missing values before division. Direct division produces inf,
    #   which looks confusing in Excel (users may think the data is corrupt); a blank cell is clearer.
    # CRITICAL: use mask instead of replace(0, pd.NA): the latter turns the column into object dtype,
    #   after which .round() raises "Expected numeric dtype, got object instead".
    #   mask fills with NaN, keeping the column as float for subsequent numeric operations.
    ratio = num / den.mask(den == 0)

    # IMPORTANT: a new column name matching an existing one SILENTLY OVERWRITES it, losing the original data.
    if NEW_COL in df.columns:
        NEW_COL = NEW_COL + "_calculated"

    # IMPORTANT: direct assignment appends on the right, preserving the order and types of existing columns.
    #   Do not reindex or rebuild the DataFrame for appearance; this can lose string dtypes in ID columns.
    df[NEW_COL] = ratio.round(4)

    out_path = os.path.join(out_dir, OUT_FILE)
    df.to_excel(out_path, index=False)
    print(f"  Wrote: {out_path} ({len(df)} rows; added column '{NEW_COL}')")
    return len(df)
```

### Pattern 4: Filter, clean, and write the result

```python
def process(df, out_dir):
    """Write a clean table after deduplication/filtering."""
    os.makedirs(out_dir, exist_ok=True)

    # IMPORTANT: subset must explicitly specify WHICH COLUMNS define duplicates. Without it, only IDENTICAL ENTIRE ROWS count,
    #   which hardly ever occur in real tables: the script runs without errors but removes nothing,
    #   and users believe deduplication worked. This is the most common mistake for this shape.
    SUBSET = ["customer_id_number"]

    before = len(df)

    # To keep the latest record, sort by time first; otherwise keep="last" keeps the last row in the file,
    # which need not be the latest. Dates may be read as text or serial numbers; normalize to datetime first.
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.sort_values("date", na_position="first")

    kept = df.drop_duplicates(subset=SUBSET, keep="last")
    removed = before - len(kept)

    # IMPORTANT: always print how many rows were removed. Silent data removal is the worst case: users do not know anything is missing,
    #   and discover it only when downstream totals fail to reconcile, too late to trace which step removed the data.
    print(f"  Deduplication: {before} rows -> {len(kept)} rows ({removed} duplicate rows removed)")

    out_path = os.path.join(out_dir, OUT_FILE)
    kept.to_excel(out_path, index=False)
    print(f"  Wrote: {out_path}")
    return len(kept)
```

## Column selection strategy

Take column names from the **actual headers**, rather than guessing from the request. A user may say "department" while the actual column is
"owning_department"/"department_name"/"dept". `ScriptSpec.required_columns` already contains verified actual column names;
use it directly rather than introducing another guessing mechanism in the code.

After reading, first apply `df.columns = [str(c).strip() for c in df.columns]`:
trailing spaces are extremely common in Excel headers; without normalization, an existing column may be reported as missing.

## Common failure modes (observed failures, not hypothetical ones)

**Paths**
- Drag-and-drop passes an absolute path that may contain Chinese characters and spaces. Use `os.path` rather than assembling path strings yourself.
- Create the output directory with `os.makedirs(out_dir, exist_ok=True)`; do not assume it exists.
- Relative paths resolve against the user's current working directory, not the script's directory. To write beside the script, use
  `os.path.dirname(os.path.abspath(__file__))`.

**Reading Excel**
- IMPORTANT: **identifier columns MUST use `dtype=str`; this is mandatory, not optional** (national ID numbers, other identifiers, card numbers,
  phone numbers, postal codes). Omitting it causes **silent data corruption**: no error, everything looks normal, but the table is already wrong:
  `110101199003078888` -> `110101199003078896` (float64 has only 53 bits of significand precision, changing the last digits of an 18-digit number);
  `0012345` -> `12345` (leading zeros lost).
  These errors propagate to downstream systems without any warning. See the `ID_COLUMNS` example above.
- Conversely, **calculation columns must NEVER use** `dtype=str` (amount/quantity/score),
  or `sum()` will concatenate strings. Decide by meaning: **is the column for identification or calculation?**
- Multi-sheet files: `pd.read_excel(path)` reads only the first sheet. User workbooks often have several sheets
  (including previous processing results); **read the one specified by `--sheet`**. The scaffolding already handles this.
- **Merged cells** are read as `NaN` (only the top-left cell has a value). Apply `ffill()` before grouping/filtering,
  or blank groups may appear or rows may be lost.
- An empty file (headers only) has `df.empty` set to True. Check explicitly; otherwise, a later
  `df.iloc[0]` may raise a confusing IndexError.

**Types**
- Excel dates may be read as `datetime`, numbers (serial numbers), or strings.
  For date processing, use `pd.to_datetime(col, errors="coerce")`, then check conversion failures with `isna()`.
- Numeric columns containing text such as "1,234" or "12%" will make `astype(float)` fail.
  Use `pd.to_numeric(col, errors="coerce")` to turn unparseable values into NaN, then decide how to handle them.
- Do not compare floating-point numbers using `==`.

**Writing Excel**
- Sheet names have hard limits: **at most 31 characters**, and none of `\ / : * ? [ ]`. Violations may cause silent truncation or errors.
- `df.to_excel(path, index=False)`: omitting `index=False` adds an unwanted row-number column.
- Use `pd.ExcelWriter` for multiple sheets in one file; repeated `to_excel` calls to the same path overwrite each other.
- Writing a file currently open in Excel raises `PermissionError`; tell users to close the file first.

**CSV (if required)**
- Write CSV with `encoding="utf-8-sig"`, or Excel may display garbled text.
- When the input CSV encoding is unknown, try `utf-8` first, then `gbk` if that fails.

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Require an `argparse` positional argument plus a `sys.argv` fallback**: users rerun the script by passing a path through
  `python 脚本名.py 新文件.xlsx`. A hardcoded path handles only the current file,
  leaving users with a script they cannot run a second time.
- **Require an `if __name__ == "__main__":` guard**, with all business logic inside `main()`;
  only imports, constants, and function/class definitions are allowed at module level.
- **Convert exceptions into readable English messages plus a nonzero exit code** (`sys.exit(1)`),
  rather than showing raw tracebacks or silently producing incorrect results and exiting successfully.
- **Use only libraries on the allowlist**: `pandas` `numpy` `openpyxl` `xlsxwriter` `matplotlib`
  `datetime` `os` `sys` `json` `re` `pathlib` `argparse` `math` `collections`
  `csv` `decimal` `itertools`.
- **Forbidden**: `subprocess` `socket` `requests` `urllib` `os.system` `os.remove`
  `shutil.rmtree` `eval` `exec` `pickle.loads`, and any call that deletes files, accesses the network, or starts processes.
  This script runs on the user's own computer, not in a sandbox.
- Validate required columns and handle empty tables. These two requirements are checked separately (users will later supply
  previously unseen files; success on the current file does not prove it will work next month).
- All characters in executable code must be ASCII: do not use arrows (-> or => in non-ASCII forms), em/en dashes, or full-width punctuation.
  Chinese characters are allowed only in string literals and comments.

## Output

- `print` progress at every key step (rows read, files written),
  so users can see what the script is doing in the console.
- End with a summary: how many rows were processed and which directory contains the result.
- On errors, print **what to do**, not just that something went wrong. For missing columns, list the actual columns;
  for missing files, explain the expected usage.
