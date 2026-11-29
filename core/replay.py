"""Re-run a recorded session with the model stubbed by the recording.

Replay holds the model's output fixed and re-executes everything else --
context assembly, the loop's state machine, the dispatch path. If the harness
still produces the same tool calls in the same order, whatever you changed
was behaviour-preserving. If it does not, the first divergence names the turn
and shows both sides.

Replay deliberately does NOT run tools for real, and the reasons are worth
keeping in mind because the alternative looks more rigorous:

  Safety.    It must be safe to replay any trace, including one full of
             destructive commands, on a machine with no sandbox until M3.
  Soundness. The next model response is forced from the recording anyway.
             If tool output were allowed to differ, that difference could not
             propagate -- it would vanish silently instead of failing loudly,
             which is the worst possible behaviour for a check.

So replay tests the harness, and the Gym tests the tools. Keeping those two
jobs separate is what makes each of them cheap.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .compact import Budget, Summary
from .boundary import Security
from ext.hooks import BLOCK, HookResult, spec_from_json
from .context import Env
from .loop import MAX_TURNS, run_session
from .protocol import ToolCall, Turn, Usage, turn_index
from .tools import ToolResult
from .trace import MemoryTrace, Session, read

WS = "<ws>"


class OverranRecording(Exception):
    """The loop asked for turn N+1 of an N-turn recording.

    Raised rather than returned, because it is not an error in replay -- it
    is a finding. The harness now takes more turns than it did.
    """

    def __init__(self, n: int):
        super().__init__(f"recording has {n} model responses; the loop wanted more")
        self.n = n


@dataclass(frozen=True)
class Divergence:
    turn: int
    kind: str            # prefix | prefix_unstable | tool_call | extra_call
                         # | extra_turn | compaction (M5) | hook | stop (M6)
                         # | skill | child (M7)
    recorded: str
    replayed: str

    def __str__(self) -> str:
        return (f"turn {self.turn}  {self.kind}\n"
                f"    recorded: {self.recorded}\n"
                f"    replayed: {self.replayed}")


def canonical(name: str, args, ws: str) -> str:
    """What "byte-identical" actually means.

    Two things are normalised away because they legitimately differ between
    runs and are not the harness's behaviour: the workspace path, which is a
    fresh temp directory every run, and dict key order, which is an artefact
    of JSON parsing. Everything else is compared literally.

    Resist widening this. Every normalisation added here is a class of bug
    replay can no longer see.
    """
    blob = json.dumps(args, sort_keys=True, ensure_ascii=False)
    line = f"{name} {blob}"
    # Guard the empty workspace: str.replace("", WS) splices the marker
    # between every character, which turns a readable call into confetti.
    return line.replace(ws, WS) if ws else line


class RecordedModel:
    """A ModelClient whose answers come out of a trace.

    It picks its turn by counting AssistantSteps in the history it is handed,
    never from a counter on self -- the same rule the fake model follows, and
    for the same reason: one instance has to be replayable more than once.
    """

    def __init__(self, session: Session):
        self.name = session.header.get("model", "recorded")
        self.turns = [self._turn(session, e)
                      for e in session.of("model_response")]

    @staticmethod
    def _turn(s: Session, e: dict) -> Turn:
        calls = tuple(
            ToolCall(id=c["id"], name=c["name"], args=c["args"],
                     raw_args=c.get("raw_args", ""))
            for c in e.get("tool_calls", []))
        return Turn(text=s.text(e.get("text", "")), tool_calls=calls,
                    finish_reason=e.get("finish_reason", "stop"),
                    usage=Usage(e.get("input_tokens", 0),
                                e.get("output_tokens", 0)))

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        # M5: by turn, not by AssistantStep count -- a compaction folds
        # turns away, and counting would rewind the script.
        i = turn_index(history)
        if i >= len(self.turns):
            raise OverranRecording(len(self.turns))
        return self.turns[i]


class RecordedSummarizer:
    """Serves each compaction's summary from the trace.

    Picks the event by the turn the loop is on -- never by a counter on
    self -- so one instance is replayable twice, M1's rule. Compaction runs
    at the top of turn N, before turn N's call, so the history it is handed
    represents N-1 turns.
    """

    def __init__(self, session: Session):
        self.by_turn = {e["turn"]: e for e in session.of("compaction")}
        self.session = session
        self.unexpected: list[int] = []

    async def __call__(self, system, history, tools, cache, *, keep: int) -> Summary:
        turn = turn_index(history) + 1
        e = self.by_turn.get(turn)
        if e is None:
            # Replay compacted where the recording did not. Never a live
            # call: fall back to the deterministic digest, and let the
            # compaction comparison report it.
            self.unexpected.append(turn)
            return Summary("", ok=False, reason="replay_unexpected")
        text = self.session.text(e.get("summary") or "")
        return Summary(text, ok=e["strategy"] == "summary",
                       reason=e.get("fallback_reason") or "",
                       finish=e.get("summary_finish") or "",
                       usage=Usage(e.get("summary_input_tokens") or 0,
                                   e.get("summary_tokens") or 0,
                                   e.get("summary_cached_tokens") or 0,
                                   cost_usd=e.get("summary_cost_usd")))


def compare_compactions(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M5's divergence kind. Three things must match: the turns at which
    compaction happened; at each, dropped_sha (the cut landed in the same
    place); and at each, block_sha (the ledger and harness facts rebuilt
    byte-identically). The third closes a blind spot: replay forces the
    model's answers, so a change to what the model only SEES never changes a
    tool call, and M1's comparison would pass it."""
    out = []
    rec = {e["turn"]: e for e in recorded}
    new = {e["turn"]: e for e in replayed}
    if sorted(rec) != sorted(new):
        t = min(set(rec) ^ set(new))
        out.append(Divergence(t, "compaction",
                              f"compacted at turns {sorted(rec)}",
                              f"compacted at turns {sorted(new)}"))
        return out
    for t in sorted(rec):
        for k in ("dropped_sha", "block_sha", "strategy"):
            if rec[t].get(k) != new[t].get(k):
                out.append(Divergence(t, "compaction",
                                      f"{k}={rec[t].get(k)}",
                                      f"{k}={new[t].get(k)}"))
                break
    return out


