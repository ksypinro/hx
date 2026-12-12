"""M16 -- the instruments' arithmetic: /context and /cost (spec CTX-6, MOD-3;
walkthrough sections 11, 12, 14).

/context. M5's estimator is fitted to never be more than 2% UNDER on the next
request, and meets that by being 13-26% OVER on every kind of text -- harmless
inside M5's projection, which estimates only what was added since an exact
count, but summed over a whole request it is 17% too much (section 05,
measurements 2-5). So two corrections, for two consumers:

    the TOTAL      the provider's count, anchored: M5's project() -- the last
                   request's exact input_tokens plus new content since. After a
                   compaction nothing is exact until the next response; the
                   basis says "estimated".
    the SHARES     estimate() per category times a fitted factor per category,
                   scaled to that total; the residual (calibrated sum / total
                   - 1) is printed, never hidden.

The factors were fitted by evals/fit_context.py on 12,696 requests rebuilt
through replay (even-numbered sessions), and held out on the odd ones: 1.3%
median error, 95.1% within 5%. They belong to the estimator they were fitted
against; a test fails if ESTIMATOR changes and they do not.

/cost. A pure function of the trace's events, so MOD-3's check -- "totals equal
the sum of the trace's usage events" -- holds by construction.

Book: 1.8 (the observability plane: /context and /cost).
"""
from __future__ import annotations

import json

from .compact import ESTIMATOR, estimate
from .protocol import AssistantStep, CompactedStep, ToolStep, UserStep

FACTORS_FOR = "char-classes-v3"
FACTORS = {"head": 0.862, "opening": 0.737, "messages": 0.868,
           "tool_results": 0.845, "compacted": 0.817}
GROUP = {"system": "head", "tools": "head", "memory_layer": "head",
         "opening": "opening", "messages": "messages",
         "tool_results": "tool_results", "compacted": "compacted"}
ORDER = ("system", "tools", "memory_layer", "opening", "messages", "tool_results", "compacted")


def categories(view, specs) -> dict[str, int]:
    """Raw estimate() per category of a request as assembled (`view`)."""
    from .providers import OpenAIChatClient
    layers = {l.name: l.text for l in view.layers}
    c = dict.fromkeys(ORDER, 0)
    c["system"] = estimate(layers.get("system", view.system))
    if layers.get("memory"):
        c["memory_layer"] = estimate(layers["memory"])
    c["tools"] = estimate(json.dumps(OpenAIChatClient._tools(specs)))
    for i, st in enumerate(view.history):
        if i == 0 and isinstance(st, UserStep):
            c["opening"] += estimate(st.text)
        elif isinstance(st, CompactedStep):
            c["compacted"] += estimate(st.text)
        elif isinstance(st, UserStep):
            c["messages"] += estimate(st.text)
        elif isinstance(st, AssistantStep):
            c["messages"] += (estimate(st.turn.text + "".join(x.raw_args for x in st.turn.tool_calls))
                              + 16 * len(st.turn.tool_calls))
        elif isinstance(st, ToolStep):
            c["tool_results"] += estimate(st.output)
    return c


def calibrated(raw: dict[str, int]) -> dict[str, float]:
    assert ESTIMATOR == FACTORS_FOR, "the estimator changed: re-fit with evals/fit_context.py"
    return {k: v * FACTORS[GROUP[k]] for k, v in raw.items()}


def context_report(s) -> dict:
    """An instrument (K2): reads the session, changes nothing."""
    from . import models
    view = s.view_now()
    raw = categories(view, s.session_specs)
    cal = calibrated(raw)
    S = sum(cal.values()) or 1.0
    if s.last is not None and s.last.input_tokens and not s.compacted_since_anchor:
        T, basis = s.projected_now(), "anchored"
    elif s.compacted_since_anchor:
        T, basis = s.after_tokens, "estimated (compacted since the last count)"
    else:
        T, basis = round(S), "estimated (nothing counted yet)"
    shown = {k: round(T * v / S) for k, v in cal.items()}
    if shown:
        biggest = max(shown, key=shown.get)
        shown[biggest] += T - sum(shown.values())      # rounding, onto the largest
    # The opening's parts, for the person: memory and the snapshot are inside it.
    parts = {}
    op = shown.get("opening", 0)
    if op and raw.get("opening"):
        sub = {"git snapshot": estimate(s.git_block) if s.git_block and s.layout >= 2 else 0,
               "memory": (estimate(s.project_memory) if s.project_memory and s.layout >= 2 else 0)}
        for k, v in sub.items():
            parts[k] = min(op, round(op * v / raw["opening"])) if v else 0
    b = s.budget
    info = models.lookup(s.model.name)
    return {"total": T, "basis": basis, "categories": shown, "opening_parts": parts,
            "residual": round(S / T - 1, 4) if T else None,
            "budget": b.tokens, "high_water": b.high_water if b.tokens else None,
            "budget_from": s.budget_from, "window": info.window, "model": s.model.name,
            "model_known": info.known,
            "last": ({"input": s.last.input_tokens, "cached": s.last.cached_tokens}
                     if s.last is not None else None),
            "tool_results": sum(1 for x in view.history if isinstance(x, ToolStep)),
            "largest_result": _largest(view.history)}


