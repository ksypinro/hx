# hx

<p align="center">
  <img src="docs/media/hx-intro.gif" width="800" alt="An animated introduction to hx: the agent reads code, edits files and runs commands in a sandbox; a permission gate, a sandbox and checkpoints keep you in control; any model; every session on record; and a loop by which hx improves itself.">
</p>

**A coding agent for your terminal.** You describe a change; hx reads your
code, edits files, runs commands in a sandbox, and shows you every step. It
works with any model behind OpenRouter, OpenAI or Anthropic, every command
goes through a permission gate you control, and every session is recorded to a
file you can replay, resume or fork.

```text
$ hx "the date parser rejects ISO weeks; fix it and run the tests"
```

## Watch the tour

A 13-chapter video tour shows each part of hx at work on a small project, from
a first task to hx improving itself. Each chapter is also a script in
[tutorial/](tutorial/), so the videos are re-recorded exactly whenever hx
changes, and each has a narration script beside it.

| | chapter | what you'll see |
|---|---|---|
| 00 | [hx in one minute](tutorial/ch00/narration.md) | failing tests to a fix from one sentence, what it cost, the session on record |
| 01 | [Install and check](tutorial/ch01/narration.md) | `hx doctor`, settings with their sources |
| 02 | [A first task](tutorial/ch02/narration.md) | the banner, tools at work, approving an edit, `/status` |
| 03 | [Safety](tutorial/ch03/narration.md) | the permission gate, deny rules, credentials never read, the sandbox, modes |
| 04 | [Undo anything](tutorial/ch04/narration.md) | `/diff`, Esc Esc, restoring code from a checkpoint |
| 05 | [Sessions](tutorial/ch05/narration.md) | naming, resuming, branching and replaying a session |
| 06 | [Context and cost](tutorial/ch06/narration.md) | `/context`, `/cost`, `/compact`, a hard budget |
| 07 | [Memory, commands and skills](tutorial/ch07/narration.md) | `/init` and `HX.md`, a slash command of your own, a skill |
| 08 | [Hooks](tutorial/ch08/narration.md) | a hook that blocks `rm -rf`, a Stop hook that wants green tests, trusting a repo |
| 09 | [Subagents](tutorial/ch09/narration.md) | `explore`, an agent of your own, what delegation costs |
| 10 | [MCP servers](tutorial/ch10/narration.md) | adding a server, its tools behind the same gate |
| 11 | [Scripting with print mode](tutorial/ch11/narration.md) | `hx -p`, pipes, JSON output, `dontAsk` for CI |
| 12 | [How hx improves itself](tutorial/ch12/narration.md) | a replay of a real round of the evolution loop |

In the videos the model's replies are scripted, so every take is identical and
costs nothing. Everything else on screen is hx itself: the tools, the gate, the
sandbox, the records.

## What hx does

**It works where you work.** An interactive session in the terminal, a single
task from the shell (`hx "..."`), or a scriptable run that prints a result and
exits (`hx -p "..."`, with JSON or a stream of events for programs). It reads,
searches and edits files, runs commands, keeps a task list, asks you questions
when it needs to, and can plan before it changes anything.

**You stay in control.**

- **What happens to my files?** hx edits inside the folder you started it in.
  Every message is a checkpoint: `/rewind` (or Esc Esc) puts your code, the
  conversation or both back where they were. See [sessions](docs/sessions.md).
- **What can it run on my machine?** Every command goes through a permission
  gate (you are asked, or a rule you wrote answers) and runs in a sandbox: the
  OS sandbox on macOS, or one Docker container per session. Network is off
  unless you allow a host. Credentials such as `.env` are never read, in any
  mode. See [permissions](docs/permissions.md) and [sandbox](docs/sandbox.md).
- **What will it cost?** `/cost` shows tokens and dollars for the session, by
  model, with where each number came from; `--max-budget-usd` stops a run at a
  limit. See [cost](docs/cost.md).

**Every session is on record.** Each session is one file, written as it
happens. List them with `hx sessions`, resume one by name, fork it to try an
idea without touching the original, or replay it to check that hx still makes
the same calls.

**You can extend it.** Yours live in `~/.hx/`; a project's live in its `.hx/`
folder and load only after you trust that folder (`hx trust`), with trust
pinned to the files' contents.

- **Memory:** `HX.md` in a project holds its commands and rules; `/init` drafts
  one, and every session in that folder loads it.
- **Commands:** a Markdown file in `commands/` becomes a slash command.
- **Skills:** folders of instructions and scripts that hx loads only when a
  task needs them.
