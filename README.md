# hx — agent harness pilot

The spine repository for the harness-engineering pilot. One harness, built
across ten milestones; nothing here is throwaway.

**Currently at: M6 — hooks and the Stop gate.**
Tutorials: [`M0`](../walkThrough/m0-walking-skeleton.html) ·
[`M1`](../walkThrough/m1-replayable-traces.html) ·
[`M2`](../walkThrough/m2-tool-layer.html) ·
[`M3`](../walkThrough/m3-sandbox-policy.html) ·
[`M4`](../walkThrough/m4-context-caching.html) ·
[`M5`](../walkThrough/m5-compaction.html) ·
[`M6`](../walkThrough/m6-hooks-stop-gate.html)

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
python evals/test_no_premature_stop.py     # M6: hooks, the Stop gate, replay controls
```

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
ext/
  hooks.py       hook contract, dispatcher, HookedRunner, the Stop rejection (M6)
  builtins.py    protect_paths, format_python (M6)
hooks.json       operator hooks, applied to every task (format-on-edit)
  protocol.py    neutral types + the ModelClient Protocol
  providers.py   one adapter per API dialect
  model.py       the factory that picks one
  loop.py        the spine — no provider names anywhere in it
gym/            g1_single, g2_cross_file, g3_test_driven (M6), g4_long_file (M5):
                task, workspace, grader, oracle, optional task.json (budget,
                max_turns, stress, hooks), optional acceptance/ (Stop check)
evals/
  run.py         the dashboard: replay gate first, then the Gym
  metrics.py     derived metrics, extracted from traces and nothing else
  fixtures/      committed recordings — this is what makes replay keyless
  make_fixture.py  promote a trace to a fixture (refuses a dirty sha)
traces/          append-only; the substrate M10 consumes. blobs/ is by hash
```

## Definition of done for M6

Model: `~deepseek/deepseek-flash-latest` pinned to Wafer, resolving to
`deepseek/deepseek-v4.1-flash-1017` on every call. Every arm: harness
`49b9f4a` (clean), 5 seeds. Tutorial:
[`m6-hooks-stop-gate.html`](../walkThrough/m6-hooks-stop-gate.html).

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
[`m5-compaction.html`](../walkThrough/m5-compaction.html).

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
  was re-recorded (`fc54713`).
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
