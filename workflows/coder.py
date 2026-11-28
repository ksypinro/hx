"""M8 -- one coder shift: a fresh window, one feature, a Stop gate on its check.

Every shift's opening message is the same template (curriculum 3.4's
"invariant prompt") with three slots: the task, the feature, and the brief.
The harness picks the feature -- State.next_feature() -- so the Stop gate it
installs and the feature the prompt names are the same by construction.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from core import config
from core.compact import Budget
from core.loop import run_session
from core.protocol import AssistantStep
from core.trace import Trace, read
from ext.hooks import HookSpec

from core.boundary import mark

from .state import DIR, Feature, State, run_check

INVARIANT = """{task}

You are one shift of a build that spans several shifts. You remember nothing
from earlier shifts; everything that survived is on disk. The harness keeps
the state of the build in .hx/, and it is accurate: it is written by the
harness after running the tests, not by an agent. .hx/ and tests/ are
read-only to you; put any experiment under scratch/, which git ignores.

This shift's feature: {id} -- {title}. Its tests: `{check}`. Build it and
nothing else. The harness runs those tests when you stop; when they pass,
stop with a short handoff note for the next shift: what you built, and
anything it must know. If the feature cannot be built as specified -- its
tests contradict each other or the spec -- reply `BLOCKED: <the reason>`.
{brief}"""

WRAP_UP = ("This is the last turn of this shift. Do not start new work: write the "
           "handoff note now -- what you did, what is left, and what failed.")

BRIEF = """
<brief from the harness, accurate as of now>
Last entries of .hx/progress.log:
{entries}

Python files: {files}

`{check}` right now:
{output}
</brief>
You do not need to re-read the log. Read the test module and the files you
will change, then build."""

SOURCE_EXCLUDED = (DIR + "/", "tests/", "scratch/")
# A shift that would compact a third time hands off instead (walkthrough 16).
HANDOFF_AFTER_COMPACTIONS = 2


def brief(state: State, feature: Feature, *, entries: int = 4, lines: int = 25,
          nonce: str | None = None) -> str:
    """What a cold reader needs before its first action, handed over instead of
    rediscovered (curriculum 1.3's "small, high-signal up-front core").
    Computed by the harness, so it is true by construction. Measured: cold
    start 4-6 turns per shift without it, 1-2 with it."""
    files = sorted(str(p.relative_to(state.ws)) for p in state.ws.rglob("*.py")
                   if not {DIR, "__pycache__", ".git", "scratch"} & set(p.parts))
    r = run_check(state.ws, feature.check)
    log = "\n".join(state.last_entries(entries)) or "(none yet)"
    out = r.tail(lines) or "(no output)"
    if nonce:
        # M9: the brief arrives in the USER message, a trusted channel. Its
        # quoted parts -- progress entries carrying the last shift's handoff
        # note, and the check's output -- were written by an agent that may
        # have read something poisoned, and by test code. They go inside the
        # session's data wrapper; the harness-computed parts stay outside.
        # The template is unchanged, so cold-start-M8's prompt hash still
        # names the text it was measured with.
        log, out = mark(log, nonce), mark(out, nonce)
    return BRIEF.format(entries=log, files=", ".join(files) or "none",
                        check=feature.check, output=out)


def is_source(path: str) -> bool:
    p = os.path.normpath(str(path))
    return not p.startswith("..") and not any(
        p == x.rstrip("/") or p.startswith(x) for x in SOURCE_EXCLUDED)


def cold_start(trace_path) -> int | None:
    """Turns before the turn holding the shift's first edit to SOURCE (an
    edit_file or write_file outside .hx/, tests/ and scratch/). None: the
    shift never edited source -- the thrash signal, which an average over
    the shifts that did would hide."""
    for e in read(trace_path).of("tool_call_start"):
        if e["tool"] in ("edit_file", "write_file") and is_source((e.get("args") or {}).get("path", "")):
            return e["turn"] - 1
    return None


def session_cost(trace_path) -> float:
    s = read(trace_path)
    c = sum(e.get("cost_usd") or 0.0 for e in s.of("model_response"))
    c += sum(e.get("summary_cost_usd") or 0.0 for e in s.of("compaction"))
    c += sum(e.get("cost_usd") or 0.0 for e in s.of("subagent_return"))
    return round(c, 6)


def final_text(res: dict) -> str:
    return next((s.turn.text for s in reversed(res.get("history", []))
                 if isinstance(s, AssistantStep) and s.turn.text.strip()), "").strip()


def stop_check(done: list[Feature], feature: Feature) -> HookSpec:
    # THIS feature's tests, plus every finished feature's: a shift that breaks
    # F1 while building F3 is not done either. One unittest call, no shell.
    mods = [f.module for f in done] + [feature.module]
    return HookSpec(event="Stop", name=f"check-{feature.id}", timeout_s=120,
                    check=("python3", "-m", "unittest", *mods))


PROTECT = HookSpec(event="PreToolUse", name="protect-state-and-tests",
                   matcher="edit_file|write_file", builtin="protect_paths",
                   with_={"prefixes": [DIR + "/", "tests/"]})
READ_ONLY_GIT = HookSpec(event="PreToolUse", name="readonly-git", matcher="bash",
                         builtin="readonly_git")


async def run_shift(state: State, feature: Feature, *, model, task: str, shift: int,
                    run_id: str, trace_root: Path, max_turns: int, brief_text: str = "",
                    hook_specs=(), places=None, make_extensions=None, budget=None,
                    handoff_after_compactions: int | None = HANDOFF_AFTER_COMPACTIONS,
                    trace_cb=None, security=None) -> dict:
    done = [f for f in state.features() if f.status == "done" and f.id != feature.id]
    trace = Trace(root=str(trace_root), model=model.name, task_id=f"shift:{feature.id}",
                  run={"id": run_id, "shift": shift, "feature": feature.id})
    if trace_cb:
        trace_cb(trace)                       # the loop records it BEFORE the shift runs
    opening = INVARIANT.format(task=task, id=feature.id, title=feature.title,
                               check=feature.check, brief=brief_text)
    exts = tuple(make_extensions(trace)) if make_extensions else ()
    res = await run_session(opening, state.ws, model, trace, max_turns=max_turns,
                            budget=budget or Budget(tokens=config.CONTEXT_BUDGET),
                            hook_specs=[*hook_specs, PROTECT, READ_ONLY_GIT,
                                        stop_check(done, feature)],
                            places=places or {}, extensions=exts, wrap_up=WRAP_UP,
                            handoff_after_compactions=handoff_after_compactions,
                            agent="coder",
                            # M9: the same nonce the brief was marked with.
                            **({"security": security} if security is not None else {}))
    return {"n": shift, "feature": feature.id, "session": trace.session_id,
            "trace": str(trace.path), "stop": res["stop_reason"], "turns": res["turns"],
            "note": final_text(res), "cost": session_cost(trace.path),
            "cold_start": cold_start(trace.path),
            "rejections": res.get("stop_rejections", 0),
            "compactions": res.get("compactions", 0)}
