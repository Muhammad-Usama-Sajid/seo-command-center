---
description: Run the site's AI-visibility checks - answer each tracked prompt with web search and record the answer, so the app can see whether AI assistants cite the site. Use when asked to check AI visibility, GEO, or whether ChatGPT/Claude/Perplexity mention the business.
argument-hint: "[site name]"
---

Run the AI visibility checks for `$ARGUMENTS` (if empty, use `list_sites`).

1. Call `ai_visibility_tasks`. It lists the prompts that are due and how to check them. If there are no prompts yet, show the `suggested_prompts` and ask the owner which to track (record_ai_answer adds a prompt the first time it is used).
2. For each due prompt, one at a time:
   - Search the web as an ordinary user asking that question would.
   - Write the answer you would really give, in 3-6 sentences, citing the sources you relied on.
   - Call `record_ai_answer` with `engine: "claude"`, your answer text and the list of source URLs.
3. Do not favour the owner's site. Mention it only if your sources justify it: the point is to measure, not to promote.
4. End with a short table: prompt, cited (yes/no), named (yes/no), who was cited instead. Point out the gaps (competitors cited, the site not) and suggest which page would answer each gap better.

Recording an answer changes nothing on the website; it is stored locally.
