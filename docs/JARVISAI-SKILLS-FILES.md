# JarvisAI provider, file tools, and skills

## JarvisAI (jarvisai.to)

Codex/GPT models only — Claude is disabled on that relay. Protocol is
OpenAI **Responses** with streaming (`https://jarvisai.to/v1/responses`);
Chat Completions does not work there.

Set your own key one of three ways (never paste it anywhere else):

1. Telegram: `/jarvisai set`, paste the key as the next message. It is
   verified, stored encrypted in the credentials vault, never logged
   or echoed, and the bot tries to delete your key message — delete it
   yourself too. `/jarvisai` shows status, `/jarvisai test` checks it,
   `/jarvisai remove` deletes the saved key.
2. Dashboard Settings API: `PUT /api/settings/credentials` with
   `{"key": "jarvisai_api_key", "value": "..."}`.
   Status: `GET /api/settings/jarvisai` (never returns the key).
3. Server env: `JARVISAI_API_KEY=...`.

Switch brains with `/model jarvisai-sol` (gpt-6.1-sol),
`/model jarvisai-astra` (gpt-6.3-astra — may be paused on the relay;
replies fall back to Sol automatically), or `/model jarvisai-6`
(gpt-6-astra). If JarvisAI fails entirely, the brain falls through to
Groq/Gemini as before. Note: the relay records prompts/replies, so do
not send secrets or private code through it.

## File tools

`files.read`, `files.list`, `files.create`, `files.write`,
`files.edit`, `files.search` — all confined to the workspace root
(`JARVIS_WORKSPACE_ROOT`, default `./workspace`). Traversal, symlink
escapes, `.git` internals and secret files (`.env`, private keys) are
refused. Writes are atomic (temp file + rename), overwrites/edits keep
a timestamped backup in `.jarvis-backups/` and return a diff preview;
`dry_run=true` previews without writing. `files.read` returns a
`sha256` you can pass as `expected_sha256` to `files.edit` so a file
that changed since reading is never clobbered.

## Skills

A skill is a folder/zip containing `SKILL.md` (frontmatter `name` +
`description`, then instructions). Install from Telegram:

- `/skills` — list installed skills
- `/skills install https://github.com/owner/repo` — also zip URLs and
  raw SKILL.md URLs (https only, SSRF-guarded)
- `/skills enable|disable|remove <name>`

Or via tools: `skills.list`, `skills.install_url`,
`skills.install_local` (workspace folder/zip), `skills.enable`,
`skills.disable`, `skills.remove`. Installing never executes skill
code; archives with traversal, symlinks, secrets or binary executables
are refused. Enabled skills load into the chat prompt (bounded).
Skills live in `JARVIS_SKILLS_DIR` / `skills_dir` / `./storage/skills`.

## Permanent memory

Jarvis already has permanent memory: the Obsidian vault
(`backend/services/obsidian_vault.py`) — rules, facts and lessons,
never deleted, revision history kept, stored in
`./storage/obsidian_vault.json` mirrored to Turso so it survives
redeploys (requires `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN` on the
server; without them it is local-disk only). Use `/memory`, `/rule`,
`/lesson`, or just tell Jarvis "remember that …".
