# hx

A coding agent for your terminal. You describe a change; hx reads your code,
edits files, runs commands in a sandbox, and shows you every step. It works
with any model behind OpenRouter, OpenAI or Anthropic, and every session is
recorded to a file you can replay, resume or fork.

```text
$ hx "the date parser rejects ISO weeks; fix it and run the tests"
```

## Three answers first

- **What happens to my files?** hx edits inside the folder you started it in.
  Every message is a checkpoint: `/rewind` (or Esc Esc) puts your code, the
  conversation or both back where they were. See [sessions](docs/sessions.md).
- **What can it run on my machine?** Every command goes through a permission
  gate (you are asked, or a rule you wrote answers) and runs in a sandbox: the
  OS sandbox on macOS, or one Docker container per session. Network is off
  unless you allow a host. See [permissions](docs/permissions.md) and
  [sandbox](docs/sandbox.md).
- **What will it cost?** `/cost` shows tokens and dollars for the session, by
  model, with where each number came from; `--max-budget-usd` stops a run at a
  limit. See [cost](docs/cost.md).

## Install

hx needs Python 3.10+ on macOS or Linux.

<!-- live -->
```bash
pipx install git+https://github.com/ksypinro/hx
mkdir -p ~/.hx && printf 'OPENROUTER_API_KEY=%s\n' "sk-or-..." > ~/.hx/.env && chmod 600 ~/.hx/.env
hx doctor
```

`hx doctor` checks Python, the install, your key, settings, trust, the sandbox,
Docker, MCP servers and storage, and prints the fix for anything wrong.

## Next

- [Quickstart](docs/quickstart.md): a first task in five minutes
- [Settings](docs/config.md) and `hx config`; [troubleshooting](docs/troubleshooting.md)
- [MCP servers](docs/mcp.md); [tools](docs/tools.md); reference:
  [flags](docs/reference/flags.md), [slash commands](docs/reference/commands.md),
  [events](docs/reference/events.md)
- Working on hx itself: [DEVELOPMENT.md](DEVELOPMENT.md) (the free suite and
  every milestone's definition of done)

hx was built in public, one milestone at a time, as the code half of a course
on harness engineering:
[ksypinro/agent-harness-engineering](https://github.com/ksypinro/agent-harness-engineering)
(read online at https://ksypinro.github.io/agent-harness-engineering/). Each
milestone is tagged (`m0` … `m22`). Licensed MIT; see [LICENSE](LICENSE).
