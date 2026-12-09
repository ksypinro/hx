"""M18 -- plan mode's exit, the task list and questions (spec PLN-1..3, TOOL-4,
TOOL-5; Book 3.5; walkthrough sections 09-13).

Three tools in one extension (M7), so they are configuration: fixed at open,
recorded in session_start.extensions, rebuilt by replay from the record. Their
STATE is not kept here. Replay serves recorded results and never runs this
runner, so the session reads what it needs -- the task list, an approved plan
-- from each call and its recorded result (core/compact.Tasks), never from
this object.

Which tools a session gets is decided once, when it opens, by who can answer
(P6): ask_user only where a person or a stdio client can reply; the Gym none
of them (K8), and the Gym's plan arm exit_plan alone (section 10).

The words live here, beside the skill tool's, rather than in
evolve/components/: a component's hash is part of every session's identity
(components.versions), and adding three would change every Gym arm's digest.
"""
from __future__ import annotations

from core.extension import Extension
from core.protocol import ToolSpec
from core.tools import ToolResult

EXIT_PLAN = ToolSpec(
    "exit_plan",
    "Present your plan for approval and leave plan mode. Call this only in plan mode, "
    "once you have read enough to know what to change and how you will check it. Do not "
    "call it to ask a question (use ask_user if you have it) or to report progress. If "
    "the plan is approved, edits are allowed from the next call; if not, the result "
    "carries the user's feedback and you stay in plan mode.",
    {"type": "object", "required": ["plan"], "properties": {"plan": {
        "type": "string",
        "description": "The plan, in Markdown: the files you will change, what you will "
                       "change in each, and how you will verify it, e.g. \"1. In "
                       "src/report.py, make total() round half-even. 2. Run python -m "
                       "pytest -q.\""}}})

