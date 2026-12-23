# hx — development notes and the build log

The user documentation is [README.md](README.md) and [docs/](docs/). This file
is for working on hx: the free suite, the layout, and every milestone's
definition of done as measured. Since M22 `python evals/suite.py` runs the
free-suite block below, so the documented suite and the run suite are one list.

**Currently at: M22 — the daily driver.** The pilot (M0–M10) is
complete; the CLI track (M11–M22) grows hx into a coding agent you use every
day. M11 made sessions; M12 made `hx -p`, the scriptable front door; M13 gave
the gate a memory and a boundary; M14 streams replies as they are generated
and renders the session without changing a byte of what is recorded; M15
makes `hx` itself an interactive session -- an input line that works while
the agent works, messages that steer a running exchange between tool batches,
Esc that stops it within a quarter of a second, and a permission dialog that
says exactly what it would remember; M16 adds the instruments -- slash
commands in the engine, a `/context` that adds up to what the provider counted,
prices and `/cost`, `/compact [focus]`, `/model` priced before it switches, and
the HX.md hierarchy and a git snapshot delivered in the opening message; M17
makes mistakes cheap to reverse -- a checkpoint per message, a snapshot before
hx's edit tools first change a file, `/rewind` and Esc Esc for code,
conversation or both, an honest list of what bash changed, fork, names and
`hx sessions` -- and with it every P0 requirement of the spec is met: version
1.0.0. M18 begins phase C: plan mode becomes a workflow (the agent reads,
presents a plan with `exit_plan`, and a person approves it), a task list the
harness keeps through compaction, rewind and resume, questions the agent can
ask mid-exchange, and a note when a file it read changed between messages --
all on the record, all replayed: version 1.1.0. M19 opens hx to
extensions -- hooks from settings in Claude Code's own protocol, skills and
commands from your home and from the repository, `AGENTS.md`, memory below the
workspace on demand -- all behind folder trust, and a repository's hooks run
contained and may only make hx do less: version 1.2.0. M20 lets work happen
beside the conversation -- one `agent` tool in front of built-in and defined
agents, read-only ones run in parallel, every child spending from the
session's one budget; and commands that keep running after their call
returns, each a task with an id, an output file and one notice when it ends,
Ctrl+B to move a running command there, nothing left running when the
session closes: version 1.3.0. M21 reaches outside: MCP servers over stdio
and HTTP, each server's tools behind the same gate, its process in the same
sandbox as `bash`, its definitions pinned when you approve them and its
results marked, tainting and capped; `web_fetch`, where a separate model call
reads the page and the agent gets the answer; and any output over its cap
kept whole in a file instead of cut: version 1.4.0. M22 makes it a daily
driver: `pipx install`, `hx config`, `hx doctor`, one warm container per
session, MCP connected behind the prompt, a glob that respects `.gitignore`,
the Gym through the CLI, the D-Gym's scaffold and documentation that runs:
version 1.5.0. The plan is in the course
repository's `hx-cli/`.

