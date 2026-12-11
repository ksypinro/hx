"""M15 -- the status footer (spec TUI-8; walkthrough section 17).

Every value is folded from the event stream (H7) -- the same events the trace
holds -- so a test can recompute the footer from the trace file. Before the
first message there are no events yet (M11 writes session_start and
permissions_loaded with the first send), so the TUI seeds it with what
permissions_loaded WILL carry: Permissions.to_json(), the same function.

M16: cost is reported, else core/models.json's estimate (est_cost_usd), else
counted as unpriced -- never 0; compaction summaries are included; a
model_switch moves the budget. Context used is the last response's input +
output tokens (after a compaction, its after_tokens) against the budget.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations


class Footer:
    def __init__(self, mode: str = "?", budget: int | None = None):
        self.mode, self.budget = mode, budget
        self.ctx, self.cost, self.unpriced = 0, 0.0, 0
        self.queued = self.tasks = 0
        self.mcp: set[str] = set()             # M21: servers connected now
        # M18 (TUI-8): the task list, folded from todo calls -- the args at
        # tool_call_start, kept when its tool_call_end is ok -- and from a
        # rewind, which carries the list it restored.
        self.todo: list[dict] | None = None
        self._todo_args: dict = {}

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
            # M16 (K5): reported, else the table's estimate, else unknown.
            cost = ev.get("cost_usd") if ev.get("cost_usd") is not None else ev.get("est_cost_usd")
            if cost is None:
                self.unpriced += 1
            else:
                self.cost += cost
        elif t == "model_switch":
            self.budget = (ev.get("budget") or {}).get("tokens", self.budget)
        elif t == "rewind":
            # M17: the conversation is shorter; the event carries its new size.
            self.ctx = ev.get("context_tokens") or 0
            if "tasks" in ev:                    # M18: the list as the rewind left it
                self.todo = list(ev["tasks"]) or None
        elif t == "tool_call_start" and ev.get("tool") == "todo":
            self._todo_args[ev.get("id")] = (ev.get("args") or {}).get("items")
        elif t == "tool_call_end" and ev.get("id") in self._todo_args:
            items = self._todo_args.pop(ev.get("id"))
            if ev.get("ok") and isinstance(items, list):
                self.todo = [{"content": str(i.get("content")), "status": i.get("status")}
                             for i in items if isinstance(i, dict)]
        elif t == "compaction":
            self.ctx = ev.get("after_tokens") or self.ctx
            sc = ev.get("summary_cost_usd")
            if sc is not None:
                self.cost += sc
        elif t == "tool_call_end" and ev.get("cost_usd"):
            self.cost += ev["cost_usd"]             # M20: what an agent's child spent
        elif t == "task_notice" and ev.get("cost_usd"):
            self.cost += ev["cost_usd"]             # M20: a background agent's
        elif t == "task_start":
            self.tasks += 1                         # M20: the slot M15 left empty
        elif t == "task_end":
            self.tasks = max(0, self.tasks - 1)
        elif t == "mcp_server":
            # M21: connected or restarted counts; closed, exited or failed does not
            if ev.get("status") in ("connected", "restarted"):
                self.mcp.add(ev.get("name"))
            else:
                self.mcp.discard(ev.get("name"))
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
        p.append(f"${self.cost:.4f}" + ("+" if self.unpriced else ""))
        if self.todo:
            done = sum(i["status"] == "completed" for i in self.todo)
            p.append(f"tasks {done}/{len(self.todo)}")
        if self.queued:
            p.append(f"⏵ {self.queued} queued")
        if self.tasks:
            p.append(f"{self.tasks} background")
        if self.mcp:
            p.append(f"mcp {len(self.mcp)}")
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
