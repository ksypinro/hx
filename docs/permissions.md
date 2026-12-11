# Permissions and trust

Every tool call goes through one gate. It looks at the call, the mode and
your rules, and decides: run it, ask you, or refuse.

**Modes** (`--permission-mode`, Shift+Tab in the session):
`default` asks before edits and before commands that are not known to be
safe; `acceptEdits` edits without asking; `plan` reads and proposes a plan
for you to approve, and changes nothing until you do; `dontAsk` refuses
whatever would have asked; `bypass` asks nothing (the sandbox still holds).

**Rules** are `tool` or `tool(pattern)`: `edit_file`, `bash(pytest *)`,
`read_file(docs/**)`, `web_fetch(domain:docs.python.org)`, `mcp__github`.
A deny beats every allow.

<!-- run -->
```bash
hx config add permissions.allow "bash(pytest *)" --scope local
hx config get permissions.allow
```
<!-- expect: bash(pytest *) -->

<!-- run -->
```bash
hx permissions check bash "pytest -q"
```
<!-- expect: allow -->

## Where settings come from

From highest to lowest: flags, `--settings`, environment, **local** (yours,
for this project, kept in `~/.hx/projects/`), **project** (`.hx/settings.json`,
committed), **user** (`~/.hx/settings.json`). `hx config list` shows the
effective value of every key and the file it came from.

## Trust

A repository can carry settings, hooks, skills, commands and MCP servers in
`.hx/`. None of it is read until you trust the folder (`hx trust`), and trust
is for the content you saw: if `.hx/` changes, hx asks again. Even trusted, a
project's settings can only make hx do *less*: it cannot allow a command, add
a network host, or switch a protection off. Its hooks run contained.

## Extensions

Hooks use Claude Code's own format and protocol (`hooks` in any settings
file); skills live in `~/.hx/skills/` or `.hx/skills/`; commands in
`~/.hx/commands/` or `.hx/commands/`. `/hooks`, `/skills` and `/agents` show
what is loaded and from where.
