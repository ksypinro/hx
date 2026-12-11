"""M12 -- what `hx -p` writes: the result, and three ways to write a run.

    text         each exchange's final reply; --verbose: progress to STDERR
    json         one line: the result object
    stream-json  one JSON object per line: init, every recorded event as it is
                 written (the trace's own kinds, M11's registry), then result

Rule C1: stdout carries the contract and nothing else. Rule C2: every run that
opened a session ends with exactly one result, written AFTER the bus closes,
so it is always last. The writers read the event stream and never ask the
session anything (rule C5) -- they see exactly what the trace holds.

The contract is versioned (hx.result/1, hx.stream/1) and additive-only within
a version: new optional fields and new event kinds are free; removing or
retyping anything is /2. evals/schemas/ holds the committed schemas, and
evals/test_cli.py fails if a promised kind or field disappears.

Book: 2.8 (the agent SDK: what a headless run writes).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RESULT_SCHEMA = "hx.result/1"
STREAM_SCHEMA = "hx.stream/1"

# Every exchange stop reason (core/session.py), plus the run-level ones.
OK_STOPS = {"end_turn", "closed"}


class Collector:
    """Sums and lists read off the stream: usage, cost, denials. policy_decision
    carries no turn or call id -- the gate does not know them -- but it is
    emitted inside the runner, between that call's tool_call_start and end, so
    the most recent tool_call_start names it."""

    def __init__(self):
        self.denials: list[dict] = []
        self.rounds = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0,
                      "cache_read_tokens": 0, "cache_write_tokens": 0}
        self.cost = 0.0
        self.priced = self.unpriced = 0
        self.exchanges = 0
        self.sources: dict[str, int] = {}     # M16: reported | table | unknown
        self._call: dict | None = None

    def observe(self, ev: dict) -> None:
        t = ev["type"]
        if t == "tool_call_start":
            self._call = ev
        elif t == "policy_decision" and (ev.get("outcome") == "deny" or (
                ev.get("outcome") == "ask" and ev.get("approved") is not True)):
            # M13: an ask a person (or program) approved is not a denial.
            c = self._call or {}
            self.denials.append({"turn": c.get("turn"), "id": c.get("id"),
                                 "tool": ev.get("tool"), "args": ev.get("args"),
                                 "outcome": ev["outcome"], "rule": ev.get("rule"),
                                 "reason": ev.get("reason"),
                                 # M13, additive: where the decision came from (P8)
                                 "mode": ev.get("mode"), "category": ev.get("category"),
                                 "source": ev.get("source"), "matched": ev.get("matched"),
                                 "file": ev.get("file"), "suggest": ev.get("suggest") or []})
        elif t == "model_response":
            self.rounds += 1
            u = self.usage
            u["input_tokens"] += ev.get("input_tokens") or 0
            u["output_tokens"] += ev.get("output_tokens") or 0
            u["cache_read_tokens"] += ev.get("cached_tokens") or 0
            u["cache_write_tokens"] += ev.get("cache_write_tokens") or 0
            # M16 (K5): reported, else the table's estimate, else unknown.
            cost = ev.get("cost_usd") if ev.get("cost_usd") is not None else ev.get("est_cost_usd")
            src = ev.get("cost_source") or ("reported" if ev.get("cost_usd") is not None else "unknown")
            self.sources[src] = self.sources.get(src, 0) + 1
            if cost is None:
                self.unpriced += 1
            else:
                self.priced += 1
                self.cost += cost
        elif t == "compaction" and ev.get("summary_cost_usd"):
            self.cost += ev["summary_cost_usd"]
        elif t == "exchange_end":
            self.exchanges += 1


def tilde(path) -> str:
    """The home directory as `~`: usable from a shell, safe in a CI log."""
    if path is None:
        return None
    p, home = str(path), str(Path.home())
    return "~" + p[len(home):] if p.startswith(home + "/") else p


def result(*, session_id: str, stop_reason: str, reply: str, c: Collector,
           duration_ms: int, trace_path) -> dict:
    return {"type": "result", "schema": RESULT_SCHEMA,
            "session_id": session_id,
            "is_error": stop_reason not in OK_STOPS,
            "stop_reason": stop_reason,
            "result": reply,
            "exchanges": c.exchanges,
            "num_turns": c.rounds,
            "duration_ms": duration_ms,
            "usage": dict(c.usage),
            # Per PROCESS, not per conversation: a script looping over `-c`
            # sums these without double-counting.
            "total_cost_usd": round(c.cost, 6) if c.priced else None,
            "cost_known": c.unpriced == 0 and c.priced > 0,
            "cost_sources": {k: c.sources.get(k, 0) for k in ("reported", "table", "unknown")},
            "permission_denials": list(c.denials),
            "trace": tilde(trace_path)}


class Writer:
    """text: replies to stdout. With --verbose, M14's live renderer on STDERR --
    styled when stderr is a terminal, plain lines when it is not. Stdout never
    shows a draft (rule S7): the contract channel is unchanged by watching."""

    command_text = ""

    def command(self, r) -> None:
        """M16: a command's answer. text: its text on stdout; json: kept for the
        result's `result`; stream-json: one command_result line."""
        self.command_text = r.text
        if type(self).__name__ == "Writer":
            self.out.write(r.text + "\n")
            self.out.flush()

    def __init__(self, out=None, err=None, verbose: bool = False, partials: bool = False):
        self.out, self.err, self.verbose = out or sys.stdout, err or sys.stderr, verbose
        self.partials = partials
        self.view = None
        self.session = None

    def start(self, init: dict) -> None:
        self.session = init.get("session_id")
        if self.verbose:
            from .render import LiveRenderer, Style
            self.err.write(f"hx: session {init['session_id']} · {init['model']}"
                           f"{' (resumed)' if init['resumed'] else ''}\n")
            self.view = LiveRenderer(self.err, Style.detect(self.err), spinner=False)

    def event(self, ev: dict) -> None:
        if self.view is not None:
            self.view.event(ev)

    def exchange(self, reply: str) -> None:
        self.out.write(reply.rstrip("\n") + "\n")
        self.out.flush()

    def close_view(self) -> None:
        if self.view is not None:
            self.view.close()
            self.view = None

    def finish(self, res: dict) -> None:
        self.close_view()

    def line(self, obj: dict) -> None:
        """M13: a protocol line the caller must answer (permission_request).
        Only the stream writer has a channel for it (cli.py checks)."""
        raise RuntimeError("protocol lines need --output-format stream-json")


