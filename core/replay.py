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

M11: a session is many exchanges. rebuild() drives a Session through every
recorded exchange with the recorded doubles; replay() compares what came out,
and Session.resume() goes live on what came out. One driver, so resume can
never rebuild differently from the way replay checks. An interrupt is data
(invariant I6): the doubles raise ReplayInterrupt exactly where the recording
was interrupted, and the session repairs through its live code path.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .compact import Budget, Summary
from .boundary import Security
from ext.hooks import BLOCK, HookResult, spec_from_json
from .context import Env
from .loop import MAX_TURNS
from .model import ModelError
from .protocol import ToolCall, Turn, Usage, turn_index
from .tools import ToolResult
from .trace import MemoryTrace, Recording, read

WS = "<ws>"


class ReplayInterrupt(Exception):
    """M11. Raised by a recorded double at the exact point the recording was
    interrupted. Session catches it beside CancelledError and treats it as its
    own interrupt -- so replay exercises the live repair path, not a copy."""

    def __init__(self, event: dict):
        super().__init__(f"interrupted at {event['at']}, turn {event['turn']}")
        self.event = event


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
                         # | skill | child (M7) | exchange | interrupt (M11)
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


# ---------- M17: a trace that went backwards (walkthrough section 10) -----------

CONVERSATION_MODES = ("both", "conversation")


def starts_branch(e: dict) -> bool:
    """A rewind that moved the conversation. A code-only rewind leaves the
    conversation where it was, so the turns after it continue the same path."""
    return e.get("type") == "rewind" and e.get("mode") in CONVERSATION_MODES


def branched_events(events) -> list[tuple[int, dict]]:
    """Each event with its branch: the number of conversation rewinds before it
    in the file (R6). The ONLY place hx counts rewinds. A turn is a position in
    the conversation, and after a rewind positions repeat; (branch, turn) does
    not. A trace that never rewound is all branch 0, and (0, turn) is exactly
    the turn-key every milestone before M17 used."""
    b, out = 0, []
    for e in events:
        out.append((b, e))
        if starts_branch(e):
            b += 1                                  # what follows is on the new path
    return out


def branched(rec: Recording, *types: str) -> list[tuple[int, dict]]:
    return [(b, e) for b, e in branched_events(rec.events) if not types or e["type"] in types]


class RecordedInterrupts:
    """M11. Where each exchange was interrupted. Keyed by (exchange, turn, at):
    turn alone repeats after a model-phase interrupt, and exchange alone does
    not say which await. The driver sets .exchange; nothing here accumulates
    across calls, so one instance replays twice (M1's rule).

    crash_ok is set only when the recording's LAST exchange never ended (the
    writer died) and the caller is resume: running out of recording there is
    the process dying, not the harness diverging (section 19)."""

    def __init__(self, rec: Recording):
        self.points = {(e["exchange"], e["turn"], e["at"]): e
                       for e in rec.of("interrupted")}
        self.exchange = 1
        self.last_exchange = 1
        self.crash_ok = False
        # M17: the path the driver is on -- set by the driver after each
        # control it applies, read by every double. Like .exchange, never
        # accumulated here, so one instance still replays twice.
        self.branch = 0

    def check(self, turn: int, at: str, call_id: str | None = None) -> None:
        e = self.points.get((self.exchange, turn, at))
        if e is not None and (at != "tools" or e.get("in_flight") == call_id):
            raise ReplayInterrupt(e)

    def in_crashed_exchange(self) -> bool:
        return self.crash_ok and self.exchange == self.last_exchange

    def crash(self, turn: int, at: str, in_flight: str | None = None) -> "ReplayInterrupt":
        return ReplayInterrupt({"exchange": self.exchange, "turn": turn, "at": at,
                                "in_flight": in_flight, "repaired": [], "why": "crash"})


class RecordedSteers:
    """M15. take(turn) from the recording: each user_steer at the round it
    entered, through the session's own _deliver_steers -- replay tests THIS
    code, not a copy. queued_ms comes back as recorded, never compared."""

    def __init__(self, session: Recording, oracle: "RecordedInterrupts | None" = None):
        self.by_turn: dict[tuple[int, int], list] = {}
        for b, e in branched(session, "user_steer"):         # M17: (branch, turn)
            self.by_turn.setdefault((b, e["turn"]), []).append(
                (session.text(e["text"]), e.get("queued_ms", 0)))
        self.items: list = []
        self.oracle = oracle

    def put(self, text):
        raise RuntimeError("a replayed session takes no new steers")

    def take(self, turn: int):
        b = self.oracle.branch if self.oracle is not None else 0
        return self.by_turn.pop((b, turn), [])

    def give_back(self):
        return []