class RecordedHooks:
    """M6. Answers the LOOP hooks from the trace and runs nothing -- replay
    must be safe whatever a trace contains, and a hook is code (a test
    runner, a formatter) just as a tool is.

    Tool hooks never reach it: replay's StubTools replaces the whole runner
    stack, and a block, a modified call or a PostToolUse note is already
    inside the recorded tool result. Loop hooks change control flow (Stop)
    or the compacted block (PreCompact), so they are served here, keyed by
    turn: stateless, like every recorded double since M1.
    """

    def __init__(self, session: Session):
        start = session.of("session_start")[0]
        self.session = session            # long reasons are stored as blobs
        self.specs = [spec_from_json(d) for d in start.get("hooks") or []]
        self.sha = start.get("hooks_sha")
        # The SCRUBBED reason the agent was shown, from the loop's own events.
        self.blocks = {e["turn"]: e for e in session.of("stop_rejection", "stop_rejected")}
        self.fired: dict[tuple[str, int], list[dict]] = {}
        for e in session.of("hook_fired"):
            self.fired.setdefault((e["event"], e.get("turn")), []).append(e)

    def has(self, event: str) -> bool:
        return any(s.event == event for s in self.specs)

    async def stop(self, turn, last_message, rejections):
        e = self.blocks.get(turn)
        text = self.session.text
        return HookResult(e["hook"], BLOCK, text(e.get("reason"))) if e else None

    async def run(self, event, payload, *, tool=None, call_id=None, turn=None):
        text = self.session.text
        return [HookResult(e["hook"], e["decision"], text(e.get("reason")),
                           text(e.get("context")))
                for e in self.fired.get((event, turn), [])]


