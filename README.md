# hx — agent harness pilot

The spine repository for the harness-engineering pilot. One harness, built
across ten milestones; nothing here is throwaway.

**Currently at: M0 — the walking skeleton.**
Full tutorial: [`../walkThrough/m0-walking-skeleton.html`](../walkThrough/m0-walking-skeleton.html)

---

## Run it

```bash
source .venv/bin/activate          # deps already installed
python evals/test_smoke.py         # no key needed, ~100ms
```

To run anything that talks to a model, put a key in `.env` (already created,
gitignored, key line left blank on purpose):

```bash
$EDITOR .env                       # paste OPENROUTER_API_KEY
python evals/run.py --milestone M0 --seeds 5
```

Single-run debug path:

```bash
cp -r gym/g1_single/workspace /tmp/g1-scratch
python main.py --task gym/g1_single/task.txt --workspace /tmp/g1-scratch
```

Swap providers without touching code:

```bash
python evals/run.py --milestone M0-native --provider anthropic \
  --model claude-sonnet-4-5 --compare M0
```

> **Safety.** M0 has no sandbox and no policy gate — those arrive at M3.
> `run_bash` executes whatever the model emits, as you, on this machine.
> Watch every session, or run the harness inside a container.

---

## Layout

```
core/
  trace.py       append-only JSONL, one line per event
  tools.py       exactly one tool: run_bash
  config.py      the only place that reads the environment
  protocol.py    neutral types + the ModelClient Protocol
  providers.py   one adapter per API dialect
  model.py       the factory that picks one
  loop.py        the spine — no provider names anywhere in it
gym/g1_single/   the benchmark: task, workspace, grader, oracle
evals/           the regression dashboard + smoke tests
traces/          append-only; the substrate M1 and M10 consume
```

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

Then M1: traces you can replay.
