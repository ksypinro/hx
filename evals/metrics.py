"""Derived metrics and human views, extracted from traces and nothing else.

Every number the dashboard prints must be reconstructible from the trace
corpus alone. That constraint is not tidiness: at M10 the evolution loop gets
the traces and no other context, so a metric that depends on some in-memory
value the runner happened to be holding is a metric M10 cannot use.
"""
from __future__ import annotations

import json
from collections import Counter
from statistics import mean

from core.replay import canonical
from core.trace import Session

# Metrics whose events do not exist yet. Listed rather than reported as 0.0,
# because a metric that reads zero because nothing emits it is a lie that
# will survive three milestones before anyone notices.
PENDING = {
    "post_compact_regress": "M5 (compaction)",
    "error_recovery_rate": "M2 (needs structured tool errors)",
}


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
    for e in resp if has_cache else []:
        if (e.get("cached_tokens") or 0) > 0:
            prev = e
            continue
        if prev is None and e.get("turn") == 1:
            why = "cold_start"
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

    errors = sum(1 for e in calls if failed(e))
    kinds = Counter(e["error_kind"] for e in calls if e.get("error_kind"))
    n = max(len(calls), 1)

    return {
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
        "policy_decisions": len(pol),
        "policy_ask_rate": round(ask / npol, 3) if pol else None,
        "policy_deny_rate": round(deny / npol, 3) if pol else None,
        "stop_reason": end.get("stop_reason"),
        "passed": verdict[0].get("passed") if verdict else None,
    }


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
    end = (s.of("session_end") or [{}])[0]
    m = session_metrics(s)

    out = [
        f"session  {s.id}   harness {h.get('harness','?')} · "
        f"{h.get('model', start.get('model','?'))} · {m['turns']} turns · "
        f"{m['tokens']} tok",
        f"task     {s.text(start.get('task','')).splitlines()[0][:76]}",
    ]

    ends = {e["id"]: e for e in s.of("tool_call_end")}
    ws = start.get("workspace", "")
    for resp in s.of("model_response"):
        t = resp["turn"]
        if turn is not None and t != turn:
            continue
        out.append("")
        out.append(f"- turn {t} ".ljust(58, "-") +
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
            e = ends.get(c["id"])
            if not e:
                continue
            flags = [f"exit={e.get('exit_code')}", f"{e.get('output_chars',0)} chars",
                     f"{e.get('ms',0)}ms"]
            if e.get("truncated"):
                flags.append("TRUNCATED")
            out.append(f"     {' · '.join(flags)}")
            for line in _preview(s, e.get("output", ""), 200 if full else 5):
                out.append(f"     {line}")

    if turn is None:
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
    def calls(s: Session) -> list[tuple[int, str]]:
        ws = (s.of("session_start") or [{}])[0].get("workspace", "")
        return [(e["turn"], canonical(e["tool"], e.get("args"), ws))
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
