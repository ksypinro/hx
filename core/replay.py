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

from .context import Env
from .loop import MAX_TURNS, run_session
from .protocol import AssistantStep, ToolCall, Turn, Usage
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
    kind: str            # prefix | prefix_unstable | tool_call | extra_call | extra_turn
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
        i = sum(isinstance(s, AssistantStep) for s in history)
        if i >= len(self.turns):
            raise OverranRecording(len(self.turns))
        return self.turns[i]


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

    @property
    def ok(self) -> bool:
        return not self.divergences

    def report(self) -> str:
        if self.ok:
            return (f"{self.session}  {self.turns} turns, {self.calls} calls  "
                    f"identical  (recorded by {self.harness})")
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
                          max_turns=start.get("max_turns", MAX_TURNS))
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
    if overran:
        div.append(Divergence(overran.n + 1, "extra_turn",
                              f"{overran.n} turns recorded",
                              "the loop asked for another"))

    return ReplayResult(session=session.id,
                        harness=session.header.get("harness", "unknown"),
                        turns=len(model.turns), calls=len(stub.expect),
                        divergences=div)
