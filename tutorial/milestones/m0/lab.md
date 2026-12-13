# M0 lab: build the walking skeleton yourself

The M0 episode shows hx's first commit being built, one part at a time. In this lab
you build the same seven parts yourself, in the same order. Each part has two
things:

- **A contract**: the names the rest of hx calls. Inside those names, the code is
  yours.
- **A checkpoint**: `python3 lab/check.py N` checks parts 1 to N.

The whole lab is free. No checkpoint calls a model API. Where a model is needed,
the checker uses M0's own `FakeModel`, loaded either with a short script or with
the moves Claude Sonnet 4.5 made when hx solved G1 for real. That recording is
M1's replay fixture. Only the model's answers are replayed: every command it asks
for runs for real, in a scratch copy of the workspace.

You need Python 3.10 or newer and a clone of hx. The milestone tags are on GitHub.

## Set up

From the root of your hx checkout:

```bash
sh tutorial/milestones/m0/lab/start.sh ~/hx-m0
```

```bash
cd ~/hx-m0 && python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

You start with what M0 did not have to invent, taken from the `m0` tag:

| File | What it is |
|---|---|
| `gym/g1_single/task.txt`, `workspace/calc.py` | the task, and the buggy file the agent gets |
| `evals/test_smoke.py` | M0's own smoke tests: the spec for part 4, so read it |
| `evals/snapshots/M0*.json` | the two committed results: Sonnet 4.5 and GPT-4o mini |
| `lab/g1_moves.jsonl` | the recorded G1 session the checker replays |
| `lab/check.py` | the checkpoints |

Everything else is yours to write:

| Part | You write | Checkpoint |
|---|---|---|
| 1 · trace | `core/trace.py` | `python3 lab/check.py 1` |
| 2 · tools | `core/tools.py` | `python3 lab/check.py 2` |
| 3 · model layer | `core/protocol.py`, `providers.py`, `config.py`, `model.py` | `python3 lab/check.py 3` |
| 4 · loop | `core/loop.py`, `evals/fake_model.py` | `python3 lab/check.py 4` |
| 5 · main.py | `main.py` | `python3 lab/check.py 5` |
| 6 · Gym | `gym/g1_single/test.sh`, `oracle.py` | `python3 lab/check.py 6` |
| 7 · dashboard | `evals/run.py` | `python3 lab/check.py` |

If you are stuck, compare with the real thing. From your hx checkout, show one
file, for example the loop:

```bash
git show m0:core/loop.py
```

Or diff your whole folder against M0, extracted to `/tmp/hx-build/m0`:

```bash
sh tutorial/milestones/lib/prepare.sh m0 && diff -ru /tmp/hx-build/m0/core ~/hx-m0/core
```

## Part 1 · trace: `core/trace.py`

**Must do.** Every run leaves a trace file. It opens with `session_start` and
closes with `session_end`. Every event carries `seq`, `ts`, `session` and `type`.

**Contract**

- `Trace(root="traces", session_id=None)` creates `root`, picks a session id when
  none is given, and exposes `.session_id` and `.path`, which is
  `root/<session>.jsonl`.
- `emit(type, **fields) -> dict` builds `{seq, ts, session, type, **fields}`,
  appends it as one JSON line, and returns it. `seq` counts 1, 2, 3 and so on.
- `read(path) -> list[dict]` loads a trace back.

**Why first.** Every other part writes into it. Keep it append-only, so that a
crash keeps every line written before it.

## Part 2 · tools: `core/tools.py`

**Must do.** Inspect, edit and check files, all through one command. Return
output the model can act on. Never hang the loop.

**Contract**

- `SPECS`: a list with one `ToolSpec(name="run_bash", description=...,
  parameters=...)`. `parameters` is a JSON Schema object with `cmd` required.
  `ToolSpec` is the protocol's first type. Write that one frozen dataclass,
  `ToolSpec(name, description, parameters)`, into `core/protocol.py` now. Part 3
  adds the rest.
- `TIMEOUT_S = 60` and `MAX_OUTPUT = 4000` are module constants, read when a
  command runs.
- `async run(name, args, cwd) -> str`:
  - runs `args["cmd"]` with bash in `cwd`, with stdout and stderr combined
  - the result is `exit=N`, then the output
  - output longer than `MAX_OUTPUT` keeps its head and its tail, with a note of
    how much was dropped
  - a timeout kills the process and returns an error string
  - so do an unknown tool or a missing `cmd`
  - it never raises

**Write the description as usage policy.** The model reads it on every call.

## Part 3 · model layer: `core/protocol.py`, `providers.py`, `config.py`, `model.py`

**Must do.** The same code runs on more than one provider. Adding a provider
never touches the loop. A missing key fails with the fix, not just the fault.

**Contract**

- **`protocol.py`** holds neutral, frozen dataclasses and imports no SDK:
  - `ToolCall(id, name, args, raw_args="")`. `args` is `None` when the model sent
    bad JSON.
  - `Usage(input_tokens=0, output_tokens=0)`
  - `Turn(text="", tool_calls=(), finish_reason="stop", usage=Usage())`
  - the history steps `UserStep(text)`, `AssistantStep(turn)` and
    `ToolStep(call_id, name, output)`
  - `ModelClient`: a `@runtime_checkable` `Protocol` with `name` and
    `async complete(system, history, tools) -> Turn`
- **`providers.py`** has two adapters, `OpenAIChatClient` and
  `AnthropicMessagesClient`. Each renders the neutral history in its own dialect,
  through a static method:
  - `OpenAIChatClient._messages(system, history)`: the system prompt is a
    message, and each tool result is its own `tool` message.
  - `AnthropicMessagesClient._messages(history)`: the system prompt is not a
    message, and the results of one turn share a single `user` message, as
    `tool_result` blocks.

  Each adapter also turns its provider's reply back into a `Turn`.
- **`config.py`** is the only part that reads `.env`. It sets `PROVIDER` and
  `MODEL`. `require_key(provider)` raises `SystemExit` with the fix: which
  variable is missing, and where to get a key.
- **`model.py`**: `build(provider=None, model=None) -> ModelClient`. OpenRouter
  reuses the OpenAI adapter with another base URL.

The checkpoint renders one history in both dialects and calls `build()` with no
key set. Nothing goes over the network.

## Part 4 · loop: `core/loop.py`, `evals/fake_model.py`

**Must do.** Stop when the model stops calling tools. Stop after 25 turns,
whatever happens. Leave a complete trace, every time.

**Contract**

- `MAX_TURNS = 25`.
- `async run_session(task, workspace, model, trace) -> dict` returns
  `stop_reason`, `turns`, `input_tokens`, `output_tokens` and `trace`.
- The stop reason starts as `max_turns`. Only a clean exit overwrites it.
- Each turn:
  1. Assemble the prompt.
  2. Make one `model.complete(system, history, tools.SPECS)` call.
  3. Append the reply.
  4. If there are no tool calls, stop with `end_turn`. Otherwise run each call
     and append its result. A call whose `args` is `None` goes back to the model
     as an error, without running.
- Emit `session_start`, `context_assembled`, `model_response`, `tool_call_start`,
  `tool_call_end` and `session_end`.
- `loop.py` imports the protocol, tools and trace, and no provider. The
  checkpoint reads its imports to make sure.
- `fake_model.py` holds the scripted `ModelClient` the smoke tests use:
  - `call(id, name, **args)` makes a `ToolCall`.
  - `says(text="", *calls)` makes a `Turn`.
  - `FakeModel(script, name="fake")` picks its next turn by counting the
    `AssistantStep`s in the history, never with a counter of its own. Read
    `test_one_double_serves_many_sessions` to see why.

The checkpoint runs M0's own `evals/test_smoke.py`. Read it before you start the
part.

## Part 5 · main.py: `main.py`

**Must do.** Take a task file and a workspace. Pick the provider and model from
`.env` or from flags. Print the result, and leave the trace.

**Contract**

- `python3 main.py --task T --workspace W` runs one session.
- `--provider`, `--model` and `--traces` are optional.
- Keep the work in `async def main()`. Get the client from `core.model.build()`,
  hand it to `run_session`, and print the result as JSON.
- No logic lives here: it is wiring only.

The checkpoint swaps `build()` for the recorded Sonnet 4.5 session and runs your
`main()` on a scratch copy of G1. It checks four things:

- the session ends with `end_turn` after 7 turns
- `calc.py` really is fixed
- the new trace names every command the agent ran
- `main.py` with no key prints the fix instead of a traceback

## Part 6 · Gym: `gym/g1_single/test.sh`, `oracle.py`

**Must do.** One single-file bug, fixable in a few turns. A grader that fails
before the fix. A grader that passes on a known-good fix.

**Contract**

- `test.sh` runs from the workspace root. Exit 0 means PASS. It lives outside
  `workspace/`, so the agent never sees it.
- `oracle.py` has `apply(workspace: Path)`, which writes the known-good `calc.py`.

The checkpoint runs your grader three times:

- on the untouched code, where it must fail
- after the oracle's fix, where it must pass
- on a fake fix that only returns the example's answer, where it must fail

A grader that only tests the example in `task.txt` passes that fake.

## Part 7 · dashboard: `evals/run.py`

**Must do.** Check each grader before trusting it. Run G1 five times, each on a
fresh copy. Save a snapshot to compare against.

**Contract**

- `grade(task_dir, ws) -> bool`
- `check_verifier(task_dir) -> str` returns `"ok"`, or says how the grader is
  broken.
- `async collect(seeds, model) -> {"gym": ..., "probes": ...}`. The probes are
  `turns/solved`, `tokens/solved` and `trace_events`, and the numbers come from
  the traces.
- `render(cur, prev, milestone) -> str`
- The command line is
  `python3 evals/run.py --milestone NAME --seeds N [--compare NAME]`. It writes
  `evals/snapshots/NAME.json`, recording the provider and the model that made it.

The checkpoint feeds a grader that always passes to `check_verifier`, runs
`collect()` with the recorded session, renders the result against
`snapshots/M0.json`, and runs `evals/run.py` with no key. That last run must spend
nothing and write nothing.

## Optional: run it for real

This step calls a paid API and is not part of any checkpoint. Put a key in `.env`
(`cp .env.example .env`), then compare your harness with M0's snapshot:

```bash
python3 evals/run.py --milestone M0-mine --seeds 5 --compare M0
```

Five real sessions run. M0's own Sonnet 4.5 run used about 9,000 tokens per solve.
While a `.env` is in the folder, the checker skips its no-key runs, so that a
check can never spend your key.

## What M0 leaves for later

Every part shipped with a named weakness: the "left out, on purpose" box on each
part's card. The episode's last map pins all nine to the milestone that fixes
them. M1 fixes the first: the trace has no version, and a session cannot be
replayed. That is why the recorded moves in `lab/` exist at all.