- **Hooks:** programs that run before or after a tool, or when the model wants
  to stop, written in Claude Code's hook format, so existing hooks work
  unchanged.
- **Subagents:** fresh agents with their own context, for one job each:
  `explore` and `general` are built in, and you can define your own in Claude
  Code's agent format. A definition can make an agent do less than its parent,
  never more.
- **MCP servers:** `hx mcp add` connects one; its tools go through the same
  gate. See [MCP](docs/mcp.md).

**It improves itself.** hx mines its own recorded sessions for what goes
wrong, proposes an edit to itself with a prediction of what it will change,
tests the edit against hx as it is, and commits it only if the prediction
holds. A person still reviews every change. Chapter 12 of the tour replays a
real round.

## Install

hx needs Python 3.10+ on macOS or Linux.

<!-- live -->
```bash
pipx install git+https://github.com/ksypinro/hx
mkdir -p ~/.hx && printf 'OPENROUTER_API_KEY=%s\n' "sk-or-..." > ~/.hx/.env && chmod 600 ~/.hx/.env
hx doctor
```

`hx doctor` checks Python, the install, your key, settings, trust, the sandbox,
Docker, MCP servers and storage, and prints the fix for anything wrong. For
OpenAI or Anthropic directly, put `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` in
the same file.

## Use it

**A session.** Run `hx` in your project, type what you want, and press Enter.
While hx works you can keep typing: a message sent mid-task steers it at the
next step.

| key or command | what it does |
|---|---|
| Esc | stop the current step; in a dialog, answer no |
| Esc Esc | open the checkpoints, to restore code, conversation or both |
| Shift+Tab | cycle the mode: `default` asks before edits, `acceptEdits` doesn't, `plan` changes nothing until you approve a plan |
| `/help` | keys and every command |
| `/cost`, `/context` | what the session has spent, and what is in the model's window |
| `/diff` | the working tree's changes |
| `/model NAME` | switch the model for the next message |
| Ctrl+D | leave |

**One task from the shell.** `hx "fix the failing tests"` opens a session
with that as its first message. `hx -p "..."` runs it without the interface,
prints the answer, and exits; add `--permission-mode acceptEdits` to let it
edit without asking.

**Pick up where you left off.**

```bash
hx sessions                      # this project's sessions, newest first
hx -c                            # continue the most recent one
hx -r coupon-fix                 # resume one by id or name (name it with --name)
hx -r coupon-fix --fork-session  # continue a copy; the original is untouched
```

**In scripts and CI.** Standard input becomes part of the prompt, the output
can be one JSON result or a stream of events, and the exit code says whether
the run succeeded.

```bash
git diff | hx -p "write a one-line commit message for this diff"
hx -p "fix the lint errors" --permission-mode dontAsk --output-format json --max-budget-usd 0.50
```

`dontAsk` refuses anything that would have asked a person, and the JSON lists
each refusal with the rule behind it.

**Set your own rules.** Ask the gate what it would do, and add a rule when you
disagree. A deny rule beats every allow.

<!-- run -->
```bash
hx permissions check bash "git push origin main"
hx config add permissions.deny "bash(git push *)" --scope user
hx permissions check bash "git push origin main"
```
<!-- expect: decision: ask -->
<!-- expect: decision: deny -->

`hx config list` shows every setting and the file it came from.

## Documentation

- [Quickstart](docs/quickstart.md): a first task in five minutes
- [Sessions](docs/sessions.md), [permissions](docs/permissions.md),
  [sandbox](docs/sandbox.md), [cost](docs/cost.md), [tools](docs/tools.md),
  [MCP servers](docs/mcp.md)
- [Settings](docs/config.md) and `hx config`; [troubleshooting](docs/troubleshooting.md)
- Reference: [flags](docs/reference/flags.md),
  [slash commands](docs/reference/commands.md), [events](docs/reference/events.md)
- The video tour: [tutorial/](tutorial/), with how to re-record it
- Working on hx itself: [DEVELOPMENT.md](DEVELOPMENT.md) (the free suite and
  every milestone's definition of done)

## How hx was built

hx was built in public, one milestone at a time, as the code half of a course
on harness engineering:
[ksypinro/agent-harness-engineering](https://github.com/ksypinro/agent-harness-engineering)
(read online at https://ksypinro.github.io/agent-harness-engineering/). Each
milestone is tagged (`m0` … `m22`).

Licensed MIT; see [LICENSE](LICENSE).
