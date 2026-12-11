# MCP servers

hx speaks MCP over stdio and Streamable HTTP. A server's tools reach the model
as `mcp__server__tool`, behind the same gate as hx's own tools; a stdio
server's process runs in the same sandbox as `bash`.

<!-- run -->
```bash
hx mcp add notes --scope user -- python3 -m some_notes_server
hx mcp list
```
<!-- expect: notes -->

- **Scopes**: `user` (`~/.hx/mcp.json`), `local` (yours, for this project) and
  `project` (`.hx/mcp.json`, read only in a trusted folder). A project's server
  asks twice: may it start, and which of its tools the model may see.
- **Pinned definitions**: what you approved is what the model sees. If a
  server changes a tool's description later, that tool is held back until you
  look (`hx mcp approve NAME`).
- **Secrets**: write `${GITHUB_TOKEN}` in the entry, not the token; hx expands
  it at start and keeps the value out of every record.
- **Install, then add**: `hx mcp add` refuses `npx -y` and `uvx` (they
  download and run code at every start); install the server first.
- **Start-up**: in the interactive session servers connect behind the prompt;
  the footer and `/mcp` show which are still connecting. Your first message
  waits for them. `hx doctor` starts each approved server once and reports it.
