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

## Scene 2: one round of the loop (≈ 40 s; pause the voice between stages)

*On screen: `replay_round.py`. Labels say **live** or **from round 2's record**.*

**[1/6] Evidence.**
> hx records every session. The evolution loop starts by reading them: here,
> about 120 sessions and almost two million tokens of transcripts, boiled down to
> about seven hundred tokens a model can read. At the top: refusals of `| tail`.

**[2/6] Seed arm.**
> Before changing anything, it measures hx as it is on tasks the evidence never
> came from: 20 sessions, all passed, seven of them hit the `tail` refusal.

**[3/6] Proposals.**
> A model proposes edits. Each one has to name the weakness it targets and
> predict a number, along with the number that would prove it wrong. These three
> are the model's real reply from round 2. The first one is ours, added to show
> what happens next.

**[4/6] Guard.**
> Before anything runs, the guard decides whether an edit may exist at all. Our
> rewrite of the prompt changes too much, so it's rejected without spending a
> single session. The real proposal is a small rewrite rule, inside the bounds.

**[5/6] Candidate arm and decision.**
> The edited hx runs the same 20 tasks. Still 20 out of 20, and `tail` refusals
> fall from seven to one. The prediction held, and a Fisher test puts the chance
> of that being luck at about two percent. Accepted.

**[6/6] Install.**
> The edit is a rule in a hooks file: when a command ends in `| tail`, drop the
> pipe and run the rest.

**Commit / And today.**
> The loop commits it with the weakness, the edit, the prediction and the
> result in the message. And then a person reviewed it, and found what the tests
> couldn't: the pattern also swallowed any command chained after the `tail`.
> The rule in hx today is the tightened one. The loop proposes, measures and
> commits; a human still reads the diff.

## Scene 3: the result (≈ 12 s)

*On screen: `hx trace show after.jsonl --turn 9 --full`. Same task; the hook
rewrites the call and the tests run.*

> The same task, a later harness. The agent still reaches for `| tail`, but now
> the hook rewrites the call, the tests run, and the agent gets its answer.

## Scene 4: every edit is a commit (≈ 8 s)

*On screen: `git log` of the M10 and evolve commits.*

> Every step is in git: round 1, which accepted nothing; round 2's edit; the
> human review that tightened it. Any of them can be read, and any can be
> reverted.

---

## Facts behind the lines (check before re-recording)

| Claim | Where it comes from |
|---|---|
| more than a third of sessions | M8 sessions: 0.382 refusals per session (stage 1, live) |
| harness hashes on screen | traces keep pre-rewrite hashes: `d9a2399` is `5aad74b` (M7), `736781e` is `f07a797` (M8) (old→new map kept outside the repo) |
| ~120 sessions, ~2M tokens -> ~700 | stage 1, live from local traces: 123 today, 117 once `b8dbf73` (skip scripted replays) is merged; tail rate 0.382 -> 0.402 |
| 7 -> 1 of 20, p ≈ 0.022 | `evolve/rounds/r2/report.json`; p recomputed live, checked by the script |
| model's real reply | `evolve/rounds/r2/proposals.txt` |
| the chained-command flaw | commit `fc6ec45` |
| round 1 accepted nothing | commit `81b9215` |

Stage 1 reads the gitignored `traces/` folder. On a machine without the M8-era
sessions it finds nothing; the rest of the replay still runs and checks out.
