# Chapter 12: how hx improves itself (narration)

About 2½ minutes. Each scene matches one in `ch12.tape`; the times are the tape's
waits, so record each paragraph as its own take and lay it over its scene.

Say it once, early, and keep it true: **nothing in this chapter calls a model.**
The two steps of the loop that cost money are served from round 2's record;
everything else on screen is hx's own code running now.

---

## Scene 1: the problem (≈ 12 s)

*On screen: `hx trace show before.jsonl --turn 7`. The gate refuses
`python3 -m unittest 2>&1 | tail -20`.*

> This is a real session from before hx learned anything. The agent runs the
> tests and pipes them into `tail` to keep the output short. `tail` isn't on the
> gate's list, so the gate refuses the whole command, and the test run is lost.
> The agent did this in more than a third of its sessions.

## Scene 2: one round of the loop (≈ 45 s; pause the voice between stages)

*On screen: `replay_round.py`. Labels say **live** or **from round 2's record**.*

**[1/7] Evidence.**
> hx records every session. The evolution loop starts by reading them: here,
> about 120 sessions and almost two million tokens of transcripts, boiled down to
> about seven hundred tokens a model can read. At the top: refusals of `| tail`.

**[2/7] Proposals.**
> A model proposes edits. Each one has to name the weakness it targets and
> predict a number, along with the number that would prove it wrong. These three
> are the model's real reply from round 2. The first one is ours, added to show
> what happens next.

**[3/7] Guard.**
> Before anything runs, the guard decides whether an edit may exist at all. Our
> rewrite of the prompt changes too much, so it's rejected without spending a
> single session. The real proposal is a small rewrite rule, inside the bounds:
> when a command ends in `| tail`, drop the pipe and run the rest.

**[4/7] Rehearsal.**
> This step is newer than round 2. The edit is replayed on commands hx has
> already recorded, for free, and that finds a fault: the rule also swallows any
> command chained after the `tail`. Today the edit would stop right here. Round 2
> had no such check, so here is what happened.

**[5/7] Seed arm.**
> It measured hx as it was, on tasks the evidence never came from: 20 sessions,
> all passed, seven of them hit the `tail` refusal.

**[6/7] Candidate arm and decision.**
> The edited hx ran the same 20 tasks. Still 20 out of 20, and `tail` refusals
> fell from seven to one. The prediction held, and a Fisher test puts the chance
> of that being luck at about two percent. Accepted.

**[7/7] Install.**
> The edit is a rule in a hooks file, and it became part of hx.

**Commit / And today.**
> The loop committed it with the weakness, the edit, the prediction and the
> result in the message. In 20 sessions nobody had chained a command after a
> `tail`, so the test couldn't see the fault. A person reading the diff did, and
> tightened the rule. Later the gate learned to allow `tail`, the rule had
> nothing left to fix, and it was removed. The loop proposes, rehearses, measures
> and commits; a human still reads the diff.

## Scene 3: the result (≈ 12 s)

*On screen: `hx trace show after.jsonl --turn 9 --full`. Same task; the hook
rewrites the call and the tests run.*

> The same task, with the rule in place. The agent still reaches for `| tail`,
> but the hook rewrites the call, the tests run, and the agent gets its answer.

## Scene 4: every edit is a commit (≈ 8 s)

*On screen: `git log` of the M10 and evolve commits.*

> Every step is in git: round 1, which accepted nothing; round 2's edit; the
> human review that tightened it. Any of them can be read, and any can be
> reverted.

---

## Facts behind the lines (check before re-recording)

| Claim | Where it comes from |
|---|---|
| more than a third of sessions | 47 of 117 M8 sessions (0.402) as recorded; 0.427 a session on screen, where M12's gate judges every call afresh |
| harness hashes on screen | traces keep pre-rewrite hashes: `d9a2399` is `5aad74b` (M7), `736781e` is `f07a797` (M8) (old→new map in `traces/harness-renames.txt`, not in git) |
| ~120 sessions, ~2M tokens -> ~700 | stage 1, live from local traces: 117 sessions, 1.94M -> 702 |
| 7 -> 1 of 20, p ≈ 0.022 | `evolve/rounds/r2/report.json`; p recomputed live, checked by the script |
| model's real reply | `evolve/rounds/r2/proposals.txt` |
| the chained-command flaw | stage 4, live: 5 of the 350 calls in `evals/fixtures/benign-calls-M8.json`; found by the review in commit `fc6ec45` |
| the rule was removed | `evolve/components/hooks/operator.json`: no rewrite rule; M13's gate allows a trailing `tail` |
| round 1 accepted nothing | commit `81b9215` |

Stage 1 reads the gitignored `traces/` folder. On a machine without the M8-era
sessions it shows the evidence round 2 wrote down, labelled as the record (204
sessions, 0.358); the rest of the replay is the same.