class RecordedNotes:
    """M18 (P7, walkthrough section 16). The notes a message carried -- the
    mode crossing plan's boundary, files changed between messages -- taken
    from exchange_start.notes. They come from the permission state and the
    disk, neither of which replay has, so the record carries the facts and
    the session's own note_text() turns them into the same words."""

    def __init__(self, session: Recording):
        self.by_exchange = {e["exchange"]: list(e.get("notes") or [])
                            for e in session.of("exchange_start")}

    def settle(self) -> None:
        pass

    async def take(self, n: int, text: str = "") -> list[dict]:
        return self.by_exchange.get(n, [])


class RecordedNotices:
    """M20 (A8). Background notices, from task_notice, where they ENTERED --
    (branch, turn) -- never when the task ended. The facts come back whole
    (the tail and the report from the record, as recorded), and the
    session's own notice_text() says the words. Replay never runs a task."""

    def __init__(self, session: Recording, oracle: "RecordedInterrupts | None" = None):
        from .background import FACTS
        self.by_turn: dict[tuple[int, int], list] = {}
        for b, e in branched(session, "task_notice"):
            self.by_turn.setdefault((b, e["turn"]), []).append(
                {k: (session.text(e[k]) if k in ("tail", "report") else e[k])
                 for k in FACTS if k in e})
        self.oracle = oracle

    def take(self, turn: int) -> list[dict]:
        b = self.oracle.branch if self.oracle is not None else 0
        return self.by_turn.pop((b, turn), [])


