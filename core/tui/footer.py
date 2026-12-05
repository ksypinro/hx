"""M15 -- the status footer (spec TUI-8; walkthrough section 17).

Every value is folded from the event stream (H7) -- the same events the trace
holds -- so a test can recompute the footer from the trace file. Before the
first message there are no events yet (M11 writes session_start and
permissions_loaded with the first send), so the TUI seeds it with what
permissions_loaded WILL carry: Permissions.to_json(), the same function.

Two numbers are approximations until M16, and say so: context used is the last
response's input + output tokens against M5's session budget; cost is the sum
of reported cost_usd, with responses that report none counted as unpriced.
"""
from __future__ import annotations


class Footer:
    def __init__(self, mode: str = "?", budget: int | None = None):
        self.mode, self.budget = mode, budget
        self.ctx, self.cost, self.unpriced = 0, 0.0, 0
        self.queued = self.tasks = 0

    def event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "permissions_loaded":
            self.mode = ev.get("mode", self.mode)
        elif t == "mode_changed":
            self.mode = ev["new"]
        elif t == "session_start":
            self.budget = (ev.get("budget") or {}).get("tokens", self.budget)
        elif t == "model_response":
            self.ctx = (ev.get("input_tokens") or 0) + (ev.get("output_tokens") or 0)
            if ev.get("cost_usd") is None:
                self.unpriced += 1
            else:
                self.cost += ev["cost_usd"]
        elif t == "steer_queued":
            self.queued = ev["n"]
        elif t == "user_steer":
            self.queued = max(0, self.queued - 1)
        elif t in ("steer_returned", "exchange_end"):
            self.queued = 0

    def parts(self) -> list[str]:
        p = [self.mode]
        if self.budget:
            p.append(f"ctx {100 * self.ctx // self.budget}%")
        p.append(f"${self.cost:.4f}" + (f" +{self.unpriced} unpriced" if self.unpriced else ""))
        if self.queued:
            p.append(f"⏵ {self.queued} queued")
        if self.tasks:
            p.append(f"{self.tasks} background")
        return p

    def text(self, width: int = 80) -> str:
        parts = self.parts()
        while len(parts) > 1 and len(" · ".join(parts)) > width - 1:
            parts.pop()                       # drops from the right; the mode always stays
        return " · ".join(parts)


def from_trace(events) -> Footer:
    f = Footer()
    for e in events:
        f.event(e)
    return f
