"""M11 -- one stream for the trace and the screen (spec SES-2, principle PR-2).

Every event a session RECORDS is also PUBLISHED, from the same emit() call,
after the same redaction, after the line is on disk. A renderer therefore
cannot show what the trace does not hold, and a subscriber never sees an event
a crash could still take back.

Display-only events (M14's text deltas, a spinner's tick) are published and
never written. KINDS says which is which; evals/test_events.py fails on any
emitted type it does not know, and on any registered kind nothing emits.

Book: 1.8 (the observability plane: one typed event stream).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    recorded: bool                       # written to the trace, or display-only
    required: tuple[str, ...] = ()       # fields every instance must carry
    since: str = ""                      # the milestone that introduced it


KINDS: dict[str, Kind] = {
    # session
    "session_start": Kind(True, ("task", "workspace", "model", "max_turns"), "M0"),
    "session_end": Kind(True, ("stop_reason", "turns"), "M0"),
    "session_resumed": Kind(True, ("exchange", "turn", "model", "harness",
                                   "replay_ms", "torn_tail_bytes"), "M11"),
    "hook_config_ignored": Kind(True, ("path",), "M6"),
    "skill_config_ignored": Kind(True, ("path",), "M7"),
    # exchange
    "exchange_start": Kind(True, ("exchange",), "M11"),
    "exchange_end": Kind(True, ("exchange", "stop_reason", "rounds", "turn",
                                "input_tokens", "output_tokens", "reply_sha"), "M11"),
    "interrupted": Kind(True, ("exchange", "turn", "at", "repaired", "why"), "M11"),
    "reply_scrubbed": Kind(True, (), "M9"),
    # round
    "context_assembled": Kind(True, ("turn", "prefix_sha", "context_sha"), "M1"),
    "model_response": Kind(True, ("turn", "finish_reason", "input_tokens",
                                  "output_tokens", "tool_calls"), "M0"),
    "model_retry": Kind(True, ("turn",), "M1"),
    "model_error": Kind(True, ("turn", "kind"), "M1"),
    "reply_truncated": Kind(True, ("turn",), "M5"),
    "wrap_up": Kind(True, ("turn",), "M7"),
    "turn_clamp": Kind(True, ("turn",), "M7"),
    # tools
    "tool_call_start": Kind(True, ("turn", "id", "tool"), "M0"),
    "tool_call_end": Kind(True, ("turn", "id", "ok", "output_chars"), "M0"),
    "tool_budget_stop": Kind(True, ("turn",), "M7"),
    "policy_decision": Kind(True, ("outcome",), "M3"),
    "permissions_loaded": Kind(True, ("mode", "trust", "layers"), "M13"),
    "rule_learned": Kind(True, ("rule", "scope"), "M13"),
    "permission_request": Kind(False, ("id", "tool"), "M13"),
    "egress": Kind(True, (), "M9"),
    "spoof_suspected": Kind(True, ("turn", "id"), "M9"),
    "diff_audit": Kind(True, (), "M9"),
    # context
    "compaction": Kind(True, ("turn", "trigger", "strategy", "dropped_sha",
                              "block_sha"), "M5"),
    "budget_stop": Kind(True, ("turn",), "M5"),
    "cost_stop": Kind(True, ("turn", "cost_usd", "max_cost_usd"), "M12"),
    "handoff": Kind(True, ("turn",), "M8"),
    # hooks and extensions
    "hook_fired": Kind(True, ("event", "hook", "decision"), "M6"),
    "stop_rejection": Kind(True, ("turn", "n", "hook"), "M6"),
    "stop_rejected": Kind(True, ("turn", "hook"), "M6"),
    "skill_loaded": Kind(True, ("name",), "M7"),
    "subagent_spawn": Kind(True, ("agent", "child"), "M7"),
    "subagent_return": Kind(True, ("agent", "child"), "M7"),
    # M8 run traces
    "run_start": Kind(True, (), "M8"),
    "run_end": Kind(True, (), "M8"),
    "plan": Kind(True, (), "M8"),
    "init_end": Kind(True, (), "M8"),
    "shift_start": Kind(True, (), "M8"),
    "shift_end": Kind(True, (), "M8"),
    "shift_error": Kind(True, (), "M8"),
    "shift_recovered": Kind(True, (), "M8"),
    "feature_done": Kind(True, (), "M8"),
    "feature_regressed": Kind(True, (), "M8"),
    "verdict": Kind(True, (), "M8"),
    # the eval runner, through append_event()
    "canary": Kind(True, (), "M9"),
    "grade": Kind(True, (), "M1"),
    # display-only (M14): previews, published and never written (rule S1)
    "assistant_delta": Kind(False, ("turn", "text"), "M14"),
    "tool_progress": Kind(False, ("turn", "index", "id", "name", "chars"), "M14"),
    "model_retrying": Kind(False, ("turn", "attempt", "kind"), "M14"),
    # M15: the interactive prompt (walkthrough section 20)
    "user_steer": Kind(True, ("exchange", "turn", "text"), "M15"),
    "mode_changed": Kind(True, ("old", "new", "why"), "M15"),
    "egress_learned": Kind(True, ("host", "port"), "M15"),
    # display-only (M15): the queue's state, acknowledging the person's input
    "steer_queued": Kind(False, ("n", "text"), "M15"),
    "steer_returned": Kind(False, ("texts",), "M15"),
    # M16: a /model switch, recorded where it acted (walkthrough section 15)
    "model_switch": Kind(True, ("old", "new", "after_exchange", "budget"), "M16"),
    # M17: a rewind, recorded after the exchange it followed; replay applies it
    # there, and the turns after a conversation rewind are a new branch
    # (walkthrough sections 10-13). A name (SES-8). A fork's own first event.
    "rewind": Kind(True, ("after_exchange", "to_exchange", "mode"), "M17"),
    "session_renamed": Kind(True, ("name",), "M17"),
    "session_forked": Kind(True, ("session", "parent_sha256", "events_sha256"), "M17"),
    # M18: a person's answer to exit_plan (approved, rejected, or nobody there),
    # and to ask_user. The plan itself is the call's argument; the answer the
    # model reads is the tool result (walkthrough sections 09, 13).
    "plan_decided": Kind(True, ("outcome", "answered", "chars"), "M18"),
    "question_answered": Kind(True, ("choice", "chars", "answered"), "M18"),
    # M19: memory below the workspace, delivered with a tool result (CTX-2);
    # a resumed session's project skill that changed since it was recorded;
    # a hook's systemMessage and a blocked prompt, shown to the person only.
    "memory_loaded": Kind(True, ("turn", "call_id", "path", "sha"), "M19"),
    "extension_changed": Kind(True, ("kind", "name"), "M19"),
    "hook_message": Kind(False, ("hook", "text"), "M19"),
    "prompt_blocked": Kind(False, ("hook", "reason"), "M19"),
    # M20: background work. task_end is WHEN (the wall clock's, never compared);
    # task_notice is WHERE its notice entered (compared, served by replay).
    # agent_progress: a child's turn and tool, for the screen only.
    "task_start": Kind(True, ("id", "kind", "what", "call_id"), "M20"),
    "task_end": Kind(True, ("id", "status"), "M20"),
    "task_notice": Kind(True, ("exchange", "turn", "id", "status"), "M20"),
    "agent_progress": Kind(False, ("call_id", "agent"), "M20"),
    # M21: an MCP server's life (started, failed, restarted, exited, closed:
    # WHEN, never compared), a notification hx did not ask for, a server's
    # progress for the screen only, and one web_fetch (the page's text as a
    # blob, the answer's cost; replay serves the recorded answer).
    "mcp_server": Kind(True, ("name", "status"), "M21"),
    "mcp_notice": Kind(True, ("server", "method"), "M21"),
    "mcp_progress": Kind(False, ("server",), "M21"),
    "web_fetch": Kind(True, ("call_id", "url", "status"), "M21"),
    # M22: the warm container's shell died and was started again; or the
    # warm path could not serve and the session uses a container per
    # command from here on (never the host). WHEN, never compared.
    "sandbox_shell_restarted": Kind(True, ("reason", "restarts"), "M22"),
    "sandbox_fallback": Kind(True, ("reason", "to"), "M22"),
}


class Subscription:
    """An async iterator over one subscriber's events. Ends when the session
    closes. The queue is unbounded on purpose: the agent never waits for a
    screen. M14 decides whether display-only kinds may be dropped under
    pressure; recorded kinds never may."""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self) -> dict:
        rec = await self.q.get()
        if rec is None:
            raise StopAsyncIteration
        return rec


class Events:
    def __init__(self):
        self._subs: list[Subscription] = []
        self._closed = False

    def subscribe(self) -> Subscription:
        s = Subscription()
        if self._closed:
            s.q.put_nowait(None)
        self._subs.append(s)
        return s

    def publish(self, rec: dict) -> None:
        # put_nowait: the agent loop never waits for a slow renderer.
        for s in self._subs:
            s.q.put_nowait(rec)

    def display(self, type: str, **fields) -> None:
        if KINDS[type].recorded:
            raise ValueError(f"{type} is a recorded kind: emit it through the trace")
        self.publish({"type": type, "display": True, **fields})

    def close(self) -> None:
        self._closed = True
        for s in self._subs:
            s.q.put_nowait(None)

    def reopen(self) -> None:
        """A resumed session publishes again (section 17)."""
        self._closed = False