def compare_notices(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M20: every notice entered at the round it entered live, with the same
    tail. task_end (when it ended) is never compared."""
    a = [(e["exchange"], e["turn"], e["id"], e.get("tail_sha")) for e in recorded]
    b = [(e["exchange"], e["turn"], e["id"], e.get("tail_sha")) for e in replayed]
    if a == b:
        return []
    turn = next((x[1] for x, y in zip(a, b) if x != y), (a or b)[0][1])
    return [Divergence(turn, "notice", str(a), str(b))]


class RecordedNested:
    """M19 (CTX-2). Answers Nested.take() from memory_loaded, keyed by
    (branch, turn, call_id) like every recorded double since M1: stateless,
    and blind to the filesystem, which may hold a different pkg/HX.md today
    or none at all (E8: replay never reads the repository)."""

    def __init__(self, session: "Recording", oracle: "RecordedInterrupts"):
        self.session, self.oracle = session, oracle
        self.by_call: dict[tuple, list[dict]] = {}
        for b, e in branched(session, "memory_loaded"):
            self.by_call.setdefault((b, e["turn"], e["call_id"]), []).append(e)
        self.settled: set = set()

    def take(self, turn: int, call) -> list[dict]:
        text = self.session.text
        return [{"path": e["path"], "chars": e.get("chars"), "sha": e["sha"],
                 "why": e.get("why"), "text": text(e.get("text")),
                 **({"cut": e["cut"]} if e.get("cut") else {})}
                for e in self.by_call.get((self.oracle.branch, turn, call.id), [])]

    def reset(self) -> None:
        pass                                   # the record already knows what was delivered

    def restore(self, settled) -> None:
        pass


def compare_steers(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M15: every steer entered at the round it entered live."""
    a = [(e["turn"], e["exchange"]) for e in recorded]
    b = [(e["turn"], e["exchange"]) for e in replayed]
    if a == b:
        return []
    turn = next((x[0] for x, y in zip(a, b) if x != y), (a or b)[0][0])
    return [Divergence(turn, "steer", str(a), str(b))]


class RecordedControls:
    """M16 (K3). Controls the person applied between exchanges -- a manual
    /compact, a /model switch -- each recorded with the exchange it followed.
    The rebuild driver applies them before the next exchange, through the
    session's own code: compact_now() (the recorded summariser answers it) and
    the recorded budget of a switch."""

    CONTROLS = ("model_switch", "rewind")            # M17: a rewind is a control too

    def __init__(self, session: Recording):
        self.after: dict[int, list[dict]] = {}
        for e in session.events:
            if (e["type"] == "compaction" and e.get("trigger") == "manual") \
                    or e["type"] in self.CONTROLS:
                self.after.setdefault(e.get("after_exchange", 0), []).append(e)

    async def apply(self, s, after_exchange: int, oracle: "RecordedInterrupts | None" = None) -> None:
        for e in self.after.pop(after_exchange, []):          # in recorded order
            if e["type"] == "model_switch":
                s.apply_recorded_switch(e)
            elif e["type"] == "rewind":
                # The session's own rewind(): the conversation half acts, the
                # code half is taken from the record (nothing executes here).
                await s.rewind(e["to_exchange"], e["mode"], recorded=e)
            else:
                await s.compact_now(e.get("focus") or "")
        if oracle is not None:
            oracle.branch = s.branch                          # the doubles read it there


class RecordedModel:
    """A ModelClient whose answers come out of a trace.

    It picks its turn by counting AssistantSteps in the history it is handed,
    never from a counter on self -- the same rule the fake model follows, and
    for the same reason: one instance has to be replayable more than once.
    M11: it also knows where each exchange's rounds stop, so an exchange that
    wants one more round is reported as that, not answered with the NEXT
    exchange's first reply.
    """

    def __init__(self, session: Recording, oracle: RecordedInterrupts | None = None):
        self.name = session.header.get("model", "recorded")
        # M17: keyed by (branch, turn). Every recorded trace numbers its
        # responses 1..N (checked over 3,337 files), so (0, turn) finds exactly
        # what the list index found before.
        self.turns = {(b, e["turn"]): self._turn(session, e)
                      for b, e in branched(session, "model_response")}
        self.last_turn = {e["exchange"]: e["turn"] for e in session.of("exchange_end")}
        self.errors = {(b, e["turn"]): e for b, e in branched(session, "model_error")}
        self.oracle = oracle or RecordedInterrupts(session)

    @staticmethod
    def _turn(s: Recording, e: dict) -> Turn:
        calls = tuple(
            ToolCall(id=c["id"], name=c["name"], args=c["args"],
                     raw_args=c.get("raw_args", ""))
            for c in e.get("tool_calls", []))
        # M12: cost and cache counts too. The cost limit decides on cost_usd,
        # and a number the loop decides on must come back from the recording,
        # or a budget-stopped session replays one round past its stop.
        return Turn(text=s.text(e.get("text", "")), tool_calls=calls,
                    finish_reason=e.get("finish_reason", "stop"),
                    usage=Usage(e.get("input_tokens", 0),
                                e.get("output_tokens", 0),
                                e.get("cached_tokens") or 0,
                                e.get("cache_write_tokens") or 0,
                                cost_usd=e.get("cost_usd")))

    async def complete(self, system, history, tools, *, cache=None, on_delta=None) -> Turn:
        # M14: on_delta is accepted and ignored -- replay never previews (S1).
        # M5: by turn, not by AssistantStep count -- a compaction folds
        # turns away, and counting would rewind the script.
        i = turn_index(history)
        o = self.oracle
        key = (o.branch, i + 1)            # M17: the position, on the path the driver is on
        o.check(i + 1, "model")
        cap = self.last_turn.get(o.exchange)
        if key not in self.turns or (cap is not None and i + 1 > cap):
            if o.in_crashed_exchange():
                e = self.errors.get(key)
                if e is not None:          # it died on a model error, not mid-call
                    raise ModelError(e.get("kind") or "unknown",
                                     RuntimeError(e.get("error") or ""), [])
                raise o.crash(i + 1, "model")
            raise OverranRecording(len(self.turns) if cap is None else cap)
        return self.turns[key]


class RecordedSummarizer:
    """Serves each compaction's summary from the trace.

    Picks the event by the turn the loop is on -- never by a counter on
    self -- so one instance is replayable twice, M1's rule. Compaction runs
    at the top of turn N, before turn N's call, so the history it is handed
    represents N-1 turns.
    """

    def __init__(self, session: Recording, oracle: RecordedInterrupts | None = None):
        self.by_turn = {(b, e["turn"]): e for b, e in branched(session, "compaction")}   # M17
        self.session = session
        self.unexpected: list[int] = []
        self.oracle = oracle or RecordedInterrupts(session)
        self.max_response = max((e["turn"] for e in session.of("model_response")),
                                default=0)

    async def __call__(self, system, history, tools, cache, *, keep: int, **_m16) -> Summary:
        turn = turn_index(history) + 1
        self.oracle.check(turn, "compaction")
        e = self.by_turn.get((self.oracle.branch, turn))
        if e is None:
            if self.oracle.in_crashed_exchange() and turn > self.max_response:
                raise self.oracle.crash(turn, "compaction")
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
    tool call, and M1's comparison alone would pass it."""
    out = []
    # M17: keyed by (branch, turn) -- a compaction on the abandoned path and
    # one at the same turn after a rewind are two compactions. Callers pass
    # every event, so branches can be counted; only compactions are compared.
    rec = {(b, e["turn"]): e for b, e in branched_events(recorded) if e["type"] == "compaction"}
    new = {(b, e["turn"]): e for b, e in branched_events(replayed) if e["type"] == "compaction"}

    def show(keys):
        return [t if b == 0 else f"{b}:{t}" for b, t in sorted(keys)]
    if sorted(rec) != sorted(new):
        t = min(set(rec) ^ set(new))[1]
        out.append(Divergence(t, "compaction",
                              f"compacted at turns {show(rec)}",
                              f"compacted at turns {show(new)}"))
        return out
    for key in sorted(rec):
        for k in ("dropped_sha", "block_sha", "strategy"):
            if rec[key].get(k) != new[key].get(k):
                out.append(Divergence(key[1], "compaction",
                                      f"{k}={rec[key].get(k)}",
                                      f"{k}={new[key].get(k)}"))
                break
    return out


def compare_contexts(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M17 (walkthrough sections 05, 10). After a rewind, every request's
    context_sha -- a hash of the whole history it was built from -- must match
    the recorded one, by (branch, turn). Turn keys alone would miss a
    truncation that dropped a user message or kept a tool result: neither
    changes a position. Only branches >= 1 are compared: 32 recorded sessions
    differ on this hash after a compaction (measurement 14), and a check that
    no rewind can reach must not start failing them now."""
    def shas(events):
        out: dict[tuple[int, int], list[str]] = {}
        for b, e in branched_events(events):
            if b and e["type"] == "context_assembled":
                out.setdefault((b, e["turn"]), []).append(e.get("context_sha"))
        return out
    rec, new = shas(recorded), shas(replayed)
    for key in sorted(rec):
        if key not in new:
            continue                               # an overrun is reported on its own
        if rec[key] != new[key]:
            return [Divergence(key[1], "context",
                               f"branch {key[0]} context_sha {rec[key]}",
                               f"branch {key[0]} context_sha {new[key]}")]
    return []


def _rel(ws: str, p) -> str | None:
    import os
    if not isinstance(p, str) or not p:
        return None
    full = os.path.normpath(os.path.join(ws, p))
    rel = os.path.relpath(full, ws)
    return None if rel.startswith("..") else Path(rel).as_posix()


def compare_rewinds(rec: Recording) -> list[Divergence]:
    """M17. The code half of a rewind, checked without a workspace: the files a
    restore considered (restored + skipped + unchanged) must be exactly the
    files the trace says hx's edit tools changed at or after the target --
    plus what earlier restores at or after it wrote (their restore points sit
    in the same timeline). That catches a plan() that walked the manifests in
    conversation order instead of time order, or took the wrong snapshot set."""
    start = (rec.of("session_start") or [{}])[0]
    ws = start.get("workspace") or ""
    starts: dict[str, dict] = {}                 # the latest start per id: ids may repeat
    exchange, touched, restored = 1, [], []      # touched: (exchange, rel); restored: (after, rel)
    out = []
    for e in rec.events:
        t = e["type"]
        if t == "tool_call_start":
            starts[e["id"]] = e
        elif t == "exchange_start":
            exchange = e["exchange"]
        elif t == "tool_call_end" and e.get("changed") and e.get("ok", True):
            st = starts.get(e.get("id")) or {}
            if st.get("tool") in ("edit_file", "write_file"):
                rel = _rel(ws, (st.get("args") or {}).get("path"))
                if rel:
                    touched.append((exchange, rel))
        elif t == "rewind" and "restored" in e:
            k = e["to_exchange"]
            undo = bool(e.get("undo"))            # the target is the restore point after k
            want = ({r for x, r in touched if (x > k if undo else x >= k)}
                    | {r for a, r in restored if a >= k})
            got = ({x["path"] for x in e.get("restored") or []}
                   | set(e.get("skipped") or []) | set(e.get("unchanged") or []))
            if want != got:
                out.append(Divergence(-1, "rewind",
                                      f"files hx changed since #{k}: {sorted(want)}",
                                      f"the rewind considered: {sorted(got)}"))
            restored += [(e["after_exchange"], x["path"]) for x in e.get("restored") or []]
    return out[:1]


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

    def __init__(self, session: Recording, oracle: RecordedInterrupts | None = None):
        start = session.of("session_start")[0]
        self.nonce: str | None = None     # M19: set by Session.open, as live (E6)
        self.session = session            # long reasons are stored as blobs
        self.specs = [spec_from_json(d) for d in start.get("hooks") or []]
        self.sha = start.get("hooks_sha")
        # The SCRUBBED reason the agent was shown, from the loop's own events.
        # M17: keyed by (branch, turn), like every turn-keyed table.
        self.blocks = {(b, e["turn"]): e
                       for b, e in branched(session, "stop_rejection", "stop_rejected")}
        self.fired: dict[tuple[str, int, int], list[dict]] = {}
        self.by_call: dict[tuple[str, int, str], list[dict]] = {}
        for b, e in branched(session, "hook_fired"):
            self.fired.setdefault((e["event"], b, e.get("turn")), []).append(e)
            if e.get("call_id"):
                self.by_call.setdefault((e["event"], b, e["call_id"]), []).append(e)
        self.oracle = oracle or RecordedInterrupts(session)

    def has(self, event: str) -> bool:
        return any(s.event == event for s in self.specs)

    async def stop(self, turn, last_message, rejections):
        self.oracle.check(turn, "stop")
        if (self.oracle.in_crashed_exchange() and self.has("Stop")
                and not self.fired.get(("Stop", self.oracle.branch, turn))):
            raise self.oracle.crash(turn, "stop")   # died while the check ran
        e = self.blocks.get((self.oracle.branch, turn))
        text = self.session.text
        return (HookResult(e["hook"], BLOCK, text(e.get("reason")), source=e.get("source"))
                if e else None)

    def said(self, r, text: str) -> str:
        from ext.hooks import said
        return said(r.source, r.hook, text, self.nonce)

    def notify(self, kind: str, message: str) -> None:
        pass                                   # nothing to reproduce (M19)

    async def drain(self) -> None:
        pass

    async def run(self, event, payload, *, tool=None, call_id=None, turn=None, exchange=None):
        """A tool hook is found by its call: M22 gave tool hooks their turn,
        which a trace recorded before then has as null."""
        text = self.session.text
        b = self.oracle.branch
        got = (self.by_call.get((event, b, call_id)) if call_id is not None else None) \
            or self.fired.get((event, b, turn), [])
        return [HookResult(e["hook"], e["decision"], text(e.get("reason")),
                           text(e.get("context")))
                for e in got]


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


def compare_exchanges(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M11. Each exchange must end the same way, at the same turn, with the
    same final text."""
    keys = ("exchange", "stop_reason", "turn", "reply_sha")
    rec = [tuple(e.get(k) for k in keys) for e in recorded]
    new = [tuple(e.get(k) for k in keys) for e in replayed]
    if rec == new:
        return []
    i = next((k for k in range(min(len(rec), len(new))) if rec[k] != new[k]),
             min(len(rec), len(new)))
    a = rec[i] if i < len(rec) else None
    b = new[i] if i < len(new) else None
    turn = (a or b)[2]
    # A different stop reason is M6's `stop` divergence, whatever the level it
    # is read at; `exchange` is everything else (where it ended, what it said).
    kind = "stop" if a and b and a[1] != b[1] else "exchange"
    return [Divergence(turn if isinstance(turn, int) else -1, kind,
                       f"exchange_end {dict(zip(keys, a)) if a else '(none)'}",
                       f"exchange_end {dict(zip(keys, b)) if b else '(none)'}")]


def compare_interrupts(recorded: list[dict], replayed: list[dict]) -> list[Divergence]:
    """M11 (I6). An interrupt must land in the same place and repair the same
    calls."""
    keys = ("exchange", "turn", "at", "in_flight", "repaired", "why")
    rec = [tuple(json.dumps(e.get(k)) for k in keys) for e in recorded]
    new = [tuple(json.dumps(e.get(k)) for k in keys) for e in replayed]
    if rec == new:
        return []
    return [Divergence(-1, "interrupt", f"{len(recorded)} interrupt(s) {rec[:2]}",
                       f"{len(replayed)} interrupt(s) {new[:2]}")]


class StubTools:
    """Feeds recorded output back. Every lookup is also an assertion."""

    def __init__(self, session: Recording, ws: str,
                 oracle: RecordedInterrupts | None = None):
        self.ws = ws
        self.expect = [(e["turn"], e["id"],
                        canonical(e["tool"], e.get("args"), ws))
                       for e in session.of("tool_call_start")]
        # M17: by (branch, id). A provider that numbers its call ids by
        # position (the scripted one does) repeats them after a rewind.
        self.output = {(b, e["id"]): session.text(e.get("output", ""))
                       for b, e in branched(session, "tool_call_end")}
        self.ends = {(b, e["id"]): e for b, e in branched(session, "tool_call_end")}
        self.i = 0
        self.divergences: list[Divergence] = []
        self.oracle = oracle or RecordedInterrupts(session)
        self.calls: list[tuple] = []      # (name, args, ok) as replayed: taint, on resume

    def _result(self, cid: str, output: str | None = None) -> ToolResult:
        """Rebuild the recorded ToolResult.

        Every field was recorded, so a replayed result is indistinguishable
        from a live one as far as the loop can tell. That is the whole basis
        of replay: only the two non-deterministic ends are swapped out, and
        this is one of them.
        """
        key = (self.oracle.branch, cid)
        e = self.ends.get(key, {})
        # M22: where a long output was saved -- the harness facts keep it
        # through compaction, so replay must hand it back to rebuild them.
        text = e.get("spilled_text")
        spilled = ({**e["spilled"], "text": text if isinstance(text, str) else ""}
                   if isinstance(e.get("spilled"), dict) else None)
        return ToolResult(
            output=self.output.get(key, "") if output is None else output,
            ok=e.get("ok", True), error_kind=e.get("error_kind"),
            exit_code=e.get("exit_code"), truncated=e.get("truncated", False),
            changed=e.get("changed", False), cost_usd=e.get("cost_usd"),
            changed_known=e.get("changed_known", True), spilled=spilled,
            created=e.get("created", False))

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
        # M11: the call the recording was interrupted in -- raise, never serve
        # its recorded "interrupted" end as if the call had returned.
        self.oracle.check(turn, "tools", cid)
        if (self.oracle.branch, cid) not in self.ends and self.oracle.in_crashed_exchange():
            raise self.oracle.crash(turn, "tools", cid)
        # Return the recorded result even on a mismatch: one divergence should
        # not cascade into a hundred meaningless ones.
        r = self._result(cid)
        self.calls.append((call.name, call.args, r.ok, r.error_kind))
        return r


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


@dataclass
class Replayed:
    """What rebuild() learned, beside the Session it built."""
    model: RecordedModel
    stub: StubTools
    sink: MemoryTrace
    summ: RecordedSummarizer
    results: list = field(default_factory=list)     # ExchangeResult per exchange
    unfinished: list[dict] | None = None            # section 19: crash repair events
    overran: OverranRecording | None = None
    divergences: list[Divergence] = field(default_factory=list)   # filled by resume
    ms: int = 0

    @property
    def calls(self) -> list[tuple]:
        return self.stub.calls


def exchanges(rec: Recording) -> list[tuple[int, str]]:
    """(n, text) for every recorded exchange. Exchange 1's text has always
    been session_start.task; later ones are in exchange_start. A pre-M11 trace
    has no exchange events, and is exactly one exchange."""
    first = rec.text(rec.of("session_start")[0]["task"])
    later = [(e["exchange"], rec.text(e.get("text")))
             for e in rec.of("exchange_start") if e["exchange"] > 1]
    return [(1, first), *later]


def unfinished_exchange(rec: Recording) -> bool:
    """Did the recording's last exchange never end? Then its writer died."""
    last = exchanges(rec)[-1][0]
    if rec.of("exchange_start"):
        return last not in {e["exchange"] for e in rec.of("exchange_end")}
    return not rec.of("session_end")                 # pre-M11: one exchange


def recorded_config(rec: Recording) -> dict:
    """The Session.open arguments a recorded session ran with -- the RECORDED
    env, memory, cap, budget and boundary, never today's (I5); its extensions
    and agent rebuilt from today's code; its prompt and tool words from the
    M10 archive, so an accepted edit cannot make an older session diverge."""
    start = rec.of("session_start")[0]
    from ext import rebuild as rebuild_ext
    extensions = tuple(rebuild_ext(d) for d in start.get("extensions") or [])
    agent_kw = agent_config(start["agent"], start) if start.get("agent") else {}
    from .components import archived_specs, replay_config
    comp = start.get("components")
    shapes = start.get("tool_shapes")              # M12; absent = version 1
    base = replay_config(comp, shapes)
    if start.get("prompt", 1) >= 2:
        # The CLI's prompt is not the component: an archived system.md must
        # not replace it (the tool words still come from the archive).
        base.pop("system", None)
    if agent_kw.get("specs") is not None:
        agent_kw = {**agent_kw, "specs": archived_specs(comp, agent_kw["specs"], shapes)}
    # An agent that brings no prompt or tools of its own (M8's coder) runs the
    # base ones, so it gets the recorded base ones.
    agent_kw = {**{k: v for k, v in base.items() if k not in agent_kw}, **agent_kw}
    return dict(
        # The RECORDED env and memory: a replay that rebuilds the opening
        # message with today's date has quietly stopped being a replay.
        env=Env.from_json(start.get("env")),
        project_memory=rec.text(start.get("memory")) or "",
        max_turns=start.get("max_turns", MAX_TURNS),
        # M5: the RECORDED budget. A pre-M5 trace has none, and replays unbounded.
        budget=Budget.from_json(start.get("budget")),
        # M9: the RECORDED boundary -- the same nonce, so the same bytes.
        security=Security.from_json(start.get("security")),
        # M12: what a front end configured -- all part of the prefix or of a
        # decision, so all handed back.
        system_append=start.get("system_append") or "",
        # M16: the recorded layout (a trace without one is layout 1), the
        # recorded snapshot, and whether its costs were table-priced.
        context_layout=start.get("context_layout", 1),
        # The recorded projection and read coverage (1 when absent: as they ran).
        anchor=start.get("anchor", 1), facts=start.get("facts", 1),
        compaction=start.get("compaction", 1), prompt=start.get("prompt", 1),
        git=start.get("git") or False,
        table_pricing=bool(start.get("table_pricing", False)),
        memory_files=tuple(start.get("memory_files") or ()),
        max_cost_usd=start.get("max_cost_usd"),
        profile=start.get("profile"),
        # M19: the opening listing's recorded form, so the same bytes
        skills_listing=start.get("skills_listing"),
        extensions=extensions, **agent_kw)


async def rebuild(rec: Recording, *, crash_ok: bool = False, bus=None):
    """Drive a fresh Session through every recorded exchange with the recorded
    doubles. Returns (session, Replayed). Nothing executes: the workspace is
    long gone, passed for fidelity and never opened."""
    from .session import Session                     # late: session imports loop
    start = rec.of("session_start")[0]
    ws = start["workspace"]
    oracle = RecordedInterrupts(rec)
    model = RecordedModel(rec, oracle)
    stub = StubTools(rec, ws, oracle)
    summ = RecordedSummarizer(rec, oracle)
    sink = MemoryTrace(f"replay-{rec.id}", bus=bus)
    s = await Session.open(Path(ws), model, sink, tool_runner=stub,
                           summarize=summ, hooks=RecordedHooks(rec, oracle),
                           **recorded_config(rec))
    s.steers = RecordedSteers(rec, oracle)           # M15: steers land where they landed
    s.notes = RecordedNotes(rec)                     # M18: what each message was told
    if rec.of("task_notice"):
        s.notices = RecordedNotices(rec, oracle)     # M20: notices where they entered
    if rec.header.get("parent"):
        # M20 (A1): a child. It stopped on the WHOLE session's spending; the
        # part its siblings spent is not in this trace, so a shared stop is
        # served from the record, like an interrupt.
        s.owns_spend = False
        s.shared_stops = {(b, e["turn"]) for b, e in branched(rec, "cost_stop")
                          if e.get("scope") == "shared"}
    if start.get("nested") or rec.of("memory_loaded"):
        s.nested = RecordedNested(rec, oracle)       # M19: memory delivered with results
    out = Replayed(model=model, stub=stub, sink=sink, summ=summ)
    script = exchanges(rec)
    oracle.last_exchange = script[-1][0]
    crashed = crash_ok and unfinished_exchange(rec)
    oracle.crash_ok = crashed
    t0 = time.perf_counter()
    controls = RecordedControls(rec)
    for n, text in script:
        oracle.exchange = n
        mark = len(sink.events)
        try:
            # M16: /compact, /model, where they acted. M17: /rewind too, and
            # the branch the doubles read moves with it.
            await controls.apply(s, n - 1, oracle)
            out.results.append(await s.send(text))
        except OverranRecording as exc:
            out.overran = exc
            break
        if crashed and n == script[-1][0]:
            # The writer died in this exchange (section 19). What the replayed
            # session just wrote to end it -- the interrupted call's end, the
            # interrupt, a model error, the exchange's end -- is exactly what
            # the live file is missing; resume appends it there.
            out.unfinished = [e for e in sink.events[mark:]
                              if e["type"] in ("interrupted", "exchange_end", "model_error")
                              or (e["type"] == "tool_call_end"
                                  and e.get("error_kind") == "interrupted")]
    if out.overran is None and not crashed:
        # M17: controls after the LAST exchange -- a rewind, then the person
        # quit. A resumed session must come back rewound, and replay must
        # check the rewind it would otherwise never reach.
        await controls.apply(s, script[-1][0], oracle)
    out.ms = round((time.perf_counter() - t0) * 1000)
    return s, out


def compare(rec: Recording, r: Replayed, *, crashed: bool = False) -> list[Divergence]:
    """Every check replay makes, except session_end (which needs a close).
    Shared with Session.resume, which refuses on any divergence. `crashed`:
    the rebuild repaired a dead writer's last exchange, so the replay's own
    repair events (its exchange_end, its crash interrupt) are not in the
    recording and are not divergences."""
    stub, sink = r.stub, r.sink
    div = list(stub.divergences)
    # The prefix hash is the cheap half of the check, and it fires before a
    # single tool call has differed: it catches an edited system prompt or a
    # reworded tool description -- changes that WILL alter behaviour but might
    # not on this particular recording.
    old = {e["prefix_sha"] for e in rec.of("context_assembled")}
    new = {e["prefix_sha"] for e in sink.events if e["type"] == "context_assembled"}
    if old != new:
        div.insert(0, Divergence(1, "prefix", " ".join(sorted(old)), " ".join(sorted(new))))
    if len(old) > 1:
        div.append(Divergence(1, "prefix_unstable", "one hash for the whole session",
                              f"{len(old)} distinct hashes"))
    div += compare_compactions(rec.events, sink.events)
    div += compare_contexts(rec.events, sink.events)               # M17
    div += compare_rewinds(rec)                                    # M17
    div += compare_stops(rec.of("stop_rejection"),
                         [e for e in sink.events if e["type"] == "stop_rejection"])
    new_x = [e for e in sink.events if e["type"] == "exchange_end"]
    new_i = [e for e in sink.events if e["type"] == "interrupted"]
    if crashed:
        new_x = new_x[:len(rec.of("exchange_end"))]
        new_i = [e for e in new_i if e.get("why") != "crash"
                 or any(x.get("why") == "crash" for x in rec.of("interrupted"))]
    if rec.of("exchange_end"):
        # M11: per-exchange outcomes. session_end says "closed" in a
        # conversation -- the user's decision, not harness behaviour.
        div += compare_exchanges(rec.of("exchange_end"), new_x)
    div += compare_interrupts(rec.of("interrupted"), new_i)
    div += compare_steers(rec.of("user_steer"),
                          [e for e in sink.events if e["type"] == "user_steer"])
    div += compare_notices(rec.of("task_notice"),                  # M20
                           [e for e in sink.events if e["type"] == "task_notice"])
    div += compare_skills(rec)
    if r.overran:
        div.append(Divergence(r.overran.n + 1, "extra_turn",
                              f"{r.overran.n} turns recorded",
                              "the loop asked for another"))
    return div


class NoSession(ValueError):
    """The trace holds a header and nothing else: nothing to replay."""


async def replay(path: str | Path) -> ReplayResult:
    session = read(path)
    if not session.of("session_start"):
        raise NoSession(f"{Path(path).name} holds no session: the process stopped "
                        "before its first message was recorded")
    s, r = await rebuild(session)
    new_x = [e for e in r.sink.events if e["type"] == "exchange_end"]
    if r.overran is None:
        # Close as the recording did: a one-exchange session (run_session) with
        # its exchange's outcome, a conversation with what its last segment said.
        rec_end = (session.of("session_end") or [{}])[-1]
        if session.of("exchange_end") and rec_end.get("stop_reason"):
            reason = rec_end["stop_reason"]
        else:
            reason = new_x[-1]["stop_reason"] if new_x else "closed"
        await s.close(stop_reason=reason)
    div = compare(session, r)
    if not session.of("exchange_end"):
        # Pre-M11: the session's stop reason was its one exchange's.
        rec_end = (session.of("session_end") or [{}])[0]
        new_end = next((e for e in r.sink.events if e["type"] == "session_end"), None)
        if (r.overran is None and new_end is not None and rec_end
                and rec_end.get("stop_reason") != new_end.get("stop_reason")):
            # Kept where M6 put it: after compactions and stops, before skills.
            at = next((i for i, d in enumerate(div) if d.kind in ("interrupt", "skill",
                                                                   "extra_turn")), len(div))
            div.insert(at, Divergence(new_end.get("turns", -1), "stop",
                                      f"stop_reason={rec_end.get('stop_reason')}",
                                      f"stop_reason={new_end.get('stop_reason')}"))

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
                        turns=len(r.model.turns), calls=len(r.stub.expect),
                        divergences=div, children=children)


def agent_config(name: str, start: dict | None = None) -> dict:
    """The run_session arguments a named agent runs with -- rebuilt from
    TODAY's code, so an edited prompt diverges on `prefix`. M7: subagents.
    M8: the initializer (its own prompt and tools) and the coder shift (the
    base prompt, plus a wrap-up turn and the handoff rule). M20: a defined
    agent from its RECORDED definition (E8); a built-in (explore, general)
    from today's code, on the tools it was recorded with."""
    from ext.subagent import AGENTS, WRAP_UP
    from ext import agents as ag
    start = start or {}
    d = None
    if start.get("definition"):
        d = ag.AgentDef.from_definition(start["definition"])
    elif name in ag.BUILTINS and name not in AGENTS:
        d = ag.BUILTINS[name]
    if d is not None:
        from ext.subagent import wrap_up_for
        from .tools import SPECS
        names = start.get("tools") or [sp.name for sp in SPECS]
        return dict(system=d.system, specs=[sp for sp in SPECS if sp.name in names],
                    agent=name, wrap_up=wrap_up_for(d))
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


def compare_skills(session: Recording) -> list[Divergence]:
    """A loaded skill's body is not in the prefix: editing it changes what
    the agent read and no hash notices. Compare what was loaded with what is
    on disk today. M19: the operator's skills only -- they are hx's code. A
    user's or a repository's skill is not, and its body is in the recorded
    tool output; replay never reads the repository (E8)."""
    from ext.skills import OPERATOR_DIR, discover
    loaded = session.of("skill_loaded")
    if not loaded:
        return []
    now = {s.name: s.sha for s in discover([OPERATOR_DIR])}
    theirs = {x["name"] for st in session.of("session_start")
              for ex in st.get("extensions") or () if ex.get("name") == "skills"
              for x in ex.get("skills") or () if x.get("source") in ("user", "project")}
    out, seen = [], set()
    for e in loaded:
        if e["name"] in seen or e["name"] in theirs:
            continue
        seen.add(e["name"])
        if now.get(e["name"]) != e.get("sha"):
            out.append(Divergence(e.get("turn", -1) if "turn" in e else -1, "skill",
                                  f"{e['name']} sha={e.get('sha')}",
                                  f"{e['name']} sha={now.get(e['name'], 'missing')}"))
    return out
