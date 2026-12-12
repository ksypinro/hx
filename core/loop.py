"""M0 agentic loop -- the spine every later milestone deepens.

M11: the loop now lives in core/session.py as Session._exchange, run once per
user message. This module keeps the loop's CONSTANTS -- every importer, and two
negative controls that monkeypatch SYSTEM and MAX_STOP_REJECTIONS, expect them
here -- and run_session, M0-M10's entry point, now one exchange of a Session.

    assemble -> call model -> partition content -> run tools
             -> append tool messages -> repeat

Stop conditions at M0: `end_turn` (the model emitted no tool calls) and
`max_turns`. Curriculum 1.1 lists six more -- cost ceiling, wall clock,
no-progress detection, explicit stop, user interrupt, token ceiling. Each
arrives with the milestone that needs it. M5 adds the token ceiling:
`context_budget`, when the next request would exceed the budget even after
compacting (or with compaction off).
"""
from __future__ import annotations

from pathlib import Path
from typing import Awaitable, Callable

from . import components
from .compact import Ledger                        # noqa: F401 -- a control patches Ledger.observe_stop
from .context import assemble                     # noqa: F401 -- patched by a control
from .protocol import ToolCall
from .tools import ToolResult

# Looked up through this module by Session at use time, like the constants:
# test_replay and test_no_premature_stop patch rejection_message, and
# test_assemble_determinism patches assemble, as negative controls.
from ext.hooks import rejection_message            # noqa: E402,F401

# The seam replay needs: a runner takes the whole ToolCall.
ToolRunner = Callable[[ToolCall, Path], Awaitable[ToolResult]]

MAX_TURNS = 25

# M5. A reply that hit max_tokens before calling a tool or answering.
MAX_TRUNCATED = 2

# M6. Rejections a Stop hook may issue before the session ends as
# stop_rejected: the third red attempt to stop ends it. Every premature stop
# the M6 walkthrough injected recovered after exactly one. M8's long loop
# replaces the count with a no-progress breaker.
MAX_STOP_REJECTIONS = 2

# M7. Consecutive tool results refused for budget (a spent spawn cap) before
# the session ends as tool_budget.
MAX_BUDGET_REFUSALS = 3
TRUNCATED_NUDGE = ("Your last reply reached the output limit before you called a "
                   "tool or gave an answer, so nothing happened. Do not work out "
                   "the whole task in one reply. Take the next single step now: "
                   "one tool call, or a short final answer.")

# M10: a component (evolve/components/prompts/system.md), byte-identical to
# the constant it replaced -- every pre-M10 fixture replays on its prefix.
SYSTEM = components.text("system")

# Prompt 2: the CLI's own (an outside review, finding 1). SYSTEM is the Gym's:
# it forbids test files, points at graders and says no human is present --
# false in a session where a person asks for a regression test and answers
# approvals. The Gym keeps SYSTEM, byte for byte, and stays evolution's to
# edit; this text is not a component. It is versioned instead: session_start
# records `prompt: 2`, replay passes it back, and a changed text is prompt 3.
CLI_SYSTEM = """\
You are hx, a coding agent working in the user's repository, at their request.

Your core tools are read_file, edit_file, write_file, grep, list_dir, and bash;
any others are described below. The working directory is the workspace root.

How to work:
- Find code with grep before reading. A bug's cause is often in a different
  file from its symptom.
- Read with read_file, not `bash cat`: it gives line numbers and does not
  flood your context with a whole file.
- Change code with edit_file, not by rewriting the file. You must read a file
  before you may edit it.
- Use bash for running tests and commands -- not for reading, editing, or
  searching.
- Add or update tests when the change calls for one or the user asks. Never
  weaken, skip or delete a test to make it pass.
- After an edit, run whatever check proves the change is correct, and say
  what you ran. If you could not check something, say that instead.
- When the request is done, reply with a short summary and stop calling tools.

A policy gate checks every tool call before it runs:
- Reads and writes inside the workspace run without asking, unless the
  user's permission settings say otherwise.
- Network access, writes outside the workspace, and anything irreversible
  (push, publish, install, delete) need approval. The user is asked; when no
  one can answer (a scripted run), they are refused unless the permission
  mode or a rule allows them.
- Credential files (.env, .ssh, *.pem) are never readable. Do not try.
- bash cannot run eval, sh -c, xargs, find -exec, or `python -c`: write a
  file and run the file instead.
A refusal names the rule and says what to do instead.
"""
PROMPT = 2      # what a CLI session records; the Gym and every older trace are 1




async def run_session(task: str, workspace: Path, model, trace, **kw) -> dict:
    """M0-M10's entry point, now one exchange of a Session. Every caller -- the
    eval runner, subagents, M8's shifts, the security suites -- keeps this
    signature, and a one-exchange session's trace is what it always was, plus
    M11's exchange_start and exchange_end."""
    from .session import Session          # late: session reads this module's constants
    s = await Session.open(workspace, model, trace, **kw)
    r = await s.send(task)       # a foreign cancel propagates, after M7's session_end
    end = await s.close(stop_reason=r.stop_reason)
    if r.stop_reason == "model_error":
        # A failed call is an exchange outcome since M11. The eval runner's
        # contract since M1 is that it RAISES -- after session_end this time.
        raise r.error
    return {**end, "reply": r.reply, "history": s.history}
