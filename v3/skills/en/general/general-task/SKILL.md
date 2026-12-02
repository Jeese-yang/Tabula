---
name: general-task
description: "Standard workflow for general tasks: plan → execute → read back, verify, and record → review → deliver. Read this first when receiving any open-ended task."
---

# General task workflow (SOP)

This is the recommended workflow. System gates enforce the requirements: delivery requires passing verification, and evidence must come from actual successful tool calls.

## 1. Planning
- Start with `write_todos` to list 3–7 steps, specifying the output of each step (which file or record).
- Use `ls` / `glob` to inspect the working directory first; do not guess filenames.
- Before using MCP for an external system (a git repository, a web page, etc.), read the corresponding `/.skills/mcp/mcp-<name>/SKILL.md`.

## 2. Execution
- Mark each todo as completed as soon as the step is done; do not wait until the end.
- Tool responses end with `〔call_id=xxx〕`; record the IDs of key calls for verification records later.
- All files are in the working directory (`/` is the folder selected by the user): use `write_file` to create files and `edit_file` to change existing files (neither requires user confirmation; each command execution does).

## 3. Read-back verification
- Read back what you have written to confirm it; do not infer success from the arguments supplied when writing:
  - After writing a file → read it back with a file-reading tool and check the content;
  - After running a command → check the exit code and output;
  - After changing git → check the status / log again.
- Register the verification with `record_verification`: describe how you verified in `method`, put the read-back call ID in `evidence_call_ids`, and set `passed` honestly.
- If the read-back reveals a problem, fix it and verify again; do not relabel `passed=false` as a pass.

## 4. Review (recommended)
- `task(subagent_type="reviewer", description="User's original request: …\nDeliverable files: /…\nExternal artifacts: …")`
- The review only lists concerns and does not block you. Fix what you can; disclose anything you cannot fix in the summary.

## 5. Delivery
- `submit_deliverable(files=[deliverable files in the working directory, e.g. /reports/summary.md], summary=…)`. Use `files=[]` when there are no new files or the artifacts are outside the working directory.
- The summary must state what was done, where the artifacts are, and which steps could not be completed and why (for example, "The user denied the write operation, so it was not executed").
- If delivery is rejected, address the reported issues (perform missing verification or check the path if a file does not exist); do not just rephrase the submission and force it through.
