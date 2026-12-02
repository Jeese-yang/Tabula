<!-- prompt:plan -->
Construct trial arguments for READ-ONLY tools of an MCP server, solely to establish that they can be called successfully.

server: {name} ({launch})
Successful tools and their results (use these to infer real paths, filenames, repositories and IDs):
{context}

Tools to test (name / description / inputSchema):
{tools}

Requirements:
- Arguments must satisfy inputSchema and include all required fields.
- Use real values from the results above. Do not invent paths or IDs.
- Choose the smallest, safest arguments (e.g. list an allowed directory itself, fetch only one log entry).
- For tools marked Previous failure, correct arguments based on the error (e.g. replace a directory mistakenly passed as a file with a real returned file).
- Omit tools for which valid arguments cannot be constructed.
- If a repository/directory path is required and no real value is available above, you may use the local working directory: {cwd}
<!-- prompt:prose -->
Write the prose portion of usage instructions for this MCP server. The system generates call examples from recorded trials; do not write them yourself.

server: {name} ({launch})
Tools and trial results:
{tools}

Requirements:
- description: one sentence explaining capabilities and when to use them. The agent uses it to decide whether to read this skill.
- tool_notes: one short tip per tool (at most 40 characters), based on its description and trial results. Do not invent capabilities.
- cautions: summarize limitations from trial failures and risk levels (e.g. access is limited to allowed directories).
- Write in English.
