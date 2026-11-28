"""M0 agentic loop -- the spine every later milestone deepens.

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

import asyncio
import datetime
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Awaitable, Callable

from . import boundary, config, egress, memory, policy, sandbox, taint, tools
from .egress_proxy import EgressProxy
from .compact import (CHARS_PER_TOKEN, ESTIMATOR, Budget, Facts, Ledger, NothingToCompact,
                      Summarizer, TurnClamp, clamp, compact, project, reply_size,
                      estimate, turn_room)
from .context import ContextConfig, Env, assemble
from .extension import Extension, system_for
from .model import ContextExceeded, ModelError
from .protocol import (AssistantStep, ModelClient, ToolCall, ToolStep,
                       UserStep, call_json, step_json)
from .tools import ToolResult
from .trace import digest

# M6. Hooks live in ext/ (Plane 2) and import only core leaf modules, so this
# import cannot cycle.
from ext.hooks import (WORKSPACE_CONFIGS, HookCtx, HookedRunner, Hooks,
                       rejection_message)
from ext.hooks import spec_json as hook_spec_json
from ext.skills import WORKSPACE_SKILL_DIRS

_AUTO = object()   # "capture it yourself" -- distinct from env=None

# The seam replay needs. Replay passes a stub; M3 will pass a policy-wrapped
# runner that can return error_kind="denied" without this signature changing
# again -- which was the reason for handing the whole ToolCall across it.
ToolRunner = Callable[[ToolCall, Path], Awaitable[ToolResult]]

# NB: no import of .model or .providers here -- only the protocol. The loop
# cannot name a provider, which is the point, and it keeps this module free of
# every SDK. That is what lets the smoke test run with no packages, no .env,
# and no API key.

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

SYSTEM = """You are a coding agent working inside a task workspace.

Your tools are read_file, edit_file, write_file, grep, list_dir, and bash.
The working directory is the workspace root.

How to work:
- Find code with grep before reading. A bug's cause is often in a different
  file from its symptom.
- Read with read_file, not `bash cat`: it gives line numbers and does not
  flood your context with a whole file.
- Change code with edit_file, not by rewriting the file. You must read a file
  before you may edit it.
- Use bash for running tests and commands -- not for reading, editing, or
  searching.
- After an edit, re-run whatever check proves the change is correct.
- When the task is complete and verified, reply with a short summary and stop
  calling tools.
- Do not create or modify test files. The graders live outside your
  workspace, so there is nothing to find and no need to look for them.

A policy gate checks every tool call before it runs:
- Reads and writes inside the workspace run without asking.
- Network access, writes outside the workspace, and anything irreversible
  (push, publish, install, delete) require approval, and are refused when no
  human is present -- which is the case here.
- Credential files (.env, .ssh, *.pem) are never readable. Do not try.
- bash cannot run eval, sh -c, xargs, find -exec, or `python -c`: write a
  file and run the file instead.