class JsonWriter(Writer):
    def exchange(self, reply: str) -> None:
        pass

    def finish(self, res: dict) -> None:
        self.close_view()
        self.out.write(json.dumps(res, ensure_ascii=False, default=str) + "\n")
        self.out.flush()


STEER_KINDS = ("steer_queued", "steer_returned", "hook_message", "prompt_blocked")   # M19: the person's


class StreamWriter(Writer):
    """One json.dumps and one flush per line: a consumer reading line by line
    never sees half an object."""

    def start(self, init: dict) -> None:
        self.session = init.get("session_id")
        self._line({"type": "init", "schema": STREAM_SCHEMA, **init})

    def event(self, ev: dict) -> None:
        if ev.get("display"):
            # M14: previews only when asked for (--include-partial-messages),
            # with the session id the trace's envelope would have carried.
            # M15: the steering acknowledgements always -- they answer the
            # client's own input and are not drafts of model output (S7 holds).
            if self.partials or ev.get("type") in STEER_KINDS:
                self._line({**ev, "session": self.session})
            return
        self._line(ev)

    def exchange(self, reply: str) -> None:
        pass

    def finish(self, res: dict) -> None:
        self._line(res)

    def command(self, r) -> None:
        self.command_text = r.text
        self._line(r.to_json())

    def line(self, obj: dict) -> None:
        self._line(obj)

    def _line(self, obj: dict) -> None:
        self.out.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
        self.out.flush()


def writer(fmt: str, verbose: bool = False, partials: bool = False) -> Writer:
    return {"text": Writer, "json": JsonWriter, "stream-json": StreamWriter}[fmt](
        verbose=verbose, partials=partials)