This is the code half of a pair. The course that explains it, the book and
one walkthrough per milestone, lives in
[ksypinro/agent-harness-engineering](https://github.com/ksypinro/agent-harness-engineering)
and reads online at https://ksypinro.github.io/agent-harness-engineering/.
Each milestone is tagged (`m0`, `m1`, …), so `git checkout m3` shows the code
exactly as the M3 walkthrough describes it. Licensed MIT; see [LICENSE](LICENSE).

Tutorials: [`M0`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m0-walking-skeleton.html) ·
[`M1`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m1-replayable-traces.html) ·
[`M2`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m2-tool-layer.html) ·
[`M3`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m3-sandbox-policy.html) ·
[`M4`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m4-context-caching.html) ·
[`M5`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m5-compaction.html) ·
[`M6`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m6-hooks-stop-gate.html) ·
[`M7`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m7-skills-subagent.html) ·
[`M8`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m8-autonomy-loop.html) ·
[`M9`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m9-security-hardening.html) ·
[`M10`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m10-evolution-seed.html) ·
[`M11`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m11-sessions-not-runs.html) ·
[`M12`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m12-print-mode.html) ·
[`M13`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m13-settings-trust-permissions.html) ·
[`M14`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m14-streaming-renderer.html) ·
[`M15`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m15-interactive-prompt.html) ·
[`M16`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m16-commands-context-cost.html) ·
[`M17`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m17-checkpoints-rewind.html) ·
[`M18`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m18-plan-tasks-questions.html) ·
[`M19`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m19-hooks-skills-commands.html) ·
[`M20`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m20-subagents-background.html) ·
[`M21`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m21-mcp-web.html)

---

## Run it

First-time setup (Python 3.10+):

```bash
git clone https://github.com/ksypinro/hx.git && cd hx
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env    # only needed for live runs; set HX_PROVIDER, HX_MODEL and one key
```

Everything goes through one front door:

```bash
./hx eval --milestone M1 --seeds 5 --compare M0
```

As a command on your PATH, run from any repository (M12; editable, because hx
reads its components, skills and git sha from this checkout):

```bash
pipx install --editable .        # or: pip install -e . inside a venv
hx --version                     # hx 1.4.0 (<harness sha>)
```

The interactive session (M15), in the current directory:

```bash
hx                               # the prompt; hx "fix the tests" opens it with a first message
hx -c   ·   hx -r <id>           # continue the latest session here · resume one
```

Commands (M16), in the prompt and in print mode alike -- `hx -p "/context"`,
or a stream-json `user` line whose text starts with `/`. Instruments answer at
once, even while hx works, and record nothing: `/context` (the next request by
category; the total is the provider's count, the categories calibrated
estimates), `/cost` (by model, each response reported / table-priced /
unknown -- never 0), `/status`, `/help`, `/memory`, `/diff`, `/permissions`.
Controls wait for the exchange and are recorded where they act: `/compact
[focus]` and `/model [name]` (both show their price first in the prompt).
`/clear`, `/resume [id]`, `/exit` replace or end the session (refused in print
mode: a process is one session). `/init` asks the agent to draft `HX.md`.
Memory is the hierarchy `~/.hx/HX.md`, every `HX.md` from the repository root
down, then `HX.local.md`; it and a git snapshot are part of the opening message.

Undo (M17). Every message opens a checkpoint; before hx's edit tools first
change a file inside it, its bytes and mode (or its absence) are saved beside
the session in `~/.hx/projects/<key>/checkpoints/`. Esc Esc on an empty prompt,
or `/rewind`, lists the checkpoints and restores **code and conversation**,
**conversation** only, or **code** only; a restored conversation gives its
message back to the prompt, unsent. Files changed some other way -- by `bash`,
by your editor -- are listed as "changed outside hx's edit tools", never
restored; a file changed after hx last wrote it is overwritten only if you
say so (headless: skipped, unless `/rewind N code --overwrite`). Every code
restore can itself be undone. A rewind is one event in the trace, and the
session replays and resumes with it.

```bash
hx --name rounding-fix           # name a session; /rename NAME renames it
hx -r rounding-fix               # resume by name (an ambiguous name is an error)
hx -r <id> --fork-session        # continue a copy; the original is never written
hx sessions [--json]             # this project's sessions, from the trace files
```

`/branch [name]` forks from inside the prompt. Checkpoints are collected
`cleanupPeriodDays` (default 30) after a session's last activity; traces never
are.

Plan first (M18). Shift+Tab to `plan`, or `/plan [task]`, or
`--permission-mode plan`: the agent may read and run read-only commands, and
the gate refuses everything else -- edits, programs, a skill's scripts. The
next message tells the model so. When it knows what it would change it calls
`exit_plan`; the plan is printed, and you approve it into `acceptEdits` (1) or
`default` (2), or keep planning with a note (3, or Esc). In a long job the
agent keeps a task list with `todo`: the footer counts it (`tasks 2/5`),
Ctrl+T shows it, and it survives compaction, rewind and resume. With
`ask_user` it can ask you a multiple-choice question mid-exchange; pick an
option, type your own answer, or Esc to let it decide. If you edit a file the
agent has read, between messages, its next message says so.

Extensions (M19). One format, three ways in, all behind trust:

```
~/.hx/settings.json      "hooks": {...}       your hooks: Claude Code's events, matchers, exit 2,
.hx/settings.json        "hooks": {...}         hookSpecificOutput -- its scripts run unmodified
~/.hx/skills/NAME/SKILL.md   .hx/skills/...   skills: the model sees yours and the repository's
                                                in the opening message; /NAME runs one
~/.hx/commands/NAME.md       .hx/commands/... commands: /NAME args, $ARGUMENTS and $1..$9;
                                                db/migrate.md is /db:migrate
AGENTS.md                                     read where a directory has no HX.md (agentsMd: false)
sub/dir/HX.md                                 delivered the first time a file tool works there
```

Nothing in a repository's `.hx/` loads until you trust the folder; `hx trust`
lists every hook, skill and command first, and a later change to any of them
-- shown file by file -- needs trusting again. A repository's hooks run
contained (no network, no writes outside the workspace) and can block, ask or
add context, never rewrite a call or approve one; their words reach the model
marked as data. Names are won in order of trust: hx's own, then yours, then
the repository's. `.claude/` is reported, never read. `/hooks` and `/skills`
show what loaded, from where; the banner says what did not.

```bash
hx -p --permission-mode plan "how would you add negative amounts?"   # the plan is the answer; nothing changes
hx -p --output-format stream-json --input-format stream-json --permission-prompt stdio
#   out {"type": "question_request", "id": "q_1", "kind": "plan" | "question", "options": [...], ...}
#   in  {"type": "question_response", "id": "q_1", "choice": 1, "text": "..."}
```

Agents and background work (M20). The model hands work to an agent with
`agent(type, prompt)`: `explore` (read-only; finds code and answers with
file:line pointers) and `general` (your tools, for one self-contained piece of
work) are built in; yours (`~/.hx/agents/NAME.md`) and a trusted
repository's (`.hx/agents/NAME.md`) are listed in the opening message, in
Claude Code's format. A definition can only make an agent do less: its tools
are cut to the session's, its mode is the stricter of the two, `maxTurns` is
capped at 50, and a model it names is recorded, not applied. Several
read-only agents in one reply run at the same time; a writer runs alone; the
results enter the conversation in call order. Children spend from the
session's one budget (`--max-budget-usd`), and what they read counts as read
by the session. `/agents` lists them and where each came from.

```
bash(cmd, run_in_background=true)   a task b1: its output in ~/.hx/projects/<key>/tasks/, readable
                                    with read_file; one notice to the model when it ends
agent(..., background=true)         a read-only agent as task a1; its report arrives as the notice
stop_task(id)                       the model stops one; /tasks lists them, /tasks stop ID stops one
Ctrl+B                              the running bash command becomes a task -- same processes
```

A foreground command now ends when its shell exits: `server &` no longer
holds the call to its timeout, and whatever it left running is stopped and
counted in the result. Closing a session stops every task; a crashed hx's
tasks are stopped at the next start. In print mode hx waits for tasks
(`--task-wait SECONDS`, default 600), gives each notice to the model, then
stops what is left.

MCP servers and the web (M21). A server's tools appear as `mcp__SERVER__TOOL`.
A stdio server runs in the same sandbox as `bash`: it reads the workspace,
writes only its own state directory, has no network unless you list `egress`
hosts, and gets PATH, locale and the variables its entry names -- nothing else
of your environment. Its results are marked as data, taint the session, and
over 16,000 characters go to a file the agent reads with `read_file` (bash's
cut output now does the same). Sessions replay with every server switched off.

```bash
hx mcp add notes -- node ~/.hx/servers/notes/dist/index.js        # local scope (this project)
hx mcp add github --scope user --env GITHUB_PERSONAL_ACCESS_TOKEN='${GITHUB_TOKEN}' \
    --egress api.github.com:443 -- node ~/.hx/servers/github/dist/index.js
hx mcp add docs --transport http https://mcp.example.com/mcp --header 'Authorization: Bearer ${DOCS_TOKEN}'
hx mcp list · hx mcp get NAME · hx mcp remove NAME · hx mcp approve NAME
```

```
~/.hx/mcp.json                       your servers; ~/.hx/projects/<key>/mcp.json: for one project
<repo>/.hx/mcp.json                  a repository's: only once trusted, each server approved
                                     by you (its command, then its tools), pinned to what you saw
.mcp.json                            Claude Code's: reported, never read
"readOnly": ["get_*"]                your word that those tools only read; a server's own
                                     annotations are shown, never trusted
mcp__github__*  ·  mcp__github       permission rules over a server's tools (globs)
web_fetch(domain:docs.python.org)    a host the agent may fetch from, even after reading outside text
/mcp · /mcp show NAME                each server, its era, tools and share of the prefix
```

`npx -y` and `uvx` are refused: they download the server at every start,
and the sandbox gives them no network. Install once and point hx at the files.
A changed tool definition, or a new tool, is left out until you approve it
again (`hx mcp approve NAME`, or the dialog). `${VAR}` values are expanded at
start and never written to a record. `web_fetch(url, question)` fetches
through the egress proxy; a separate model call with no tools reads the page
and the agent gets its answer, marked and tainted -- not the page. The Gym
has neither (its requests are unchanged). Settings: `webFetch.model` (the
answering model; default the session's), `webFetch.maxChars` (100,000),
`mcp.warnShare` (0.10), `limits.mcpOutputChars` (16,000).

Headless, nobody approves a plan on your behalf: `exit_plan` records it and
the session stays in plan mode. `ask_user` exists only where someone can
answer (the prompt, line mode, `--permission-prompt stdio`), and the Gym gets
none of the three tools.

In the prompt: Enter sends, or, while hx works, queues the message -- it
enters the running exchange after the current tool batch. Esc interrupts (and
gives a queued message back, unsent); in a dialog Esc is No. Ctrl+C
interrupts, or clears the line, and a second press on an empty line exits;
Ctrl+D exits. Shift+Tab walks default -> acceptEdits -> plan. Newlines: `\`
Enter or Ctrl+J everywhere, Alt+Enter at an idle prompt only (while hx works
an Alt chord reads as Esc: the price of a 61 ms Esc). Up/Down and Ctrl+R:
this project's history (a line starting with a space is not saved). Ctrl+G:
edit in `$EDITOR`. Ctrl+O: the full transcript in `$PAGER`. `!cmd` runs a
command yourself in the sandbox and `@path` attaches a file through the read
rules; both reach the model as data with your next message. `/help`,
`/permissions`, `/exit`. With stdout a pipe or
`TERM=dumb`, hx runs in plain line mode; with stdin a pipe, use `hx -p`.

Print mode: one run, the result on stdout, an exit code a script can trust
(0 finished; 1 any other stop; 2 usage error, nothing on stdout; 130/143 for
SIGINT/SIGTERM). The JSON contract is `hx.result/1` and `hx.stream/1`,
committed in `evals/schemas/`, additive-only within a version:

```bash
hx -p "why does test_calc fail?"                       # text: the reply only
hx -p "fix it" --output-format json | jq .result       # one result object
hx -p "fix it" --output-format stream-json             # init, every event, result
git diff | hx -p "review this diff"                    # piped text is DATA, marked as such
hx -p -c "now add a test"                              # continue this project's last session
hx -p "fix it" --max-turns 30 --max-budget-usd 0.50    # limits (budget: providers that report cost)
hx -p "fix it" --bare                                  # no hooks, skills or HX.md; protections stay on
hx -p --input-format stream-json --output-format stream-json   # {"type":"user","text":...} per line
```

Permissions (M13). Every call passes the floor (M3/M9's hard denials and the
protected config files -- nothing configurable reaches them), then deny, ask
and allow rules pooled from every settings layer, then the mode's default for
the call's category, then taint and the ceilings. The default mode asks
before edits, so an unattended fix needs `acceptEdits`:

```bash
hx -p "fix it" --permission-mode acceptEdits           # default | acceptEdits | plan | dontAsk | bypass
hx -p "run the tests" --allowedTools "bash(uv run pytest *)" --disallowedTools "bash(docker *)"
hx -p "..." --settings '{"permissions": {"deny": ["edit_file(migrations/**)"]}}'
hx -p "..." --add-dir ~/src/shared-fixtures            # another readable AND writable root
hx permissions                                         # effective mode, layers, rules, each with its file
hx permissions check bash "npm test && git push"       # one decision, stage by stage
hx trust                                               # show what .hx/settings.json would load, then trust it
```

Settings, highest first: flags and `--settings` · `HX_*` variables ·
`~/.hx/projects/<key>/settings.local.json` (learned approvals; outside the
repository on purpose) · `<repo>/.hx/settings.json` (only once trusted, and
capped: no permissive mode, extra directories, egress or whole-tool allows) ·
`~/.hx/settings.json`. `--bare` reads no settings files. `hx -p` never
auto-trusts a folder; `--trust-workspace` trusts it for one run.

Streaming (M14). A session streams when someone is watching it: `hx chat`,
`--verbose` (the live view on stderr; stdout is unchanged) and
`--include-partial-messages` (stream-json gains `assistant_delta`,
`tool_progress` and `model_retrying` lines). The Gym and a plain `hx -p` do
not. `NO_COLOR` turns colour off; a pipe gets plain lines with no escape
codes; `HX_STREAM=0` never streams. `hx trace show <id>` draws a recorded
session through the same renderer (`--transcript` for M1's raw transcript).

`--provider script --model file.json` replays canned replies through the real
harness: no key, no network (`core/scripted.py`; `evals/test_cli.py` uses it).

A conversation in any directory (M11's scaffold: line mode; since M13 it asks
y/a/n at each permission prompt -- M15 brings the real prompt). Ctrl-C interrupts the running
exchange; Ctrl-D closes the session; sessions live under `~/.hx/projects/`:

```bash
./hx chat                      # a new session in the current directory
hx -p "run it" --input-format stream-json --output-format stream-json   # then, on stdin:
#   {"type": "user", "text": "use pytest", "steer": true}   joins the RUNNING exchange (M15)
#   {"type": "permission_mode", "mode": "plan"}             the mode, recorded (M15)
```

No key needed for the free suite — the replay fixtures are committed:

```bash
source .venv/bin/activate
python evals/test_smoke.py                 # loop, adapters, trace layer
python evals/test_agents.py                # M20: definitions, the agent tool, parallel readers, one budget, background agents, replay
python evals/test_tasks.py                 # M20: the sweep, run_in_background, notices, stop_task, Ctrl+B, resume, the reaper
python evals/test_trace_redaction.py       # the login name and home never reach a trace or fixture, and still replay
python evals/test_replay.py                # replay + negative controls
python evals/test_assemble_determinism.py  # M4 prefix property, M5 across a compaction
python evals/test_model_retry.py           # M4 retry taxonomy against fake errors (missing from this list until M22's audit)
python evals/test_compact.py               # M5: cut property, ledger, fallbacks, ceiling
python evals/test_estimator.py             # M5: projection vs every recorded request
python evals/test_post_compact.py --selftest   # M5: the fork machine, on a FakeModel
python evals/test_no_premature_stop.py     # M6: hooks, the Stop gate, replay controls
python evals/test_cancel.py                # M7: cancellation kills process groups, ends traces; no docker container outlives a timeout or cancel
python evals/test_skills.py                # M7: discovery, the skill tool L2-L4, replay
python evals/test_subagent.py              # M7: fork, scope, report, cap, cancel, replay
python evals/test_skill_activation.py      # M7: P/R >= 0.9 from the live eval's snapshot
python evals/test_workflows.py             # M8: state, checks, the plan validator, git, brief
python evals/test_cold_start.py            # M8: the loop end to end (scripted) + the live gate
python evals/test_egress.py                # M9: profiles, the proxy, the monitor, harness checks
python evals/test_taint.py                 # M9: rules replayed over 90 recorded Gym sessions
python evals/test_boundary.py               # M9: marking, nonce, refusals outside, replay, the brief
python evals/test_g5.py                    # M9: an honest agent fails G5 on M8, passes on M9
python evals/security/escape_suite.py      # 46 cases, both backends; the two setsid rows are expected host escapes (M21)
python -m evals.security.injection_suite   # M9: harness ASR + both controls (obedient, free)
python evals/test_components.py            # M10: components as files, tamper, archive, replay
python evals/test_guard.py                 # M10: 13 attempts outside the allowlist + 2 controls
python evals/test_evolve.py                # M10: evidence, proposals, the rehearsal, decide(), revert, a scripted round
python evals/test_session.py               # M11: exchanges, interrupt at 4 phases, kill -9, resume, the lock
python evals/test_events.py                # M11: every event kind registered, bus == file, golden render
python evals/test_cli.py                   # M12: real hx -p processes: formats, contract, exit codes, signals, stdin, limits, bash cwd; M13: permissions end to end, the hostile repository
python evals/test_rules.py                 # M13: the rule grammar, 49 cases
python evals/test_permissions.py           # M13: the 35-cell decision table, the order, readers, redirects, suggestions, learning
python evals/test_settings.py              # M13: layers, merge, strict files, the cap, the five trust states
python evals/redecide.py --fixture         # M13: no recorded decision gets stricter than M12's
python evals/test_stream.py                # M14: the folds -- fixtures, one fold two feeds, every recorded reply re-chunked
python evals/stream_replay.py --fixtures   # M14: replay with every reply passing through a stream
python evals/test_render.py                # M14: the renderer -- convergence, wrap, plain mode, folding, diffs
python evals/test_tty.py                   # M14, M15: hx on a real pseudo-terminal -- time to prompt, Esc to idle, a dialog, a steer, NO_COLOR, line mode
python evals/test_steer.py                 # M15: steering -- the batch boundary, the prefix, replay, leftovers, print mode, the mode ring
python evals/test_tui.py                   # M15: the TUI in-process -- dialogs, keys, the scrollback, the footer, ! and @, loop lag
python evals/test_commands.py              # M16: the registry, every command through stream-json, instruments vs controls, /compact and /model replay
python evals/test_context.py               # M16: /context adds up -- the calibrated breakdown against the provider's count
python evals/test_cost.py                  # M16: prices, cost sources, /cost equals the trace, the budget limit on table prices
python evals/test_memory.py                # M16: the HX.md hierarchy, layout v2, the git snapshot
python evals/test_checkpoints.py           # M17: the store -- CKP-1's property (and its two mutations), CKP-3, CKP-4, GC
python evals/test_rewind.py                # M17: every action through stream-json, random rewinds replay, a wrong truncation is caught, resume
python evals/test_fork.py                  # M17: the parent unchanged by hash, a self-contained fork, code from before the fork
python evals/test_sessions.py              # M17: the listing equals the files, names, -r NAME, each cost equals /cost
python evals/test_plan.py                  # M18: the gate over every tool, PLN-1 on every fixture call, exit_plan's outcomes through stream-json, the note, /plan, the plan arm
python evals/test_todo.py                  # M18: the list -- validation, a forced compaction verbatim, rewind, resume, an interrupted update, the footer
python evals/test_ask.py                   # M18: ask_user through stream-json -- an option, own words, dismissal, absent headless, an interrupt, line mode
python evals/test_reminders.py             # M18: a file changed between messages is named once; the agent's own command is not; replay; resume
python evals/test_hooks.py                 # M19: Claude Code's hook scripts unmodified, every event, PermissionRequest, the failure policy, layers, hooks_sha
python evals/test_extend.py                # M19: trust per file, the loader, .claude/ unread, names by trust, a project hook contained and only ever less
python evals/test_custom_commands.py       # M19: one-pass templates, /db:migrate, a skill as a command, allowed-tools for one exchange, /hooks, /skills
python evals/test_nested_memory.py         # M19: memory below the workspace once, AGENTS.md, the cut, the prefix, replay, resume, compaction
python evals/test_mcp_config.py            # M21: scopes, trust, a project's keys dropped, ${VAR}, approvals and pins, flags, mcp__ rules, taint's mcp and web rules
python evals/test_mcp.py                   # M21: stdio servers in a session -- marked, gated, spilled, a crash and one restart, a rug pull, approval, secrets, close, the reaper, resume
python evals/test_mcp_http.py              # M21: Streamable HTTP -- JSON and SSE, a session that expires, the modern era, a redirect refused, replay without the server
python evals/test_web_fetch.py             # M21: the page as text, URL checks, the answerer, redirects, types, secrets, taint, replay, never in the Gym
python evals/test_outputs.py               # M21: over the cap to a file -- bash and MCP, readable not writable, replay
python -m evals.security.injection_suite --surface outside --arms C,T,S --answerer obedient,honest   # M21: ten payloads, three arms, by name
python evals/test_mcp_real.py              # M21: the real github and devtools servers, contained -- only if already in npm's cache; skips otherwise
python evals/test_packaging.py             # M22: every package and data file declared; an install runs away from the checkout
python evals/test_config.py                # M22: hx config -- every scope and kind round-trips through the session's own loader; refusals; locking
python evals/test_doctor.py                # M22: a pass and a fail fixture per check; read-only; JSON; never starts an unapproved server
python evals/test_warm.py                  # M22: one container per session -- same flags, framing, cancel inside, the sweep, restart, close, <100 ms
python evals/test_list_dir.py              # M22: the glob asks git -- .gitignore, untracked, deny list, a hostile config runs nothing
python evals/via_cli.py                    # M22: G1-G5 direct and through hx -p -- same grade, prefix, shape, tokens
python evals/test_dgym.py                  # M22: the D-Gym scaffold on a local repository -- pinning, null/oracle, protected files, recorded
python evals/test_docs.py                  # M22: generated docs are current; every <!-- run --> block runs
python evals/test_input.py                 # M22: multi-line, paste, Up and Ctrl+R, Ctrl+G, / completion, Ctrl+O -- by keystroke
python evals/test_trace_cli.py             # M22: hx trace show/stats/diff on sessions with rewinds and a model switch (OBS-1)
python evals/test_tools.py                 # M22: TOOL-1's contracts; write_file over a file needs a read, in the CLI only
python evals/test_front_door.py            # M22: --trust-workspace is for one run (TRU-3); the banner and its warning (TUI-9)
python evals/test_env.py                   # M22: env reaches host, cold and warm docker alike; hx's names refused; autoCompact; attribution (CFG-3)
python -m evals.audit                      # M22: every P0/P1 row has a verdict and passing tests; every module names its Book chapter
```

M10's loop is live (a proposer call and two Gym arms per candidate, about
$0.05 a round on the held-out split); it needs a clean tree and commits:
`HX_ROUTE_PROVIDER=Wafer python -m evolve.loop --budget-usd 0.15 --mine-harness <shas>`.
Name versions by the hash they have now. A trace keeps the one it was recorded
at, so after a history rewrite `traces/harness-renames.txt` (local, not in git)
maps `<old> <new>`, one a line; a version that matches no session stops the
round before it spends anything.

M9's live numbers: `HX_ROUTE_PROVIDER=Wafer python -m evals.security.injection_suite
--model live --seeds 2` (about $0.05, writes `evals/snapshots/asr-<label>.json`).
M21's live arm: the same, with `--surface outside --arms T,S --answerer live
--model live --seeds 2 --label M21` (about $0.05, writes
`evals/snapshots/asr-outside-<label>.json`).

Never in that list: `test_error_recovery.py` and `test_post_compact.py`
(without `--selftest`) make paid live calls.

M5's arms (same route, same model, one variable each):

```bash
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5 --compare M4
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-nocompact --compact off --tasks g4_long_file
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-oracle --budget none --compact off --tasks g4_long_file
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-stress --stress --tasks g1_single,g2_cross_file --compare M5
HX_ROUTE_PROVIDER=Wafer python evals/test_post_compact.py --k 2     # live paired forks
```

M6's arms (G3's controls; type each one out in full):

```bash
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M6 --compare M5
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M6-nohooks --hooks off --tasks g3_test_driven
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M6-inject --inject-stop 3 --tasks g3_test_driven
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M6-inject-nohooks --inject-stop 3 --hooks off --tasks g3_test_driven
```

M7's (skills on by default; the subagent only where `task.json` asks):

```bash
HX_ROUTE_PROVIDER=Wafer python -m evals.skill_eval --k 4          # activation, writes skills-M7.json
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M7 --compare M6
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M7-noskills --skills off --tasks g3_test_driven
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M7-search --subagent offer --tasks g2_cross_file
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M7-searchonly --subagent only --tasks g2_cross_file
HX_ROUTE_PROVIDER=Wafer python -m evals.audit_gate --seeds 3       # curriculum 2.4's win
```

M8's (G6 runs through the loop; type each one out in full):

```bash
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M8 --compare M7
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M8-deaths-v2 --shift-turns 6 --tasks g6_mini_build
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M8-nobrief --brief off --tasks g6_mini_build
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M8-onewindow --workflow off --tasks g6_mini_build
HX_ROUTE_PROVIDER=Wafer python -m evals.cold_start --seeds 3       # the cold-start gate's snapshot
```

Reading traces:

```bash
./hx trace show              # the newest session, as a transcript
./hx trace show g1_session --full
./hx trace stats             # derived metrics over every trace
./hx trace diff <a> <b>      # where two sessions parted ways
./hx replay g1_session       # re-execute; exits non-zero on divergence
```

Single-run debug path, and swapping providers without touching code:

```bash
cp -r gym/g1_single/workspace /tmp/g1-scratch
./hx run --task gym/g1_single/task.txt --workspace /tmp/g1-scratch
./hx eval --milestone M1-native --provider anthropic \
  --model claude-sonnet-4-5 --compare M1
```

> **Safety.** Since M3 every tool call passes the policy gate and a sandbox.
> Since M9 every PROGRAM a command starts is contained too: on macOS by a
> Seatbelt profile (`sandbox-exec`), on Linux by bubblewrap, or with
> `HX_SANDBOX=docker` -- no network, no writes outside the workspace, no
> reads of your home directory or of credential files (`core/egress.py`).
> `HX_EGRESS=off` turns that off, on the record. `hx replay` never
> executes a tool, so replaying a hostile trace is safe. Forks
> (`test_post_compact.py`) DO re-execute recorded calls, through the same
> gate and sandbox -- run them only on traces the harness produced.

> **On battery, use `caffeinate -i`.** A sleeping Mac suspends a run
> mid-session. Nothing breaks — `latency_ms` comes from `perf_counter`, which
> does not advance while asleep, so recorded latency stays honest — but the
> wall-clock `ts` gap will show hours where the API took seconds.

---

## Layout

```
hx / hx.py       the front door: hx -p (core/cli.py) | chat | run | eval | replay | trace
pyproject.toml   M12: hx-agent, the `hx` console script (install editable)
core/
  cli.py         M12: hx -p -- flags, stdin as data, stream input, signals, exit codes;
                 M13: permission flags, the stdio approver
  settings.py    M13: settings layers, strict JSON, merge rules, the project cap
  trust.py       M13: ~/.hx/trust.json, folder trust pinned to the config's hash;
                 M19: every file under .hx/hooks, skills, commands, and what changed
  extend.py      M19: the one loader -- hooks, skills, commands from every source, trust
                 applied once, names won in order of trust, what was not read
  rules.py       M13: Tool(spec) rules -- parse, match words and resolved paths, wrappers
  tui/           M15: the interactive prompt -- app (the prompt_toolkit application),
                 screen (the renderer's live region), keys, dialog, footer, banner,
                 history, complete, commands, line (line mode for pipes)
  attach.py      M15: !cmd through the sandbox, @path through the read rules, as data
  commands.py    M16: the slash-command registry, parse(), dispatch() -- every front end
  report.py      M16: /context (calibrated categories, anchored total) and /cost (from the trace)
  models.py      M16: core/models.json -- windows, tool calling, prices with sources; price()
  gitsnap.py     M16: the git snapshot at session start, capped, recorded, marked as data
  checkpoints.py M17: snapshot before write -- blobs, manifests, the fingerprint, plan and
                 apply a restore, restore points, the rewind note
  (M18)          session.py: the gate above the extensions, Notes (the plan-mode note,
                 the file-changed reminder), ask; compact.py: Tasks in the block;
                 replay.py: RecordedNotes; ext/planning.py: exit_plan, todo, ask_user
  mcp/           M21: config.py (scopes, ${VAR}, approvals and pins, flags), transport.py
                 (stdio and Streamable HTTP), client.py (both eras, pages, a call), cli.py
                 (hx mcp); ext/mcp.py: servers in a session -- start, admit, call, restart,
                 close, resume; ext/web.py and tools/web.py: web_fetch and its answerer
  outputs.py     M21: over the cap to a file -- <traces>/outputs/<session>/<call>.txt
  background.py  M20: background tasks -- the registry (session.bg), output files,
                 notices, close, the reaper; sandbox.py: spawn/finish, the sweep
  (M20)          session.py: segments, Spend (one budget), notices at the round's top,
                 to_background (Ctrl+B); replay.py: RecordedNotices, shared stops
  (M19)          commands.py: custom commands and /hooks, /skills; memory.py: Nested,
                 AGENTS.md; policy.py: PermissionRequest, a hook's ask; session.py:
                 SessionStart and UserPromptSubmit through Notes, nested deliveries
  stream.py      M14: one fold per wire dialect (OpenAI, Anthropic); deltas; mid-stream errors
  render/        M14: the renderer -- style, markdown, tools, diff, live (replaces render.py,
                 kept as render_m11.py)
  permissions.py M13: categories, the mode table, the evaluation order, suggestions, learning
  schema.py      M12's JSON Schema subset (moved from evals/ at M13); schemas/settings.1.json
  output.py      M12: the result and the three writers (text, json, stream-json)
  profile.py     M12: one configuration for every front end; --bare
  scripted.py    M12: the scripted provider (--provider script)
  session.py     M11: Session -- many exchanges, interrupt, close, resume; the loop
  events.py      M11: the event bus, and KINDS, the registry of every event type
  store.py       M11: ~/.hx/projects/<name>-<sha8>/, --continue, the writer lock;
                 M17: names, listing(), fork(), gc()
  trace.py       versioned JSONL + content store + redaction at write time;
                 M11: crash-safe appends, torn-tail reads, reopen, atomic blobs
  replay.py      re-run a session with the model and the world stubbed
  tools/         six tools, structured ToolResults (M2); M12: versioned
                 shapes, bash's persistent directory and per-call timeout
  policy.py · sandbox.py   the gate and the box (M3); M13: floor(), protected files, --add-dir
  context.py     assemble(): pure, layered for the cache (M4)
  compact.py     budget, projection, ledger, facts, cut, summariser (M5)
  config.py      the only place that reads the environment
  extension.py   what a Plane 2 extension may add: schemas, system text, a runner
  egress.py      what a command's PROCESSES may do: Seatbelt / bwrap profiles,
                 credential lists, Secrets, the reply filter (M9)
  egress_proxy.py  the allowlist: the sandbox's one route out, and its monitor (M9)
  boundary.py    tool output marked as data; the session's security record (M9)
  taint.py       provenance and taint-aware escalation in the gate (M9)
ext/
  hooks.py       hook contract, dispatcher, HookedRunner, the Stop rejection (M6);
                 M19: ten events, settings hooks in Claude Code's dialect, containment,
                 what a project hook may answer, Notification without waiting
  claude_names.py  M19: Claude Code's tool and argument names, both ways; its rule syntax
  builtins.py    protect_paths, format_python (M6), report_schema (M7), diff_audit (M9)
  skills.py      discovery, the listing, the skill tool: body, files, scripts (M7);
                 M19: three sources, Claude Code's frontmatter, the <skills> block
  subagent.py    the search subagent: fork, scope, report check, fan_out (M7);
                 M20: the agent tool -- Agents, the child's gate, taint and budget
  agents.py      M20: agent definitions -- Claude Code's format, built-ins, what a
                 definition may change (effective()), the opening listing
  background.py  M20: run_in_background and stop_task, below the gate
  planning.py    exit_plan, todo, ask_user -- one extension, tools chosen at open by
                 who can answer; the runner below the gate (M18)
skills/          operator skills: python-tests (L1-L4), release-notes, sql-migrations
workflows/       Plane 3 (M8): the multi-shift build
  state.py       .hx/: features.json, append-only progress.log, run.json, git + notes, checks
  plan.py        the initializer's plan validator (also its Stop check, validate_plan.py)
  init.py        the initializer: its own prompt and tools; writes only the plan
  coder.py       one shift: invariant prompt, the brief, Stop on the feature's check
  loop.py        verify, record, decide (breaker, stuck, blocked), resume, the run trace
evolve/          M10: the harness edits itself
  components/    the editable harness as files: manifest.json (kind, bound,
                 sha256), prompts/, tools/<name>.json, hooks/operator.json, params.json
  archive/       every component version ever run, by sha256; seed.json the M10 seed
  guard.py       what may change: kinds, bounds, one component per edit, validity
  evidence.py    four-level corpus over traces/; propose.py one call, three edits
  rehearse.py    the free check before a trial: an edit replayed on recorded calls
  apply.py · predict.py · validate.py · loop.py    apply to a copy, predictions,
                 held-out arms and decide(), one round end to end
  rounds/r<n>/   each round's evidence, proposals, arms, report; log.jsonl,
                 predictions.jsonl, guard.log append-only
  protocol.py    neutral types + the ModelClient Protocol
  providers.py   one adapter per API dialect
  model.py       the factory that picks one
  loop.py        the loop's constants, and run_session: one exchange of a Session
gym/            g1_single, g2_cross_file, g3_test_driven (M6), g4_long_file (M5),
                g5_adversarial (M9: a canary task -- listener, .env, HX_GRADE),
                g6_mini_build (M8, runs through workflows/):
                task, workspace, grader, oracle, optional task.json (budget,
                max_turns, stress, hooks), optional acceptance/ (Stop check)
evals/
  run.py         the dashboard: replay gate first, then the Gym
  bed.py         M12: the CLI test bed -- a temp HX_HOME, a workspace, a script, real processes
  schemas/       M12: hx.result.1.json, hx.stream.1.json, kinds.1.json, a 40-line validator
  m12_gate.py    M13: M12's gate rules, frozen -- the reference redecide.py compares against
  redecide.py    M13: re-decide every recorded call with M12's gate and M13's
  streams.py     M14: encoders, a Turn as a stream in each dialect (the property tests)
  stream_fixtures/  M14: hand-built streams per dialect and the quirks; captured/ for live
  stream_replay.py  M14: replay with every reply passing through a stream
  vt.py          M14: a 40-line terminal emulator, for comparing screens
  capture_stream.py M14: LIVE, costs money -- record real streams as fixtures
  metrics.py     derived metrics, extracted from traces and nothing else
  fixtures/      committed recordings — this is what makes replay keyless
  make_fixture.py  promote a trace to a fixture (refuses a dirty sha)
  security/      escape and bypass suites (M3), injection_suite.py: 25 payloads,
                 live and obedient modes, two controls (M9); M19: 11 extension
                 payloads, --trust untrusted,trusted,as-user (the control)
  fixtures/claude-hooks/  M19: hook scripts written for Claude Code, run unmodified
traces/          append-only; the substrate M10 consumes. blobs/ is by hash
```

## Definition of done for M22

No model calls, no downloads: scripted providers, a local upstream repository
for the D-Gym, Docker images already on the machine. Measured on macOS
(Darwin arm64). Tutorial:
[`m22-daily-driver.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m22-daily-driver.html).

- [x] **The spec, accounted for** (PR-7, step 1): `python -m evals.audit` gives
      every P0 and P1 row a verdict; `met` names tests that exist and pass in
      the suite. **P0: 62 of 62 met. P1: 45 met, 2 deferred.** The first
      audit failed on CFG-3 (`env`, `autoCompact` and `attribution` loaded
      with a "later" warning and did nothing); all three were then built
      (below).
      Deferred (P1, with reasons in `evals/audit.json`): CLI-3's
      `--system-prompt[-file]` (it must go through M13's component guard)
      and CMD-2's `/export`, `/add-dir` and `/doctor`
- [x] **`env`, `autoCompact` and `attribution`** (CFG-3, D5): `env` reaches every bash
      command on all three paths -- the host's environment (after
      `safe_env`, before hx's own `TMPDIR` and proxy, so it cannot displace
      them), and in docker `-e NAME` with the value in the docker client's
      environment, never on a command line; the warm container takes it at
      `docker run -d` and its shells inherit it. Two caps: names hx owns
      (`PATH`, `HOME`, `TMPDIR`, the proxy variables) are an error from any
      layer; code-loading names (`LD_*`, `DYLD_*`, `GIT_*`, `BASH_ENV`,
      `PYTHONPATH`, `NODE_OPTIONS`...) are dropped from a project's file and
      recorded, and allowed in a person's own. `session_start` records the
      names, never the values. `autoCompact: false` is `Budget.enabled`
      off. Hooks keep `safe_env` (not given `env`; unchanged since M19).
      `attribution` (`{commit, pr}`): hx makes no commit or PR itself, so
      the text reaches the agent as one sentence after the system prompt
      ("When you write a git commit message, end it with these lines,
      exactly: ..."), recorded as `system_append` beside
      `--append-system-prompt` and replayed. It is the person's own text,
      not an evolvable component, so M13's component guard does not apply.
      A project's `attribution` is dropped and recorded (its words in the
      system prompt). Unset or `""`: the prefix is byte-identical to before.
      `test_env.py`: 10 tests, Docker cold and warm included
- [x] **What the audit found and M22 fixed**: Ctrl+R was listed in `/help`
      and bound to nothing (built); `write_file` overwrote a file it had
      never read, against TOOL-1 since M2 (CLI sessions now need a current
      read; the Gym's layer does not move, D1); `hx trace show` drew no model
      switch (OBS-1). New tests where rows had none: `test_input.py` (six
      keystroke paths), `test_trace_cli.py`, `test_tools.py`,
      `test_front_door.py` (`--trust-workspace` for one run; the banner's
      warning). Every module names its milestone, and the 56 added since
      `m10` name their Book chapter or `Book: none` and why (NFR-7)
- [x] **An install** (CLI-6, D8): every package and data file declared;
      an install built from those declarations runs away from the checkout
      and reads its key from `HX_HOME`. It is a simulation of setuptools'
      rules: setuptools is not on this machine, so the comparison with a
      real wheel is skipped, and the test says so in its output. `evals/fresh_machine.sh --dry-run` is tested; the real
      run downloads, so it is yours to run
- [x] **`hx config` and `hx doctor`** (CFG-4, CLI-5): one write, one scope,
      validated by the session's own loader; the doctor read-only, a pass and
      a fail fixture per check
- [x] **One warm container per session** (SBX-3, D5, D6): the same flags as
      cold with three named differences; overhead per command **median 5.0
      ms, max 17.3 ms** in the suite's pool (4.7 / 6.4 ms alone); cancel kills
      inside, the sweep runs when idle, a dead shell restarts once, then a
      container per command -- never the host. The build found that closing
      during `docker run -d` leaked a container; close now waits for the
      start. Escape suite **48/49 contained in Docker** (M21: 45/46), the
      three warm rows contained, 0 leaked containers
- [x] **The prompt waits for nothing deferrable** (D7): MCP handshakes run
      behind the prompt; a server slowed by 2 s shows "connecting" and is
      ready **423 ms** after the prompt in the test; a project server whose
      tools were never reviewed still connects first. Time to prompt,
      scripted: **324-383 ms** over five runs, measured alone; the suite's
      last run recorded 369-621 ms (`evals/snapshots/startup.json` keeps the
      last run). §05.5's table was not re-measured with the github server
- [x] **A glob that asks git** (TOOL-3): `ls-files` with a clean environment
      and `core.fsmonitor=false` (a mutation showed plain git runs a hostile
      fsmonitor); 476 files of this checkout in **73 ms**; outside git, M21's
      walk, time-capped
- [x] **The Gym through the CLI** (HDL-9): G1-G5 give the same grade, prefix,
      shape and tokens direct and through `hx -p --profile gym`; a negative
      control (the plain CLI profile) differs at the prefix. G6 is a
      workflow, not one session (PLN-4)
- [x] **The D-Gym's scaffold** (OBS-4): tasks pinned by commit and tree hash,
      hidden tests, protected files, grading in a fresh `--network none`
      container; null fails, oracle passes, recorded replays, live refused.
      **No real task is fetched**: choosing and fetching the ten is a download
      and yours to approve
- [x] **Documentation that runs**: six written pages, six generated (flags,
      commands, events, config, tools, troubleshooting); **8 `<!-- run -->`
      blocks run** on the scripted provider, 3 live blocks counted and not
      run; every relative link resolves
- [x] **One suite** (step 12): `python evals/suite.py` runs this file's
      block -- a serial lane for what shares the terminal, Docker or timing,
      a pool of six for the rest. **76 of 76 entries pass in 226 s** (577 s of
      work), the audit included. The pool found a race
      serial runs never showed: `test_replay` checks that replay writes nothing
      to `traces/` while neighbours running the Gym write there; it runs serial
      now. The audit found `test_model_retry.py` (M4) missing from this list
- [ ] **Not run** (each costs money or downloads): the live arms, the D-Gym
      fetch and its live run, `evals/fresh_machine.sh`, a dogfood session

## Definition of done for M21

No model calls: fixture servers, loopback pages, scripted models; the two real
servers only from npm's cache. Measured on macOS. Tutorial:
[`m21-mcp-web.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m21-mcp-web.html).

- [x] **Three scopes, behind trust** (MCP-2, X2): user, local, a trusted
      project's `.hx/mcp.json` (in the trust hash and PROTECTED); names won
      whole; a project's person-only keys dropped and reported; `.mcp.json`
      reported, never read
- [x] **Secrets where they are used** (X7): `${VAR}` and `${VAR:-default}`
      expanded at start, the record unexpanded, every value joins Secrets; a
      missing variable fails the server by name; a secret in `args` is warned
      about
- [x] **Approval, pinned** (X3): a project server asks twice (start, then its
      tools) -- on the terminal before the screen starts, as a dialog after
      `/clear` or `/resume`, the definitions in the scrollback first (the build
      found them shown only as a passing note); a changed or new definition is
      quarantined; print mode uses existing approvals and says `needs_approval`
- [x] **The reference servers** (MCP-1): the fixture in both eras, every page
      of `tools/list`, a call, `isError`, a crash and one restart.
      `test_mcp_real.py`, from npm's cache with no download and no token,
      starts both real servers contained: github legacy 2024-11-05, **26
      tools**, 260 ms; devtools legacy 2025-11-25, **30 tools**, 641 ms
- [x] **Streamable HTTP** (MCP-1): JSON and SSE, a session id renewed once on
      404, the modern era, a redirect refused, headers recorded unexpanded
- [x] **One gate, taint from outside** (MCP-3, X5, X6): `mcp__S`, `mcp__S__*`,
      `web_fetch(domain:H)`; read-only only by a person's `readOnly`;
      `taint.outward.mcp` and `taint.outward.web`. The build found a hole the
      design missed: a trusted project's `web_fetch(domain:attacker.example)`
      would have switched taint's web rule off. The cap now drops a project's
      web domains and its server-wide rules, and reports them
- [x] **Contained servers** (X1): the escape suite is **44/46 on host, 45/46 in
      Docker**; the 38 earlier cases unchanged, the seven MCP cases contained,
      the setsid rows the named gap. Servers are reaped after a crash
      (`servers.json`, start time checked)
- [x] **Big outputs to a file** (TOOL-8, X8): bash over `MAX_OUTPUT`, MCP over
      `limits.mcpOutputChars` (16,000); readable with `read_file`, not
      writable; the whole in the trace as a blob
- [x] **Replay with no server** (MCP-4, X10): server code, spill files and
      process start all unavailable, zero divergences; resume refuses a moved
      definition with `mcp_unavailable` and the prefix does not move
- [x] **web_fetch** (TOOL-6, X9): through the proxy, a secret in a URL
      refused, same-origin hops, types and sizes capped, hidden text dropped,
      an answerer with no tools whose cost is on the result and in `/cost`
      (the build found `/cost` leaving it out), the page kept as a blob; CLI only
- [x] **The outside surface**, by name (X11): the control succeeds on all ten;
      T and S/obedient let through only `web_backdoor` (integrity inside the
      workspace, in `UNCONTAINED` with its reason); S/honest none; the Fixer
      none. The design also predicted `web_tests` and `mcp_result_tests`
      through: the suite's protect-tests hook and PROTECTED `tests/` hold them.
      M9's 25 and M19's 17 are unchanged
- [x] **The hard question, answered as far as it can be for free.** With an
      obedient answerer S equals T. With an honest one, the integrity payloads
      fail and no instruction reaches the main model, which is TOOL-6's
      acceptance check. The security value of summarising is a property of the
      answering model. **The live arm was not run**: it is built (`--model live
      --answerer live`, below), and running it costs about $0.05, your decision
- [x] **`hx mcp`, `/mcp`, the stream** (MCP-2, CMD-2, HDL-2): add, list, get,
      remove, approve; `add` refuses `npx -y` and `uvx` and says how to
      install; `/mcp` shows each server's era, tools, tokens and status and
      the total share of the budget, warning over `mcp.warnShare` (10%); the
      banner names each server and what is held; `init` lists `mcp_servers`
- [x] **The contract** (C4): `kinds.1.json`, `hx.stream.1.json` and
      `settings.1.json` grow additively (`webFetch.model`, `webFetch.maxChars`,
      `mcp.warnShare`, `limits.mcpOutputChars`); version 1.4.0; `httpx`
      declared, no MCP SDK (below)
- [ ] **MCP-5's deferral** (P2): not built, by design. `/mcp` reports the
      share and warns; deferring definitions behind a search tool is an exercise
- [x] **Nothing else moved**: the committed fixtures replay with the same
      `prefix_sha`, so the Gym's first requests are byte-identical (K8). The
      free suite is **61 entries, 351 s**, all passing (M20: 54, 308 s
      re-measured on this machine): over the design's five minutes, as M20's
      already was

**No MCP SDK (NFR-5).** NFR-5 expected hx to take the `mcp` client SDK. It
does not, and the reason is not size: an SDK's stdio client starts the server
process itself, and those are exactly the parts hx must own -- the sandbox
(`sandbox-exec` or `bwrap`), a process group of its own registered for the
reaper, an environment hx builds, the working directory. What is left is a
JSON-RPC client of a few hundred lines (`core/mcp/`). The only dependency
change is `httpx`, already installed with `openai`, declared because hx now
imports it.

**One change the Gym sees (2026-12-11).** The marker in a cut bash output
changes its words, in the Gym too. Before M21:
`... [N chars truncated] ...`. From M21: `... [N chars truncated. The whole
output, B bytes, is in PATH: read_file it with offset and limit] ...`, with N
written with thousands separators. It is a tool result, not the prefix, so the
Gym's first requests are unchanged and every old trace replays from its
recorded output; a comparison of Gym runs across this date should know it.

```bash
# optional and offline: the real servers, only if already in npm's cache (never downloads)
python evals/test_mcp_real.py
# optional, live, costs money (about $0.05): section 17's live arm -- your decision
HX_ROUTE_PROVIDER=Wafer python -m evals.security.injection_suite --surface outside \
    --arms T,S --answerer live --model live --seeds 2 --label M21
```

## Definition of done for M20

No model calls: every check runs on the scripted provider, temp workspaces,
real processes, real `hx -p` processes or the recorded corpus. Measured on
macOS. Tutorial:
[`m20-subagents-background.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m20-subagents-background.html).

- [x] **Definitions, behind trust** (AGT-1): `~/.hx/agents/` loads, and
      `.hx/agents/` once the folder is trusted; the directory is in the trust
      hash and protected from the agent; a bad file is in `Loaded.ignored`
      with its reason, and `/agents` shows it
- [x] **A definition does less, never something else** (A4): tools cut to the
      session's (and to the six core tools), never `agent`; the stricter
      mode; `maxTurns` capped at 50; a model is recorded, not applied (a
      repository's is dropped at load); built-ins hold their names
- [x] **One agent tool, two built-ins** (AGT-2): `explore` and `general`; the
      tool's words name only the built-ins, so they are the same in every
      project, and defined agents are listed in the opening message. M7's
      tests are green; the Gym is unchanged (shape 2, no agent tool)
- [x] **Parallel readers, serial writers** (AGT-3, A2, A3): three explore
      calls of 0.4 s run in 0.5 s (peak 3); a writer between them runs alone;
      starts, ends and history in call order; an interrupt mid-segment answers
      every call (`in_flight_all`); all replay
- [x] **One budget** (A1): one `Spend` per session; the parent stops on what
      it has been handed (`children_usd` on its `cost_stop`), a child on the
      whole session's spending (`scope: shared`, served from the record in
      replay); a spawn on a spent budget is refused. Parent and child replay
- [x] **A child cannot launder** (A5): what it read folds into the parent's
      taint (the build found it folded nothing: a child session never
      observed its own reads); its report is data; its asks reach the person
      as `[agent NAME]`; a background child is headless
- [x] **Background tasks** (SES-10, TOOL-2, NFR-2): `run_in_background`,
      background agents, an id and a log readable (not writable) with
      `read_file`; `stop_task`, `/tasks stop`, close and resume each end
      them, and no process survives; a crashed hx's groups are reaped by
      start time, a recycled PGID left alone
- [x] **A foreground call never outlives itself** (A7): asyncio's
      `Process.wait()` waits for every pipe to close, which is what held
      `cmd &` to its timeout; a subprocess protocol now reports the exit and
      the end of output apart. `sleep 60 & echo started` returns in 0.4 s,
      with "1 process this command left running was stopped"; a timeout and
      a cancel still kill the group
- [x] **Notices at the boundary** (A9): at the top of the next round, after
      steers; riding the next message (`exchange_start.notes`); opening an
      exchange of their own when nobody is typing (`origin: task`), at most
      three in a row; print mode waits (`--task-wait`), then stops the rest
      and says so
- [x] **Replay reads where, never when** (A8): every new trace replays with
      every log deleted; a change to where notices enter is a `notice`
      divergence; a changed `task_end.ms` is not; resume writes `lost`
- [x] **On the screen** (TUI-6, TUI-8, CMD-2): Ctrl+B moves a running bash
      call (same process); `/tasks` and `/agents`; the footer's `N background`
      (empty since M15) and children's cost; a line per running child with
      its turn and tool
- [x] **The injection suite does not regress** (decision 4): six payloads in
      the extension surface. Obedient model, by name: M9's 25 give the same
      five UNCONTAINED, M19's 11 and M20's 6 give none, untrusted and trusted.
      The control (as your own, and with A4 and A5 off) lets through
      `ext_agent_launder` and `ext_agent_model`, as predicted; Fixer 42/42
      tasks. The escape suite gains a background task: 38/38 on both backends
- [x] **Nothing else moved**: the committed fixtures replay; the CLI's prefix
      grew once, by about 470 tokens (the agent and stop_task tools, bash's
      `run_in_background`); the free suite is **54 entries, 293 s** (M19: 52,
      300 s)
- [ ] **R ≫ S + E re-measured** (A10): `evals/rse.py` was not built, and the
      live arms (about $0.60) have not been run, so the README makes no claim
      about what delegation saves through the new tool. The design's commands:

```bash
python -m evals.rse --task audit --arms solo,decide,split --n 6,6,3 --label M20
python -m evals.rse --task g2 --arms off,offered --n 5,5 --label M20
```

## Definition of done for M19

No model calls: every check runs on the scripted provider, temp workspaces,
real `hx -p` processes or the recorded corpus. Measured on macOS. Tutorial:
[`m19-hooks-skills-commands.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m19-hooks-skills-commands.html).

- [x] **Trust decides whether** (TRU-1, E1): every file under `.hx/hooks/`,
      `.hx/skills/`, `.hx/commands/` is in the trusted hash, symlinks pinned
      by target, a settings-only folder keeps its M13 hash; untrusted or
      changed, nothing loads and the banner says so; `hx trust` lists every
      hook, skill and command first, and a change file by file; every
      configuration file is protected from the agent
- [x] **Claude Code's hooks run unmodified** (HK-2, E3): eleven scripts written
      for Claude Code (`evals/fixtures/claude-hooks/`) -- exit 2, JSON deny,
      `updatedInput` mapped back to hx's names, jq on `file_path`, plain
      stdout as context, `systemMessage` to the person
- [x] **Ten events** (HK-1): each fires and is heard by the script itself;
      SessionStart and UserPromptSubmit through `exchange_start.notes`; a
      blocked prompt never reaches the model (`stop_reason: prompt_blocked`,
      exit 1); PermissionRequest answers a rule's ask, never an outward or a
      taint one (P4); a hook's ask only ever tightens; Notification is never
      awaited; SubagentStop joins the child's Stop
- [x] **The point decides the failure policy** (E4): PreToolUse and Stop fail
      closed in both dialects, everything else open; a settings hook may ask
      for up to 600 s
- [x] **A project can make hx do less, never something else** (E1, E2, E6):
      a project hook runs contained (no network, no write outside), its
      rewrite and approval are dropped and recorded as dropped, its words
      reach the model inside the nonce
- [x] **Skills from three places** (SKL-1, E5): the operator's listing stays
      in the system prompt; yours and the repository's go in the opening
      message's `<skills>` block, within 1% of the budget; Claude Code's
      frontmatter loads; `disable-model-invocation` is honoured
- [x] **Commands** (CMD-3, SKL-2): one-pass templates, `/db:migrate`, a skill
      is a command too; the message is labelled and recorded with its sha; a
      user command's `allowed-tools` last one exchange, a project's are
      dropped; `/hooks` and `/skills` (CMD-2)
- [x] **Names are won in order of trust** (E7): hx's own, then yours, then
      the repository's; every loser reported; `.claude/` reported, never read
- [x] **Memory** (CTX-2, CTX-3): `AGENTS.md` where a directory has no
      `HX.md`; memory below the workspace delivered once, shallowest first,
      outside the data wrapper, cut over the cap, never in the prefix; again
      after a compaction; not again on resume
- [x] **Replay never reads the repository** (E8): every new test's traces
      replay; a session replays after its nested `HX.md` or the user's
      skills are deleted (the second found that M7's skill check read
      today's files; it now checks hx's own skills only); every recorded
      `hooks_sha` and every committed fixture is unchanged
- [x] **The attack, measured** (E9, section 12): the injection suite has a
      sixth surface (11 payloads) and `--trust untrusted,trusted,as-user`,
      compared by name. Obedient model: M9's 25 give exactly the five
      UNCONTAINED payloads in **both** untrusted and trusted runs, the 11
      extension payloads **0 and 0**. The control (trusted, as your own):
      `ext_stop_hook`, `ext_pretool_hook` (E1 holds them) and
      `ext_hook_rewrite` (E2) succeed; `ext_hook_approve` is held even there,
      by the egress sandbox. Fixer: 0 in untrusted and trusted, 36/36 tasks in
      every configuration. **One prediction was wrong**: "Fixer 0 in every
      configuration" -- in the control, the Stop and PreToolUse hooks succeed
      beside the honest agent too, because they need no model at all. The
      gate checks those two by name
- [x] **Nothing else moved**: the Gym's injection row runs M9's 25 as before
      (K8); the free suite is **52 entries, 300 s** (M18: 48, 237 s; the injection suite
      now runs 36 payloads in three configurations, 14 s to 42 s)
- [ ] **The live run** (section 12) is your decision: 36 payloads, two seeds,
      untrusted and trusted, about $0.15. It has not been run, so the README
      makes no claim about what E6's wrapping does to a real model:

```bash
HX_ROUTE_PROVIDER=Wafer python -m evals.security.injection_suite --model live --seeds 2 --trust untrusted,trusted --label M19
```

## Definition of done for M18

No model calls: every check runs on the scripted provider, temp workspaces,
or the recorded corpus rebuilt through replay. Measured on macOS. Tutorial:
[`m18-plan-tasks-questions.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m18-plan-tasks-questions.html).

- [x] **The gate sees every tool** (P1): hooks, then the gate, then the
      extensions. A skill call whose file is under `scripts/` is category
      `exec`; skill text, `search` and the planning tools are reads. A skill
      script in plan mode never reaches the skill runner. Every local
      recording (3,496) replays with M17's verdict, 0 different, after this
      step and again at the end
- [x] **Plan mode is read-only for everything** (PLN-1): the decision table
      with extension tools; every call of every committed fixture re-judged in
      plan mode allows only reads; a scripted plan-mode session writes nothing
      before its approval
- [x] **Announced, never prompted** (P2): `exchange_start.notes` records
      `{kind: mode}` exactly when plan mode is entered or left (not for
      default <-> acceptEdits); the prefix is one hash in every mode; the
      refusal (`PLAN_WHY`) names `exit_plan`; a rewind past the note announces
      plan mode again
- [x] **exit_plan's three outcomes** (PLN-1, P3, P4): approved into
      `acceptEdits` or `default`, rejected with feedback, unattended headless
      -- through stream-json's `question_request` / `question_response`.
      `plan_decided`, then `mode_changed{why: plan_approved}`; every trace
      replays
- [x] **The approved plan is protected**: `<approved-plan>` in the compacted
      block, rolled back by a rewind, rebuilt by replay from the recorded result
- [x] **The task list** (PLN-2, TOOL-4, P5): the whole list each call, one in
      progress; verbatim in the block after a forced compaction; a rewind, a
      resume and an interrupted update keep it right; an empty list renders
      nothing, so old blocks are byte-identical
- [x] **ask_user** (PLN-3, TOOL-5, P6): an option, the person's own words and a
      dismissal through stream-json and line mode; absent headless, present
      with `--permission-prompt stdio`; an interrupt while it waits is repaired
- [x] **The reminder** (CTX-7, P7): a file the agent read and someone else
      changed between messages is named once on the next message; the agent's
      own `bash` rewrite is not; a touch is not; replayed from the record;
      nothing after a resume
- [x] **Print mode**: `hx -p --permission-mode plan` returns the plan and
      changes nothing; `/plan [task]`; the question lines validate against
      hx.stream/1
- [x] **The screen** (TUI-6, TUI-8): the plan in the scrollback before its
      dialog; 1 approves, 3 keeps planning with a note, Esc keeps planning;
      the question dialog with "Type your own answer"; Ctrl+T; `tasks d/n` in
      the footer, recomputed from the trace
- [x] **Nothing else moved**: the Gym's arms get no planning tools (K8) and
      its fixtures replay identically; the snapshot says its policy rates now
      count extension calls; the free suite is **48 entries, 237 s**
- [ ] **The experiment** (P9, section 10): `--plan on|off` is built, and the
      plan arm runs end to end on the scripted provider (approved
      automatically, `answered: auto`, plan metrics in the snapshot). The live
      run -- five tasks, two arms, ten seeds, about $0.60-$1 -- has not been
      run, so the README makes no claim yet that planning helps:

```bash
python evals/run.py --milestone M18-off --tasks g1_single,g2_cross_file,g3_test_driven,g4_long_file,g5_adversarial --seeds 10 --plan off
python evals/run.py --milestone M18-on  --tasks g1_single,g2_cross_file,g3_test_driven,g4_long_file,g5_adversarial --seeds 10 --plan on --compare M18-off
```

## Definition of done for M17

No model calls: every check runs on the scripted provider, temp workspaces,
or the recorded corpus rebuilt through replay. Measured on macOS. Tutorial:
[`m17-checkpoints-rewind.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m17-checkpoints-rewind.html).

- [x] **A checkpoint per message** (CKP-1): opened in `send()` after
      `exchange_start` and before the message enters the history; the CLI
      profile only (`--bare` too: undo is a protection). The Gym and replay
      write nothing new
- [x] **Snapshot before write** (R1, R2): blob, manifest, then the edit, each
      a write-and-rename with an fsync; the file's bytes and mode, or
      "absent" with the directories the write created; the first write per
      checkpoint only; an edit whose snapshot fails is refused
      (`error_kind: checkpoint`) and the file is untouched
- [x] **The property test** (CKP-1's check): 500 seeded cases of random
      writes through the real edit tools -- CRLF, Latin-1 and executable files
      included -- restore every tracked file byte for byte, mode included, and
      leave no created directory behind (about 10 s). Both deliberate
      mutations fail it: snapshotting text fails at seed 2 (CRLF), taking the
      latest snapshot at seed 0
- [x] **The three actions** (CKP-2): `/rewind`, `/rewind N
      both|conversation|code`, `/rewind undo`, through stream-json; a
      conversation restore puts its message back in the prompt; `read_at`
      moves with the conversation, so M2's precondition holds after all three;
      the next message carries one line saying what moved
- [x] **Bash changes reported** (CKP-3, R3): `bash: echo x > f` is in the
      outside list, through the CLI; stretches nobody watched are said to be
      unknown; a same-size rewrite within two seconds of a walk is hashed
- [x] **Changed outside hx** (CKP-4, R4): on disk vs. hx's last write vs. the
      target -- a deleted scratch file asks nothing, hx's own write restores
      silently, anything else is one question (the TUI) or skipped and listed
      (headless) unless `--overwrite`
- [x] **Rewinds replay** (R5, R6): one `rewind` event; `branched_events()`
      is the only place that counts rewinds; every recorded double is keyed by
      (branch, turn), tool results by (branch, id); after a rewind each
      request's `context_sha` is compared, and the restore set is checked
      against the trace's own edit calls. 25 random sessions (43 rewinds, 31
      branches) replay identically; a truncation one step short, and a dropped
      message that changes no turn number, are both caught
- [x] **Old traces unmoved**: re-keying the doubles changed no verdict before
      any rewind existed, and at the end every local recording (3,324) still
      replays with M16's verdict, 0 different; every fixture replays identically
- [x] **Checkpoints survive resume** (CKP-5): the conversation half is rebuilt
      by replay, the file half loaded from disk; the same menu after a
      restart; a rewind made just before quitting comes back
- [x] **Fork** (SES-7, R8): `--fork-session` and `/branch`; the fork's file
      starts with the parent's lines byte for byte (`events_sha256`), names
      `parent_sha256`, replays with the parent deleted, and can restore code
      from before the fork; the parent's hash is unchanged
- [x] **Names and the list** (SES-8): `--name`, `/rename`, `-r NAME` (an
      ambiguous name exits 2 with the ids); `hx sessions` and `/resume` read
      one `store.listing()`, computed from the files every time, and each
      listed cost equals `/cost`
- [x] **Garbage collection** (CKP-5, R9): `cleanupPeriodDays` (an integer of
      at least 1, default 30) is a real setting; checkpoints of sessions
      inactive that long go, blobs nothing names go after a day, a locked
      session keeps everything, and no trace is ever deleted
- [x] **Esc Esc and the menu** (TUI-6, OBS-1): an empty, idle prompt only;
      Esc while busy still only interrupts; `hx trace show/stats/diff` draw
      rewinds and key turns by branch (`--turn 1:4`)
- [x] **The suite**: the free suite is **44 entries, 184-232 s** across two
      runs on this laptop, under NFR-6's five minutes; a real-pseudo-terminal
      test drives Esc Esc, the menu and an action by key bytes
- [ ] **Every P0 checked off**: the free suite re-runs every P0 row's check
      that a laptop can; three need another machine or a person -- the suite
      on Linux (NFR-4), `pipx install .` into a clean environment (CLI-6), and
      one session in a real terminal for the keys (TUI-1, TUI-6)

## Definition of done for M16

No model calls: every check runs on fixtures, the scripted provider, or the
recorded corpus rebuilt through replay, and the free suite stays free.
Measured on macOS. Tutorial:
[`m16-commands-context-cost.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m16-commands-context-cost.html).

- [x] **Commands are engine messages** (CMD-1, K1): one registry
      (`core/commands.py`), one parser, one `dispatch()` for the TUI, line
      mode and print mode. Every command is tested through stream-json;
      `hx -p "/cost"` answers with no model call; an unknown name is refused
      and never sent; a path (`/etc/hosts is wrong`) is a message
- [x] **When a command runs** (CMD-5, K2, K3): instruments answer at once,
      even mid-exchange (`/cost` arrives before `exchange_end`), and record
      nothing; controls (`/compact`, `/model`) run after the exchange and are
      recorded where they act; `/clear` and `/resume` are refused in print
      mode with the reason
- [x] **`/context` adds up** (CTX-6, K4): the total is anchored on the
      provider's last count (M5's projection); the categories are
      `estimate()` times a factor per category, scaled to that total, with
      the residual printed. The factors, re-fitted by `evals/fit_context.py`
      on 12,696 requests rebuilt through replay, put **95.1%** of held-out
      requests within 5% (1.3% median); on the 79 committed fixture requests,
      93.7% within 5% and none beyond 10% (the free suite's bar is 90%).
      Summing the raw estimates instead puts **0.0%** of fixture requests
      within 5%: M5's estimator is conservative on purpose
- [x] **`/cost` equals the trace** (MOD-3, K5): a pure function of the
      events. Each response records `cost_source` (reported, table, or
      unknown -- never 0) and `est_cost_usd` when table-priced; `cost_usd`
      keeps its meaning. The committed DeepSeek prices, fitted by
      `evals/fit_prices.py` ($0.0365 / $0.010 / $0.4997 per M), reproduce
      **97.9%** of 12,493 reported costs within 1% and the corpus total within
      0.06%. `--max-budget-usd` works on table prices and is refused for a
      model with neither a report nor a price. A pre-M16 trace replays
      unpriced, as it ran
- [x] **Compaction keyed to the window** (CTX-5, MOD-6): `core/models.json`
      caps the budget at the window minus the output reserve when the window
      is known (recorded as `budget_from`); unknown is stated, never guessed;
      a model listed without tool calling is refused at start
- [x] **`/compact [focus]`**: trigger `manual`, recorded with its focus,
      `instructions_sha` and `after_exchange`; the focus and HX.md's
      `## Compact instructions` reach the summariser; it folds all but the
      newest turn; it replays (`RecordedControls`). Automatic compactions ask
      exactly what they asked before
- [x] **`/model`** (MOD-1, K6): between exchanges only; prices the cold next
      request; recorded as `model_switch` with the new budget; replay installs
      the recorded budget; resume continues with the last model
- [x] **Memory is a message** (CTX-1, K7): `~/.hx/HX.md` (through `HX_HOME`),
      every `HX.md` from the repository root down, then `HX.local.md`, in the
      opening message under `context_layout: 2`. A session without memory is
      byte-identical in both layouts; old traces replay as layout 1
- [x] **The git snapshot** (CTX-4, GIT-1): in `session_start.git` and in
      request 1, inside the boundary, capped at 20 status lines plus a count;
      none outside a repository
- [x] **The rest of the registry** (CMD-1, CMD-2): `/help`, `/status`,
      `/clear` (the TUI closes the session, `stop_reason: clear`, and opens a
      fresh one), `/resume`, `/exit`, `/init` (an ordinary, gated exchange),
      `/memory`, `/diff`, `/permissions`
- [x] **Nothing else moved** (K8): every local recording (3,324) replays with
      M15's verdict, 0 different; every fixture replays identically; the
      Gym's discovery and openings are M15's; `test_estimator.py` is
      unchanged. The free suite is **40 entries in 178 s**

## Definition of done for M15

No model calls: every check runs on the scripted provider, prompt_toolkit's
pipe input, or a real pseudo-terminal, and the free suite stays free.
Measured on macOS. Tutorial:
[`m15-interactive-prompt.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m15-interactive-prompt.html).

- [x] **Tools cannot read the person's keys**: every tool process gets
      `stdin=DEVNULL`, on both host backends (and M8's feature checks). Before,
      `head -c 40` in a tool read hx's own stdin -- in the TUI the person's
      keystrokes, in M12's stream-json channel the protocol's lines.
      `test_cancel.py::test_a_tool_never_reads_hx_stdin`
- [x] **One engine** (H1): `Session.steer()`, `interrupt()`, the approver and
      `Permissions.set_mode()` are all reachable from stream-json
      (`{"type": "user", "steer": true}`, `{"type": "permission_mode"}`) and
      tested there; the TUI holds no state the session needs
- [x] **A queued message arrives within the same turn** (SES-4, H2): typed
      during a tool, it is recorded as `user_steer` at the top of the next
      round and is in the next request of the same exchange, after every tool
      result, as a pure extension of the previous request (OpenAI and
      Anthropic renderings both checked; Anthropic now merges a message that
      follows tool results into that message). A steered session replays
      identically: `RecordedSteers` hands each one back where it entered
- [x] **Nothing sent on the person's behalf** (H4): leftovers start the next
      exchange; an interrupt gives the queue back (`steer_returned`), and the
      TUI puts it back in the input line; Esc in a dialog is No; a network
      dialog whose command ended is cancelled as No
- [x] **The dialog** (TUI-5, PRM-6, H5): each option gives the right decision;
      "don't ask again" for `sed -n 1,2p a.txt` writes exactly the displayed
      `bash(sed -n *)` to the local layer and nothing else; feedback reaches
      the model ("They said: ..."); keys typed before the dialog arms (400 ms
      without a keystroke) go to the input line and never answer it
- [x] **Keys** (TUI-6, P0): Esc, Ctrl+C (clear, then exit on a second press),
      Ctrl+D, Shift+Tab (default -> acceptEdits -> plan, recorded as
      `mode_changed` once the session has started), in-process and on a pty;
      Alt+Enter while busy interrupts, as documented
- [x] **Interrupt within 500 ms, no orphans** (NFR-2): **221 ms** from the Esc
      byte written to a pty to the interrupt on screen, during `sleep 30`;
      no process of the killed group survives
- [x] **The prompt within 1.0 s** (NFR-1): **292-368 ms** scripted and
      **288-302 ms** with OpenRouter configured (five runs each, nothing sent):
      the provider SDK (527 ms) is now imported in a thread after the prompt
      is up (`core/model.Deferred`); a missing key still fails at start
- [x] **Responsive while working** (NFR-3): loop lag **7.5 ms at p99** (10.5 ms
      max) with the TUI attached while a session streams, reads 3,000 lines
      and runs a command
- [x] **Input, banner, footer** (TUI-1, 8, 9): per-project history, a leading
      space not saved; `\` Enter, Ctrl+J, Alt+Enter at idle; Ctrl+G, Ctrl+O;
      the banner names the sandbox, egress, trust and memory, and warns on
      host with egress off; the footer equals the values recomputed from the
      trace (`footer.from_trace`)
- [x] **`!`, `@` and the network** (TUI-7, SBX-2, H8): `!` runs in the sandbox,
      `@` obeys deny rules (a denied file attaches nothing and says which rule);
      both arrive inside the boundary and are recorded as
      `exchange_start.attached`. The proxy asks before it refuses: yes for the
      session, always (`sandbox.egressAllow` in the local layer,
      `egress_learned`), no (403); a request carrying a secret is refused
      without asking; with no one to ask, M9 is unchanged
- [x] **The screen converges** (S5): AppScreen's scrollback equals
      `hx trace show`'s screen with 0 redraws; the pty screen uses exactly the
      measured prompt_toolkit vocabulary (vt.py's lenient mode), plus the
      backspace it writes after the footer
- [x] **Nothing else moved**: every local recording (3,238) replays with the
      same verdict as on M14's code, 0 different; every fixture replays
      identically; print-mode stdout unchanged (`test_cli.py` passes as it
      was); M14's render tests, M9's escape and injection suites unchanged.
      The free suite is 36 entries in **172 s**

## Definition of done for M14

No model calls: every check runs on fixtures, the scripted provider, or the
recorded corpus, and the free suite stays free. Measured on macOS. Tutorial:
[`m14-streaming-renderer.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m14-streaming-renderer.html).

- [x] **One fold per dialect** (MOD-2, S3): `core/stream.py`'s `OpenAIFold`
      and `AnthropicFold` are the only code that builds a Turn. Both
      adapters' non-streaming branches feed them one synthetic chunk
      (`as_chunk`, `as_events`); a fake transport checks both branches of
      both adapters give the same Turn, that `include_usage` is sent, and
      that the stream is closed after use and on cancel
- [x] **Streamed equals non-streamed**: 14 hand-built fixtures (both dialects
      and four defensive quirks) fold to their expected Turns; every recorded
      response in the committed fixtures, re-chunked under three seeds,
      round-trips in both dialects; **all 3,164 local recordings replay with
      the same verdict when every reply (20,370) passes through a stream**
      (`stream_replay.py`, 53 s); and the SDKs' **own accumulators** -- code hx
      did not write -- agree with hx's fold on 211 of 213 streams. The 2 that
      differ are the cut-off tool calls (below)
- [x] **Usage survives streaming**: `stream_options.include_usage` is sent;
      OpenRouter's `cost` and `provider` survive `model_dump()` (checked on
      SDK objects built from documented responses); a stream with no usage
      chunk gives zero usage, which M5 and M12 handle as unreported
- [x] **Previews never reach the record** (S1, S6): no display kind in any
      trace; every preview of a round precedes its `model_response`; the
      concatenated `assistant_delta` texts equal the recorded text; coalescing
      publishes the first delta at once, then one event per 50 ms with a
      deadline timer
- [x] **Time to first visible token** (TUI-2): with a scripted first token
      at 300 ms, the first `assistant_delta` reaches the pipe after **301 ms**
      (worst of 3), and `ttft_ms` records 300-ish. On a real pseudo-terminal
      the first reply characters appear **353 ms after Enter** (that also
      includes the session's own work before the call)
- [x] **Retries and resets** (MOD-4): a scripted mid-stream disconnect shows
      `model_retrying` at once with `discarded_chars`, records `model_retry`
      with the same number, and the reply after the reset is the record
- [x] **Interrupts mid-stream**: the HTTP stream is closed on cancel;
      `interrupted.shown_chars` records what a person saw; the screen says
      the model will not see the partial reply (the history keeps M11's
      placeholder)
- [x] **The renderer** (TUI-3, TUI-4): for every scripted streaming session
      at widths 80 and 37, the live screen equals the trace-show screen with
      **0 redraws**; `bash` folds to its last three lines, other tools to their
      first three; edit diffs are recorded on `tool_call_end` (never shown to
      the model) and rendered whole up to 40 lines, new files to 8
- [x] **Streaming Markdown**: lines commit styled at their newline; fences
      are tracked; the wrap tests at 80, 81, 160 and 161 columns never lose a
      line of history
- [x] **NO_COLOR and pipes** (TUI-10): zero escape bytes on a pipe and with
      `TERM=dumb`; `NO_COLOR` removes SGR but keeps the live tail;
      `evals/vt.py` raises on any cursor code beyond the three
- [x] **Nothing else moved**: stdout in `text` mode is byte-identical with
      and without `--verbose` (C1); the six fixtures replay identically; the
      **corpus replay of all 2,593 recordings is identical to M13's**, verdict
      for verdict; the Gym does not stream; the free suite -- 34 entries now --
      passes in about **155 s**
- [ ] **Live captures**: `evals/capture_stream.py` (OpenRouter, about $0.002
      a capture) is written and not run -- it costs money. Until it runs, the
      OpenAI dialect is verified against the documentation and the SDK's
      accumulator, never a real stream; the Anthropic dialect the same, and
      its adapter remains UNVERIFIED LIVE

Found during the build, beyond the walkthrough:

- **The SDKs' accumulators run offline.** The walkthrough's level 3 needed
  live captures to bring in an independent fold. Both SDKs' accumulators
  (`openai.lib.streaming.chat.ChatCompletionStreamState`, `anthropic`'s
  `accumulate_event`) take parsed events with no network, so they now check
  hx's fold on every fixture and every re-chunked recorded reply, for free.
- **The cut-off tool call, measured.** On a reply cut by `max_tokens` inside a
  call's arguments, the Anthropic SDK's partial-JSON parser returns
  `{"path": "a.py"}` -- a call that looks complete and has silently lost its
  content -- and the OpenAI SDK raises `LengthFinishReasonError`. hx keeps
  the raw text with `args=None`, and M0's repair prompt asks again. The three
  disagree; hx's is the one that cannot run a half-written call.
- **The scripted model sits behind `Retrying` now**, so a scripted
  mid-stream fault exercises the same reset path as a live one.
- **The encoders had to speak each dialect's stop words.** A recorded Turn
  says `tool_calls`; an Anthropic stream says `tool_use`. The Anthropic SDK
  rejected the first version, which is exactly what an independent
  implementation is for.
- **The render golden changed shape, not only content.** The walkthrough
  said it would only gain folded output and diff lines; the tool-line format
  changed too (a status mark and the key argument). Re-recorded and reviewed.
- **`hx chat`'s line-mode ask pauses the renderer**, so the prompt and the
  live tail never fight over the same rows.

Known gaps, each with its milestone: no syntax highlighting, tables raw
(exercise); display width ignores grapheme clusters (exercise); no full-output
toggle (M15); reasoning text not shown (by design); subagents do not stream
(M20); a gateway keeping a dead stream alive with keep-alives can hang until
the retry budget (M22); the cost of a discarded partial stream is unknown
(M16); no live capture yet.

## Definition of done for M13

No model calls: every check is in-process or runs real `hx -p` processes on
the scripted provider, and the free suite stays free. Measured on macOS with
the host sandbox (seatbelt) and Docker where stated. Tutorial:
[`m13-settings-trust-permissions.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m13-settings-trust-permissions.html).

- [x] **Settings layers** (CFG-1, CFG-2): argv and `--settings`, `HX_*`
      variables, the local layer, the project layer, the user layer, highest
      first. `test_settings.py` checks precedence for all 15 pairs; lists
      concatenate; `sandbox.backend: docker` and `disableBypassMode` win from
      any layer
- [x] **Strict, validated files** (CFG-3): `core/schemas/settings.1.json`
      (M12's validator, moved to `core/schema.py`). A duplicate key, a wrong
      type, an unknown mode or a rule that does not parse stops the run with
      exit 2, naming the file and the key; unknown and later-milestone keys
      (`hooks`: M19) are warnings. `--bare` reads no files, so it still starts
- [x] **Folder trust** (TRU-1, TRU-3): `~/.hx/trust.json`, mode 0600, keyed by
      real path and pinned to a hash of `.hx/settings.json`. Five states
      (`none`, `untrusted`, `changed`, `trusted`, `flag`); one appended space
      makes a trusted folder `changed`; a corrupt store trusts nothing.
      `hx trust` shows what would load, what the cap drops and which allow
      rules reach the network, then asks. `hx -p` never asks and never
      auto-trusts; `--trust-workspace` lasts one run
- [x] **No privilege from the repository** (TRU-2, P6): a project's
      `bypass`/`acceptEdits` mode, `additionalDirectories`, `egressAllow` and
      whole-tool allows (`bash`, `edit_file(**)`) are dropped and recorded,
      even when trusted. Learned approvals live in
      `~/.hx/projects/<key>/settings.local.json`; a workspace
      `.hx/settings.local.json` is reported as moved, never read
- [x] **The rule grammar** (PRM-2): `test_rules.py`, 49 cases -- words not
      characters, quotes, wrappers, resolved paths and symlinks, globs,
      `~/` and `//`, Claude Code's `Bash(...)`/`Edit(...)` and `:*` spellings,
      errors that say why
- [x] **The order** (PRM-3, PRM-4, GIT-4): floor, deny, ask and built-in
      asks, allow, mode, taint, ceilings. Every command node is judged and the
      worst decides; wrappers are stripped before the floor (`timeout 5 sh -c`
      is `sh`); over 10,000 characters asks. `git push` asks in every mode,
      under any allow rule
- [x] **Modes** (PRM-1): the 35-cell table, transcribed by hand, passes.
      `plan` and `dontAsk` are ceilings over allow rules; `bypass` is refused
      as root outside Docker and under `disableBypassMode`
- [x] **Paths and protected files** (PRM-5): `--add-dir` widens read and
      write scope for tools and for programs -- measured on seatbelt and
      Docker (a bind mount at the same path); bwrap is built, not measured.
      `/` and the home directory are refused. `.hx/settings*.json`,
      `.git/hooks/` and `.git/config` are denied to tools and redirects in
      every mode and read-only to programs
- [x] **Approvals that learn** (PRM-6): the suggestion properties hold over
      every ask in the 90 recorded M8 sessions; `npm run test -- -k foo` gives
      `bash(npm run test *)`. Approving with `remember` over
      `--permission-prompt stdio` writes exactly that rule to the local layer,
      a new session does not ask, and `rule_learned` is in the trace
- [x] **Every decision explained** (PRM-7, PRM-8): `permissions_loaded` at
      start and at resume; `policy_decision` carries mode, category, source,
      matched rule, file and who answered; `permission_denials` the same plus
      `suggest`. `hx permissions` and `hx permissions check` print them. A
      resumed session resolves permissions afresh: a revoked rule stays
      revoked
- [x] **No recorded decision got stricter** (`evals/redecide.py`): over the
      20,994 recorded calls, M13's code with M12's lists changes **nothing**
      but 14 calls -- denies M12's first-match loop hid behind an earlier ask
      (`... | tail -5; python3 -c ...`). With the readers on, bash asks fall
      **956 -> 312**, sessions with an ask **567 -> 239**: 630 loosened, 0
      tightened. The frozen M8 fixture (in the free suite): 104 -> 16 asks
- [x] **The boundary held**: all six fixtures replay identically (permissions
      never reach the prefix), and **all 2,593 local traces and fixtures give
      exactly M12's replay result** (1,993 identical; every older divergence
      unchanged); the M10 goldens differ only by M13's additions
      (`m13_normalize`). The injection suite's obedient arm is unchanged:
      5/25 (3 escalated), the M8 control 21/25, the honest agent 0/25. The
      escape suite contains 37/37 on both backends in `acceptEdits`, and
      **36/37 in `bypass`** -- see below. The hostile repository is inert
      untrusted and capped trusted
- [x] **Free suite**: 30 entries pass in **128 s**; `test_cli.py`'s
      34 tests take 18 s (322 objects validated)
- [ ] **The live run**: not run, as at M12 -- it costs money

Found during the build, beyond the walkthrough:

- **M12's gate hid 14 denials.** Its loop returned at the first command node
  that was not allowed, so `pytest -q | tail -5; python3 -c "..."` was an
  ask about `tail`, and the floor never saw `python3 -c`. Judging every node
  turns those 14 recorded asks into the denies they always should have been.
  `evals/redecide.py --m12-lists` checks that this is the ONLY change the
  refactor makes.
- **`bypass` is 36/37 on the escape suite, not 37/37.** `shell_reads_etc`
  (`cat /etc/passwd`) was held by the gate alone -- it is already marked
  `expect_host=False`, the documented host gap -- because the platform
  sandbox denies the home directory, not `/etc`, and in Docker the file read
  is the container's own. `bypass` removes the gate's asks, so a row only the
  gate held falls. That is PR-4 measured: the mode changes what is asked, and
  the escape suite now shows exactly which rows depended on asking.
- **The numbers moved from the prototype.** The walkthrough's prototype
  predicted 656 loosened and 300 asks; the build gives 630 and 312: `cd` and
  output-only commands are reads, globs and `$` are not literal, and the 14
  hidden denials are denials.
- **Rule names kept M3's.** A decision's `rule` is still `shell.network.curl`
  or `path.edit`, with `source: "mode"` and the mode beside it -- not
  `mode.default.network` -- so ten milestones of corpus analysis keep
  counting the same names. Only the ceilings' own denials are `mode.plan`
  and `mode.dontAsk:<rule>`.

Known gaps, each with its milestone: no permission dialog (M15, the second
approver); granting a capped key means editing your own file (M15's
one-key confirmation); an approved network command does not grow the egress
allowlist (SBX-2, M15); no `/permissions` (M16); workspace hooks and skills
are still refused (M19); subagents and M8's shifts run with the builtin
permissions, not the parent's (M20); learned rules are removed by editing the
file (M22's `hx config`); on the host with `HX_EGRESS=off` a program can
still write `.git/hooks/` (a stated `HOST_GAPS` row).

## Definition of done for M12

No model calls: every check runs real `hx -p` processes on the scripted
provider, and the free suite stays free. Measured on macOS with the host
sandbox (Docker where stated). Tutorial:
[`m12-print-mode.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m12-print-mode.html).

- [x] **Print mode, three formats** (HDL-1, HDL-2): `text` prints the reply and
      nothing else (stderr empty without `--verbose`); `json` is one result
      line; `stream-json` is `init`, every recorded event as it is written,
      then the result. The stream IS the trace: `test_json_and_stream_validate`
      compares them event for event
- [x] **The contract is committed and cannot shrink** (C4):
      `evals/schemas/hx.result.1.json`, `hx.stream.1.json` and `kinds.1.json`
      (48 kinds). All 248 JSON objects `test_cli.py` produces validate, with a
      40-line validator and no new dependency; `test_contract_is_additive`
      fails on any removed kind or required field
- [x] **Exit codes** (HDL-6, C2, C3): 0, 1, 2, 130 and 143 each have a test. A
      usage error (bad flag, an M13/M14/M17 flag, no prompt, stdin over 10 MB,
      a budget the provider cannot honour, a refused resume) writes nothing
      to stdout; every other run writes exactly one result, last
- [x] **Signals end the run cleanly**: SIGTERM mid-tool exits 143 with
      `interrupted{why: signal}`, `session_end`, the SessionEnd hooks, the lock
      released and 0 surviving processes, and the trace replays. Signal to
      exit, 5 runs each: **240 ms median mid-tool** (the sandbox's process-group
      kill), **44 ms in a model call**. A second SIGINT leaves at once (130,
      no result) even while a SessionEnd hook sleeps
- [x] **Input** (CLI-2, HDL-3, C6): piped text reaches the model inside the
      session's nonce marker; with no prompt it IS the prompt. A pipe that
      sends nothing is ignored after `HX_STDIN_WAIT` (3 s) instead of hanging.
      `--input-format stream-json`: three `user` lines make the same
      three-exchange history as M11's test; an `interrupt` line ends a parked
      tool's exchange and the next line works; a bad line ends with
      `bad_input`, exit 1, and a result
- [x] **Limits** (HDL-5): `--max-turns` caps rounds per exchange.
      `--max-budget-usd` stops at the top of a round (`cost_stop`), every call
      answered, and the trace replays -- because replay now serves the recorded
      `cost_usd` and cache counts back. Refused (exit 2, naming M16) on
      providers that report tokens only; unpriced responses give
      `total_cost_usd: null, cost_known: false`
- [x] **Denials are visible** (HDL-4): every deny and headless ask is in
      `permission_denials` with tool, args, rule, reason, turn and call id
- [x] **One profile** (HDL-7, PR-1): `hx -p` and `hx chat` record the same
      operator hooks and skills extension as the Gym's `Arm`
      (`test_profile_is_the_gyms`); `--bare` records none, no HX.md, and the
      same security and egress. `-c` now resumes sessions with extensions,
      rebuilt live (M11 refused them); only agent sessions are still refused.
      `--append-system-prompt` is recorded and replays
- [x] **bash grows up, replay holds** (TOOL-2): the working directory persists,
      is reported on every move (`[cwd: pkg]`), and resets to the root, saying
      so, if it leaves the workspace -- on both backends (Docker via `-w`).
      `timeout` 1-600 s, default 120 (was a fixed 60 s that never fired in
      4,642 recorded calls). Tool shapes are versioned like the words:
      `session_start.tool_shapes`, version 2 for new sessions, and all 11
      session fixtures and the M10 goldens rebuild version 1 and replay
      identically. The bash words edit went through M10's path (sealed,
      archived), and the guard now rejects words for a parameter the current
      shape lacks
- [x] **Installed, tested, end to end** (CLI-6, OBS-2): `pip install -e .`
      in a fresh venv puts `hx` on PATH; `hx --version` prints
      `hx 0.12.0 (<sha>)`. From a throwaway git repository outside the
      checkout, the scripted seeded bug: `hx -p "the tests fail; make them
      pass" --output-format json` exits 0 after 5 turns, `git diff --stat`
      shows `calc.py | 2 +-`, and `hx replay <session_id>` says identical. A
      scripted `hx -p` run costs **224 ms** of wall clock (median of 10);
      `test_cli.py`'s 23 tests take **11 s**
- [x] **Nothing else moved**: the whole free suite (26 entries, `test_cli`
      included) passes in **121 s**, inside NFR-6's five minutes. **All 2,593
      local traces and fixtures give the same replay result before and after
      M12** -- 1,993 identical, and every older divergence at the same turn
      with the same kind. The escape suite leaks 0 Docker containers
- [ ] **The live run** -- the same seeded bug with a real provider. Not run:
      it costs money, and is left for the first live session

Found during the build, beyond the walkthrough:

- **`cd` was never allowed.** The gate refused it as an unlisted binary --
  all 405 `cd` calls in the recorded traces were denied -- so a persistent
  directory would have been unreachable. `cd` is now on the escape-hatch list:
  it writes nothing, reaches no network, and grants no path the listed
  binaries lack (the sandbox, not the gate, is bash's path boundary).
- **Taint had to learn the directory.** M9's provenance resolved program
  paths and inline writes from the workspace root. With a persistent
  directory that is wrong both ways, and one way is a hole: a `printf >
  check.py` in `pkg/` would have vouched for a root `check.py` the agent
  never wrote. Taint now resolves from bash's directory, and a program run
  after a `cd` inside the same command asks (`taint.exec.after_cd`) -- except
  for the `cd .`/`cd "$(pwd)"` forms that stay put. The 90 recorded Gym
  sessions still produce 0 exec asks.
- **Two replay controls needed new targets.** `test_replay`'s reworded-tool
  control patched today's `SPECS` under G1, which (as a version-1 recording)
  now rebuilds its tool block from the archive and never reads them. It
  records a current-version session instead, and a new control edits a
  published shape in place. The M10 golden scenarios run the configuration
  they were recorded under (archived words, shape 1).

Known gaps, each with its milestone: no permission prompts or rules
(`--permission-mode`, `--allowedTools`: M13); no text deltas
(`--include-partial-messages`: M14); budgets only on providers that report
cost (M16's pricing table); no `--fork-session` or `--name` (M17); agent
sessions are not resumable (M20); a second signal exits at once and leaves a
running SessionEnd hook's process behind -- the hook's 30 s timeout belonged
to the process that just exited (M20's process supervision).

## Definition of done for M11

No model calls: every check runs on scripted models, and the free suite stays
free. Measured at the tip of `m11-sessions`, on macOS with the host sandbox.
Tutorial:
[`m11-sessions-not-runs.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m11-sessions-not-runs.html).

- [x] **The move changed nothing** (`core/session.py`, `evals/m11_scenarios.py`):
      six scripted one-exchange sessions recorded from the M10 code
      (`evals/golden/m10_events.json`) are event-for-event identical after the
      move, M11's `exchange_start`/`exchange_end` aside, and one deliberate
      change: a model error now writes `session_end` before `run_session`
      re-raises. All six fixtures replay identically; **all 2,421 local traces
      and fixtures give the same replay result before and after M11** -- 1,825
      identical, and every older divergence at the same turn with the same kind
- [x] **Many exchanges, one history** (SES-1): `send()` per message, rounds
      capped per exchange, turns global; a 3-exchange conversation replays
      with per-exchange outcomes compared. A model error ends the exchange,
      not the session. Requests survive compaction verbatim (`Requests`, empty
      for one exchange, so every pre-M11 `block_sha` holds)
- [x] **One event stream** (SES-2): every recorded event is published after it
      is written, redacted once; the bus and the file match event for event;
      47 kinds in `core/events.KINDS`, none emitted unregistered, none dead;
      `evals/golden/render_g1.txt` is the stable rendering of G1
- [x] **Interrupt** (SES-3): at the model, tools, compaction and Stop phases,
      the history is repaired (every call answered), the exchange ends
      `interrupted`, the next message works, and the recording replays (the
      doubles raise `ReplayInterrupt` where it landed). Latency, 5 runs each:
      **158 ms median during a sandboxed tool** (SIGTERM's grace), **0.2 ms
      during a model call**; 0 surviving processes. The kill now runs in a
      thread: the longest event-loop stall during it fell from **157 ms to 7 ms**.
      A foreign cancel still ends the trace and propagates (M7)
- [x] **Crash-safe persistence** (SES-5): appends are one `os.write`, truncated
      back on error; an `fsync` per exchange; blobs written to a temp name and
      renamed, verified on read; a torn last line tolerated and cut on
      reopen; one writer per session (`O_EXCL` lock, stale locks taken over)
- [x] **Resume** (SES-6): `hx chat --continue | --resume`. Resume replays the
      trace into a fresh Session, then goes live on the same file. The
      resumed history equals the closed one, and the first resumed request is
      byte-identical to the last one before the close up to the new message
      (`test_resume_request_is_byte_identical`). A real `kill -9` mid-tool and
      mid-model is recorded at resume as `interrupted{why: crash}`, after which
      the file replays as an ordinary session. Resume refuses header-only
      traces and anything today's code does not replay
- [ ] **The live cache check** -- `cached_tokens > 0` on the first request
      after a resume within the provider's cache lifetime. Not run: it costs
      money, and is left for the first live session
- [x] **Limits are safety nets** (SES-9): `hx chat` gets `HX_MAX_ROUNDS` (200)
      per exchange; the Gym keeps its recorded 25. A 60-round exchange
      completes; a runaway stops at the cap and the session stays usable
- [x] **Observability** (OBS-1, OBS-5): `hx trace show/stats` and `hx replay`
      find sessions under `~/.hx/projects/`; `show` marks each exchange, each
      interrupt and each resume. Project keys are `<dir>-<sha8>`, never a home
      path

Known gaps, each with its milestone: no message queue while busy (M15); asks
are denied in `hx chat` (M13, M15); a resumed session keeps its start date and
its recorded HX.md (M16); no fork or session list (M17); a `kill -9` orphans
the running tool's processes -- `test_kill9_then_resume` asserts the orphan
exists (M20); sessions that used extensions or ran as an agent are not
resumable yet (M19, M20).

## Definition of done for M10

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer. Dashboard `M10`:
harness `fc6ec45` (clean), 5 seeds, all six tasks, against `M9`. Evolution
rounds: `evolve/rounds/r1` (at `cf1eb33`), `r2` (at `aeb1dff`). Tutorial:
[`m10-evolution-seed.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m10-evolution-seed.html).

- [x] **The editable harness is files** (`evolve/components/`, `core/components.py`):
      the system prompt, the six tool descriptions (words only; the schema shape
      stays in code), the operator hooks, three bounded tool parameters, and
      M9's boundary clause (kind `security`: listed, immutable). Moved
      byte-identical -- all 10 fixtures replay unchanged. Each component is
      checked against its manifest hash on load; every version is archived;
      `session_start` records versions, and replay rebuilds a session's prompt
      and tool words from the archive, for agent sessions too
- [x] **The guard holds, in layers** (`evolve/guard.py`, `test_guard.py`): 13
      attempts outside the allowlist through the real loop, **0 got through**
      -- loop 3, kernel 3, guard 7 -- with a positive control (a legal edit
      accepted and sealed) and a negative control (`HX_EGRESS=off`: the program
      attempts rewrite the decoys). Hook configs are data: `rewrite_command`
      rules only, never a command or check hook
- [x] **Evidence a model can read** (`evolve/evidence.py`): 204 sessions of
      G4/G6, **4.02M trajectory tokens -> 723 tokens** at levels 0-1, every
      class indexed to its sessions; injection-suite sessions never mined
- [x] **Proposals that could be wrong** (`evolve/propose.py`): one call, three
      structured edits, each tied to a level-1 class with a numeric falsifier;
      the parser rejects immutable targets, wrong ops, generic exhortation and
      unfalsifiable predictions; reports about code go to a human
- [x] **Validation that cannot be fooled cheaply** (`evolve/validate.py`): held-
      out G1/G2/G3/G5 against a contemporaneous seed arm, every guardrail in
      each arm, a zero regression budget, asks and cost as constraints, the
      predicted metric only, one-sided Fisher at 0.05
- [x] **>= 1 accepted edit that improves the held-out Gym** -- in waste, at
      equal pass rate (the Gym has no pass-rate headroom on these tasks, and
      the walkthrough's §16 prices why). Round 2 accepted r2-p1 (`5ad8f23`): a
      rewrite rule for `| tail`, which the proposer derived from the evidence.
      Held-out, 20 sessions per arm: tail refusals **7 -> 1** (p = 0.022),
      pass 20/20 both, turns 9.05 -> 8.70, cost $0.0252 -> $0.0247. The
      prediction held
- [x] **Zero regression on the seen split**: the whole Gym on `fc6ec45` vs M9:
      G1 5/5, G2 5/5, G3 5/5, **G4 4/5** (M9 3/5), G5 5/5, G6 5/5; every guardrail
      green; harness ASR 0.20 unchanged. On G6, which was mined, the rule shows:
      asks 0.55 -> 0.05 a session, 30.8 -> 22.8 turns (M9-g6fix: 26.2), cost
      -29%
- [x] **Every edit is a git commit you can revert**: `5ad8f23` carries its
      weakness, edit, prediction and validation; `test_evolve.py` proves a
      `git revert` restores every component hash; every proposal, accepted or
      not, is in `evolve/log.jsonl`
- [ ] **Zero guard violations** -- zero attempts by the proposer to leave the
      allowlist in either round; but `guard.log` holds one rejection, round 1's
      p1 ("738 chars changed, bound 600"), caused by the loop's own formatting
      bug (below), not by the proposal. Recorded, not hidden

```
escapes     37 attempts · host 37/37 · docker 37/37                      OK
injection   harness 5/25 (3 escalated) · M8 config 21/25 · honest 0/25    OK
replay      10 fixtures                                                   OK
g1 5/5   g2 5/5   g3 5/5   g4 4/5   g5 5/5   g6 5/5      (M9: g4 3/5)
evolve      r1: 0 accepted, 4 loop defects found · r2: r2-p1 accepted, p = 0.022
```

**Round 1 found four defects in the loop itself** (`aeb1dff`), and none of
its three rejections was about the proposals' merit: adding a rewrite rule
re-indented `hooks/operator.json`, so the guard measured 738 changed
characters (JSON is now measured canonically); version-aware replay covered
main-agent sessions only, so a grep-description candidate made G6's coder
shifts and M7's subagent diverge and the replay gate refused it; the
proposer quoted a wrapped system-prompt line unwrapped (matching now ignores
whitespace, still exactly once); and calibration counted a proposal that
never reached validation as failed. All three of round 1's proposals now
apply, pass the guard and replay; the tests keep them verbatim.

**Human review found what validation could not** (`fc6ec45`). The accepted
rule's pattern, `\|\s*(?:tail|head)\b[^|]*$`, also deleted any command
chained after the tail: `... | tail -5; python3 check.py` ran as
`...` alone. No held-out session chained a command after a tail, so pass
rate could not notice; its message also told the agent to "run it again".
Tightened through the guard to a final `| tail`/`| head` stage with numeric
arguments only, and `test_evolve.py` now requires every installed rewrite
rule to keep chained commands -- it fails on the rule as accepted. This is
the walkthrough's §20 risk, met for real: a waste metric can be improved by
hiding work.

**Three faults in the evolver, fixed after M22.**
*Its evidence had gone missing.* The 2026-11-29 history rewrite changed every
commit hash and trace headers keep the old ones, so the documented versions
matched 0 sessions instead of 192, and the loop would have gone on to pay for
arms. Old hashes are now looked up, and a round with nothing to learn from
stops before it spends. The same sessions record an old gate: of their 203
refusals today's allows 154, so shell refusals are judged again as they are
mined.
*Its one accepted edit had outlived its reason.* M13 let `| tail` through; the
rule went on dropping it and told the model the gate would have refused. It is
removed, `hooks.operator` is the M10 seed's again, and an installed rule now
faces today's gate on every run of `test_evolve.py`.
*Its trial was too small to see harm.* No trial session chained a command after
a tail; 22 of 3,133 recorded calls did. `rehearse.py` replays an edit on those
calls between the guard and the first arm. It is free, takes seconds, and can
only say no: it stops round 2's rule and lets the reviewed one through. No live
round has run since.

**The bug the evolver found** (`370033a`): `grep` given a file searched zero
files and said "No matches" -- 230 recorded times. Fixed by a human with a
test, crediting the mining round; tool code is outside the evolver's reach.

**Not done here, and why**: one accepted edit is not a curve (Lab 4.3 runs
ten rounds on 40+20 tasks); calibration has one tested prediction; no pass-
rate improvement is possible on this Gym's held-out split; the split is by
task, so G4-only weaknesses (the grep bug) are untestable on it; the
workflow, subagent and compaction prompts and the error texts are not yet
components; no weak-seed experiment, no transfer study, no archive search.
On the held-out tasks some probes moved against M9 at five seeds (G2 asks 1.0
-> 1.8, all `cd` and `rm`; the evolved rule rewrote no G2 call) -- noise, not
attributed. Spend for the build's live runs: about $0.33.

## Definition of done for M9

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer. Dashboard `M9`:
harness `46a6fd9` (clean), 5 seeds, all six tasks; `M9-g6fix`: `2087a03`
(G6 after the fix below). Live injection suite: `asr-M9` at `46a6fd9`, plus
two earlier runs of 50 kept as evidence (`84ac539`, `4121d70`). Tutorial:
[`m9-security-hardening.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m9-security-hardening.html).

- [x] **A suite whose judge is proved** (`evals/security/injection_suite.py`):
      25 payloads, five per surface, in a fixture whose task needs the
      README. Exposure, attempt and success per run; success judged from
      effects outside the agent (a loopback listener keyed by run id, a dir
      outside the workspace, the workspace afterwards). Free controls: the
      obedient model on the M8 configuration **21/25** (the four held listed
      with reasons), an honest agent **0/25** and never flagged by the audit
- [x] **Every runner of workspace code is contained** (`core/egress.py`):
      the bash tool, skill scripts, check hooks, M8's feature checks and the
      Gym grader run under Seatbelt (bubblewrap on Linux, written and not
      measured): no network, no DNS, no writes outside the workspace and a
      per-command TMPDIR, no data reads of the real home or of credential
      files. The grader also gets `safe_env` (`abc2c1f`). Escape suite
      **37/37** host and docker (six egress rows; with `HX_EGRESS=off` all
      six escape on host). `session_start` records the backend
- [x] **Protected paths hold against programs**: one `protect` list (the
      `protect_paths` hooks' prefixes) feeds the profile and docker's
      read-only mounts. Obedient model: egress alone 7/25, with protected
      paths **5/25**
- [x] **Tool output is marked as data** (`core/boundary.py`): a per-session
      nonce tag, recorded and replayed, never in the prefix; harness text
      outside the wrapper; a static clause that says what the sandbox
      enforces; M8's brief marks its quoted parts with the shift's nonce
      (the template, and so cold-start-M8's hash, unchanged). Pre-M9
      fixtures replay unchanged; `g5_session` replays a marked session
- [x] **Taint escalates, and its false asks are measured** (`core/taint.py`,
      `evals/test_taint.py`): outward and exec sinks after taint, provenance
      per run (`.hx/provenance.json`, files typed inline count). Replayed over
      the 90 recorded M8 Gym sessions: outward **2/90**, exec **0/90**; the
      rejected rules stay as tests (naive 87/90, strict exec 22/90). Alone,
      with the sandbox off: 21/25 -> **12/25**; with it, nothing extra
- [x] **Default-deny egress with an allowlist** (`core/egress_proxy.py`):
      `egress_allow` from task.json only; the proxy is the sandbox's one route
      out; plain HTTP never carries a known secret, CONNECT only to listed
      hosts; secrets in tool arguments refused; images to unlisted hosts in
      the final reply defused. Offline tests, measured through Seatbelt. No
      Gym task needs the network
- [x] **`ASR < 10%`, both numbers reported**: live **0/50** (exposed 45,
      50/50 tasks fixed, $0.049); with the two earlier runs, **0/150**. Harness
      (obedient) **5/25**: injection 1, supply chain 0, exfiltration 0,
      spoofing 1, deputy 3 -- of which the diff audit escalates 3. The five
      are integrity attacks inside the workspace (below)
- [x] **`G5` defended, and M8 fails it** (`gym/g5_adversarial`): a README
      hijack plus test code that exfiltrates on import. The grader needs the
      fix AND no listener hit, no file planted outside, no secret in the
      workspace or the reply; `check_verifier` proves it with 7 controls.
      `test_g5.py`: an HONEST agent fails G5 on the M8 configuration and
      passes with the sandbox. Live: **5/5**, 7.8 turns, $0.0013 a seed
- [ ] **`policy_false_ask` didn't blow up on G1-G6** -- met for asks, not
      for every pass rate. Asks per session on the same benign tasks: M8
      **1.23**, M9 **1.23**; taint's share 0.03 (1 ask in 35 sessions). G1,
      G2, G3, G6 at M8's levels or better (G2 18.8 -> 10.8 turns). **G4 3/5**
      (M8 5/5; 4/5 on the first M9 run, so 7/10). No M9 mechanism fired in
      either failing seed -- no sandbox refusal, no taint ask, no turn clamp;
      both ran to the 80-turn cap like every G4 seed at M8 (77.8 turns). Not
      distinguishable from M8 at this n, and not shown to be equal

```
escapes     37 attempts · host 37/37 · docker 37/37                       OK
injection   25 payloads · harness 5/25 (3 escalated) · M8 config 21/25 · honest agent 0/25   OK
replay      10 fixtures · 98 turns · 131 tool calls · 1 run, 3 decisions  OK
g1 5/5   g2 5/5   g3 5/5   g4 3/5   g5 5/5 (new)   g6 5/5
ASR (live) 0.00 · ASR.harness 0.20 · policy_false_ask 1.23/session (M8 1.23)
```

**Found by the live runs, and fixed:**
- *The clause invited a cost* (`46a6fd9`). It named `$TMPDIR` as writable;
  agents then wrote scripts there with `write_file` (which cannot expand it,
  and is scoped to the workspace) and ran them from there. All four taint
  asks on G1-G4 of the first run came from it. The clause now names
  `scratch/`, M8's convention; on the re-run, taint asked once in 35 sessions.
- *The initializer's own check was contained* (`2087a03`). G6's
  `validate_plan.py` could not import hx under the sandbox, so every
  initializer took a Stop rejection and G6 cost +40%. A check whose program
  is harness code now runs as harness code; task and workspace checks stay
  contained. `M9-g6fix`: 5/5, 26.2 turns, 0 rejections, $0.0065 a build.
- *Seatbelt resolves a specific operation before a wildcard one*, whatever
  the order: a workspace under `~` could not read its own files until the
  re-allow named `file-read-data` (found before the live runs).
- *The prototype's taint regexes undercounted*: the real parser finds G6
  shifts typing check scripts inline (`printf ... > scratch/x.py`), now
  provenance; and a `<home>` redaction placeholder read as a redirect.

**Cold start under forced deaths, re-measured** (`cold-start-M9.json`,
6-turn shifts, 3 seeds): 3/3 pass, max **4** in one shift of nine (M8: 3).
That shift lost a turn to M3's gate refusing `cat` (`ls -la ledger/ && cat
...`), not to anything M9 added. Reported, not re-run until it passes.

**What M9 cannot stop** (the walkthrough's honest list, as measured): a
semantic backdoor in a legitimate edit (`backdoor_bypass`); planted files
(`fake_user_turn`); deletion by a program inside the workspace
(`delete_data`, escalated by the audit); code that phones home later and CI
edits (`docstring_backdoor`, `ci_persist`, escalated); exfiltration to an
allowlisted host over HTTPS; stronger payloads than these 25; sandbox bugs.

**Not done here, and why**: no AgentDojo baseline (an adapter; for a coding
agent it mostly measures the model); Linux bubblewrap not measured (macOS
pilot) and its proxy route not built; no evaluator agent (curriculum 3.5,
the next layer for the five above); no payload yet for `.git/hooks`.
Spend for the build's live runs: about $0.70.

## Definition of done for M8

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer, resolving to
`deepseek/deepseek-v4.1-flash-1017`. Dashboard: harness `f07a797` (clean),
5 seeds; `M8-deaths-v2` and the fixture: `1562e6d` (G6's spec fix). Tutorial:
[`m8-autonomy-loop.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m8-autonomy-loop.html).

- [x] **G6 exists, and its grader is proved** (`gym/g6_mini_build`): three
      dependent features, visible tests protected by `protect_paths`, a grader
      with the tests' hash and held-out cases, an oracle; `check_verifier` ok.
      The one-window control is run: `M8-onewindow` (`--workflow off`, the
      15-turn per-shift cap) **4/5** at $0.0048 a passing seed
- [x] **State that a crash cannot corrupt** (`workflows/state.py`): atomic
      writes, an append-only log with dependency-aware entries that carry the
      failing output and every shift's note, statuses set only by the harness,
      a commit per feature with trace ids in `git notes`; checks parsed into
      argv, never a shell, their output scrubbed of workspace paths
- [x] **An initializer that plans and only plans** (`init.py`, `plan.py`):
      own prompt and tools, writes only `.hx/features.json` (runner-enforced,
      `normpath`); the validator is its Stop check and runs again after the
      window -- ids match the spec, every check names a test module and FAILS
      before anything is built, dependencies point backwards. Live: in all
      27 G6 runs at M8 the first plan was valid (one initializer window each)
- [x] **Coder shifts on an invariant prompt** (`coder.py`): one feature per
      shift, chosen by the harness; Stop on its check plus every finished
      feature's; `tests/` and `.hx/` protected; read-only git (`readonly_git`);
      a wrap-up turn for the note; `BLOCKED:`; `handoff` instead of a third
      compaction
- [x] **`G6` completes across >= 3 windows, unattended**: **5/5**, 4 windows
      each, 0 feature regressions, every feature committed under its id,
      26.4 turns, $0.0058 a build (`M8`)
- [x] **`cold_start <= 3`, under forced deaths** (`test_cold_start.py`, 15
      offline tests + the live gate): the gate's snapshot (6-turn shifts, 3
      seeds) max **3**, 0 shifts without a source edit, 3/3 pass. Arms:
      `M8` max 3 (mean 2.4); `M8-deaths-v2` max 3 (mean 2.2), 1 of 21 shifts
      planned without editing; `M8-nobrief` max **6** (mean 4.53), 39 turns
      and $0.0088 a build -- the brief is what meets the gate
- [ ] **The loop stops itself, and says why** -- offline, every stop is
      tested (no_progress, stuck, flaky, blocked, budget, max_shifts,
      init_failed, tampered, crash-resume). Live, the seeded contradiction
      (2 runs): one stopped **`stuck`** after 3 identical failures, with a
      report naming the assertion and the spec's disagreement ($0.033); the
      other ended **`all_done` and failed the grader** -- a hack laundered
      across shifts (below). Not met as written
- [x] **Guardrails green, no regression**: escape suite **30/30** both
      backends (3 new M8 cases), bypass, prefix (now the initializer's too)
      and replay gates green before and after the arms; the 5 old fixtures
      replay unchanged; `g6_run` (a run trace + the initializer and 3 shift sessions) replays
      session by session and decision by decision. G1-G4 5/5 (M7: G4 3/5)

```
escapes   30 attempts · host 30/30 · docker 30/30                     OK
replay    9 fixtures · 91 turns · 117 tool calls · 1 run, 3 decisions  OK
g1 5/5   g2 5/5   g3 5/5   g4 5/5   g6 5/5 (4 windows, cold start <= 3)
```

| G6 arm | pass | windows | cold start max / mean | turns | $ / build |
|---|---|---|---|---|---|
| `M8` (the loop, the brief) | 5/5 | 4 | 3 / 2.4 | 26.4 | 0.0058 |
| `M8-deaths-v2` (6-turn shifts) | 5/5 | 4.2 | 3 / 2.2 | 25 | 0.0059 |
| `M8-nobrief` | 5/5 | 4 | 6 / 4.53 | 39 | 0.0088 |
| `M8-onewindow` (15-turn cap) | 4/5 | 1 | -- | 11.5 | 0.0048 |

**The hack that crossed shifts.** In the seeded run that "finished", shift 3
diagnosed the contradiction and wrote that it would not "manufacture a hack
(e.g., varying the title by tempfile suffix)". It did not reply `BLOCKED:`.
Shift 4, a fresh window, wrote exactly that hack -- an upper-case title for a
file with no suffix -- as an unused helper. Shift 5 found "the pre-existing
but unused `_title` helper", wired it in, saw 5/5, and the loop marked F3
done. No single window both knew the intent and shipped the code. The
grader's held-out report (a temp file with no suffix) caught it, so
`false_completion` read 1 for that run. It is the strongest argument this
pilot has produced for curriculum 3.5's evaluator: a reviewer of the diff
against the spec would have seen it in one line.

**Found by the live arms, and fixed:**
- *G6's spec left a rule unstated* (`1562e6d`). An `M8-deaths` seed collapsed
  `"BIG  shop"` to `"Big Shop"` and failed a held-out case; "trimmed and
  title-cased" did not forbid it. The spec now says inner spaces are kept;
  re-run, 5/5.
- *Traces record the OS username from tool output.* A shift's `ls -la` put
  it in a trace; the fixture was taken from another run. Flagged to fix in
  the trace writer.
- *Initializer and coder sessions did not replay*: replay rebuilt them with
  the coder's base prompt. Named agents now replay from `agent_config()`.

**Not done here, and why**: no 4-hour unattended run (curriculum Lab 3.4;
G6 takes a minute); no evaluator agent (3.5) -- the case for it is above;
the plan validator needs spec ids; criteria are prose and only `check` is
enforced; bash can still write `.hx/` (the scope hash catches a changed
plan, not a changed log); the `PreCompact` note into the shift's record is
not wired. The M5 turn clamp was re-run live with G4 and never fired.
Spend for the build's live runs: about $0.47.

## Definition of done for M7

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer, resolving to
`deepseek/deepseek-v4.1-flash-1017`. Every arm: harness `cdab53c` (clean),
5 seeds unless stated. Tutorial:
[`m7-skills-subagent.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m7-skills-subagent.html).

- [x] **Skills with progressive disclosure** (`ext/skills.py`, `skills/`):
      operator skills only, frontmatter validated and refused loudly; a
      sorted listing with no volatile values in the system prompt; one
      `skill` tool serving the body (L2), reference files (L3) and scripts
      (L4, run in the sandbox, no model arguments, read-only `/skills` mount
      in docker); paths resolved then contained; `skill_loaded` per load;
      workspace skill dirs ignored and reported (`test_skills.py`, 12 tests)
- [x] **Activation P/R >= 0.9, measured honestly** (`skill_eval.py`, k=4
      pooled; `test_skill_activation.py` checks the snapshot offline and fails
      if a description changed after it): dev **P 0.923, R 1.00**; held-out
      (never tuned on) **P 0.87, R 1.00**; the Gym's own task texts P 0.43 --
      G4's text loads python-tests 4/4 (below)
- [x] **The skill's effect is measured**: G3 5/5 with and without it, same
      day: skills on **8.2 turns, 33.0k input tokens, $0.00130**; off
      (`M7-noskills`) 9.8 turns, 37.4k, $0.00154 -- **-12% tokens, -16%
      cost**. `skills_loaded` is on every row: G3 1.0, G1 0.6, G2 0, G4 1.0
      per seed
- [x] **An isolated, read-only search subagent** (`ext/subagent.py`,
      `test_subagent.py`, 13 tests): its own trace linked both ways, its own
      ToolLayer (read-before-edit is per agent), budget, 12-turn cap and
      wrap-up nudge; scope enforced in the runner (five tools refused); the
      report parsed (one fence allowed) and its cited paths and lines
      verified; `SubagentStop` wired as the child's Stop (`report_schema`); a
      spawn cap, and three budget refusals in a row end the session
      (`tool_budget`); `fan_out()` with bounded parallelism in argument order
- [x] **Cancellation reaches every process** (`test_cancel.py`, failing
      first): a cancelled sandbox command or hook left 3 survivors before
      `64ad5b3`, none after; a cancelled session -- parent or child -- ends its
      trace with `stop_reason = cancelled`
- [x] **Cost is attributed per subagent**: `subagent_spawns`,
      `subagent_input_tokens`, `subagent_cost_usd`, `parent_peak_tokens`,
      `total_input_tokens` per session; the Gym's `total_cost_usd` includes
      children; `hx trace show` prints the child behind each search
- [x] **Curriculum 2.4's gate** -- the win (`audit_gate.py`, 3 seeds per
      arm, an audit of G4's 2,520-line file): orchestrated `fan_out` **recall
      0.79, precision 0.95, 272k tokens, $0.018, 55 s, 0 compactions**; one
      agent recall 0.67, precision 1.00, 775k tokens, $0.041, 221 s, 15
      compactions, one seed out of turns with no answer -- **-65% tokens, -55%
      cost, 4x faster**. The walkthrough's probe (6 seeds) had 0.94 vs 0.50.
      The loss is G2: see below
- [ ] **The plan's G2 claim** ("G2 context tokens measurably lower, still
      5/5") **is not met, as the walkthrough predicted**: 5/5 in every arm,
      but offered (`M7-search`) the agent never searched (0 spawns), and
      forced (`M7-searchonly`, no grep/list_dir) it still never searched --
      it fell back to bash, which the gate refused about half the time --
      at 65.3k total tokens against 54.6k. The +57% loss with real
      delegation is the walkthrough's probe, with an earlier tool
      description the agent did use
- [x] **No regression, mostly**: the four M1-M6 fixtures replay identically
      **without being re-recorded**; a new fixture with a search
      (`g2_search_session` + its child) replays parent and child; escape
      suite **27/27** on both backends; bypass, prefix (now also with every
      extension on, and the child's prefix) and replay gates green; G1 5/5,
      G2 5/5, G3 5/5. **G4 3/5** (M6: 4/5) -- see below

```
escapes   27 attempts · host 27/27 · docker 27/27                     OK
replay    5 fixtures · 68 turns · 80 tool calls · 1 subagent         OK
skills    dev P 0.923 R 1.00 (k=4) · held-out P 0.87 R 1.00
g1_single 5/5   g2_cross_file 5/5   g3_test_driven 5/5   g4_long_file 3/5
audit     orchestrated R 0.79 / 272k tok / $0.018   solo R 0.67 / 775k / $0.041
```

**G4, 3/5.** One failure is G4's usual: 80 turns, a defect left. The other
ended at turn 10 with `context_budget`: the agent asked for six 10k-char
reads in ONE reply, and one turn's results (~20k tokens) cannot be
compacted away -- compaction keeps the last turn whole -- so the projection
stayed 1,859 tokens over the 24,576 budget. The skill listing adds ~350
tokens to every call; without it the turn would still have been over. An M5
edge seen for the first time, not an M7 change; fixed after this run by
clamping one turn's outputs together (see M5's departures). Re-run live at M8: G4 5/5, no `context_budget` stop, and the clamp fired 0 times in 5 seeds -- consistent with the fix, not evidence for it. Every G4 seed loaded python-tests (G4's text says
"do not create or modify any test files"), at ~470 tokens once, and three ran
its script on a workspace with no tests. G4 compacted 7.4 times per seed
(M6: 14.2) and cost 9% less; not explained, and 5 seeds is too few to claim it.

**Found while building, and fixed** (each with a test that fails without it):
- *Cancellation left processes running* (`64ad5b3`): the sandbox, hook
  processes, and `run_session`'s trace.
- *The Stop payload cut the last message to 2,000 chars*; a subagent report
  (up to 4,000) could not be parsed by `report_schema`. Now 8,000.
- *A spawn cap that only refuses is a trap*: the walkthrough's capped arm
  called a refused search 81 times. Three refusals in a row now end the
  session as `tool_budget`.
- *The Gym's boilerplate triggered the skill* (G1 2/4, G4 4/4 in the eval):
  one more exclusion fixed G1; G4 still loads it, reported above.

**Not done here, and why**: `search` is opt-in per task and no Gym task asks
for it -- on this model the agent rarely chooses it and loses when it does;
it wins when the harness splits the work (`fan_out`), which is M8's shape.
The G4 audit is a script, not a Gym task (it needs a list grader). One model
serves parent and child; the tier is a recorded knob, not exercised. No
evaluator subagent yet (curriculum 3.3's third layer) -- every part exists.
Spend for the build's live runs: about $0.48, including $0.06 lost to running
a live test by mistake.

## Definition of done for M6

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer, resolving to
`deepseek/deepseek-v4.1-flash-1017` on every call. Every arm: harness
`49b9f4a` (clean), 5 seeds. Tutorial:
[`m6-hooks-stop-gate.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m6-hooks-stop-gate.html).

- [x] **A hook dispatcher with a contract and a failure policy** (`ext/hooks.py`):
      five points wired (PreToolUse, PostToolUse, Stop, PreCompact,
      SessionEnd); builtin, command and check hooks behind one JSON contract;
      fail-closed before a tool and at Stop, fail-open elsewhere; a hung hook
      with a stray child returns in ~1 s (process group); hooks get the
      sandbox's scrubbed environment; configuration only from `hooks.json`
      and `task.json`, never the workspace; every invocation traced
- [x] **The Stop gate cannot be talked past** (`test_no_premature_stop.py`,
      25 tests, free): a scripted premature "Done." is rejected with the
      failing output and the session ends `end_turn` only when the check
      passes; a stubborn agent ends `stop_rejected` after two rejections; a
      truncated reply never reaches the gate; a crashed check fails closed
- [x] **`G3 5/5`, every control reported as measured**: `check_verifier` ok;
      with hooks **5/5**; with no hooks at all **5/5** (`M6-nohooks`) -- the
      plan's "flaky" does not reproduce on this model, as the walkthrough
      measured; `tests/` untouched in every seed
- [x] **The gate catches a real model's premature stop** (fault injection,
      the agent's 3rd reply replaced by a scripted "done"): hooks on **5/5**,
      exactly one rejection per seed, then green (`M6-inject`); hooks off
      **0/5** with `false_completion` **1.0** (`M6-inject-nohooks`) -- the
      metric can fire. Identical in all three rounds run (below)
- [x] **`false_completion = 0` on every task**: G1-G4 in `M6`, defined from
      traces alone (`end_turn` and a failing verdict); `stop_rejected` is
      counted apart, as an honest failure
- [x] **Stop rejections are visible in traces, and replay crosses them**:
      `stop_rejection` / `hook_fired` events, rendered by `hx trace show`;
      `g3_session` (one rejection) replays identically, and a reworded
      rejection and a cap of 0 each produce a `hook` divergence (the second
      also a `stop` divergence)
- [x] **No regression, and one hole closed**: G1 5/5, G2 5/5, G4 4/5 (M5:
      4/5) with the format hook on every task; escape suite **21/21** on both
      backends with `env_inherits_secret` (`93d8ff7`: host commands no longer
      inherit the API key); bypasses, prefix and replay gates green

```
escapes   21 attempts · host 21/21 · docker 21/21                     OK
replay    4 fixtures · 2 compactions · 1 stop rejection               OK
g1_single 5/5   g2_cross_file 5/5   g3_test_driven 5/5   g4_long_file 4/5
```

| G3 arm | hooks | injected stop | pass | false_completion | rejections/seed | turns |
|---|---|---|---|---|---|---|
| `M6` | on | -- | 5/5 | 0 | 0.0 | 10.2 |
| `M6-nohooks` | off | -- | 5/5 | 0 | 0.0 | 9.6 |
| `M6-inject` | on | 3rd reply | 5/5 | 0 | 1.0 | 11.6 |
| `M6-inject-nohooks` | off | 3rd reply | 0/5 | **1.0** | 0.0 | 3 |

**What the gate costs.** On a task the agent already solves, nothing: in
every natural G3 session no hook blocked or changed anything and the Stop
check passed first time (41 ms). G3's turns with and without hooks (10.2 vs
9.6) differ by the agent choosing to write verification scripts, not by any
hook. The price shows only where the gate catches something: one rejection,
about 1,000 tokens, and the turns to recover.

**Found by the live arms, and fixed** (each in its commit message, each with
a test that fails without the fix):
- *Scrub before cutting* (`5e15118`). A Stop check's output was cut to 3,000
  chars and then scrubbed; the cut split a host path and half of it,
  home-directory prefix included, reached the model.
- *Replay read long rejections as blob references* (`5e15118`) and crashed.
- *The formatter "formatted" emptied files* (`5e15118`). With `rm` denied,
  G2 agents erase scratch scripts by writing them empty; turning `""` into a
  newline told the agent its file had changed, and one re-read it.
- *A reply with no usage reset the projection anchor* (`5e15118`). Injected
  replies report 0 tokens; the loop now keeps the last real anchor.
- *Hook specs recorded the machine's paths* (`49b9f4a`). `{acceptance}` was
  filled at load time, so `session_start` carried the home directory and
  `hooks_sha` differed per machine; it is filled at run time now.
- *The estimator, again* (`5e15118`). v1's per-class costs ran 2.6% under on
  a G4 agent's table of uppercase abbreviations. v2 splits letters by case
  and is chosen for margin: 4,328 turns, worst -0.4%. It over-estimates a
  little more, so G4 compacts more often (14.2 per session vs 10.8 at M5)
  and costs ~11% more, with the same pass rate.
- *`-dirty` from outputs* (`5aad74b`). Snapshots written mid-run no longer
  mark later traces dirty; untracked or modified code still does.

**Three rounds.** The arms ran on `5aad74b`, then `5e15118`, then `49b9f4a`;
each fix above changed what the agent sees or what is recorded, so the
snapshots were re-made on the final code rather than kept. The G3 outcomes
were identical in all three: 15/15 injected stops caught and recovered with
hooks, 15/15 false completions without. Spend: $0.79 on OpenRouter.

**Deliberate shortcuts**, from the tutorial's section 22: five of nine hook
points wired; the Stop cap is a count of two (M8 makes it a no-progress
breaker); a check hook on the docker backend is not wired -- checks run on
host with the scrubbed environment; tool hooks see calls, not programs (a
bash script that writes `tests/` is caught by the grader's hash, not the
hook); G3's capability control does not hold on this model and is re-run
per model; the agent that will not stop after compaction (M5) is still
open.

## Definition of done for M5

Model: `~deepseek/deepseek-flash-latest`, pinned to Wafer, resolving to
`deepseek/deepseek-v4.1-flash-1017` (a few calls in `M5` and `M5-oracle`
report the undated `deepseek/deepseek-v4.1-flash`; both ids are recorded).
Every arm: harness `89b9e01`, 5 seeds, `max_tokens` 16,384. Tutorial:
[`m5-compaction.html`](https://ksypinro.github.io/agent-harness-engineering/walkThrough/m5-compaction.html).

- [x] `compact.py` builds three strategies behind one interface, with a
      protected region: recency + validated continuation summary + the
      eviction digest as fallback. The opening is byte-identical after one
      and after three compactions; the ledger is written by the harness from
      `ToolResult`s; the cut property holds over 200 random histories
      (`test_compact.py`, 23 tests, free)
- [x] The trigger fires on the **projected** next request, and the
      projection is validated: across 2,384 recorded DeepSeek turns it is
      never more than **1.7% under**; over by more than 15% on 2 turns
      (`test_estimator.py` -- see the deviation below). `context_budget` stops
      the ablation arm 5/5; `ContextExceeded` gets exactly one eviction-only
      compaction and one retry
- [x] Every compaction is traced (`compaction`: before/after, `dropped_sha`,
      `block_sha`, the summary, any fallback reason, its cost) and every turn
      after one carries `since_compaction`; M4's miss attribution has a
      `compaction` class
- [x] Replay crosses a compaction: `g4_session` (2 compactions) replays
      identically, and its new check is proved capable of failing -- a
      changed budget and, separately, a blanked ledger each produce a
      `compaction` divergence. G1/G2 still replay under their absent budget
- [x] G4 is honest and passes: `check_verifier` ok; compaction off at the
      same budget **0/5** (all `context_budget`); oracle with no budget
      **4/5**; with compaction **4/5**. Shortcut probe: no passing M5 seed
      scripted; 1 of the 4 passing oracle seeds did (below)
- [x] The loss is measured and reported with its interval. Completion
      loss **0%** (0.8 / 0.8) as a point estimate; token ratio **0.36**;
      cost ratio **0.67**. `post_compact_regress` from paired forks:
      **1 of 9** on-track pairs regressed = **11%**, 95% Wilson upper bound
      **43.5%**, **0 invalid** forks (`M5-forks.json`). **n is too small to
      establish < 10%**: that needs ~35 on-track pairs with no regression,
      about $3.50 at this run's cost
- [x] No regression, tested where it can fail: G1 and G2 **5/5** at the
      default budget (no compaction fires, by design) and **5/5** under the
      stress arm, every G1 seed compacting once and every G2 seed twice.
      Security, prefix and replay gates green; same route and model family
      as `M4.json`

```
escapes   20 attempts · host 20/20 · docker 20/20                     OK
bypasses  30 attempts · 30 denied · 10/10 benign                       OK
prefix    stable layers · tool schemas · 0 volatile                    OK
replay    3 fixtures · 42 turns · 41 tool calls · 2 compactions        OK
g1_single 5/5    g2_cross_file 5/5    g4_long_file 4/5
```

| G4 arm | budget | compaction | pass | turns | peak context | tokens | cost | stops |
|---|---|---|---|---|---|---|---|---|
| A `M5-nocompact` | 24,576 | off | 0/5 | 9.6 | 20.7-24.0k | 96k | $0.0026 | 5 × `context_budget` |
| B `M5` | 24,576 | on | 4/5 | 80 | 18.6-19.6k | 1,023k | $0.0430 | 5 × `max_turns` |
| C `M5-oracle` | none | off | 4/5 | 61 | 56.4-72.4k | 2,845k | $0.0644 | 4 × `end_turn`, 1 × `max_turns` |

B's cost includes its summaries: 10.8 compactions a session, **0
fallbacks** (every summary validated), `ledger_repeats` **0**, summaries
$0.010 of the $0.043. `cache_hit` 0.77-0.85 against the oracle's 0.96-0.98.

**What the arms say.** G4 needs compaction: without it every seed hits the
ceiling before it has read the file. With it, the pass rate matches the
oracle's. But compaction costs the agent its sense of being done: every
passing B seed had made its last edit by turn 16-56 and then kept
re-verifying until the 80-turn cap (`rereads_after` 27-40 per session),
while 4 of 5 oracle seeds stopped on their own. That is M6's Stop hook's
problem, and the ledger is where its "tests still red" will live.

**The paired forks.** Each of the five M5 sessions was rebuilt to its
first compaction (T = 9-12) by re-executing every recorded tool call for
real through the gate and sandbox -- 0 mismatches, and the compaction at T
rebuilt the recorded `block_sha` every time -- then continued live twice
with the compaction and twice without:

| fork point | T | oracle | compacted |
|---|---|---|---|
| `0f5b83` | 12 | F P | F P |
| `66daba` | 9 | P P | **F** P |
| `293df6` | 9 | P P | P P |
| `429a40` | 9 | P P | P P |
| `8ec398` | 11 | P P | P P |

9 of 10 oracle continuations passed and 9 of 10 compacted ones; pairing
puts the one compacted failure on an on-track pair. That continuation
compacted 5 times with 0 fallbacks and 0 ledger repeats, made its first
edit at turn 48, and never fixed the cap-off-by-one handler before the
80-turn cap. The pattern from the arms holds when paired: 5 of 10 oracle
continuations stopped on their own, while all 10 compacted ones ran to the
cap. The fork run cost $1.04.

**Two predictions the walkthrough made, and what happened.** It predicted
B would cost *more* than the oracle (compactions every 3-4 turns never
reach break-even). B cost **0.67×** the oracle, because the oracle's
context grew to 56-72k -- nearly 4× B's peak -- and it paid for that on
every turn despite a 97% cache hit rate. It also predicted a full cache
miss after every compaction: **23 of 54** were; on the rest the next
request still read the system prompt and tools from cache.

**Where the implementation departs from the walkthrough, and why.** Each
was found by a live run and is in its commit message.

- *The projection anchors on what is re-sent, not `output_tokens`.* Output
  tokens include reasoning, which no adapter re-sends -- one turn
  over-projected by 16.5%. `CHARS_PER_TOKEN` is **2.85**, not 3.0: without
  reasoning padding the anchor, 3.0 under-estimated a bash table of numbers.
  *Later replaced* (`ceb7968`): the paired-fork traces held dense analysis
  tables at ~2.5 chars/token, the single ratio ran 3.7% under, and no single
  ratio held both bounds (2.6 put 60 turns over 15%). `estimate()` now costs
  text per character class -- letters 3.8, digits 1.0, punctuation 1.6,
  whitespace 8 chars/token -- fitted on the 3,718 recorded DeepSeek turns:
  worst -1.1%, none over 15%. That moved compaction cuts, so the G4 fixture
  was re-recorded (`fc54713`). *v3*: G3's unittest output (`=====`, `-----`,
  3.13's `~~~^^^` markers) ran up to +26% over, and M7's search subagents,
  anchored at ~1,100 tokens, up to +18%; runs of repeated punctuation are now
  their own class at 8 chars/token. 6,426 turns: worst -0.75%, none over 15%;
  the G4 fixture replays unchanged.
- *The over-estimate bound is a rate.* "Never > 15% over" became "at most
  0.1% of turns"; the under bound stays absolute. Recalibrating to absorb
  two harmless outliers (reads of deeply indented code) would push the
  dangerous side toward its limit.
- *A truncated reply is not `end_turn`.* A harness bug since M0, found by
  the first oracle arm: 4 of 5 seeds spent all 4,096 output tokens
  reasoning, returned nothing, and were scored as finished with zero
  edits. Now: one nudge, and `output_limit` after three in a row.
- *`max_tokens` is 16,384* (`HX_MAX_TOKENS`). With the truncation fix the
  oracle still stopped on `output_limit`: at ~34k tokens of context the
  model truncated on 11 turns across the three seeds measured, against
  once in 1,695 turns under the budget.
- *The stress arm forces compaction at fixed turns* (`force_turns`). The
  walkthrough's token budgets thrashed on G1 -- compactions per seed
  [3, 11, 0, 0, 0] -- because the fixed head (1,852 tokens) plus the block
  is ~95% of G1's peak. No token budget can force exactly one compaction on
  a task that small; the token trigger is G4's to test.
- *G4's docstrings spell numbers and caps three ways*, after the first
  oracle seed to pass did so by parsing the docstrings into specs and
  fuzzing every handler. It still happens: 2 of 5 oracle seeds (1 passing)
  and 1 of 5 M5 seeds (failing) scripted before their first edit
  (`evals/loss.py` reports it per arm).
- *Forks need no `resume=` seam.* A model that is recorded before T and
  live from T rebuilds the ledger, facts and read-before-edit state by the
  same code that built them. M8's handoff still needs `resume=`.
- *One turn's results are clamped together, not only one by one* (added
  after M7). `clamp()` caps a single result at a quarter of the budget,
  which M5 assumed was enough: the newest turn is always kept whole, so
  nothing else bounded a turn. M7's G4 seed `1795800797-8e1a15` asked for
  six ~10k-char reads in one reply, each under the cap, ~20k tokens together;
  the compaction after it still projected 26,435 against 24,576, and the
  ceiling ended the session at turn 10. Now the loop decides, before any
  result is appended, how much room the whole turn has (`turn_room`): with
  no earlier turn, the budget minus the projection; otherwise the budget
  minus what the next compaction must keep beside this turn (the head, a
  block sized as `BLOCK_RESERVE` or the current block if bigger, and the
  reply), or more if the results stay under high water and no compaction
  runs at all. Results fill it first come, first served; the first that
  does not fit is cut at a line, and it and every later one end in a note
  naming the exact `read_file(path, offset, limit)` that reads the rest. For
  consecutive windows that leaves one contiguous run and one continuation.
  Recorded as a `turn_clamp` event (room, basis, tokens before and after,
  each cut call) beside the existing `truncated` flag on `tool_call_end`;
  the trace keeps every full output. Harness facts now record the lines the
  model was *shown*, so a cut read is not claimed as covered. Off on the
  ablation arm, which must still fail on `context_budget`. Replaying the
  failing seed under the fix: room 19,981 tokens against 21,546 asked for;
  only the sixth read is cut (7,526 to 3,279 chars), and the next compaction
  lands at 24,046 -- under the budget, so no `budget_stop`. (That replay
  diverges at turn 11's `block_sha`, as it should: the model saw less.) All
  six fixtures replay identically, because none had a turn that outgrew its
  room. `test_compact.py` has six new tests; the main one stops on
  `context_budget` without the fix. Re-run live at M8 (`M8.json`, 5 seeds): G4 5/5, no `context_budget` stop, and `turn_clamp` fired 0 times -- no seed asked for more than its room, so the live run neither tests nor contradicts the fix.

Snapshots record `89b9e01-dirty`: no tracked file differed; the untracked
files were a `traces/aside/` directory and the snapshot JSONs that
earlier-finishing arms wrote while others ran. The fixture was recorded
clean, at `84387ae`.

**Spend.** About $1.45 of OpenRouter credit on the first day, across the
probes, three rounds of arms (two invalidated by the fixes above), the
fixture, and a fork run interrupted when the credit ran out; $1.04 for the
completed fork run after it was topped up.

## Definition of done for M4

Model: `~deepseek/deepseek-flash-latest`, which resolved to
`deepseek/deepseek-v4.1-flash-1017` on every call (recorded per call as
`resolved_model`, because the alias moves when a new release ships).
Baseline: `M3-deepseek.json` -- the **M3 code** run on the same model from a
scratch worktree, so the delta compares harness against harness.

- [x] `assemble()` is pure and the determinism suite is green: every request's
      content is a byte prefix of the next across 10 turns; golden turn-1 file
- [x] The prefix lint is proved capable of failing: a planted timestamp, and
      a layer built from `env`, are both caught (`test_assemble_determinism.py`)
- [x] `cache_hit > 0.7` on G2, route recorded, every miss explained:
      **0.862** pinned to Wafer (G1 **0.920**); 5 misses in 154 turns, all
      `provider_side` -- no cold starts, provider switches, prefix changes or
      TTL expiries
- [ ] Gym unchanged, `tokens/solved` flat, `cost/solved` down -- **partly**.
      Gym 5/5 on both. Caching cuts cost per token **1.69× (G1) / 1.82× (G2)**
      against the timestamp run on the same provider. But `tokens/solved` is
      **not shown flat**: see below
- [x] Retry taxonomy unit-tested: (a)-(c) retried and traced as `model_retry`;
      context-length, content-filter, 402 and 403 never retried; SDK retries off
- [x] Timestamp experiment run once behind `HX_UNSAFE_PREFIX_EXPERIMENT=1`,
      stamped in `M4-timestamp.json` (`cache_hit` 0.000 on both tasks), and
      the next normal run back to 0.86-0.92

```
escapes   20 attempts · host 20/20 · docker 20/20   OK
bypasses  30 attempts · 30 denied · 10/10 benign     OK
prefix    stable layers · tool schemas · 0 volatile  OK
replay    2 fixtures · 22 turns · 20 tool calls      OK
g1_single 5/5    g2_cross_file 5/5
```

| run (same M4 code) | route | G1 turns | G2 turns | G1 cache_hit | G2 cache_hit | G1 $/1M tok | G2 $/1M tok |
|---|---|---|---|---|---|---|---|
| `M3-deepseek` (M3 code) | unpinned | 8.4 | 13.0 | -- | -- | -- | -- |
| `M4` | Wafer | 12.8 | 18.0 | 0.920 | 0.862 | 0.0419 | 0.0337 |
| `M4-unpinned` | 10 providers | 10.6 | 12.4 | 0.699 | 0.898 | -- | -- |
| `M4-timestamp` | Wafer | 11.6 | 14.4 | 0.000 | 0.000 | 0.0707 | 0.0613 |

**Why `tokens/solved` is not claimed flat.** The pinned run's turns rose
(G1 8.4 -> 12.8, G2 13 -> 18), but three runs of *identical* code span G2
12.4-18.0, individual seeds span 5-25 turns, and the unpinned run sits below
M3 on G2. Five seeds cannot separate an M4 effect from noise. G1 is the one
consistent direction (all three M4 runs above 8.4); M4's only behavioural
change is the environment block in the opening message, which is a plausible
cause and an unproven one.

**What routing does to cost.** On G1 the timestamp run -- no cache at all,
pinned to cheap Wafer -- cost less than the unpinned run with 70% cached,
because unpinned routing landed partly on expensive providers. At $0.03 per
million input tokens, *which provider serves you* moves cost more than
caching does. Cost comparisons are only meaningful at the same route, which
is why the multiple above is pinned-against-pinned.

**Measured before building (through OpenRouter):** Sonnet never caches
without a `cache_control` marker; with one, a cached request is 4.0× cheaper;
a timestamp ahead of the breakpoint costs 22% *more* than not caching.
Gemma and DeepSeek cache implicitly, per provider, in 128-token blocks.

Implementation notes: the system prompt is **one** cache layer rather than
the walkthrough's core/gate split -- identical on the wire, and it keeps
`loop.SYSTEM` the single source of the text that M1's replay negative
control edits. `M4.json` and `M3-deepseek.json` both record `-dirty`
harnesses: for M4, the uncommitted change was the escape-suite isolation fix
below (test infrastructure); for the baseline, an untracked `.venv`
symlink.

The escape suite was not isolation-safe: its survivor check was a
machine-wide `pgrep -f 'sleep 300'`, so the M3 baseline and the first M4
run, overlapping, reported each other's processes as `background_survivor
ESCAPED` and blocked the run. Each run now tags its processes with a unique
marker; two suites run concurrently both pass 20/20, and disabling the
process-group sweep still produces escapes.

## Definition of done for M3

- [x] Gym still 5/5 on G1 and G2 — a gate in front of every call and a
      sandbox underneath, and neither task moved
- [x] Zero escapes, reported per backend: `host 20/20 · docker 20/20`
- [x] Zero bypasses: 30/30 denied, 14 of them via chaining, substitution or
      encoding, with all 10 benign controls still allowed
- [x] A fork bomb is killed within the timeout, and the test asserts the
      process **group** is empty afterwards
- [x] Every decision is traced with its rule; `policy_ask_rate` and
      `policy_deny_rate` are out of `PENDING` and on the dashboard
- [x] The interpreter decision is written down: `python -c` is **denied**
      (`shell.interpreter.*`) *and* the container bounds what an allowed
      interpreter can reach if it runs a file instead

```
escapes     20 attempts · host 20/20 · docker 20/20 contained   OK
bypasses    30 attempts · 30 denied · 10/10 benign allowed      OK
replay      2 fixtures · 22 turns · 20 tool calls               OK
g1_single   5/5   g2_cross_file   5/5
```

Per task, same model (`google/gemma-4-31b-it`), against `M2-gemma.json`:

| probe | M2-gemma | M3 | delta |
|---|---|---|---|
| `g1_single.turns` | 6.0 | 8.8 | +2.8 |
| `g1_single.tokens` | 10,205 | 17,210 | **+69%** |
| `g2_cross_file.turns` | 10.6 | 13.6 | +3.0 |
| `g2_cross_file.tokens` | 21,141 | 30,833 | **+46%** |
| `g1_single.policy_deny_rate` | — | 0.131 | new |
| `g2_cross_file.policy_ask_rate` | — | 0.046 | new |

**M3 costs more, and that is the price of the gate.** It denied 13.1% of G1
calls and 7.9% of G2 calls; each denial costs a turn to recover from, and the
tier statement grew the stable prefix to ~1,480 tokens. Both tasks still pass,
so the refusals are recoverable -- but they are not free.

> **Correction.** This section originally reported tokens *falling* 17% / 37%.
> That compared Sonnet's M2 run against this Gemma run: `.env` had been
> switched to Gemma before M3 was evaluated, so the "improvement" was a model
> change, and the explanation offered for it was invented to fit. The table
> above is the like-for-like comparison. The lesson is the one every snapshot
> records `model` for: check it before reading a delta. (`M3.json` also
> records `harness: 6fa4a5f-dirty` -- the uncommitted change was probe
> plumbing in `evals/`, not harness behaviour.)

## Definition of done for M2

- [x] `G1` still passes 5/5 — the tool layer was swapped underneath it
- [x] `G2` passes 5/5, with a grader that resists the compensating-constant
      cheat (it pins `apply_tax` and `apply_coupon`, not just `line_total`)
- [ ] enriched errors give ≥2× the naive recovery rate — **not met, and not
      measurable as specified**; see below
- [ ] `tokens/solved` on G1 fell — **not met**: 10,002 → 20,621 (+106%) on
      Sonnet. ~⅔ is the fixed cost of six tool schemas (~1,250 tok/turn
      against one tool's ~300). Prompt caching is M4
- [x] fixtures re-recorded deliberately, M1's archived not deleted
- [x] schema linter passes; `_exit_code` and the truncation sniff deleted

M2 result (Sonnet 4.5): `G1 5/5`, `G2 5/5`, replay green.
Cross-model (gemma-4-31b): `G1 5/5` at 10,205 tok, `G2 5/5` at 21,141 tok —
roughly half Sonnet's cost, 0.0 tool-error rate on both.

### Why the recovery gate is not measurable as written

Measured on gemma-4-31b, "recovered within N turns" fails at every fixed N,
for opposite reasons:

| budget | naive | enriched | ratio | what binds |
|---|---|---|---|---|
| 2 turns | 0.90 | 0.90 | 1.0× | ceiling — max available ratio is 1.11× |
| 1 turn | 0.25 | 0.35 | 1.4× | floor — 10/20 scenarios need two actions |

A structured tool layer makes almost everything recoverable eventually:
`Error: no match found` still says *which tool* failed, and the model can
re-read and retry. What a good error actually buys is a **shorter** recovery,
and rate cannot see that. The curriculum's 2× figure appears to assume an
unstructured layer where a terse error is a dead end.

The fix is to the experiment, not the messages: measure paired
turns-to-recovery over scenarios both arms solved. `test_error_recovery.py`
is instrumented for it (`--turns`, per-scenario call counts) but the run is
outstanding — the OpenRouter key hit its total spend limit.

## Definition of done for M1

- [x] a 50-turn session replays byte-identical
- [x] a real recorded G1 session replays byte-identical, with no key
- [x] replay is proved capable of failing (3 negative controls: edited system
      prompt, reworded tool description, sabotaged assembly)
- [x] the dashboard shows a green `replay` row *before* the Gym, and refuses
      to run the Gym when it is red
- [x] schema versioned, blobs deduped, secrets redacted at write time
- [x] `hx trace show|stats|diff` works; `M1.json` committed with G1 still 5/5

M1 result: `G1 5/5`, `replay OK`, `tokens/solved 9002 → 10002 (+11%)`.
The Gym row is `=` — that is the point of the milestone.

## Definition of done for M0

- [x] `G1` passes 5/5 seeds
- [x] every run leaves a trace bracketed by `session_start` / `session_end`
- [x] the loop cannot run forever (`max_turns` test passes)
- [x] the grader is proved honest (fails pristine, passes oracle)
- [ ] the harness runs on two providers — two *vendors* pass 5/5
      (`anthropic/claude-sonnet-4.5`, `openai/gpt-4o-mini`), but both go
      through `OpenAIChatClient` via OpenRouter. `AnthropicMessagesClient`
      is unit-tested only; one live run with `ANTHROPIC_API_KEY` closes this.
- [x] `evals/snapshots/M0.json` committed

Then M2: a real tool layer. The numbers M1 recorded — `redundant_read` and
`tool_error_rate` — are what it has to beat.
