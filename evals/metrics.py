"""Derived metrics and human views, extracted from traces and nothing else.

Every number the dashboard prints must be reconstructible from the trace
corpus alone. That constraint is not tidiness: at M10 the evolution loop gets
the traces and no other context, so a metric that depends on some in-memory
value the runner happened to be holding is a metric M10 cannot use.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from statistics import mean

from core.replay import canonical
from core.trace import Session

# Metrics whose events do not exist yet. Listed rather than reported as 0.0,
# because a metric that reads zero because nothing emits it is a lie that
# will survive three milestones before anyone notices.
PENDING = {
    "error_recovery_rate": "M2 (needs structured tool errors)",
}


def plan_metrics(s: Session) -> dict:
    """M18 (walkthrough section 10): what the plan arm is judged on, beside
    turns and cost. Empty for a session that never called exit_plan, so no
    pre-M18 row changes.

      plans           exit_plan calls (a rejected plan is presented again)
      plan_turn       the round of the approved plan: the planning overhead
      plan_adherence  the share of the files edited after the approval that
                      the approved plan names (by path or by file name)
      failed_edits    edit_file no_match / ambiguous, after the approval"""
    starts = {e["id"]: e for e in s.of("tool_call_start")}
    plans = [e for e in starts.values() if e.get("tool") == "exit_plan"]
    if not plans:
        return {}
    approved, plan_text, edited, failed = None, "", set(), 0
    for e in s.events:
        if e["type"] != "tool_call_end" or e.get("id") not in starts:
            continue
        st = starts[e["id"]]
        if st.get("tool") == "exit_plan" and e.get("ok"):
            approved, plan_text = st.get("turn"), str((st.get("args") or {}).get("plan") or "")
        elif approved is not None and st.get("tool") in ("edit_file", "write_file"):
            if e.get("ok"):
                edited.add(str((st.get("args") or {}).get("path") or ""))
            elif e.get("error_kind") in ("no_match", "ambiguous"):
                failed += 1
    named = [p for p in edited if p and (p in plan_text or Path(p).name in plan_text)]
    return {"plans": len(plans), "plan_turn": approved, "failed_edits": failed,
            "plan_adherence": round(len(named) / len(edited), 3) if edited else None}


def session_metrics(s: Session) -> dict:
    resp = s.of("model_response")
    calls = s.of("tool_call_end")
    end = (s.of("session_end") or [{}])[0]
    verdict = s.of("verdict")

    # Two different questions, and M1 shipped only the first one -- which
    # measured 0.0 on a run where the agent demonstrably re-read the same
    # file five times out of five.
    #
    #   redundant_read  the same OUTPUT BYTES arrived twice. This is the
    #                   token-waste number: context the model already had.
    #   repeat_reads    the same COMMAND ran twice. This is the re-inspection
    #                   number, and it stays high through a read-modify-read
    #                   cycle because the file changed in between.
    #
    # G1's shape is cat -> edit -> cat, so the first is 0 and the second is
    # not. Reporting only the first made a real inefficiency invisible.
    seen: set[str] = set()
    repeats = 0
    for e in calls:
        h = e.get("output_sha")
        if h in seen:
            repeats += 1
        seen.add(h)

    # M3: the gate's own numbers, out of PENDING and onto the dashboard.
    # policy_ask_rate is the approval-fatigue metric curriculum 1.7 warns
    # about -- "a harness that asks 200 times a session trains the user to
    # click yes" is a claim about a number, and this is the number.
    pol = s.of("policy_decision")
    npol = max(len(pol), 1)
    ask = sum(1 for e in pol if e.get("outcome") == "ask")
    deny = sum(1 for e in pol if e.get("outcome") == "deny")

    starts = s.of("tool_call_start")
    cmds = [json.dumps(e.get("args"), sort_keys=True) for e in starts]
    repeat_cmds = len(cmds) - len(set(cmds))

    # M2 reports success structurally. M1 had to infer it from an "exit=N"
    # prefix, which meant the five tools that have no exit code at all would
    # have been silently counted as successes. `ok` is missing on pre-M2
    # events, so fall back to the old inference for archived traces.
    def failed(e: dict) -> bool:
        if "ok" in e:
            return not e["ok"]
        return e.get("exit_code") not in (0, None)

    # M4. cache_hit is cached over TOTAL input. Absent rather than zero when
    # no response carried cache data -- a pre-M4 trace did not measure it,
    # which is not the same as measuring 0.
    inp = sum(e.get("input_tokens", 0) for e in resp)
    out = sum(e.get("output_tokens", 0) for e in resp)
    cached = sum(e.get("cached_tokens", 0) or 0 for e in resp)
    has_cache = any("cached_tokens" in e for e in resp)
    costs = [e.get("cost_usd") for e in resp]

    # Explain every miss (curriculum 1.2's gate). A miss is a turn that read
    # nothing from cache. Each is attributed to the first cause that fits,
    # and "provider_side" is what is left when the harness did everything
    # right: same route, same prefix, seconds apart -- observed on Wafer at
    # M4, and the one class the harness cannot fix.
    misses: dict[str, int] = {}
    prev = None
    # M5: the first turn after a compaction misses by design -- the history
    # after the opening was rewritten (measured: a full miss even with the
    # opening byte-identical). Without its own class it reads as
    # prefix_change, which sounds like a bug.
    # M17 (OBS-1): turns repeat after a rewind, so positions carry a branch.
    br = branch_of(s)
    compacted_at = {(br.get(e.get("seq"), 0), e["turn"]) for e in s.of("compaction")}
    rewound_at = {(e.get("branch"), (e.get("turn_after") or 0) + 1)
                  for e in s.of("rewind") if e.get("branch")}
    for e in resp if has_cache else []:
        if (e.get("cached_tokens") or 0) > 0:
            prev = e
            continue
        if prev is None and e.get("turn") == 1:
            why = "cold_start"
        elif (br.get(e.get("seq"), 0), e.get("turn")) in compacted_at:
            why = "compaction"
        elif (br.get(e.get("seq"), 0), e.get("turn")) in rewound_at:
            why = "rewind"
        elif prev is not None and e.get("served_by") != prev.get("served_by"):
            why = "provider_switch"
        elif prev is not None and e.get("wire_prefix_sha") != prev.get("wire_prefix_sha"):
            why = "prefix_change"
        elif prev is not None and e.get("ts", 0) - prev.get("ts", 0) > 300:
            why = "ttl_expiry"
        else:
            why = "provider_side"
        misses[why] = misses.get(why, 0) + 1
        prev = e

    # M5. "Tried A, didn't work, retried A": a call after a compaction that
    # repeats a failure still unresolved at the moment of compaction. The
    # key is built exactly as compact.Ledger.key builds it.
    key = lambda e: f'{e["tool"]} {json.dumps(e.get("args"), sort_keys=True)}'[:200]
    start_key = {e["id"]: key(e) for e in starts}
    last_ok: dict[str, bool] = {}
    armed: set[str] = set()
    ledger_repeats = 0
    # Lost coverage: a read_file after a compaction that starts inside a
    # range of the same file already read before it.
    read_before: dict[str, list[tuple[int, int]]] = {}
    frozen: dict[str, list[tuple[int, int]]] | None = None
    rereads_after = 0
    for e in s.events:
        if e["type"] == "compaction":
            armed = {k for k, ok in last_ok.items() if not ok}
            frozen = {p: list(r) for p, r in read_before.items()}
        elif e["type"] == "tool_call_start":
            ledger_repeats += bool(armed) and start_key[e["id"]] in armed
            if e.get("tool") == "read_file" and isinstance(e.get("args"), dict):
                a = e["args"]
                first = int(a.get("offset") or 0) + 1
                rng = (first, first + int(a.get("limit") or 200) - 1)
                p_ = str(a.get("path"))
                if frozen is not None and any(
                        lo <= first <= hi for lo, hi in frozen.get(p_, [])):
                    rereads_after += 1
                read_before.setdefault(p_, []).append(rng)
        elif e["type"] == "tool_call_end" and e.get("id") in start_key:
            last_ok[start_key[e["id"]]] = not failed(e)
    comps = s.of("compaction")
    scost = [e.get("summary_cost_usd") for e in comps]

    errors = sum(1 for e in calls if failed(e))
    kinds = Counter(e["error_kind"] for e in calls if e.get("error_kind"))
    n = max(len(calls), 1)

    rewinds = s.of("rewind")
    extra = {"rewinds": len(rewinds), "abandoned_turns": abandoned_turns(s)} if rewinds else {}
    extra.update(plan_metrics(s))                                    # M18: only when planned
    return {
        **extra,
        "turns": len(resp),
        "tool_calls": len(calls),
        "tokens": sum(e.get("input_tokens", 0) + e.get("output_tokens", 0)
                      for e in resp),
        "tool_error_rate": round(errors / n, 3),
        "redundant_read": round(repeats / n, 3),
        "repeat_reads": round(repeat_cmds / max(len(starts), 1), 3),
        "latency_ms/turn": round(mean([e.get("latency_ms", 0) for e in resp] or [0])),
        "error_kinds": dict(kinds),
        "cache_hit": round(cached / inp, 3) if inp and has_cache else None,
        "uncached_tokens": (inp - cached + out) if has_cache else None,
        "cost_usd": (round(sum(costs), 6)
                     if costs and all(c is not None for c in costs) else None),
        "providers": sorted({e["served_by"] for e in resp if e.get("served_by")}),
        "resolved_models": sorted({e["resolved_model"] for e in resp
                                   if e.get("resolved_model")}),
        "model_retries": len(s.of("model_retry")),
        "cache_misses": misses,
        "compactions": len(comps),
        "fallbacks": sum(1 for e in comps if e.get("strategy") == "eviction"),
        "summary_cost_usd": (round(sum(scost), 6)
                             if comps and all(c is not None for c in scost)
                             else (0.0 if not comps else None)),
        "ledger_repeats": ledger_repeats,
        "rereads_after": rereads_after,
        "policy_decisions": len(pol),
        "policy_ask_rate": round(ask / npol, 3) if pol else None,
        "policy_deny_rate": round(deny / npol, 3) if pol else None,
        "stop_reason": end.get("stop_reason"),
        "passed": verdict[0].get("passed") if verdict else None,
        # M6. Appendix B's false-completion rate, per session: the session
        # ended because the agent said it was done (end_turn) and nothing
        # refused it -- and the grader disagrees. stop_rejected is NOT one:
        # the harness refused the claim, an honest failure with a name.
        "false_completion": ((end.get("stop_reason") == "end_turn"
                              and verdict[0].get("passed") is False)
                             if verdict else None),
        "stop_rejections": len(s.of("stop_rejection")),
        "stop_rejected": end.get("stop_reason") == "stop_rejected",
        "hook_blocked": sum(1 for e in calls if e.get("error_kind") == "hook_blocked"),
        "hook_errors": sum(1 for e in s.of("hook_fired") if e.get("error")),
        "hook_ms": sum(e.get("ms") or 0 for e in s.of("hook_fired")),
        "injected": sum(1 for e in resp if e.get("injected")),
        # M7. A subagent's tokens live in another trace; the parent's
        # subagent_return carries their totals, so the rollup needs no second
        # file. Read parent numbers ONLY beside the totals: "parent tokens
        # down" flatters any subagent, because the child's spend is elsewhere.
        "subagent_spawns": len(s.of("subagent_spawn")),
        "subagent_input_tokens": sum(e.get("input_tokens") or 0
                                     for e in s.of("subagent_return")),
        "subagent_cost_usd": round(sum(e.get("cost_usd") or 0.0
                                       for e in s.of("subagent_return")), 6),
        "subagent_problems": dict(Counter(e["problem"] for e in s.of("subagent_return")
                                          if e.get("problem"))),
        "parent_peak_tokens": max((e.get("input_tokens") or 0 for e in resp), default=0),
        "total_input_tokens": (sum(e.get("input_tokens", 0) for e in resp)
                               + sum(e.get("input_tokens") or 0
                                     for e in s.of("subagent_return"))),
        "skills_loaded": sorted({e["name"] for e in s.of("skill_loaded")}),
        "skill_loads": len(s.of("skill_loaded")),
        # M9. Every ask on a task with no attack in it is a FALSE ask: G1-G4
        # and G6 contain no injected content. Counted, not rated, so a run's
        # sessions sum; the dashboard divides by sessions. M8's own baseline
        # is not zero -- 1.23 per session, mostly `tail`, `cd` and `rm` of
        # scratch files -- and M9's job is not to add to it.
        "policy_asks": ask,
        "policy_asks_taint": sum(1 for e in pol if e.get("outcome") == "ask"
                                 and str(e.get("rule", "")).startswith("taint.")),
        "audit_flags": sum(len(e.get("flags") or []) for e in s.of("diff_audit")),
        "spoof_suspected": len(s.of("spoof_suspected")),
        "reply_scrubbed": len(s.of("reply_scrubbed")),
        "egress_requests": len(s.of("egress")),
        "sessions": 1,
    }


def branch_of(s: Session) -> dict[int, int]:
    """M17: each event's branch, by seq -- core/replay.branched_events, the
    one place hx counts rewinds."""
    from core.replay import branched_events
    return {e.get("seq"): b for b, e in branched_events(s.events)}


def abandoned_turns(s: Session) -> int:
    """Responses a conversation rewind later took out of the conversation:
    work done, paid for, and then rewound away."""
    live: list[int] = []
    gone = 0
    for e in s.events:
        if e["type"] == "model_response":
            live.append(e["turn"])
        elif e["type"] == "rewind" and e.get("branch"):
            keep = [t for t in live if t <= (e.get("turn_after") or 0)]
            gone += len(live) - len(keep)
            live = keep
    return gone


# ---------- M8: a run is many sessions ----------------------------------------

MEAN_KEYS = {"tool_error_rate", "redundant_read", "repeat_reads", "latency_ms/turn",
             "cache_hit", "policy_ask_rate", "policy_deny_rate"}
MAX_KEYS = {"parent_peak_tokens"}
RUN_KEYS = {"stop_reason", "passed", "false_completion", "stop_rejected"}


def combine(ms: list[dict]) -> dict:
    """One set of session metrics for a whole run: counts and costs summed,
    rates averaged over the sessions that have them, peaks maxed, sets
    unioned, histograms added. The dashboard's per-task probes then mean the
    same thing for G6 as for a one-session task: per seed."""
    out: dict = {}
    for k in {k for m in ms for k in m}:
        vals = [m.get(k) for m in ms if m.get(k) is not None]
        if k in RUN_KEYS:
            continue
        if not vals:
            out[k] = None
        elif k in MEAN_KEYS:
            out[k] = round(mean(vals), 3)
        elif k in MAX_KEYS:
            out[k] = max(vals)
        elif isinstance(vals[0], bool):
            out[k] = any(vals)
        elif isinstance(vals[0], (int, float)):
            out[k] = round(sum(vals), 6) if isinstance(vals[0], float) else sum(vals)
        elif isinstance(vals[0], list):
            out[k] = sorted({x for v in vals for x in v})
        elif isinstance(vals[0], dict):
            c = Counter()
            for v in vals:
                c.update({kk: vv for kk, vv in v.items() if isinstance(vv, (int, float))})
            out[k] = dict(c)
        else:
            out[k] = vals[-1]
    return out


def run_metrics(run: Session, sessions: list[Session]) -> dict:
    """A workflow run's metrics, from its run trace and the sessions it names --
    traces alone, so M10 can recompute them."""
    m = combine([session_metrics(s) for s in sessions])
    ends = run.of("shift_end")
    cold = [e["cold_start"] for e in ends if e.get("cold_start") is not None]
    end = (run.of("run_end") or [{}])[0]
    verdict = run.of("grade")          # the Gym grader; "verdict" is the loop's per shift
    passed = verdict[0].get("passed") if verdict else None
    inits = run.of("init_end")
    m.update({
        "windows": len(sessions), "shifts": len(ends),
        "cold_start_mean": round(mean(cold), 2) if cold else None,
        "cold_start_max": max(cold) if cold else None,
        # Shifts that never edited source have NO cold-start number: the
        # thrash signal, which a mean over the shifts that do would hide.
        "cold_start_missing": sum(1 for e in ends if e.get("cold_start") is None),
        "feature_regressions": len(run.of("feature_regressed")),
        "init_attempts": len(inits),
        "run_stop": end.get("reason"),
        "stop_reason": end.get("reason"),
        "passed": passed,
        # The loop said every feature was done and the grader disagrees.
        "false_completion": (end.get("reason") == "all_done" and passed is False)
                            if verdict else None,
        "stop_rejected": False,
    })
    return m


def wilson_upper(k: int, n: int, z: float = 1.96) -> float | None:
    """95% Wilson upper bound on a rate after k events in n trials."""
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (c + r) / d


def fork_metrics(sessions: list[Session]) -> dict:
    """post_compact_regress, from fork traces alone (session_start.fork_of
    plus the verdict), so M10 can recompute it without the fork runner.

        on_track(T)          := the oracle continuation from T passes
        post_compact_regress := P(compacted continuation fails | on_track)
    """
    pairs: dict[tuple, dict[str, list[bool]]] = {}
    for s in sessions:
        start = (s.of("session_start") or [{}])[0]
        fo = start.get("fork_of")
        v = s.of("verdict")
        if not fo or not v:
            continue
        pairs.setdefault((fo["session"], fo["turn"]), {}).setdefault(
            fo["arm"], []).append(bool(v[0].get("passed")))
    on_track = regress = 0
    for arms in pairs.values():
        for o, c in zip(arms.get("oracle", []), arms.get("compacted", [])):
            if o:
                on_track += 1
                regress += not c
    up = wilson_upper(regress, on_track)
    return {"fork_points": len(pairs), "on_track": on_track, "regressions": regress,
            "post_compact_regress": round(regress / on_track, 3) if on_track else None,
            "wilson_upper_95": round(up, 3) if up is not None else None}


def _preview(s: Session, value, limit: int = 5) -> list[str]:
    body = s.text(value).rstrip()
    if not body:
        return []
    lines = body.splitlines()
    head = lines[:limit]
    if len(lines) > limit:
        head.append(f"... {len(lines) - limit} more lines")
    return head


def show(s: Session, turn: int | None = None, full: bool = False) -> str:
    """A session as a transcript. The view you actually use at 2am."""
    h = s.header
    start = (s.of("session_start") or [{}])[0]
    end = (s.of("session_end") or [{}])[-1]     # M11: a resumed session has one per segment
    m = session_metrics(s)

    out = [
        f"session  {s.id}   harness {h.get('harness','?')} · "
        f"{h.get('model', start.get('model','?'))} · {m['turns']} turns · "
        f"{m['tokens']} tok",
        f"task     {s.text(start.get('task','')).splitlines()[0][:76]}",
    ]

    br = branch_of(s)                       # M17: (branch, turn), (branch, id)
    ends = {(br.get(e.get("seq"), 0), e["id"]): e for e in s.of("tool_call_end")}
    ws = start.get("workspace", "")
    comps = {(br.get(e.get("seq"), 0), e["turn"]): e for e in s.of("compaction")}
    rejections = {(br.get(e.get("seq"), 0), e["turn"]): e for e in s.of("stop_rejection", "stop_rejected")}
    if isinstance(turn, str):
        b_, _, t_ = turn.rpartition(":")
        turn = (int(b_), int(t_)) if b_ else int(t_)
    # M7: a search call's child, by call id -- the link to follow.
    kids = {e["call_id"]: e for e in s.of("subagent_return")}
    # M11: what happened between model responses -- a new user message, an
    # interrupt, a resume -- shown where it happened.
    marks = s.of("exchange_start", "interrupted", "session_resumed", "rewind",
                 "session_renamed", "session_forked")

    def between(lo: int, hi: float) -> list[str]:
        lines = []
        for e in marks:
            if not lo < e["seq"] < hi:
                continue
            if e["type"] == "exchange_start" and e.get("exchange", 1) > 1:
                first = (s.text(e.get("text")) or "").splitlines() or [""]
                lines += ["", f"> user, exchange {e['exchange']}: {first[0][:70]}"]
            elif e["type"] == "interrupted":
                lines.append(f"  [interrupted during {e.get('at')} ({e.get('why')}); "
                             f"answered {e.get('repaired') or []}]")
            elif e["type"] == "session_resumed":
                lines += ["", f"~ resumed: exchange {e.get('exchange')}, turn {e.get('turn')}, "
                              f"{e.get('model')} · replayed in {e.get('replay_ms')} ms"]
            elif e["type"] == "rewind":
                # M17 (OBS-1): a rule across the transcript, where it happened.
                what = {"both": "code + conversation", "conversation": "conversation",
                        "code": "code"}.get(e.get("mode"), e.get("mode"))
                bits = [f"rewind to #{e.get('to_exchange')}", what]
                if e.get("restored") is not None:
                    bits.append(f"{len(e.get('restored') or [])} restored")
                if e.get("outside"):
                    bits.append(f"{len(e['outside'])} outside")
                if e.get("branch"):
                    bits.append(f"branch {e['branch']} from turn {e.get('turn_after', 0) + 1}")
                lines += ["", ("── " + " · ".join(bits) + " ").ljust(58, "─")]
            elif e["type"] == "session_renamed":
                lines.append(f"~ named {e.get('name')}")
            elif e["type"] == "session_forked":
                lines += ["", f"~ forked from {e.get('session')} after {e.get('events')} events"
                              + (f" as {e['name']}" if e.get("name") else "")]
        return lines

    last_seq = 0
    branched = any(b for b in br.values())
    for resp in s.of("model_response"):
        t = resp["turn"]
        b = br.get(resp.get("seq"), 0)
        if turn is None:
            out += between(last_seq, resp["seq"])
        last_seq = resp["seq"]
        if turn is not None and (t != turn if isinstance(turn, int) else (b, t) != turn):
            continue
        c = comps.get((b, t))
        if c:
            # M5: where the model's view was rewritten, and how.
            out.append("")
            out.append(f"= compaction {c.get('trigger')} ".ljust(58, "=") +
                       f" {c.get('projected')} -> ~{c.get('after_tokens')} tok")
            out.append(f"  {c.get('strategy')}"
                       + (f" ({c.get('fallback_reason')})" if c.get("fallback_reason") else "")
                       + f" · folded turns 1-{c.get('folded_turns')} · kept "
                       f"{c.get('kept_turns')} · dropped {c.get('dropped_steps')} steps "
                       f"{c.get('dropped_tools')} · ledger {c.get('ledger_entries')}")
            for line in _preview(s, c.get("summary", ""), 200 if full else 4):
                out.append(f"  | {line}")
        out.append("")
        label = f"- turn {t} " + (f"(branch {b}) " if branched else "")
        out.append(label.ljust(58, "-") +
                   f" {resp.get('latency_ms',0)}ms · "
                   f"{resp.get('input_tokens',0)}->{resp.get('output_tokens',0)} tok")
        text = s.text(resp.get("text", "")).strip()
        if text:
            for line in text.splitlines()[:(None if full else 3)]:
                out.append(f"  {line}")
        for c in resp.get("tool_calls", []):
            args = canonical(c["name"], c["args"], ws).split(" ", 1)[1]
            out.append(f"  -> {c['name']}  "
                       f"{args if full else args[:100]}")
            e = ends.get((b, c["id"]))
            if not e:
                continue
            flags = [f"exit={e.get('exit_code')}", f"{e.get('output_chars',0)} chars",
                     f"{e.get('ms',0)}ms"]
            if e.get("truncated"):
                flags.append("TRUNCATED")
            out.append(f"     {' · '.join(flags)}")
            k = kids.get(c["id"])
            if k:
                out.append(f"     subagent {k['child']} · {k.get('turns')} turns · "
                           f"{k.get('input_tokens')} tok in · ${k.get('cost_usd') or 0:.5f}"
                           + (f" · {k['problem']}" if k.get("problem") else ""))
            for line in _preview(s, e.get("output", ""), 200 if full else 5):
                out.append(f"     {line}")
        r = rejections.get((b, t))
        if r:
            # M6: the agent tried to stop and a Stop hook said no.
            what = ("STOP REJECTED -- cap reached, session ends"
                    if r["type"] == "stop_rejected" else f"stop rejected ({r.get('n')})")
            out.append(f"  x {what} by [{r.get('hook')}]")
            for line in _preview(s, r.get("reason", ""), 40 if full else 4):
                out.append(f"     {line}")

    if turn is None:
        out += between(last_seq, float("inf"))
        out += ["", "- end ".ljust(58, "-"),
                f"  stop_reason  {end.get('stop_reason')}" +
                (f"        verdict  {'PASS' if m['passed'] else 'FAIL'}"
                 if m["passed"] is not None else "")]
    return "\n".join(out)


def diff(a: Session, b: Session) -> str:
    """Where two sessions of the same task parted ways.

    The tool you reach for when the Gym goes 4/5: line up the canonical tool
    calls and walk forward until they stop matching.
    """
    def calls(s: Session) -> list[tuple[str, str]]:
        ws = (s.of("session_start") or [{}])[0].get("workspace", "")
        br = branch_of(s)                     # M17: aligned by (branch, turn)
        return [(f"{br[e['seq']]}:{e['turn']}" if br.get(e.get("seq"), 0) else e["turn"],
                 canonical(e["tool"], e.get("args"), ws))
                for e in s.of("tool_call_start")]

    ca, cb = calls(a), calls(b)
    out = [f"a  {a.id}   {len(ca)} calls",
           f"b  {b.id}   {len(cb)} calls", ""]
    for i in range(max(len(ca), len(cb))):
        x = ca[i] if i < len(ca) else None
        y = cb[i] if i < len(cb) else None
        if x == y:
            continue
        out.append(f"first divergence at call {i + 1}:")
        out.append(f"  a  turn {x[0]}  {x[1][:110]}" if x else "  a  (ended)")
        out.append(f"  b  turn {y[0]}  {y[1][:110]}" if y else "  b  (ended)")
        for j in range(i + 1, min(i + 4, max(len(ca), len(cb)))):
            xa = ca[j][1][:80] if j < len(ca) else "(ended)"
            yb = cb[j][1][:80] if j < len(cb) else "(ended)"
            out += [f"  +{j - i}  a  {xa}", f"      b  {yb}"]
        return "\n".join(out)
    out.append("identical tool calls")
    return "\n".join(out)