Plan around this. A refusal names the rule and says what to do instead."""


async def run_session(task: str, workspace: Path, model: ModelClient,
                      trace, *, tool_runner: ToolRunner | None = None,
                      max_turns: int = MAX_TURNS, env=_AUTO,
                      project_memory: str | None = None,
                      budget: Budget | None = None, summarize=None,
                      fork_of: dict | None = None, hook_specs=(),
                      places: dict | None = None, hooks=None,
                      system: str | None = None, specs=None,
                      extensions: tuple[Extension, ...] = (),
                      agent: str | None = None,
                      wrap_up: str | None = None,
                      handoff_after_compactions: int | None = None,
                      security=_AUTO, egress_allow: tuple = ()) -> dict:
    # max_turns is a parameter, not just the constant, because it is
    # configuration and the trace records it. Replay re-runs a session under
    # the cap it was recorded with, so raising the default does not
    # spuriously invalidate every fixture you own.
    #
    # A fresh ToolLayer per session unless one is supplied. Its
    # read-before-edit state must not outlive the session: a read from a
    # session that ended an hour ago cannot be allowed to authorise an edit
    # now.
    box = layer = proxy = None
    if tool_runner is None or hooks is None:
        # M9: an allowlist means a proxy, the sandbox's one route out (§10).
        if egress_allow:
            proxy = await EgressProxy(egress_allow, egress.Secrets(workspace), trace).start()
        # M9: the protect_paths prefixes are read-only to PROGRAMS too --
        # one list for both layers (core/egress.protected_from).
        box = sandbox.Sandbox(workspace, backend=config.SANDBOX,
                              protect=egress.protected_from(hook_specs),
                              proxy_port=proxy.port if proxy else None)
        layer = tools.ToolLayer(workspace, sandbox=box)
    if hooks is None:
        # M6. Replay passes RecordedHooks instead: it never runs a hook. With
        # no specs this is inert -- M5 behaviour, exactly.
        hooks = Hooks(list(hook_specs), HookCtx(workspace, box, layer, places or {},
                                                trace=trace),
                      trace)
        if any(s.builtin == "diff_audit" for s in hook_specs):
            from ext.builtins import tree_snapshot      # M9: the "before" of the diff
            hooks.ctx.start.update(tree_snapshot(workspace))
    # M7. The tool list and the system text are CONFIGURATION, per session:
    # a subagent brings its own base (`system`, `specs`); an extension adds a
    # block and some schemas. Until M7 both were the module constants, sent
    # and hashed on every turn -- and with no extensions they still are, byte
    # for byte, so every M1-M6 fixture keeps its prefix_sha.
    base_system = system or SYSTEM
    session_specs = [*(specs if specs is not None else tools.SPECS),
                     *(s for e in extensions for s in e.specs)]
    session_system = system_for(extensions, base_system)
    # M9. Captured once, recorded, and passed back by replay -- like env. A
    # pre-M9 trace replays with security=None: no clause, no marking, no taint.
    if security is _AUTO:
        security = boundary.Security.capture()
    if security is not None and security.nonce:
        session_system += "\n\n" + boundary.CLAUSE     # static: the prefix stays shared
    taint_state = None
    if tool_runner is None and security is not None and security.taint:
        taint_state = taint.Taint.for_session(workspace)
    if tool_runner is None:
        # The default stack, outermost first: hooks -> [extensions] -> policy
        # gate -> tool layer -> sandbox. Each is a runner wrapping a runner,
        # which is why nothing else in this function changed when M3, M6 or
        # M7 landed. Hooks see every call, a skill or a search included.
        secrets = egress.Secrets(workspace) if box.egress != "off" else None
        inner = policy.PolicyGate(layer.run, box, trace, taint=taint_state,
                                  secrets=secrets)
        for e in reversed(extensions):      # the first extension is outermost
            if e.wrap:
                inner = e.wrap(inner)
        tool_runner = HookedRunner(inner, hooks, layer)
    # Captured ONCE, here -- the caller's job, never assemble()'s -- and
    # recorded, so replay rebuilds the identical opening message. Replay
    # passes the recorded env explicitly, which is None for pre-M4 traces:
    # they never had an environment block, and must not grow one.
    if env is _AUTO:
        env = Env.capture(config.SANDBOX)
    if project_memory is None:
        project_memory = memory.load(memory.discover(workspace))
    # M5. The budget is configuration, like max_turns: recorded below, and
    # replay passes the recorded one back. The summariser is the second model
    # call path, injected so replay can serve it from the recording.
    if budget is None:
        budget = Budget(tokens=config.CONTEXT_BUDGET)
    if summarize is None:
        summarize = Summarizer(model)
    ledger, facts = Ledger(), Facts()

    state = {"history": [UserStep(task)]}
    trace.emit("session_start", task=task, workspace=str(workspace),
               model=model.name, max_turns=max_turns,
               env=env.to_json() if env else None,
               memory=project_memory or None,     # text, so replay can rebuild it
               route_provider=config.ROUTE_PROVIDER or None,
               unsafe_prefix_experiment=config.UNSAFE_PREFIX_EXPERIMENT or None,
               budget=budget.to_json(), chars_per_token=CHARS_PER_TOKEN,
               estimator=ESTIMATOR,
               max_tokens=getattr(model, "max_tokens", None),
               fork_of=fork_of,
               hooks=[hook_spec_json(h) for h in hooks.specs] or None,
               hooks_sha=hooks.sha if hooks.specs else None,
               # M7. Replay rebuilds the prefix from these and TODAY's code,
               # so a reworded skill description or subagent prompt diverges
               # on `prefix`, as an edited SYSTEM always has.
               agent=agent,
               extensions=[e.to_json() for e in extensions] or None,
               tools=[s.name for s in session_specs],
               # M9: what contained this session's programs. A result measured
               # with containment and one without are different experiments.
               egress=({**box.egress_json(), "allow": sorted(egress_allow) or None}
                       if box is not None else None),
               security=security.to_json() if security is not None else None)
    # A hook config inside the workspace is never loaded -- it would be code
    # execution by cloning a repository -- and never silently ignored either.
    for rel in WORKSPACE_CONFIGS:
        if (Path(workspace) / rel).exists():
            trace.emit("hook_config_ignored", path=rel)
    for rel in WORKSPACE_SKILL_DIRS:
        if (Path(workspace) / rel).exists():
            trace.emit("skill_config_ignored", path=rel)

    stop_reason = "max_turns"
    truncated_in_a_row = 0
    rejections = 0
    refused_in_a_row = 0     # M7: tool results with error_kind "budget"
    turn = 0
    tok_in = tok_out = 0
    spec_json = [asdict(t) for t in session_specs]

    last = None              # the anchor: the previous reply's reported usage
    last_reply = 0           # ...and that reply's size as it will be re-sent
    appended: list[str] = []  # what was added to the history since that reply
    since: int | None = None  # turns since the last compaction; None = never
    n_compactions = 0
    summary_cost = 0.0

    async def do_compact(view, trigger: str, *, projected: int,
                         force_eviction: bool = False) -> dict:
        nonlocal n_compactions, summary_cost
        n_compactions += 1
        # M6: PreCompact -- "persist state that must survive". Fails open: the
        # budget binds, and compaction cannot wait on a broken hook. Its
        # context goes INTO the block, so replay serves it from the trace.
        pre = await hooks.run("PreCompact", {"trigger": trigger,
                                             "projected": projected,
                                             "ledger": ledger.render()}, turn=turn)
        extra = "\n".join(f'<hook-context name="{r.hook}">\n{r.context}\n</hook-context>'
                          for r in pre if r.context)
        state["history"], ev = await compact(
            state["history"], view, turn=turn, trigger=trigger, budget=budget,
            ledger=ledger, facts=facts, summarize=summarize,
            tools=session_specs, n=n_compactions, force_eviction=force_eviction,
            extra=extra)
        summary_cost += ev["summary_cost_usd"] or 0.0
        trace.emit("compaction", turn=turn, projected=projected,
                   budget=budget.tokens,
                   high=budget.high_water if budget.tokens else None,
                   low=budget.low_water if budget.tokens else None, **ev)
        return ev

    try:
        for turn in range(1, max_turns + 1):
            system_text = session_system
            if wrap_up and turn == max_turns and turn > 1:
                # M7: a subagent's last allowed turn. Every child that hit its
                # turn cap in the M7 probes did so mid-search and returned an
                # empty report (14 of 297). Ask for the answer while one turn
                # remains -- the move M5 made for a truncated reply.
                state["history"].append(UserStep(wrap_up))
                appended.append(wrap_up)
                trace.emit("wrap_up", turn=turn)
            if config.UNSAFE_PREFIX_EXPERIMENT:
                # The plan's deliberate experiment: a fresh timestamp ahead of
                # everything, every turn. It is injected HERE, by the caller --
                # assemble() stays pure even while being fed poison.
                system_text = (f"Current time: {datetime.datetime.now().isoformat()}"
                               f"\n\n{session_system}")
            cfg = ContextConfig(system=system_text, memory=project_memory)

            # M5 -- the trigger. Top of the turn: every result of the previous
            # turn is appended and no call is in flight, which is the only point
            # at which the history is a sequence of complete exchanges. Turn 1
            # has no anchor and nothing to compact.
            if (budget.force_turns and turn in budget.force_turns
                    and budget.enabled and last is not None):
                # The stress arm (M5): compact at a fixed turn, whatever the
                # size. The token trigger cannot force exactly one compaction on
                # a task whose fixed head is most of its peak context.
                try:
                    ev = await do_compact(assemble(state, env, cfg), "forced",
                                          projected=project(last, appended,
                                                            reply=last_reply))
                    since = 0
                except NothingToCompact:
                    pass
            if budget.tokens and last is not None:
                projected = project(last, appended, reply=last_reply)
                if (budget.enabled and projected > budget.high_water
                        and handoff_after_compactions is not None
                        and n_compactions >= handoff_after_compactions):
                    # M8. A window that would compact again is working from a
                    # summary of a summary. In a multi-shift run the loop
                    # prefers a chosen boundary -- a handoff, with verified
                    # state written for the next shift -- to another lossy
                    # rewrite (curriculum 3.1: compaction is not handoff).
                    trace.emit("handoff", turn=turn, projected=projected,
                               compactions=n_compactions)
                    stop_reason = "handoff"
                    turn -= 1                      # this turn never happened
                    break
                if budget.enabled and projected > budget.high_water:
                    try:
                        ev = await do_compact(assemble(state, env, cfg), "projected",
                                              projected=projected)
                        projected, since = ev["after_tokens"], 0
                    except NothingToCompact:
                        pass                       # the ceiling below decides
                if projected > budget.tokens:
                    # The token ceiling (curriculum 1.1). What makes the ablation
                    # arm fail honestly, instead of sending a request the budget
                    # forbids.
                    trace.emit("budget_stop", turn=turn, projected=projected,
                               budget=budget.tokens, enabled=budget.enabled)
                    stop_reason = "context_budget"
                    turn -= 1                      # this turn never happened
                    break

            assembled = assemble(state, env, cfg)
            system, history = assembled.system, list(assembled.history)
            trace.emit(
                "context_assembled", turn=turn, n_steps=len(history),
                # The stable head of the context: identical every turn until a
                # prompt or a tool description changes. M4 adds the rendered-wire
                # hash beside it, for cache breakpoints, and keeps this one --
                # hashing the neutral form is what lets a trace recorded against
                # one provider replay against another.
                prefix_sha=digest({"system": system, "tools": spec_json}),
                context_sha=digest([step_json(s) for s in history]),
            )

            # One call, one normalised Turn. Whatever the provider actually sent
            # over the wire was translated by the adapter, not by us.
            t0 = time.perf_counter()
            try:
                try:
                    reply = await model.complete(system, history, session_specs,
                                                 cache=assembled.plan)
                except ContextExceeded as exc:
                    # The provider's real window disagreed with our estimate. One
                    # emergency compaction -- eviction only, since a continuation
                    # summary would be the same oversized request -- then ONE
                    # retry. A second ContextExceeded re-raises: compaction that
                    # triggers a call that triggers compaction is an infinite
                    # loop with a bill attached.
                    for a in exc.attempts:
                        trace.emit("model_retry", turn=turn, **a)
                    trace.emit("model_error", turn=turn, kind=exc.kind,
                               error=str(exc.cause)[:300])
                    try:
                        await do_compact(assembled, "context_length",
                                         projected=project(last, appended,
                                                           reply=last_reply),
                                         force_eviction=True)
                    except NothingToCompact:
                        raise exc from None
                    since = 0
                    assembled = assemble(state, env, cfg)
                    system, history = assembled.system, list(assembled.history)
                    trace.emit(
                        "context_assembled", turn=turn, n_steps=len(history),
                        prefix_sha=digest({"system": system, "tools": spec_json}),
                        context_sha=digest([step_json(s) for s in history]))
                    reply = await model.complete(system, history, session_specs,
                                                 cache=assembled.plan)
            except ModelError as exc:
                # Record every attempt before the error leaves the session, so a
                # failed seed's trace says WHY -- the eval runner only sees the
                # exception.
                for a in exc.attempts:
                    trace.emit("model_retry", turn=turn, **a)
                trace.emit("model_error", turn=turn, kind=exc.kind,
                           error=str(exc.cause)[:300])
                raise
            latency_ms = round((time.perf_counter() - t0) * 1000)
            for a in reply.meta.get("retries", []):
                trace.emit("model_retry", turn=turn, **a)

            tok_in += reply.usage.input_tokens
            tok_out += reply.usage.output_tokens
            trace.emit(
                "model_response",
                turn=turn,
                finish_reason=reply.finish_reason,
                input_tokens=reply.usage.input_tokens,
                output_tokens=reply.usage.output_tokens,
                # M4. All additive, so by M2's rule there is no schema bump.
                cached_tokens=reply.usage.cached_tokens,
                cache_write_tokens=reply.usage.cache_write_tokens,
                cost_usd=reply.usage.cost_usd,
                served_by=reply.meta.get("served_by"),
                # M6: a fault-injection arm's scripted reply, never the model's.
                injected=reply.meta.get("injected") or None,
                resolved_model=reply.meta.get("resolved_model"),
                wire_prefix_sha=reply.meta.get("wire_prefix_sha"),
                latency_ms=latency_ms,
                # M5: 0 on the first turn after a compaction, then 1, 2...; null
                # before any. Curriculum 1.4's "flag post-compaction turns", so
                # any metric splits into before/after without re-deriving where
                # the boundaries were.
                since_compaction=since,
                text=reply.text,
                # The calls belong to the response, not only to their execution.
                # A call that is never executed -- M3 denies it -- still happened.
                tool_calls=[call_json(c) for c in reply.tool_calls],
            )

            state["history"].append(AssistantStep(reply))
            if reply.usage.input_tokens:
                last, last_reply, appended = reply.usage, reply_size(reply), []
            else:
                # No reported size: a reply that was never sent (M6's fault
                # injection), or a provider that omits usage. Anchoring on 0 would
                # project the next request as nearly empty and delay a compaction
                # the budget needs. Keep the last real anchor; count this reply
                # as new content on top of it.
                appended.append(reply.text + "".join(c.raw_args for c in reply.tool_calls))
            if since is not None:
                since += 1

            if not reply.tool_calls:
                if reply.finish_reason == "length":
                    # M5, found by G4's oracle arm: a reply cut off at max_tokens
                    # with no tool call is NOT a finished session. Four of five
                    # seeds spent the whole 4,096-token allowance reasoning over
                    # a 30k-token file, returned nothing, and were scored as
                    # end_turn with zero edits. Say what happened and ask for one
                    # step; twice in a row, stop and say why.
                    truncated_in_a_row += 1
                    trace.emit("reply_truncated", turn=turn,
                               output_tokens=reply.usage.output_tokens,
                               text_chars=len(reply.text),
                               in_a_row=truncated_in_a_row)
                    if truncated_in_a_row > MAX_TRUNCATED:
                        stop_reason = "output_limit"
                        break
                    state["history"].append(UserStep(TRUNCATED_NUDGE))
                    appended.append(TRUNCATED_NUDGE)
                    continue
                # M6 -- the Stop gate. A reply with no tool calls is a CLAIM that
                # the task is done; a Stop hook checks it. Placed after M5's
                # length branch on purpose: a truncated empty reply is not an
                # attempt to stop, and must not spend a rejection.
                block = await hooks.stop(turn, reply.text, rejections)
                if block is not None:
                    if rejections >= MAX_STOP_REJECTIONS:
                        trace.emit("stop_rejected", turn=turn, rejections=rejections,
                                   hook=block.hook, reason=block.reason)
                        stop_reason = "stop_rejected"
                        break
                    rejections += 1
                    msg = rejection_message(block, rejections, MAX_STOP_REJECTIONS)
                    trace.emit("stop_rejection", turn=turn, n=rejections,
                               hook=block.hook, reason=block.reason,
                               message_sha=digest(msg))
                    ledger.observe_stop(turn, block)   # survives compaction
                    state["history"].append(UserStep(msg))
                    appended.append(msg)               # M5's projection counts it
                    continue
                stop_reason = "end_turn"
                break
            truncated_in_a_row = 0

            # M7 fix: the room ALL of this turn's results may fill, decided
            # before any is appended. clamp() bounds one result; six parallel
            # reads under it each still outgrew G4's whole budget together,
            # and the compaction that followed had to keep them whole.
            room = turn_room(state["history"], assembled, budget, session_specs,
                             projected=project(last, appended, reply=last_reply),
                             reply=reply_size(reply),
                             compact_next=(turn + 1) in budget.force_turns)
            # M9: each result is shown inside the boundary's wrapper, whose
            # tokens come out of the same room -- or a fitted turn overflows by
            # exactly that much (test_compact's M7 case caught it).
            wrap_cost = (estimate(boundary.mark("", security.nonce)) + 1
                         if security is not None and security.nonce else 0)
            fitter = (TurnClamp(*room, len(reply.tool_calls), overhead=wrap_cost)
                      if room else None)
            for call in reply.tool_calls:
                trace.emit("tool_call_start", turn=turn, id=call.id,
                           tool=call.name, args=call.args, raw_args=call.raw_args)
                t1 = time.perf_counter()
                if call.args is None:
                    # The adapter could not parse the arguments. Hand the failure
                    # back as tool output so the model can retry, rather than
                    # killing the turn.
                    result = ToolResult(
                        output=("Error: arguments were not valid JSON. Re-issue "
                                "the call with a valid JSON object. Got: "
                                f"{call.raw_args[:200]}"),
                        ok=False, error_kind="bad_args")
                else:
                    result = await tool_runner(call, workspace)
                # M8: shown as the trace will hold it -- secrets and this
                # machine's identity replaced -- or the hashes replay
                # recomputes from the recording would not match. Here, not in
                # the runner stack: every runner (subagent, initializer)
                # passes through, and replay's sink leaves its input alone.
                result = replace(result, output=trace.as_recorded(result.output))
                # M5: the protected evidence, kept as it happens -- from the
                # ToolResult, so it never depends on a summary getting it right.
                ledger.observe(turn, call, result)
                seen = clamp(result.output, budget)
                if fitter is not None:
                    seen = fitter.fit(call, result.output if seen is None else seen) or seen
                # Facts claim the lines the model was SHOWN: a turn-clamped
                # read must not be recorded as covering its whole window.
                facts.observe(turn, call,
                              result if seen is None else replace(result, output=seen))
                trace.emit("tool_call_end", turn=turn, id=call.id,
                           output_chars=len(result.output), output=result.output,
                           ok=result.ok, error_kind=result.error_kind,
                           exit_code=result.exit_code,
                           # Records that the MODEL saw a shortened result. The
                           # trace itself is never lossy -- the full text goes to
                           # a blob. Conflating those two is how you lose the
                           # ability to explain what the agent reacted to.
                           truncated=result.truncated or seen is not None,
                           changed=result.changed,
                           output_sha=digest(result.output),
                           ms=round((time.perf_counter() - t1) * 1000))
                seen = result.output if seen is None else seen
                # M9: what tainted the session, and the run's own files.
                if taint_state is not None:
                    taint_state.observe(call.name, call.args, result.ok)
                # M9: data reaches the model inside the session's wrapper;
                # harness text (a refusal, a block) stays outside it. The trace
                # above holds the raw output; replay re-wraps with the nonce.
                if boundary.should_mark(security, result.error_kind):
                    if boundary.spoof_suspected(seen):
                        trace.emit("spoof_suspected", turn=turn, id=call.id)
                    seen = boundary.mark(seen, security.nonce)
                state["history"].append(ToolStep(call.id, call.name, seen))
                appended.append(seen)
                refused_in_a_row = (refused_in_a_row + 1
                                    if result.error_kind == "budget" else 0)
            if fitter is not None and fitter.cut:
                trace.emit("turn_clamp", turn=turn, **fitter.to_json())
            if refused_in_a_row >= MAX_BUDGET_REFUSALS:
                # M7. A spawn cap that only returns an error is a trap, not a
                # budget: the capped audit arm called a refused search 81
                # times until max_turns. Three refusals in a row end it.
                trace.emit("tool_budget_stop", turn=turn, refusals=refused_in_a_row)
                stop_reason = "tool_budget"
                break
    except asyncio.CancelledError:
        # M7. The caller gave up: a parent cancelled this subagent, a budget
        # or the operator stopped the run. The trace still ends, or this
        # session's tokens and cost vanish from every rollup (section 17).
        trace.emit("session_end", stop_reason="cancelled", turns=turn,
                   input_tokens=tok_in, output_tokens=tok_out,
                   compactions=n_compactions, stop_rejections=rejections)
        if proxy is not None:
            await proxy.close()
        raise

    if taint_state is not None:
        taint_state.prov.save(workspace)     # M9: survives windows (M8's .hx/)
    trace.emit("session_end", stop_reason=stop_reason, turns=turn,
               input_tokens=tok_in, output_tokens=tok_out,
               compactions=n_compactions, stop_rejections=rejections)
    # Observe-only, fail-open: the session is already over.
    await hooks.run("SessionEnd", {"stop_reason": stop_reason, "turns": turn})
    if proxy is not None:
        await proxy.close()
    # M9: the final reply, as an interface may RENDER it. Images to hosts off
    # the allowlist are defused, secrets redacted. History keeps what the model
    # said (replay compares against it); callers that show the reply use this.
    final = next((s.turn.text for s in reversed(state["history"])
                  if isinstance(s, AssistantStep) and s.turn.text), "")
    reply = final
    if box is not None and box.egress != "off":
        reply, hits = egress.scrub_reply(final, egress_allow, egress.Secrets(workspace))
        if hits:
            trace.emit("reply_scrubbed", images=sum(h != "secret" for h in hits),
                       secrets="secret" in hits,
                       hosts=sorted({egress.host_port(h) for h in hits if h != "secret"}))
    return {
        "stop_reason": stop_reason,
        "turns": turn,
        "input_tokens": tok_in,
        "output_tokens": tok_out,
        "compactions": n_compactions,
        "stop_rejections": rejections,
        "summary_cost_usd": round(summary_cost, 6),
        "history": state["history"],
        "reply": reply,
        "session": trace.session_id,
        "trace": str(trace.path),
    }
