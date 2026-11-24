# hx — agent harness pilot

The spine repository for the harness-engineering pilot. One harness, built
across ten milestones; nothing here is throwaway.

**Currently at: M5 — compaction.**
Tutorials: [`M0`](../walkThrough/m0-walking-skeleton.html) ·
[`M1`](../walkThrough/m1-replayable-traces.html) ·
[`M2`](../walkThrough/m2-tool-layer.html) ·
[`M3`](../walkThrough/m3-sandbox-policy.html) ·
[`M4`](../walkThrough/m4-context-caching.html) ·
[`M5`](../walkThrough/m5-compaction.html)

---

## Run it

Everything goes through one front door:

```bash
./hx eval --milestone M1 --seeds 5 --compare M0
```

No key needed for the free suite — the replay fixtures are committed:

```bash
source .venv/bin/activate
python evals/test_smoke.py                 # loop, adapters, trace layer
python evals/test_replay.py                # replay + negative controls
python evals/test_assemble_determinism.py  # M4 prefix property, M5 across a compaction
python evals/test_compact.py               # M5: cut property, ledger, fallbacks, ceiling
python evals/test_estimator.py             # M5: projection vs every recorded request
python evals/test_post_compact.py --selftest   # M5: the fork machine, on a FakeModel
```

M5's arms (same route, same model, one variable each):

```bash
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5 --compare M4
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-nocompact --compact off --tasks g4_long_file
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-oracle --budget none --compact off --tasks g4_long_file
HX_ROUTE_PROVIDER=Wafer ./hx eval all --milestone M5-stress --stress --tasks g1_single,g2_cross_file --compare M5
HX_ROUTE_PROVIDER=Wafer python evals/test_post_compact.py --k 2     # live paired forks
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

> **Safety.** Since M3 every tool call passes the policy gate and a sandbox
> (`HX_SANDBOX=docker` for real network isolation). `hx replay` never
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
hx / hx.py       the front door: run | eval | replay | trace show/stats/diff
core/
  trace.py       versioned JSONL + content store + redaction at write time
  replay.py      re-run a session with the model and the world stubbed
  tools/         six tools, structured ToolResults (M2)
  policy.py · sandbox.py   the gate and the box (M3)
  context.py     assemble(): pure, layered for the cache (M4)
  compact.py     budget, projection, ledger, facts, cut, summariser (M5)
  config.py      the only place that reads the environment
  protocol.py    neutral types + the ModelClient Protocol
  providers.py   one adapter per API dialect
  model.py       the factory that picks one
  loop.py        the spine — no provider names anywhere in it
gym/            g1_single, g2_cross_file, g4_long_file (M5): task, workspace,
                grader, oracle, optional task.json (budget, max_turns, stress)
evals/
  run.py         the dashboard: replay gate first, then the Gym
  metrics.py     derived metrics, extracted from traces and nothing else
  fixtures/      committed recordings — this is what makes replay keyless
  make_fixture.py  promote a trace to a fixture (refuses a dirty sha)
traces/          append-only; the substrate M10 consumes. blobs/ is by hash
```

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