TODO = ToolSpec(
    "todo",
    "Keep a task list for multi-step work. Send the WHOLE list every time, each item "
    "with its status; never just the item that changed. Use it when the work has three "
    "or more steps or the user asked for several things; skip it for one quick change. "
    "Keep exactly one item in_progress while you work, and mark an item completed as "
    "soon as it is done. The list is shown to the user and survives compaction.",
    {"type": "object", "required": ["items"], "properties": {"items": {
        "type": "array",
        "description": "Every item, in order, each with content and a status, e.g. "
                       "[{\"content\": \"Fix total()\", \"status\": \"in_progress\"}, "
                       "{\"content\": \"Run the tests\", \"status\": \"pending\"}]",
        "items": {"type": "object", "required": ["content", "status"], "properties": {
            "content": {"type": "string"},
            "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}}}}}})

ASK_USER = ToolSpec(
    "ask_user",
    "Ask the user a multiple-choice question when you cannot go on without their "
    "decision: two reasonable approaches with different costs, or a requirement the task "
    "does not state. Do not ask for permission to run a tool (the harness asks), and do "
    "not ask what you can find out by reading. The chosen option, or the user's own "
    "answer, is the result.",
    {"type": "object", "required": ["question", "options"], "properties": {
        "question": {"type": "string",
                     "description": "One question, e.g. \"Should totals round half-even "
                                    "or half-up?\""},
        "options": {"type": "array", "items": {"type": "string"}, "minItems": 2,
                    "maxItems": 4,
                    "description": "Two to four short answers the user can pick, e.g. "
                                   "[\"Half-even (banker's rounding)\", \"Half-up\"]"}}})

SPECS = (EXIT_PLAN, TODO, ASK_USER)
NAMES = tuple(s.name for s in SPECS)

STATUSES = ("pending", "in_progress", "completed")
MAX_ITEMS, MAX_CHARS = 50, 300
PLAN_OPTIONS = ("Yes, and accept edits", "Yes, and ask before edits",
                "No, keep planning")
EDITS = {"acceptEdits": "edits run without asking.",
         "default": "each edit asks the user first."}
APPROVED = ("The user approved your plan. The permission mode is now {mode}: {edits} "
            "Carry the plan out{track}.")
REJECTED = ("The user did not approve the plan, so you are still in plan mode. Their "
            "feedback: {feedback}\nRevise the plan (read more if you need to), then call "
            "exit_plan again.")
UNATTENDED = ("Nobody is here to approve a plan: this session runs unattended. The plan "
              "was recorded and the session stays in plan mode, so nothing can be "
              "changed. Give the plan as your final reply, and stop.")
NOT_IN_PLAN = ("Not in plan mode: there is nothing to approve. Go on within the current "
               "permission mode.")


def extension(tools=NAMES, *, live: bool = False) -> Extension:
    """`live`: give it a runner (a session to run in). Replay rebuilds only the
    prefix, so it passes live=False and gets wrap=None."""
    specs = tuple(s for s in SPECS if s.name in tools)
    note = ("You also have " + ", ".join(s.name for s in specs) + ": "
            + "; ".join(USE[s.name] for s in specs) + ".")
    wrap = None
    if live:
        def wrap(inner, session=None):
            return PlanningRunner(inner, session, tuple(s.name for s in specs))
    return Extension(name="planning", specs=specs, system=note, wrap=wrap,
                     config={"tools": [s.name for s in specs]})


USE = {"exit_plan": "in plan mode, present your plan with exit_plan",
       "todo": "track multi-step work with todo",
       "ask_user": "ask the user with ask_user when only they can decide"}


def check_items(items) -> str | None:
    if not isinstance(items, list) or not items:
        return "items must be a non-empty list."
    if len(items) > MAX_ITEMS:
        return f"at most {MAX_ITEMS} items."
    for n, i in enumerate(items, 1):
        if not isinstance(i, dict) or i.get("status") not in STATUSES:
            return f"item {n} needs a status: one of {', '.join(STATUSES)}."
        c = i.get("content")
        if not isinstance(c, str) or not c.strip() or len(c) > MAX_CHARS:
            return f"item {n} needs content of 1-{MAX_CHARS} characters."
    if sum(i["status"] == "in_progress" for i in items) > 1:
        return "only one item may be in_progress at a time."
    return None


class PlanningRunner:
    """Below the gate since M18 (section 07): it sees only calls the gate
    allowed. Everything it decides reaches the model as the tool result, which
    is what replay serves back."""

    def __init__(self, inner, session, tools):
        self.inner, self.session, self.tools = inner, session, tools

    async def __call__(self, call, cwd):
        fn = {"exit_plan": self._exit_plan, "todo": self._todo,
              "ask_user": self._ask}.get(call.name) if call.name in self.tools else None
        return await fn(call) if fn else await self.inner(call, cwd)

    # -- exit_plan (section 09) --

    async def _exit_plan(self, call) -> ToolResult:
        s = self.session
        plan = str((call.args or {}).get("plan") or "").strip()
        if s.permissions.mode != "plan":
            return ToolResult(output=NOT_IN_PLAN, ok=False, error_kind="not_in_plan")
        if not plan:
            return ToolResult(output="Error: the plan is empty. Write what you will change, "
                                     "where, and how you will check it.",
                              ok=False, error_kind="bad_args")
        if s.ask is None:                                      # P3: nobody to approve
            s.trace.emit("plan_decided", outcome="unattended", answered="none",
                         chars=len(plan))
            return ToolResult(output=UNATTENDED, ok=False, error_kind="unattended")
        r = await s.ask("plan", {"plan": plan, "options": list(PLAN_OPTIONS)})
        if r.choice in (1, 2):
            mode = "acceptEdits" if r.choice == 1 else "default"
            s.trace.emit("plan_decided", outcome="approved", mode=mode,
                         answered=r.answered, chars=len(plan))
            s.permissions.set_mode(mode, s.trace, why="plan_approved")
            track = " and track its steps with todo" if "todo" in self.tools else ""
            return ToolResult(output=APPROVED.format(mode=mode, edits=EDITS[mode],
                                                     track=track))
        feedback = (r.text or "").strip()
        s.trace.emit("plan_decided", outcome="rejected", answered=r.answered,
                     chars=len(plan), feedback_chars=len(feedback))
        return ToolResult(output=REJECTED.format(feedback=feedback or "(none given)"),
                          ok=False, error_kind="plan_rejected")

    # -- todo (section 12) --

    async def _todo(self, call) -> ToolResult:
        items = (call.args or {}).get("items")
        problem = check_items(items)
        if problem:
            return ToolResult(output=f"Error: {problem} The list is unchanged; send the "
                                     "whole list again.", ok=False, error_kind="bad_args")
        done = sum(i["status"] == "completed" for i in items)
        now = next((i["content"] for i in items if i["status"] == "in_progress"), None)
        return ToolResult(output=f"Task list updated: {done} of {len(items)} completed"
                                 + (f"; working on: {now}" if now else "") + ".")

    # -- ask_user (section 13) --

    async def _ask(self, call) -> ToolResult:
        a = call.args or {}
        q, opts = str(a.get("question") or "").strip(), a.get("options")
        if (not q or not isinstance(opts, list) or not 2 <= len(opts) <= 4
                or not all(str(o).strip() for o in opts)):
            return ToolResult(output="Error: ask one question with 2-4 non-empty options.",
                              ok=False, error_kind="bad_args")
        s = self.session
        opts = [str(o) for o in opts]
        if s.ask is None:                  # P6 says this cannot happen; never hang on it
            return ToolResult(output="Nobody is here to answer: decide yourself, and say "
                                     "which way you went.", ok=False, error_kind="unattended")
        r = await s.ask("question", {"question": q, "options": opts})
        choice = r.choice if isinstance(r.choice, int) and 1 <= r.choice <= len(opts) else None
        text = (r.text or "").strip()
        s.trace.emit("question_answered", choice=choice, chars=len(text),
                     answered=r.answered)
        if choice:
            return ToolResult(output=f"The user chose: {opts[choice - 1]}")
        if text:
            return ToolResult(output=f"The user answered in their own words: {text}")
        return ToolResult(output="The user dismissed the question without answering. "
                                 "Decide yourself, and say which way you went.",
                          ok=False, error_kind="dismissed")
