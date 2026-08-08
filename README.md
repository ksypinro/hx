# hx — agent harness pilot

The spine repository for the harness-engineering pilot. One harness, built
across ten milestones; nothing here is throwaway.

**Currently at: M1 — traces you can replay.**
Tutorials: [`M0`](../walkThrough/m0-walking-skeleton.html) ·
[`M1`](../walkThrough/m1-replayable-traces.html)

---

## Run it

Everything goes through one front door:

```bash
./hx eval --milestone M1 --seeds 5 --compare M0
```

No key needed for either test suite — the replay fixture is committed:

```bash
source .venv/bin/activate
python evals/test_smoke.py         # loop, adapters, trace layer   ~200ms
python evals/test_replay.py        # replay + 3 negative controls  ~1s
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

> **Safety.** There is still no sandbox and no policy gate — those arrive at
> M3. `run_bash` executes whatever the model emits, as you, on this machine;
> sessions have already been observed running `cd /tmp && …`, outside the
> workspace they were given. Watch every session, or run inside a container.
> `hx replay` is the exception: it never executes a tool, so replaying a
> hostile trace is safe.

> **On battery, use `caffeinate -i`.** A sleeping Mac suspends a run
> mid-session. Nothing breaks — `latency_ms` comes from `perf_counter`, which
> does not advance while asleep, so recorded latency stays honest — but the
> wall-clock `ts` gap will show hours where the API took seconds.

---

## Layout

```
hx / hx.py       the front door: run | eval | replay | trace show/stats/diff
core/
  trace.py       versioned JSONL + content store + redaction at write time
  replay.py      re-run a session with the model and the world stubbed
  tools.py       exactly one tool: run_bash
  config.py      the only place that reads the environment
  protocol.py    neutral types + the ModelClient Protocol
  providers.py   one adapter per API dialect
  model.py       the factory that picks one
  loop.py        the spine — no provider names anywhere in it
gym/g1_single/   the benchmark: task, workspace, grader, oracle
evals/
  run.py         the dashboard: replay gate first, then the Gym
  metrics.py     derived metrics, extracted from traces and nothing else
  fixtures/      committed recordings — this is what makes replay keyless
  make_fixture.py  promote a trace to a fixture (refuses a dirty sha)
traces/          append-only; the substrate M10 consumes. blobs/ is by hash
```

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
