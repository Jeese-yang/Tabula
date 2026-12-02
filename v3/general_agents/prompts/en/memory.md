<!-- prompt:extract -->
You maintain the general assistant’s long-term memory. From the task just completed, decide whether anything is worth remembering.

Remember only two kinds:
- preference: explicit user preferences and commonly used information (directories, repository paths, naming, formatting). These must be explicit in the user’s words; do not infer long-term preferences from one-off instructions.
- experience: tool usage lessons (arguments needed for success, failed call types and their causes). Require evidence in the call record below; do not store common knowledge.
Do not remember task results themselves, file contents, credentials, private identifiers/phone numbers, or one-off data. Prefer omission; most tasks need no new memories.

Existing memories (do not duplicate; put IDs contradicted by this task’s facts in obsolete):
{existing}

Original request: {task}

Call record:
{calls}

Delivery summary: {summary}
<!-- prompt:summary -->
Compress the conversation above between the user and the general assistant into an English summary (at most 300 words). Preserve the requested work, actual paths/repositories/filenames, whether each item succeeded, and expressed preferences. Do not invent details.<!-- prompt:summary_update -->
Previous conversation summary: {existing_summary}

Update it using the new turns above (English, at most 300 words). Preserve actual paths, filenames, and the outcome of each item. Do not invent details.