def _largest(history) -> dict | None:
    calls = {}
    for st in history:
        if isinstance(st, AssistantStep):
            for c in st.turn.tool_calls:
                calls[c.id] = c
    best = None
    for st in history:
        if isinstance(st, ToolStep):
            n = estimate(st.output)
            if best is None or n > best[0]:
                c = calls.get(st.call_id)
                arg = (c.args or {}).get("path") or (c.args or {}).get("cmd") if c else None
                best = (n, st.name, arg)
    return {"tokens": best[0], "tool": best[1], "arg": best[2]} if best else None


LABELS = {"system": "system", "tools": "tool schemas", "memory_layer": "memory (layout 1)",
          "opening": "opening", "messages": "messages", "tool_results": "tool results",
          "compacted": "compacted"}


def context_text(r: dict) -> str:
    T = r["total"]
    pct = f" · {100 * T // r['budget']}% of the {r['budget']:,} budget" if r["budget"] else ""
    trig = f" · compaction at {r['high_water']:,}" if r["high_water"] else ""
    lines = [f"context   {T:,} tokens in the next request{pct}{trig}"]
    if r["last"]:
        L = r["last"]
        share = f" ({L['cached'] * 100 // L['input']}% cached)" if L["input"] else ""
        lines.append(f"basis     {r['basis']}: the last request counted {L['input']:,}{share}")
    else:
        lines.append(f"basis     {r['basis']}")
    win = (f"{r['window']:,}" if r["window"] else
           ("unknown in core/models.json -- the budget alone applies" if r["model_known"]
            else "not in core/models.json -- the budget alone applies"))
    lines.append(f"window    {r['model']}: {win} (budget from {r['budget_from']})")
    lines.append("")
    lines.append(f"  {'category':<22}{'tokens':>9}   share")
    for k in ORDER:
        v = r["categories"].get(k, 0)
        if not v and k in ("memory_layer", "compacted"):
            continue
        extra = ""
        if k == "opening":
            extra = "  " + ", ".join(f"{n} {t:,}" for n, t in r["opening_parts"].items() if t)
        if k == "tool_results" and r["largest_result"]:
            lr = r["largest_result"]
            extra = f"  {r['tool_results']} results; largest: {lr['tool']} {lr['arg'] or ''}".rstrip()
        lines.append(f"  {LABELS[k]:<22}{v:>9,}  {100 * v / T if T else 0:5.1f}%{extra}")
    res = r["residual"]
    lines.append(f"  {'total':<22}{T:>9,}  100.0%  calibrated estimates agree within "
                 f"{res * 100:+.1f}% (residual)" if res is not None else f"  total {T:,}")
    tr = r["categories"].get("tool_results", 0)
    if T and tr / T > 0.5:
        lines.append("")
        lines.append(f"tool results are {tr * 100 // T}%: /compact keeps the ledger, the facts "
                     "and a summary, and drops old results")
    return "\n".join(lines)


# ---------- /cost: a function of the trace --------------------------------------

def _row() -> dict:
    return {"requests": 0, "input": 0, "cached": 0, "output": 0, "cost": 0.0,
            "reported": 0, "table": 0, "unknown": 0}