def compare_stops(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """A rejection must happen at the same turn and say the same thing.
    message_sha covers what the MODEL was shown, which no tool call reveals
    -- the blind spot block_sha closed for compaction at M5."""
    rec = [(e["turn"], e.get("message_sha")) for e in recorded]
    new = [(e["turn"], e.get("message_sha")) for e in replayed]
    if rec == new:
        return []
    i = next((k for k in range(min(len(rec), len(new))) if rec[k] != new[k]),
             min(len(rec), len(new)))
    turn = (rec[i] if i < len(rec) else new[i])[0]
    return [Divergence(turn, "hook", f"stop rejections {rec[i:i + 2]}",
                       f"stop rejections {new[i:i + 2]}")]


class StubTools:
    """Feeds recorded output back. Every lookup is also an assertion."""

    def __init__(self, session: Session, ws: str):
        self.ws = ws
        self.expect = [(e["turn"], e["id"],
                        canonical(e["tool"], e.get("args"), ws))
                       for e in session.of("tool_call_start")]
        self.output = {e["id"]: session.text(e.get("output", ""))
                       for e in session.of("tool_call_end")}
        self.ends = {e["id"]: e for e in session.of("tool_call_end")}
        self.i = 0
        self.divergences: list[Divergence] = []

    def _result(self, cid: str, output: str | None = None) -> ToolResult:
        """Rebuild the recorded ToolResult.

        Every field was recorded, so a replayed result is indistinguishable
        from a live one as far as the loop can tell. That is the whole basis
        of replay: only the two non-deterministic ends are swapped out, and
        this is one of them.
        """
        e = self.ends.get(cid, {})
        return ToolResult(
            output=self.output.get(cid, "") if output is None else output,
            ok=e.get("ok", True), error_kind=e.get("error_kind"),
            exit_code=e.get("exit_code"), truncated=e.get("truncated", False),
            changed=e.get("changed", False))

    async def __call__(self, call: ToolCall, cwd: Path) -> ToolResult:
        got = canonical(call.name, call.args, self.ws)
        if self.i >= len(self.expect):
            self.divergences.append(Divergence(
                -1, "extra_call", "(recording ended)", got))
            return ToolResult(output="REPLAY: no recorded output for this call",
                              ok=False, error_kind="replay_overrun")
        turn, cid, want = self.expect[self.i]
        self.i += 1
        if got != want:
            self.divergences.append(Divergence(turn, "tool_call", want, got))
        # Return the recorded result even on a mismatch: one divergence should
        # not cascade into a hundred meaningless ones.
        return self._result(cid)


@dataclass
class ReplayResult:
    session: str
    harness: str
    turns: int
    calls: int
    divergences: list[Divergence] = field(default_factory=list)
    children: list["ReplayResult"] = field(default_factory=list)   # M7

    @property
    def ok(self) -> bool:
        return not self.divergences and all(c.ok for c in self.children)

    def report(self) -> str:
        kids = (f", {len(self.children)} subagent(s) replayed"
                if self.children else "")
        if self.ok:
            return (f"{self.session}  {self.turns} turns, {self.calls} calls{kids}  "
                    f"identical  (recorded by {self.harness})")
        if not self.divergences:
            bad = next(c for c in self.children if not c.ok)
            return (f"{self.session}  DIVERGED in subagent {bad.session}\n"
                    + bad.report())
        first, rest = self.divergences[0], self.divergences[1:]
        out = [f"{self.session}  DIVERGED  (recorded by {self.harness})",
               str(first)]
        if rest:
            out.append(f"    + {len(rest)} downstream divergence(s); "
                       "fix the first and re-run")
        return "\n".join(out)


async def replay(path: str | Path) -> ReplayResult:
    session = read(path)
    start = session.of("session_start")[0]
    ws = start["workspace"]
    # The workspace is long gone -- a temp dir from a previous run. It is
    # passed for fidelity and never opened, because nothing executes.
    task = session.text(start["task"])

    model = RecordedModel(session)
    stub = StubTools(session, ws)
    sink = MemoryTrace(f"replay-{session.id}")
    summ = RecordedSummarizer(session)

    # M7. The configuration the session ran under, rebuilt from the record
    # and TODAY's code: extensions (skills listing, subagent tool) and, for a
    # child session, its agent's own system prompt, tools and wrap-up.
    from ext import rebuild
    extensions = tuple(rebuild(d) for d in start.get("extensions") or [])
    agent_kw = agent_config(start["agent"]) if start.get("agent") else {}
    # M10: the prompt and tool words the session RAN with, from
    # evolve/archive/, not today's components -- an accepted edit must not
    # make every older fixture diverge on its prefix. Agent sessions bring
    # their own system prompt; their core tools' words still come from the
    # archive.
    from .components import archived_specs, replay_config
    rec = start.get("components")
    base = replay_config(rec)                    # the base prompt and core tools, as recorded
    if agent_kw.get("specs") is not None:
        agent_kw = {**agent_kw, "specs": archived_specs(rec, agent_kw["specs"])}
    # An agent that brings no prompt or tools of its own (M8's coder) runs the
    # base ones, so it gets the recorded base ones.
    agent_kw = {**{k: v for k, v in base.items() if k not in agent_kw}, **agent_kw}

    overran = None
    try:
        await run_session(task, Path(ws), model, sink, tool_runner=stub,
                          # The RECORDED env and memory, never today's: a
                          # replay that rebuilds the opening message with
                          # today's date has quietly stopped being a replay.
                          # Pre-M4 traces have neither, and get neither.
                          env=Env.from_json(start.get("env")),
                          project_memory=session.text(start.get("memory")) or "",
                          # The cap the session was recorded under, not
                          # today's default -- see run_session.
                          max_turns=start.get("max_turns", MAX_TURNS),
                          # M5: the RECORDED budget. A pre-M5 trace has none,
                          # never compacted, and replays unbounded.
                          budget=Budget.from_json(start.get("budget")),
                          summarize=summ,
                          # M6: the RECORDED hook decisions; nothing runs.
                          hooks=RecordedHooks(session),
                          # M9: the RECORDED boundary -- the same nonce, so the
                          # same bytes; None for pre-M9 traces, which had none.
                          security=Security.from_json(start.get("security")),
                          extensions=extensions, **agent_kw)
    except OverranRecording as exc:
        overran = exc

    div = list(stub.divergences)

    # The prefix hash is the cheap half of the check, and it fires before a
    # single tool call has differed: it catches an edited system prompt or a
    # reworded tool description -- changes that WILL alter behaviour but might
    # not on this particular recording.
    rec = {e["prefix_sha"] for e in session.of("context_assembled")}
    new = {e["prefix_sha"] for e in sink.events
           if e["type"] == "context_assembled"}
    if rec != new:
        div.insert(0, Divergence(1, "prefix", " ".join(sorted(rec)),
                                 " ".join(sorted(new))))
    if len(rec) > 1:
        div.append(Divergence(1, "prefix_unstable",
                              "one hash for the whole session",
                              f"{len(rec)} distinct hashes"))
    div += compare_compactions(
        session.of("compaction"),
        [e for e in sink.events if e["type"] == "compaction"])
    div += compare_stops(
        session.of("stop_rejection"),
        [e for e in sink.events if e["type"] == "stop_rejection"])
    rec_end = (session.of("session_end") or [{}])[0]
    new_end = next((e for e in sink.events if e["type"] == "session_end"), None)
    if (not overran and new_end is not None and rec_end
            and rec_end.get("stop_reason") != new_end.get("stop_reason")):
        div.append(Divergence(new_end.get("turns", -1), "stop",
                              f"stop_reason={rec_end.get('stop_reason')}",
                              f"stop_reason={new_end.get('stop_reason')}"))
    div += compare_skills(session)
    if overran:
        div.append(Divergence(overran.n + 1, "extra_turn",
                              f"{overran.n} turns recorded",
                              "the loop asked for another"))

    # M7. A subagent call replays from its recorded report, like any tool;
    # the child is a session of its own, and replays as one when its trace
    # sits beside the parent's.
    children = []
    for e in session.of("subagent_return"):
        p = Path(path).parent / f"{e['child']}.jsonl"
        if p.exists():
            children.append(await replay(p))
        else:
            div.append(Divergence(-1, "child", f"subagent trace {e['child']}",
                                  "missing: copy it beside the parent"))

    return ReplayResult(session=session.id,
                        harness=session.header.get("harness", "unknown"),
                        turns=len(model.turns), calls=len(stub.expect),
                        divergences=div, children=children)


def agent_config(name: str) -> dict:
    """The run_session arguments a named agent runs with -- rebuilt from
    TODAY's code, so an edited prompt diverges on `prefix`. M7: subagents.
    M8: the initializer (its own prompt and tools) and the coder shift (the
    base prompt, plus a wrap-up turn and the handoff rule)."""
    from ext.subagent import AGENTS, WRAP_UP
    if name in AGENTS:
        spec = AGENTS[name]
        return dict(system=spec.system, specs=list(spec.tools), agent=name, wrap_up=WRAP_UP)
    from workflows import coder, init
    if name == "initializer":
        return dict(system=init.INIT_SYSTEM, specs=list(init.INIT_TOOLS), agent=name)
    if name == "coder":
        return dict(agent=name, wrap_up=coder.WRAP_UP,
                    handoff_after_compactions=coder.HANDOFF_AFTER_COMPACTIONS)
    raise KeyError(f"no agent named {name!r}")


def compare_skills(session: Session) -> list[Divergence]:
    """A loaded skill's body is not in the prefix: editing it changes what
    the agent read and no hash notices. Compare what was loaded with what is
    on disk today."""
    from ext.skills import OPERATOR_DIR, discover
    loaded = session.of("skill_loaded")
    if not loaded:
        return []
    now = {s.name: s.sha for s in discover([OPERATOR_DIR])}
    out, seen = [], set()
    for e in loaded:
        if e["name"] in seen:
            continue
        seen.add(e["name"])
        if now.get(e["name"]) != e.get("sha"):
            out.append(Divergence(e.get("turn", -1) if "turn" in e else -1, "skill",
                                  f"{e['name']} sha={e.get('sha')}",
                                  f"{e['name']} sha={now.get(e['name'], 'missing')}"))
    return out
