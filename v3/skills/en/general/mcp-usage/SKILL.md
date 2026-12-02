---
name: mcp-usage
description: "How to select and use MCP tools: read the corresponding SKILL.md first, follow tool name prefixes, use unverified tools cautiously, and handle failed calls and user denials."
---

# MCP usage guidelines

## Choose a tool
- Each active MCP server has a guide at `/.skills/mcp/mcp-<name>/SKILL.md`. Read it before use.
- Tool names include the server prefix: `filesystem_read_text_file`, `git_git_log` (the git prefix is repeated; use it exactly as shown).
- Use the built-in file tools (`ls / read_file / write_file / edit_file / glob / grep`) for files in the working directory, without MCP; use MCP only when an external system (a git repository, a web page, etc.) is needed.

## Fill arguments from examples
- The call examples in SKILL.md are actual successful calls made during registration; following their parameter format is the safest approach.
- filesystem can access only its allowed directories; use absolute paths with forward slashes.
- For git, set `repo_path` to the absolute path of the repository root.

## Unverified tools
- The section on unverified tools in SKILL.md lists tools that were not trialed during registration (write tools are excluded from trial calls by policy) or whose trial calls failed.
- Write tools require user confirmation every time. Before calling one, clearly state in your reasoning what will be written and where.
- For a read-only tool whose trial call failed, you may try once; if it fails, use another approach instead of retrying repeatedly.

## Call failure
- Use the error message to correct the parameters (common issues: treating a directory as a file, paths outside allowed directories, or missing required fields). Retry at most once for the same error.
- If it still fails, use another tool or honestly explain that this step cannot be completed. Do not fabricate results.

## User denied the request
- Do not retry or call the same type of tool again with different parameters or wording.
- Skip this step; complete, verify, and deliver the remaining work as usual. State in the summary: "This step was not executed because the user denied it."