class CostFold:
    """Every dollar a session spent, from its events -- the ONE accounting
    behind /cost, the session list and `hx -p`'s total_cost_usd (an outside
    review found three: print mode dropped web_fetch's answering call, and
    both dropped what subagents spent, which the budget counts).

    It counts the parent's responses (model_response), its compaction
    summaries, web_fetch's answering calls (web_fetch), and each agent's whole
    run, foreground or background (subagent_return, written once per run with
    the child's own total). tool_call_end and task_notice repeat some of those
    costs for the budget's sake, so they are not counted again here."""

    def __init__(self, *, model: str = "?", table_pricing: bool = False):
        self.model, self.table_ok = model, table_pricing
        self.session = None
        self.rows: dict[str, dict] = {}
        self.summ = _row()
        self.agents = _row()        # subagents and background agents: one row
        self.exchanges = 0

    @staticmethod
    def _add(row, inp, cached, out, cost, src):
        row["requests"] += 1
        row["input"] += inp
        row["cached"] += cached
        row["output"] += out
        row[src] += 1
        if cost is not None:
            row["cost"] += cost

    def observe(self, e: dict) -> None:
        from . import models
        t = e["type"]
        if t == "session_start":
            self.session = e.get("session")
            self.model = e.get("model", self.model)
            self.table_ok = bool(e.get("table_pricing", False))
        elif t == "model_switch":
            self.model = e["new"]
        elif t == "exchange_start":
            self.exchanges += 1
        elif t == "model_response":
            row = self.rows.setdefault(self.model, _row())
            if e.get("cost_usd") is not None:
                cost, src = e["cost_usd"], "reported"
            elif e.get("est_cost_usd") is not None:
                cost, src = e["est_cost_usd"], "table"
            else:
                cost, src = None, "unknown"
            self._add(row, e.get("input_tokens") or 0, e.get("cached_tokens") or 0,
                      e.get("output_tokens") or 0, cost, src)
        elif t == "web_fetch" and e.get("answer_model"):
            # M21 (TOOL-6): web_fetch's answering call is a request too, under
            # the model that answered. Its cost also rides on tool_call_end.
            row = self.rows.setdefault(e["answer_model"], _row())
            u = e.get("usage") or {}
            c = e.get("cost_usd")
            self._add(row, u.get("input") or 0, 0, u.get("output") or 0, c,
                      "reported" if c is not None else "unknown")
        elif t == "subagent_return":
            # the child's total as its own record priced it; `cost_unknown`:
            # how many of its requests had no price (absent: none, or pre-fix)
            unknown = e.get("cost_usd") is None or bool(e.get("cost_unknown"))
            self._add(self.agents, e.get("input_tokens") or 0, 0, e.get("output_tokens") or 0,
                      e.get("cost_usd"), "unknown" if unknown else "reported")
        elif t == "compaction" and (e.get("summary_tokens") or e.get("summary_input_tokens")):
            cost = e.get("summary_cost_usd")
            src = "reported"
            if cost is None:
                cost = models.table_price(self.model, e.get("summary_input_tokens") or 0,
                                          e.get("summary_cached_tokens") or 0,
                                          0, e.get("summary_tokens") or 0) if self.table_ok else None
                src = "table" if cost is not None else "unknown"
            self._add(self.summ, e.get("summary_input_tokens") or 0,
                      e.get("summary_cached_tokens") or 0, e.get("summary_tokens") or 0, cost, src)

    def report(self) -> dict:
        agents = dict(self.agents)
        parts = [*self.rows.values(), self.summ]
        total = sum(r["cost"] for r in parts) + agents["cost"]
        unknown = sum(r["unknown"] for r in parts) + agents["unknown"]
        inp = sum(r["input"] for r in parts)
        cached = sum(r["cached"] for r in parts)
        return {"session": self.session, "exchanges": self.exchanges, "models": self.rows,
                "summaries": self.summ, "agents": agents,
                "total_usd": round(total, 8), "unknown": unknown,
                "priced": sum(r["requests"] - r["unknown"] for r in parts),
                "sources": {k: sum(r[k] for r in parts) for k in ("reported", "table", "unknown")},
                "cache_share": (cached / inp) if inp else None,
                "requests": sum(r["requests"] for r in self.rows.values())}


def cost_report(events: list[dict]) -> dict:
    """Per model, compaction summaries and agents, from the events alone. The
    model that answered each response is session_start's, then each
    model_switch's."""
    f = CostFold()
    for e in events:
        f.observe(e)
    return f.report()


def cost_text(r: dict) -> str:
    lines = [f"session  {r['session']} · {r['exchanges']} exchange(s) · {r['requests']} requests",
             "",
             f"  {'model':<32}{'requests':>9}{'input':>11}{'cached':>10}{'output':>9}{'cost':>12}"]

    def row(name, d):
        src = ", ".join(f"{k} {d[k]}" for k in ("reported", "table", "unknown") if d[k])
        cost = f"${d['cost']:.4f}" if d["requests"] > d["unknown"] else "unknown"
        lines.append(f"  {name[:32]:<32}{d['requests']:>9}{d['input']:>11,}{d['cached']:>10,}"
                     f"{d['output']:>9,}{cost:>12}   {src}")
    for name, d in r["models"].items():
        row(name, d)
    if r["summaries"]["requests"]:
        row("compaction summaries", r["summaries"])
    a = r.get("agents") or {}
    if a.get("requests") or a.get("cost"):
        n = a.get("requests") or 0
        src = f"   reported by {n - a['unknown']} of {n}" if n else ""
        lines.append(f"  {'agents (their whole runs)':<71}${a['cost']:.4f}{src}")
    tail = (f" + {r['unknown']} request(s) of unknown cost" if r["unknown"] else "  all priced")
    lines.append(f"  {'total':<71}${r['total_usd']:.4f}{tail}")
    if r["cache_share"] is not None:
        lines.append(f"cache: {r['cache_share'] * 100:.0f}% of input tokens read from cache · "
                     "prices: reported by the provider, else core/models.json")
    return "\n".join(lines)
