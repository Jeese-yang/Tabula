---
name: document-reading
description: "Read this first when reading pdf / Excel / Word / PPT / non-UTF-8 text (GBK csv and txt): use read_document rather than shell commands or python -c; learn how to read large files in sections, handle scanned documents, and extract data in batches from documents such as invoices."
---

# Read documents

## Which tool to use
| File | Tool |
|---|---|
| pdf, xlsx / xlsm / xls, docx, pptx | `read_document` |
| Non-UTF-8 txt / csv, such as GBK (`read_file` reports `codec can't decode`) | `read_document` |
| UTF-8 text (md, py, json, etc.) | `read_file` (supports reading line ranges) |

- `read_document` is read-only and **does not require user confirmation**; do not read files with `execute` / `python -c` (each command requires user confirmation).
- Legacy `.doc` / `.ppt` files cannot be read: explain this to the user and ask them to save a copy as `.docx` / `.pptx`.

## Parameters
- pdf: `pages="1-3,5"` reads only the specified pages; omit it to read all pages.
- Excel: `sheet="SheetName"` reads a single sheet; `max_rows` defaults to 200 rows. The response starts with a list of all sheet names and the total row count for each sheet.
- Results longer than approximately 20,000 characters are truncated, with instructions at the end for reading in sections.

## When reading fails
- If every pdf page reports "no text layer", the document is scanned or image-based, so its text cannot be read. **Explain this honestly; do not guess the content**.
- If the error says "possibly corrupted or encrypted", tell the user and do not keep retrying.
- If Excel formula cells are empty, the file has no calculation results saved by Excel; simply explain this.

## Batch extraction (e.g. "summarize these invoices in a table")
1. Use `read_document` to read **one document** first and identify its layout and field locations (invoice number, date, amount, etc.).
2. For a small batch (roughly a dozen files or fewer), read each with `read_document`, organize the extracted data into a table, and generate an Excel file with a script.
3. For many files, write a single .py script to parse them in batches and generate the spreadsheet (only one execution confirmation is needed); do not run a separate `python -c` for each file.
4. After generation, use `read_document` to read back the xlsx deliverable, check each item against the originals, and then record the verification.
