"""M11 -- a session: many exchanges, one history, one trace.

    open()       build the stack once -- the setup phase of M10's run_session
    send(text)   one exchange: the user's message, then rounds until the model
                 stops calling tools (M0's loop, unchanged inside)
    interrupt()  stop the running exchange; keep what finished; answer every
                 unanswered tool call (walkthrough section 15)
    close()      session_end, SessionEnd hooks, the proxy -- the teardown phase
    resume()     replay the trace into a fresh session, then go live (section 17)

Vocabulary: a ROUND is one model call and its tool results; the trace calls it
a `turn`, and every recorded trace says so. An EXCHANGE is one user message
and every round it causes. Claude Code calls an exchange a "turn"; hx cannot.

Six invariants hold this module up (walkthrough section 06):
  I1 pairing      before any model call, every tool call has exactly one answer
  I2 trace=truth  this object's state is a function of its trace and the code
  I3 prefix       system, tools, memory and env are fixed at open
  I4 one writer   one process appends to a session's trace at a time
  I5 recorded     replay and resume use what session_start recorded
  I6 interrupts   are recorded where they landed, and replay lands them there

Book: 1.1 (the agentic loop, held across many messages).
"""
from __future__ import annotations

import asyncio
import copy
import datetime
import inspect
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import boundary, config, egress, memory, policy, sandbox, settings, taint, tools
from . import components
from . import loop as _loop
from .compact import (CHARS_PER_TOKEN, COMPACTION, ESTIMATOR, Budget, Facts, Ledger,
                      NothingToCompact, Requests, Summarizer, Tasks, TurnClamp, clamp,
                      cold_size, compact, estimate, project, reply_size, turn_room)
from . import models
from .context import LAYOUT, ContextConfig, Env

# How the next request's size is projected. 1: always from the last counted
# response (M5). 2: from the compacted history's estimate until the next count,
# and from a cold estimate before the first, so the first request is held to
# the budget too. Recorded in session_start; a trace without it replays as 1.
ANCHOR = 2
from .gitsnap import GitSnapshot
from .egress_proxy import EgressProxy
from .events import Events
from .extension import Extension, system_for
from .model import ContextExceeded, ModelError
from .protocol import (AssistantStep, ToolStep, UserStep, call_json, step_json,
                       turn_index)
from .stream import ArgsDelta, CallStart, TextDelta
from .tools import ToolResult
from .trace import digest

from ext.hooks import BLOCK, WORKSPACE_CONFIGS, HookCtx, HookedRunner, Hooks
from ext.hooks import said as hook_said
from ext.hooks import spec_json as hook_spec_json
from ext.skills import WORKSPACE_SKILL_DIRS

_AUTO = object()   # "capture it yourself" -- distinct from env=None

# The loop's constants stay in core/loop.py, where every importer (and two
# negative controls that monkeypatch loop.SYSTEM and loop.MAX_STOP_REJECTIONS)
# expects them. Read through the module, at use time, so a patch takes effect.

# M11: what an interrupted call, a call never started, and an abandoned
# request say to the model. CONSTANTS: replay rebuilds the repaired history
# byte for byte, so nothing here may depend on a clock or a count.
INTERRUPTED_CALL = ("[interrupted: the user stopped this call before it finished. "
                    "Anything it changed may be half-done; check before relying on it.]")
NOT_RUN = "[not run: the user interrupted before this call started.]"
INTERRUPTED_REPLY = "[The user interrupted this request before you replied.]"
# M15: how a message typed mid-exchange reaches the model. A constant too.
STEER_HEAD = "[The user sent this while you were working:]"


class Steers:
    """M15 (SES-4). Messages typed while an exchange runs. They are DISPLAY
    until take() hands them to Session._deliver_steers -- the one place a
    steer enters the history, at the top of a round after the first, where I1
    holds: every call of the batch before has its answer, and no request is in
    flight (walkthrough section 10). Replay answers the same take() from the
    trace (core/replay.RecordedSteers), so a steer lands where it landed (I6)."""

    def __init__(self, session):
        self.session = session
        self.items: list[tuple[str, float]] = []      # (text, when queued)

    def put(self, text: str) -> None:
        self.items.append((text, time.monotonic()))
        self.session.bus.display("steer_queued", n=len(self.items), text=text)

    def take(self, turn: int) -> list[tuple[str, int]]:
        out = [(t, round((time.monotonic() - q) * 1000)) for t, q in self.items]
        self.items = []
        return out

    def give_back(self) -> list[str]:
        """H4: an interrupt sends nothing. What was queued goes back."""
        out = [t for t, _ in self.items]
        self.items = []
        if out:
            self.session.bus.display("steer_returned", texts=out)
        return out


# ---------- M18: notes at the start of a message (walkthrough sections 08, 14) ----

PLAN_ON = ("[hx: plan mode is on. You can read files and run read-only commands; anything "
           "that would change something is refused. Research the task, then call exit_plan "
           "with your plan -- the user approves it before anything changes.]")
PLAN_ON_NO_TOOL = ("[hx: plan mode is on. You can read files and run read-only commands; "
                   "anything that would change something is refused. Research the task and "
                   "give your plan as your reply.]")
PLAN_OFF = "[hx: plan mode is off; the permission mode is now {mode}.]"
FILES_CHANGED = ("[hx: since your last message these files were changed by someone else: "
                 "{paths}. Re-read them before relying on what you saw.]")
HOOK_CONTEXT = "[hx: a {event} hook ({hook}) added this:]\n{text}"     # M19


def note_text(notes, *, exit_plan: bool = True, nonce: str | None = None) -> str:
    """A pure function of what exchange_start.notes records, so replay says
    the same words from the record (P7). CONSTANT words: no clock, no count."""
    out = []
    for n in notes or ():
        if n.get("kind") == "mode":
            if n.get("mode") == "plan":
                out.append(PLAN_ON if exit_plan else PLAN_ON_NO_TOOL)
            else:
                out.append(PLAN_OFF.format(mode=n.get("mode")))
        elif n.get("kind") == "files_changed" and n.get("paths"):
            out.append(FILES_CHANGED.format(paths=", ".join(n["paths"])))
        elif n.get("kind") == "hook_context" and n.get("text"):
            # M19 (E6): a project hook's words arrive as data, from the record
            text = hook_said(n.get("source"), n["hook"], n["text"], nonce)
            out.append(HOOK_CONTEXT.format(event=n.get("event"), hook=n["hook"], text=text))
        elif n.get("kind") == "task":
            # M20 (A9): a background task that ended between messages. The
            # facts are recorded here, so replay says the same words.
            from .background import notice_text
            out.append(notice_text({**n, "kind": n.get("task_kind")}, nonce=nonce))
        # "prompt_blocked" says nothing to the model: the message never reaches it
    return "\n".join(out)


def _snap(p: Path):
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _sha_file(p: Path) -> str | None:
    import hashlib
    try:
        return hashlib.sha256(p.read_text(encoding="utf-8", errors="replace")
                              .encode("utf-8")).hexdigest()
    except OSError:
        return None


class Notes:
    """M18. What the next message must tell the model that it cannot see: the
    mode crossed the plan boundary (section 08), or a file it read was changed
    on disk between messages (CTX-7, section 14). Live only: replay answers
    take() from exchange_start.notes (core/replay.RecordedNotes).

    The reminder's baseline is taken at the END of an exchange (settle), so a
    file the agent's own command rewrote during the exchange is never named
    (measurement 9); a stat per file, and a hash only when size or mtime moved
    (measurement 10)."""

    def __init__(self, session, start: str | None = "startup"):
        self.s = session
        self.seen: dict = {}                      # path -> ((mtime_ns, size), sha)
        self.pending_start = start                # M19: SessionStart's source, said once

    def settle(self) -> None:
        layer = getattr(self.s, "layer", None)
        if layer is None:
            self.seen = {}
            return
        self.seen = {p: (_snap(p), _sha_file(p)) for p in layer.read_at}

    async def take(self, n: int, text: str = "") -> list[dict]:
        out = self.mode_and_files()
        # M20 (A9): background tasks that ended while nobody was talking.
        bg = getattr(self.s, "bg", None)
        if bg is not None:
            tr = self.s.trace
            for f in bg.take_facts():
                out.append({**{k: v for k, v in f.items() if v is not None},
                            "kind": "task", "task_kind": f["kind"],
                            "tail": tr.as_recorded(f.get("tail") or ""),
                            "report": tr.as_recorded(f.get("report") or "")})
        # M19 (HK-1): SessionStart and UserPromptSubmit act at the start of an
        # exchange -- exactly the moment notes exist for. A hook's context is
        # one more kind of note, a blocked prompt another: replay needs no
        # new key (RecordedNotes answers from exchange_start.notes).
        hooks = self.s.hooks
        start, self.pending_start = self.pending_start, None
        if start and hooks.has("SessionStart"):
            for r in await hooks.run("SessionStart", {"source": start}, exchange=n):
                if r.context:
                    out.append({"kind": "hook_context", "event": "SessionStart",
                                "hook": r.hook, **({"source": r.source} if r.source else {}),
                                "text": r.context})
        if hooks.has("UserPromptSubmit"):
            for r in await hooks.run("UserPromptSubmit", {"prompt": text}, exchange=n):
                if r.decision == BLOCK:                 # first block wins (M6)
                    return out + [{"kind": "prompt_blocked", "hook": r.hook,
                                   **({"source": r.source} if r.source else {}),
                                   "reason": r.reason}]
                if r.context:
                    out.append({"kind": "hook_context", "event": "UserPromptSubmit",
                                "hook": r.hook, **({"source": r.source} if r.source else {}),
                                "text": r.context})
        return out

    def mode_and_files(self) -> list[dict]:
        out = []
        told, now = self.s.mode_told, self.s.permissions.mode
        if (now == "plan") != (told == "plan"):
            out.append({"kind": "mode", "mode": now})
        changed = []
        for p, (st, h) in self.seen.items():
            if _snap(p) == st:
                continue                          # the common case: one stat
            if _sha_file(p) != h:
                changed.append(self.s.layer._rel(p))
        self.seen = {}                            # said once
        if changed:
            out.append({"kind": "files_changed", "paths": sorted(changed)})
        return out


# ---------- M14: previews (walkthrough section 11) -------------------------------

KEY = re.compile(r'"(path|cmd|pattern|name|question)"\s*:\s*"((?:[^"\\]|\\.)*)"')
WINDOW_S = 0.05            # walkthrough section 05, measurement 7: 14% of per-token events


class Previews:
    """Deltas -> display-only bus events (rule S6). The first goes out at once
    -- that is time-to-first-visible-token -- and the rest are merged into one
    event per window. A timer flushes a window a pause would otherwise strand:
    coalescing needs a DEADLINE, not just a counter. Display events may be
    coalesced here, by their producer; the bus never drops anything, and
    recorded events are never touched -- M11's open question, answered."""

    def __init__(self, bus, turn: int):
        self.bus, self.turn = bus, turn
        self.text: list[str] = []
        self.args: dict[int, list[str]] = {}
        self.calls: dict[int, CallStart] = {}
        self.dirty: set[int] = set()
        self.first_at = self.last_at = None
        self.shown = 0                       # characters of text published
        self._timer = None

    def __call__(self, d) -> None:            # the model's on_delta
        now = time.monotonic()
        self.first_at = self.first_at or now
        if isinstance(d, TextDelta):
            self.text.append(d.text)
        elif isinstance(d, CallStart):
            self.flush()                     # a new tool line: never merged into text
            self.calls[d.index] = d
            self.args[d.index] = []
            self.bus.display("tool_progress", turn=self.turn, index=d.index,
                             id=d.id, name=d.name, chars=0, key=None)
            self.last_at = time.monotonic()
            return
        elif isinstance(d, ArgsDelta):
            self.args.setdefault(d.index, []).append(d.text)
            self.dirty.add(d.index)
        if self.last_at is None or now - self.last_at >= WINDOW_S:
            self.flush()
        elif self._timer is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self.flush()
                return
            self._timer = loop.call_later(max(0.0, WINDOW_S - (now - self.last_at)), self.flush)

    def flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.text:
            chunk = "".join(self.text)
            self.text, self.shown = [], self.shown + len(chunk)
            self.bus.display("assistant_delta", turn=self.turn, text=chunk)
        for i in sorted(self.dirty):
            if i in self.calls:
                raw = "".join(self.args.get(i, ()))
                m = KEY.search(raw)          # display only: never parsed as JSON
                self.bus.display("tool_progress", turn=self.turn, index=i,
                                 id=self.calls[i].id, name=self.calls[i].name,
                                 chars=len(raw), key=m.group(2) if m else None)
        self.dirty.clear()
        self.last_at = time.monotonic()

    def reset(self, info: dict) -> None:      # Retrying's on_retry
        self.flush()
        self.bus.display("model_retrying", turn=self.turn, **info)
        self.args, self.calls, self.dirty = {}, {}, set()


_ACCEPTS: dict = {}


def _accepts(fn, name: str) -> bool:
    """Rule S2: pass on_delta / on_retry only to a client that declares them."""
    key = (getattr(fn, "__func__", fn), name)
    if key not in _ACCEPTS:
        try:
            params = inspect.signature(fn).parameters
            _ACCEPTS[key] = name in params or any(
                p.kind is p.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            _ACCEPTS[key] = False
    return _ACCEPTS[key]


class SessionBusy(RuntimeError):
    """send() while an exchange is running. M15 replaces this with a queue."""


class CannotResume(RuntimeError):
    """A trace this harness cannot rebuild. Never guessed around."""


@dataclass(frozen=True)
class ExchangeResult:
    exchange: int          # 1, 2, 3 ... per session
    stop_reason: str       # end_turn | max_turns | interrupted | model_error | ...
    rounds: int            # model calls this exchange made
    reply: str             # the final text, scrubbed for display (M9)
    input_tokens: int      # this exchange only
    output_tokens: int
    error: Exception | None = None     # the ModelError, when stop_reason says so


@dataclass
class _Phase:
    """Where the exchange is waiting -- where an interrupt would land."""
    at: str = "between"                # model | tools | compaction | stop | between
    call_id: str | None = None
    t0: float = field(default_factory=time.perf_counter)
    previews: object = None            # M14: the model call's Previews, when streaming
    calls: tuple = ()                  # M20: every call of a segment in flight

    def elapsed_ms(self) -> int:
        return round((time.perf_counter() - self.t0) * 1000)


@dataclass
class _Exchange:
    """State that belongs to one exchange (walkthrough section 09). Everything
    else lives on the Session."""
    n: int
    rounds: int = 0
    stop_reason: str = "max_turns"
    truncated_in_a_row: int = 0
    rejections: int = 0
    refused_in_a_row: int = 0          # M7: tool results with error_kind "budget"
    tok_in: int = 0
    tok_out: int = 0
    last_text: str = ""
    error: Exception | None = None


@dataclass(frozen=True)
class ConversationState:
    """M17 (walkthrough section 09): what a conversation rewind to checkpoint
    #exchange puts back -- the session as it was just BEFORE that message
    entered the history. Steps are frozen, so the history costs a tuple of
    pointers; the compaction evidence (ledger, facts, requests) is copied,
    because it is mutated in place and turn numbers repeat after a rewind."""
    exchange: int
    prompt: str
    history: tuple
    read_at: dict                   # M2's precondition, as the model knew it then
    anchor: tuple                   # M5: last, last_reply, appended, compacted_since_anchor,
                                    #     after_tokens, since
    ledger: object
    facts: object
    requests: object
    tasks: object = None            # M18: the task list and the approved plan
    mode_told: str | None = None    # M18: the mode the conversation was last told
    nested: tuple = ()              # M19: the directories nested memory has settled


REWIND_MODES = ("both", "conversation", "code")


def unanswered(history) -> list:
    """Calls in the newest assistant step that have no ToolStep yet -- the
    exact set I1 says must be empty before the next model call."""
    for i in range(len(history) - 1, -1, -1):
        if isinstance(history[i], AssistantStep):
            done = {s.call_id for s in history[i + 1:] if isinstance(s, ToolStep)}
            return [c for c in history[i].turn.tool_calls if c.id not in done]
    return []


def segments(calls, together) -> list[list]:
    """M20 (A2). Consecutive calls that may run together, in call order.
    Everything else is a segment of one, which is the M19 loop exactly."""
    out: list[list] = []
    for c in calls:
        if out and together(c) and together(out[-1][-1]):
            out[-1].append(c)
        else:
            out.append([c])
    return out


class Spend:
    """M20 (A1). One ledger per top-level session, shared by every child.

    total   -- everything spent, as it happens. A CHILD stops on it at the top
               of each of its rounds: the money is gone whoever spent it.
    settled -- what the parent's conversation has been handed: its own
               responses, and each child's cost when its report arrives (on
               tool_call_end.cost_usd, or task_notice.cost_usd). The PARENT
               stops on it, so replay -- which never runs a child -- reaches
               the same decision from the record."""

    def __init__(self, cap: float | None):
        self.cap, self.total, self.settled = cap, 0.0, 0.0

    def own(self, usd: float) -> None:          # the parent's own response or summary
        self.total += usd
        self.settled += usd

    def child(self, usd: float) -> None:        # a child's response, live only
        self.total += usd

    def arrived(self, usd: float) -> None:      # a child's cost, on its report or notice
        self.settled += usd

    def exhausted(self) -> bool:
        return self.cap is not None and self.total >= self.cap


class Session:
    def __init__(self):                       # use open() or resume()
        self.history: list = []
        self.exchange = 0                     # exchanges begun
        self.turn = 0                         # round number in progress (trace `turn`)
        self.started = False                  # session_start written?
        self.closed = False
        self.bus = Events()
        self.requests = Requests()
        # M18 (sections 08, 12-14): the task list and approved plan, read off
        # the session's own calls; the mode the conversation was last told
        # about; who answers plans and questions; the next message's notes.
        self.tasks = Tasks()
        self.mode_told: str | None = None
        self.ask = None
        self.notes = Notes(self)
        self._running: asyncio.Task | None = None
        self._interrupt = False
        self._why = "user"
        self._phase = _Phase()
        self._lock = None
        self.steers = Steers(self)            # M15: messages for the running exchange
        # M17 (walkthrough sections 07-12). The conversation half of every
        # checkpoint, by exchange; the checkpoints on the current path; the
        # number of conversation rewinds so far (replay's branch); the file
        # half, when this session keeps one (the CLI profile).
        self.states: dict[int, "ConversationState"] = {}
        self.path: list[int] = []
        self.branch = 0
        self.checkpoints = None
        self.pending_note: str | None = None
        self.name: str | None = None
        self._fp_task: asyncio.Task | None = None
        self.trace_rewinds: list[dict] = []
        self.unfinished_restore = None        # a restore point no rewind event names
        # M19: the session's custom commands and skills-as-commands (CMD-3,
        # SKL-2); what the next exchange records it came from, and allows;
        # what the loader found and did not load; nested memory (CTX-2); the
        # opening message's second skill listing (E5).
        self.commands: dict = {}
        self.pending_attach: list | None = None
        self.extensions_ignored: tuple = ()
        self.nested = None
        self.skills_listing: dict | None = None
        self.skills_block = ""
        self.notices = None                   # M20: Notices live, RecordedNotices in replay
        self.notice_run = 0                   # M20: notice exchanges in a row (A9)
        # M21: the MCP servers (ext/mcp.Servers), the values their ${VAR}s
        # expanded to (every Secrets holder learns them), where big outputs go,
        # and the floor's Secrets.
        self.mcp = None
        self.mcp_secrets: list = []
        self.outputs = None
        self.floor_secrets = None

    # ---------- open: the setup phase of M10's run_session -------------------

    @classmethod
    async def open(cls, workspace, model, trace, *, tool_runner=None,
                   max_turns: int | None = None, env=_AUTO,
                   project_memory: str | None = None,
                   budget: Budget | None = None, summarize=None,
                   fork_of: dict | None = None, hook_specs=(),
                   places: dict | None = None, hooks=None,
                   system: str | None = None, specs=None,
                   extensions: tuple[Extension, ...] = (),
                   agent: str | None = None,
                   wrap_up: str | None = None,
                   handoff_after_compactions: int | None = None,
                   security=_AUTO, egress_allow: tuple = (),
                   tool_shapes: int | None = None,
                   system_append: str = "", max_cost_usd: float | None = None,
                   profile: str | None = None, bus=None,
                   permissions=None, approve=None, add_dirs: tuple = (),
                   stream: bool = False, approve_network=None,
                   context_layout: int | None = None, git=_AUTO,
                   user_memory: bool = False, table_pricing: bool = True,
                   memory_files: tuple = (), checkpoints: bool = False,
                   name: str | None = None, ask=None, commands: dict | None = None,
                   extensions_ignored: tuple = (), nested=None, agents_md: bool = False,
                   skills_listing: dict | None = None,
                   spend: "Spend | None" = None, agent_def: dict | None = None,
                   shared_stops=None,
                   taint_state=None, mcp_servers: dict | None = None,
                   approve_mcp=None, defer_mcp: bool = False,
                   facts: int | None = None, anchor: int | None = None,
                   compaction: int | None = None, prompt: int | None = None) -> "Session":
        s = cls()
        # M20 (A1): the ledger. A child is handed its parent's; a top-level
        # session opens its own. `shared_stops`: replay's -- the turns where a
        # recorded child stopped because its SIBLINGS spent the money.
        s.spend = spend if spend is not None else Spend(max_cost_usd)
        s.owns_spend = spend is None
        s.shared_stops = shared_stops
        # M20 (E8): a user's or a project's agent, recorded whole in the
        # child's session_start, so replay rebuilds it without the file.
        s.agent_def = agent_def
        s.bg = None                    # M20: the background registry (core/background.py)
        # M18: who answers exit_plan and ask_user -- ask(kind, payload) -> Reply.
        # None: nobody (the Gym, headless print mode). Not configuration: the
        # TOOLS are, and the profile decided them from this (P6). M19: hx is
        # about to wait for a person -- Notification hooks hear of it first.
        s.ask = s._noticed(ask)
        s.commands = dict(commands or {})
        s.extensions_ignored = tuple(extensions_ignored)
        s.name = name                          # M17 (SES-8): --name, recorded in session_start
        # M16 (walkthrough section 09): where memory and the git snapshot go.
        # New sessions are layout 2; replay passes the recorded one (1 if absent).
        s.layout = context_layout if context_layout is not None else LAYOUT
        # How the budget is projected (ANCHOR) and how read coverage is kept
        # (Facts.VERSION). New sessions get today's; replay passes the
        # recorded ones, 1 when absent -- the behaviour those traces ran.
        s.anchor = anchor if anchor is not None else ANCHOR
        s.facts_version = facts if facts is not None else Facts.VERSION
        s.compaction_version = compaction if compaction is not None else COMPACTION
        # Which base prompt: 1, the Gym's SYSTEM (and every trace without the
        # field); 2, the CLI's own (loop.CLI_SYSTEM). The profile asks for 2.
        s.prompt_version = prompt if prompt is not None else 1
        # M16 (K5): price unreported costs from core/models.json. Replay passes
        # what the session recorded, so a pre-M16 cost limit replays as it ran.
        s.table_pricing = table_pricing
        # M15 (SBX-2): who answers "may a command reach this host?". None:
        # M9's headless refusal, exactly.
        s.approve_network = approve_network
        # M14: preview replies as they are generated. A front end with someone
        # watching sets it (hx chat, --verbose, --include-partial-messages);
        # the Gym does not, so its numbers stay comparable.
        s.stream = stream
        # M13. None means Permissions.builtin(): acceptEdits, no files read --
        # the Gym's configuration and every library caller's: explicit,
        # recorded, the same on every machine. Front ends pass what
        # core/profile.py resolved from settings. Permissions are NOT prefix
        # (P7): nothing here reaches the model's request.
        from .permissions import Permissions
        s.permissions = permissions or Permissions.builtin()
        s.permissions.workspace = Path(workspace).resolve()
        s.approve, s.add_dirs = approve, tuple(add_dirs)
        if bus is not None:
            s.bus = bus           # M12: a caller that subscribed before anything ran
        s.workspace, s.model, s.trace = workspace, model, trace
        s.max_turns = max_turns if max_turns is not None else _loop.MAX_TURNS
        s.fork_of, s.agent = fork_of, agent
        s.wrap_up, s.handoff_after_compactions = wrap_up, handoff_after_compactions
        s.egress_allow, s.extensions = tuple(egress_allow), tuple(extensions)
        s.hook_specs, s.places = tuple(hook_specs), places
        # M12. Configuration, so recorded in session_start and handed back by
        # replay (I5): --append-system-prompt's text, the cost limit, and which
        # profile built this session (core/profile.py).
        s.system_append, s.max_cost_usd, s.profile = system_append or "", max_cost_usd, profile
        # M12: the tool SHAPE version these specs were built on. Replay passes
        # the recorded one with the specs it rebuilt; live sessions run today's.
        from .tools.specs import SHAPE_VERSION
        s.tool_shapes = tool_shapes or SHAPE_VERSION
        s._attach(trace)
        # max_turns is a parameter, not just the constant, because it is
        # configuration and the trace records it. Replay re-runs a session under
        # the cap it was recorded with. From M11 it caps each EXCHANGE.
        #
        # A fresh ToolLayer per session unless one is supplied. Its
        # read-before-edit state must not outlive the session: a read from a
        # session that ended an hour ago cannot be allowed to authorise an edit
        # now.
        s.box = s.layer = s.proxy = None
        if tool_runner is None or hooks is None:
            await s._build_sandbox()
        if hooks is None:
            hooks = s._live_hooks()
        s.hooks = hooks
        # M21 (MCP-1..3): the person's servers, started contained and together;
        # what the model will see of them is decided here, once, and recorded
        # (X4). Live only: replay rebuilds the specs from the record.
        s.mcp_ready = None
        if mcp_servers and tool_runner is None:
            from ext import mcp as ext_mcp
            if defer_mcp:
                # M22 (NFR-1, D7): the interactive front end. Whether each
                # server may start is asked now; the handshakes run behind the
                # prompt, and the first message waits for them (_join_mcp) --
                # before session_start, so the record is what M21 wrote.
                rest = await ext_mcp.connect_later(s, dict(mcp_servers), approve=approve_mcp)
                if rest is not None and rest.review_first:
                    # a project's tools, never reviewed: a person is asked, so now
                    e = await rest
                    if e is not None:
                        extensions = (*extensions, e)
                        s.extensions = tuple(extensions)
                elif rest is not None:
                    s.mcp_ready = asyncio.get_running_loop().create_task(rest.coro)
            else:
                e = await ext_mcp.connect_all(s, dict(mcp_servers), approve=approve_mcp)
                if e is not None:
                    extensions = (*extensions, e)
                    s.extensions = tuple(extensions)
        # M7. The tool list and the system text are CONFIGURATION, per session:
        # a subagent brings its own base (`system`, `specs`); an extension adds a
        # block and some schemas. With no extensions they are the module
        # constants, byte for byte, so every M1-M6 fixture keeps its prefix_sha.
        s._base_system = system or (_loop.CLI_SYSTEM if s.prompt_version >= 2 else _loop.SYSTEM)
        s._base_specs = list(specs if specs is not None else tools.SPECS)
        # M9. Captured once, recorded, and passed back by replay -- like env. A
        # pre-M9 trace replays with security=None: no clause, no marking, no taint.
        if security is _AUTO:
            security = boundary.Security.capture()
        s.security = security
        s.extensions = tuple(extensions)
        s._assemble_tools()
        if hasattr(s.hooks, "nonce"):
            s.hooks.nonce = security.nonce if security is not None else None   # M19 (E6)
        s.taint_state = None
        if tool_runner is None and security is not None and security.taint:
            s.taint_state = taint.Taint.for_session(workspace)
        if taint_state is not None:
            # M20 (A5): a child observes into the Taint its gate judges by --
            # the copy the parent folds back. M7's search child never did.
            s.taint_state = taint_state
        s._wire_mcp()
        s._own_runner = tool_runner is None
        if tool_runner is None:
            tool_runner = s._runner_stack()
            # M20: background work, where an extension asked for it and the
            # host backend can run it. Live only: replay passes its own runner.
            if any(e.name == "background" and e.wrap for e in extensions) \
                    and s.box is not None and s.box.backend != "docker":
                from .background import Background, Notices, root_for
                s.bg = Background(s, root_for(trace))
                s.notices = Notices(s.bg)
                s.layer.background_ok = True
        if s.layer is not None:                                   # replay has no layer
            s.layer.overwrite_needs_read = profile is not None    # M22 (TOOL-1): not the Gym
        s.tool_runner = tool_runner
        # Captured ONCE, here -- the caller's job, never _loop.assemble()'s -- and
        # recorded, so replay rebuilds the identical opening message.
        if env is _AUTO:
            env = Env.capture(config.SANDBOX)
        s.env = env
        if project_memory is None:
            # M16 (CTX-1): the CLI profile reads the hierarchy, the user's own
            # file included; everyone else keeps M4's discovery (K8).
            paths = (memory.hierarchy(workspace, user=True, agents_md=agents_md) if user_memory
                     else memory.discover(workspace))
            mem = memory.load_memory(paths, s._memory_guard(workspace))
            project_memory, memory_files = mem.text, mem.files
            s.compact_instructions = mem.compact_instructions
        else:
            s.compact_instructions = memory.compact_instructions(project_memory or "")
        s.project_memory = project_memory
        s.memory_files = tuple(memory_files)
        # M16 (CTX-4): the git snapshot, captured once. _AUTO: the caller did not
        # ask (the Gym, library callers) -- no snapshot, so their openings stay
        # byte-identical. True: capture now (the CLI profile). A dict: replay.
        if git is True:
            git = GitSnapshot.capture(workspace)
        elif isinstance(git, dict):
            git = GitSnapshot.from_json(git)
        elif git is _AUTO or git is False:
            git = None
        s.git = git
        nonce = security.nonce if security is not None else None
        s.git_block = git.render(nonce) if git is not None else ""
        # M5. The budget is configuration, like max_turns: recorded, and
        # replay passes the recorded one back. The summariser is the second
        # model call path, injected so replay can serve it from the recording.
        # The contextBudget setting (docs/config.md), else HX_CONTEXT_BUDGET's
        # value: the env layer is one of the settings' layers, so a file above
        # it wins, as it does for maxToolRounds.
        s.configured_budget = int(settings.value(s, "contextBudget", config.CONTEXT_BUDGET))
        if budget is None:
            # M16 (CTX-5, MOD-6): never more than the model's real window minus
            # its output reserve, when the table knows the window.
            tokens, s.budget_from = models.budget_tokens(
                s.configured_budget, models.lookup(model.name), getattr(model, "max_tokens", None))
            # M22 (CFG-3): autoCompact false is the ablation arm's switch,
            # set by a person -- the session stops at the budget instead.
            budget = Budget(tokens=tokens, enabled=settings.value(s, "autoCompact", True))
        else:
            s.budget_from = "caller"           # replay's recorded budget, a Gym arm's
        s.budget = budget
        # M19 (E5): the user's and the project's skills, listed in the opening
        # message within 1% of the budget. The form is recorded; replay passes
        # it back, so the same bytes are rebuilt.
        s.skills_block, s.skills_listing = "", None
        entries = [x for e in s.extensions if e.name == "skills"
                   for x in e.config.get("skills") or ()]
        if any(x.get("source") in ("user", "project") for x in entries):
            from ext.skills import more_listing
            form = (skills_listing or {}).get("form")
            text, form = more_listing(entries, max(1, (budget.tokens or 131072) // 100), form)
            if text:
                s.skills_block = text
                s.skills_listing = {"form": form, "tokens": estimate(text)}
        # M20 (E5): agents a person defined, listed beside those skills. The
        # agent tool's own words name only the built-ins, so they are the same
        # in every project; this text comes from the recorded entries.
        s.agent_defs = {}
        for e in s.extensions:
            if e.name == "agents":
                from ext import agents as ag
                s.agent_defs = {x["name"]: x for x in e.config.get("agents") or ()}
                text = ag.listing_entries(e.config.get("agents") or ())
                if text:
                    s.skills_block = (s.skills_block + "\n\n" + text) if s.skills_block else text
        # M19 (CTX-2): memory below the workspace, on demand -- the CLI's
        # Nested, replay's RecordedNested, or nothing (the Gym, K8).
        if nested is True:
            s.nested = memory.Nested(workspace, agents_md=agents_md,
                                     guard=s._memory_guard(workspace))
        else:
            s.nested = nested or None
        s.summarize = summarize if summarize is not None else Summarizer(model)
        s.ledger, s.facts = Ledger(), Facts(s.facts_version)
        # The projection anchor and the totals: SESSION state (section 09).
        s.tok_in = s.tok_out = 0
        s.last = None             # the anchor: the previous reply's reported usage
        s.last_reply = 0          # ...and that reply's size as it will be re-sent
        s.appended: list[str] = []  # added to the history since that reply
        s.since: int | None = None  # turns since the last compaction; None = never
        s.n_compactions = 0
        s.summary_cost = 0.0
        s.rejections_total = 0
        # M12: what this session has cost, as the provider reported it, and how
        # many responses reported nothing (the cost limit is then a lower bound).
        s.cost_usd = 0.0
        s.unpriced = 0
        # M16: /context's anchor bookkeeping. After a compaction nothing is
        # exact until the next response is counted (section 11).
        s.compacted_since_anchor = False
        s.after_tokens = 0
        s.provider = None                  # set by the front end that built the model
        s.spec_json = [asdict(t) for t in s.session_specs]
        # M17 (CKP-1): the file half of every checkpoint -- the CLI profile's,
        # beside its trace. Never the Gym's, never replay's (nothing executes
        # there), so their sessions write nothing new anywhere.
        if checkpoints and s.layer is not None and getattr(trace, "path", None):
            from .checkpoints import Checkpoints
            s.checkpoints = Checkpoints.for_trace(workspace, trace.path, trace.session_id)
            s._wire_checkpoints()
        return s

    def _assemble_tools(self) -> None:
        """The tool block and the system text from the base and the extensions.
        Run at open, and once more when deferred MCP servers arrive (M22) --
        never after session_start: from there the prefix is frozen (PR-3)."""
        exts = self.extensions
        self.session_specs = [*self._base_specs, *(sp for e in exts for sp in e.specs)]
        self.session_system = system_for(exts, self._base_system)
        if self.system_append:
            # M12: after the base prompt and its extension blocks, before the
            # boundary clause -- part of the prefix, so recorded and replayed.
            self.session_system += "\n\n" + self.system_append
        if self.security is not None and self.security.nonce:
            self.session_system += "\n\n" + boundary.CLAUSE   # static: the prefix stays shared

    async def _join_mcp(self) -> None:
        """M22: the servers started behind the prompt, joined before the first
        message is recorded. Usually long done."""
        t, self.mcp_ready = getattr(self, "mcp_ready", None), None
        if t is None:
            return
        e = await t
        if e is None:
            return
        self.extensions = (*self.extensions, e)
        self._assemble_tools()
        self.spec_json = [asdict(sp) for sp in self.session_specs]
        self._wire_mcp()
        if self._own_runner:
            self.tool_runner = self._runner_stack()

    async def _cancel_mcp(self) -> None:
        """Leaving before the first message: stop the handshakes; mcp.close()
        then ends any server that already started."""
        t, self.mcp_ready = getattr(self, "mcp_ready", None), None
        if t is not None and not t.done():
            t.cancel()
        if t is not None:
            try:
                await t
            except BaseException:                  # noqa: BLE001 -- leaving anyway
                pass

    def _wire_mcp(self) -> None:
        """M21 (X5, X6): what the gate and taint know about each MCP tool, and
        who says a host may receive data."""
        if self.mcp is not None:
            self.permissions.mcp = self.mcp.info()
        if self.taint_state is not None:
            self.taint_state.mcp = self.permissions.mcp
            self.taint_state.names_host = self.permissions.names_host

    def _wire_checkpoints(self) -> None:
        self.layer.before_write = self.checkpoints.before_write
        self.layer.after_write = self.checkpoints.after_write

    def _attach(self, trace) -> None:
        self.trace = trace
        trace.bus = self.bus

    def _can_ask_network(self) -> bool:
        """M15: someone can be asked, and the proxy is reachable from the
        sandbox -- seatbelt only (bubblewrap and Docker: M9's known gaps)."""
        if getattr(self, "approve_network", None) is None or config.SANDBOX == "docker":
            return False
        try:
            return egress.backend() == "seatbelt"
        except Exception:                                  # noqa: BLE001
            return False

    def _learn_egress(self, key: str) -> None:
        from .output import tilde
        from .permissions import LocalFile
        f = LocalFile(Path(self.workspace))
        f.add_egress(key)
        host, _, port = key.rpartition(":")
        self.trace.emit("egress_learned", host=host, port=int(port), file=tilde(f.path))

    async def _build_sandbox(self) -> None:
        # M9: an allowlist means a proxy, the sandbox's one route out (§10).
        # M15: so does someone to ask -- an empty list then asks, host by host.
        ask = self._can_ask_network()
        if self.egress_allow or ask:
            self.proxy = await EgressProxy(self.egress_allow, egress.Secrets(self.workspace),
                                           self.trace,
                                           ask=self.approve_network if ask else None,
                                           learn=self._learn_egress).start()
        # M9: the protect_paths prefixes are read-only to PROGRAMS too --
        # one list for both layers (core/egress.protected_from).
        self.box = sandbox.Sandbox(self.workspace, backend=config.SANDBOX,
                                   write_extra=getattr(self, "add_dirs", ()),
                                   protect=egress.protected_from(self.hook_specs),
                                   proxy_port=self.proxy.port if self.proxy else None,
                                   env=getattr(self.permissions.eff, "env", None) or {})
        if config.SANDBOX == "docker" and os.getenv("HX_WARM", "1") != "0":
            # M22 (SBX-3): one container for the session, started now in the
            # background -- the prompt never waits for it (D7); the first bash
            # call does. HX_WARM=0 keeps M3's container per command.
            from .warm import WarmContainer
            self._warm_held = []
            self.box.warm = WarmContainer(self.box, self.trace.session_id, emit=self._warm_emit)
            self.box.warm.start()
        self.layer = tools.ToolLayer(self.workspace, sandbox=self.box)
        # M22: grep holds each file it opens to the read deny rules NOW in force.
        self.layer.read_denied = (lambda p: getattr(self, "permissions", None) is not None
                                  and self.permissions.read_denied(p))
        # M21 (TOOL-8): over the cap goes to a file the model can read.
        from .outputs import Outputs
        self.outputs = Outputs.for_session(self.trace, self.box)
        self.layer.outputs = self.outputs

    def _warm_emit(self, kind: str, **fields) -> None:
        """M22: the warm container's events -- held until session_start, then
        written in order (as MCP's are)."""
        if getattr(self, "started", False):
            self.trace.emit(kind, **fields)
        else:
            self._warm_held.append((kind, fields))

    async def _close_warm(self) -> None:
        w = getattr(self.box, "warm", None) if self.box is not None else None
        if w is not None:
            await w.close()                    # docker rm -f: every process with it

    def _live_hooks(self) -> Hooks:
        # M6. Replay passes RecordedHooks instead: it never runs a hook. With
        # no specs this is inert -- M5 behaviour, exactly.
        hooks = Hooks(list(self.hook_specs),
                      HookCtx(self.workspace, self.box, self.layer, self.places or {},
                              trace=self.trace,
                              mode=lambda: self.permissions.mode,     # M19: the mode NOW
                              trace_path=str(getattr(self.trace, "path", "") or "") or None),
                      self.trace)
        sec = getattr(self, "security", None)
        hooks.nonce = sec.nonce if sec is not None else None
        if any(sp.builtin == "diff_audit" for sp in self.hook_specs):
            from ext.builtins import tree_snapshot      # M9: the "before" of the diff
            hooks.ctx.start.update(tree_snapshot(self.workspace))
        return hooks

    def _runner_stack(self):
        # The stack, outermost first: hooks -> policy gate -> [extensions] ->
        # tool layer -> sandbox. Each is a runner wrapping a runner. M18 (P1,
        # walkthrough section 07): the gate moved above the extensions. M7 had
        # it below them, so a skill's script ran without the gate seeing it --
        # harmless until a mode (plan) had to stop programs from running.
        secrets = (egress.Secrets(self.workspace, extra=self.mcp_secrets)
                   if self.box.egress != "off" else None)
        self.floor_secrets = secrets
        if self.taint_state is not None:       # M12: taint resolves from bash's directory
            self.taint_state.where = lambda: self.layer.cwd
        inner = self.layer.run
        for e in reversed(self.extensions):    # the first extension is outermost
            if e.wrap:
                # M18: a wrapper that takes the session gets it (the planning
                # tools act on the mode, the trace and the person).
                inner = (e.wrap(inner, session=self) if _accepts(e.wrap, "session")
                         else e.wrap(inner))
        gate = policy.PolicyGate(inner, self.box, self.trace,
                                 taint=self.taint_state, secrets=secrets,
                                 permissions=self.permissions, approve=self.approve,
                                 hooks=self.hooks if isinstance(self.hooks, Hooks) else None,
                                 where=lambda: self.layer.root / self.layer.cwd)
        return HookedRunner(gate, self.hooks, self.layer, turn=lambda: self.turn)

    # ---------- the first message writes session_start ------------------------

    def _begin(self, text: str) -> None:
        """session_start carries the first message as `task`, so a one-exchange
        session's trace is what M10 wrote, field for field."""
        if self.started:
            return
        box, hooks = self.box, self.hooks
        self.trace.emit(
            "session_start", task=text, workspace=str(self.workspace),
            model=self.model.name, max_turns=self.max_turns,
            env=self.env.to_json() if self.env else None,
            memory=self.project_memory or None,   # text, so replay can rebuild it
            # M16: where memory and the snapshot went, what was loaded, and the
            # snapshot itself -- all recorded, so replay rebuilds the bytes.
            context_layout=self.layout,
            # Each only when past version 1, so an older session_start is unchanged.
            **({"anchor": self.anchor} if self.anchor > 1 else {}),
            **({"facts": self.facts_version} if self.facts_version > 1 else {}),
            **({"compaction": self.compaction_version} if self.compaction_version > 1 else {}),
            **({"prompt": self.prompt_version} if self.prompt_version > 1 else {}),
            memory_files=list(self.memory_files) or None,
            git=self.git.to_json() if self.git is not None else None,
            budget_from=self.budget_from, table_pricing=self.table_pricing,
            route_provider=config.ROUTE_PROVIDER or None,
            unsafe_prefix_experiment=config.UNSAFE_PREFIX_EXPERIMENT or None,
            budget=self.budget.to_json(), chars_per_token=CHARS_PER_TOKEN,
            estimator=ESTIMATOR,
            max_tokens=getattr(self.model, "max_tokens", None),
            fork_of=self.fork_of,
            hooks=[hook_spec_json(h) for h in hooks.specs] or None,
            hooks_sha=hooks.sha if hooks.specs else None,
            # M7. Replay rebuilds the prefix from these and TODAY's code.
            agent=self.agent,
            extensions=[e.to_json() for e in self.extensions] or None,
            tools=[sp.name for sp in self.session_specs],
            # M9: what contained this session's programs.
            egress=({**box.egress_json(), "allow": sorted(self.egress_allow) or None}
                    if box is not None else None),
            security=self.security.to_json() if self.security is not None else None,
            # M10: which harness ran, by content.
            components=components.versions(),
            # M12: the parameter shapes, versioned like the words above.
            tool_shapes=self.tool_shapes,
            # M12: configuration a front end chose; replay hands it back.
            profile=self.profile, max_cost_usd=self.max_cost_usd,
            system_append=self.system_append or None,
            # M17: whether this session keeps checkpoints, and its name (SES-8).
            **({"checkpoints": True} if self.checkpoints is not None else {}),
            **({"name": self.name} if self.name else {}),
            # M19: what the loader found -- commands by name, source and hash;
            # what was not loaded and why; the opening listing's form; whether
            # nested memory is on. Each only when present: an M18 session's
            # session_start is unchanged.
            **({"commands": [{"name": c.name, "source": c.source, "kind": c.kind, "sha": c.sha}
                             for c in sorted(self.commands.values(), key=lambda c: c.name)]}
               if self.commands else {}),
            **({"extensions_ignored": list(self.extensions_ignored)}
               if self.extensions_ignored else {}),
            **({"skills_listing": self.skills_listing} if self.skills_listing else {}),
            **({"nested": True} if self.nested is not None else {}),
            # M20: a defined agent's whole definition (E8), in its child's trace.
            **({"definition": self.agent_def} if self.agent_def else {}))
        # A hook config inside the workspace is never loaded -- it would be code
        # execution by cloning a repository -- and never silently ignored either.
        # M13: what decides what may run -- mode, trust, layers and their
        # hashes, every rule with its source, what was ignored and why (P8).
        self.trace.emit("permissions_loaded", **self.permissions.to_json())
        if self.mcp is not None:
            self.mcp.flush()                   # M21: each server's start, after session_start
        for kind, fields in getattr(self, "_warm_held", ()):
            self.trace.emit(kind, **fields)    # M22: the warm container, held until now
        self._warm_held = []
        for rel in WORKSPACE_CONFIGS:
            if (Path(self.workspace) / rel).exists():
                self.trace.emit("hook_config_ignored", path=rel)
        loaded_project = any(x.get("source") == "project" for e in self.extensions
                             if e.name == "skills" for x in e.config.get("skills") or ())
        for rel in WORKSPACE_SKILL_DIRS:
            if rel == ".hx/skills" and loaded_project:
                continue                       # M19: a trusted folder's skills were loaded
            if (Path(self.workspace) / rel).exists():
                self.trace.emit("skill_config_ignored", path=rel)
        self.started = True

    # ---------- send: one exchange ---------------------------------------------

    @property
    def busy(self) -> bool:
        """An exchange is running: Ctrl-C means interrupt, not exit."""
        return self._running is not None

    def events(self):
        """Every recorded event as it is written, plus display-only events."""
        return self.bus.subscribe()

    async def send(self, text: str, attached: list | None = None, *,
                   origin: str | None = None) -> ExchangeResult:
        opened_by = origin          # M20 (A9): "task", or None for a person's message
        if self._running is not None:
            raise SessionBusy("an exchange is running: interrupt() it or wait")
        if self.closed:
            raise RuntimeError("the session is closed")
        if not self.started:
            await self._join_mcp()     # M22: servers connected behind the prompt
        w = getattr(self.box, "warm", None) if not self.started and self.box is not None else None
        if w is not None:
            await w.known()        # M22: session_start records the image by ID (~50 ms, once)
        self._begin(text)                                   # session_start, once
        self.exchange += 1
        n = self.exchange
        # M17 (section 09): a rewind's note rides on the next message. The note
        # is a function of the recorded rewind, so it is NOT in the recorded
        # text: replay's own rewind() sets the same note, and adds it the same way.
        note, self.pending_note = self.pending_note, None
        if note:
            attached = [*(attached or []), {"kind": "rewind_note", "chars": len(note)}]
        # M19 (CMD-3): a custom command says which file its text came from.
        origin, self.pending_attach = self.pending_attach, None
        if origin:
            attached = [*(attached or []), *origin]
        # M18 (P2, P7): the mode crossing the plan boundary, files changed since
        # the last message. Recorded as FACTS; the words are note_text()'s.
        # M19: SessionStart and UserPromptSubmit hooks, the same way.
        notes = await self.notes.take(n, text)
        self.trace.emit("exchange_start", exchange=n,
                        # exchange 1's text is session_start.task already
                        text=text if n > 1 else None,
                        # M15: what !cmd and @path attached; the text has them already
                        **({"attached": attached} if attached else {}),
                        **({"notes": notes} if notes else {}),
                        # M20 (A9): an exchange a task's notice opened, no person
                        **({"origin": opened_by} if opened_by else {}))
        blocked = next((x for x in notes if x.get("kind") == "prompt_blocked"), None)
        if blocked is not None:
            # M19: a UserPromptSubmit hook said no. The message never enters
            # the history and no request is made; the person sees the reason.
            self.last_blocked = blocked
            self.bus.display("prompt_blocked", hook=blocked["hook"], reason=blocked.get("reason", ""))
            self.trace.emit("exchange_end", exchange=n, stop_reason="prompt_blocked",
                            rounds=0, turn=turn_index(self.history), input_tokens=0,
                            output_tokens=0, reply_sha=digest(""), error=None)
            return ExchangeResult(n, "prompt_blocked", 0, "", 0, 0, None)
        # M19 (CMD-3): a user command's allowed-tools, for this exchange only.
        scoped = []
        for a in attached or ():
            if a.get("kind") == "command" and a.get("allow") and a.get("source") != "project":
                from . import rules as _rules
                for r in a["allow"]:
                    rule = _rules.parse(r, source="command", path=f"command:{a['name']}",
                                        anchor=Path(self.workspace))
                    self.permissions.rules["allow"].append(rule)
                    scoped.append(rule)
        # M17 (CKP-1): the checkpoint opens BEFORE the message enters, so a
        # rewind to #n means "as things were when I was about to send n".
        self.states[n] = self._state_now(n, text)
        self.path.append(n)
        if self.checkpoints is not None:
            from .checkpoints import fingerprint
            self._fp_for = self.checkpoints.open(n, text)
            # Section 08: in a thread, overlapped with the model call; awaited
            # before the first tool runs, never before the request.
            self._fp_task = asyncio.ensure_future(asyncio.to_thread(fingerprint, self.workspace))
        for x in notes:
            if x.get("kind") == "mode":
                self.mode_told = x["mode"]
        told = note_text(notes, exit_plan=any(sp.name == "exit_plan"
                                              for sp in self.session_specs),
                         nonce=self.security.nonce if self.security is not None else None)
        full = "\n\n".join(t for t in (note, told, text) if t) if (note or told) else text
        if not self.history:
            # The opening: protected (M5). M17: "empty", not "exchange 1" -- a
            # rewind to #1 empties the history, and the next message opens it.
            self.history = [UserStep(full)]
        else:
            self.history.append(UserStep(full, exchange=n))
            self.appended.append(full)                      # M5's projection counts it
        self.requests.observe(n, text)
        self._interrupt, self._why = False, "user"
        self._running = asyncio.create_task(self._exchange(n))
        try:
            return await self._running
        finally:
            self._running = None
            self._phase = _Phase()
            for rule in scoped:                             # M19: the exchange is over
                if rule in self.permissions.rules["allow"]:
                    self.permissions.rules["allow"].remove(rule)
            await self._settle_fp()                         # an exchange that ran no tool

    def _state_now(self, n: int, text: str) -> ConversationState:
        layer = getattr(self, "layer", None)
        return ConversationState(
            n, text, tuple(self.history), dict(layer.read_at) if layer is not None else {},
            (self.last, self.last_reply, tuple(self.appended), self.compacted_since_anchor,
             self.after_tokens, self.since),
            copy.deepcopy(self.ledger), copy.deepcopy(self.facts), copy.deepcopy(self.requests),
            copy.deepcopy(self.tasks), self.mode_told,
            tuple(sorted(getattr(self.nested, "settled", ()) or ())))

    async def _settle_fp(self) -> None:
        """M17 (section 08): hand the checkpoint's fingerprint to the store.
        Shielded: an interrupt during the wait must not lose the walk."""
        t = self._fp_task
        if t is None or self.checkpoints is None:
            return
        try:
            fp = await asyncio.shield(t)
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001 -- a gap, said so
            fp = None
        if self._fp_task is t:
            self._fp_task = None
            self.checkpoints.observe(fp, owner=getattr(self, "_fp_for", None))

    def steer(self, text: str) -> None:
        """M15. A message for the RUNNING exchange: it enters at the next batch
        boundary (H2). If the exchange ends first, take_queued() returns it, and
        the front end sends it as the next exchange."""
        if self._running is None:
            raise RuntimeError("no exchange is running: send() it")
        if text.strip():
            self.steers.put(text)

    @property
    def queued(self) -> list[str]:
        return [t for t, _ in getattr(self.steers, "items", ())]

    def take_queued(self) -> list[str]:
        out = self.queued
        if hasattr(self.steers, "items"):
            self.steers.items = []
        return out

    def _deliver_steers(self, x: "_Exchange", turn: int) -> None:
        for text, waited in self.steers.take(turn):
            self.trace.emit("user_steer", exchange=x.n, turn=turn, text=text,
                            queued_ms=waited)      # a fact about the run, like latency_ms
            msg = f"{STEER_HEAD}\n{text}"
            self.history.append(UserStep(msg))
            self.appended.append(msg)              # M5's projection counts it
            self.requests.observe(x.n, text)       # survives compaction verbatim (M11)

    def interrupt(self, why: str = "user") -> None:
        if self._running is None or self._interrupt:
            return                                # idempotent: Esc twice is one interrupt
        self._interrupt, self._why = True, why
        self._running.cancel()

    def _cfg(self, system_text: str | None = None) -> ContextConfig:
        """M16: one place builds the context config, layout included."""
        return ContextConfig(system=system_text if system_text is not None else self.session_system,
                             memory=self.project_memory, git=self.git_block, layout=self.layout,
                             skills=self.skills_block)

    def view_now(self):
        """The next request as assemble() would build it (for /context)."""
        # Before the first message, the opening without a task: the head, env,
        # snapshot and memory the first request will carry.
        return _loop.assemble({"history": self.history or [UserStep("")]}, self.env, self._cfg())

    def projected_now(self) -> int:
        if ((self.compacted_since_anchor and self.anchor < 2)
                or (self.last is None and not self.compacted_since_anchor)):
            return self.after_tokens or 0
        return self._projection()

    def _projection(self, view=None) -> int:
        """M5's projection of the next request, from the best anchor there is.

        After a compaction the last count described a history that no longer
        exists, so the anchor is the compacted history's estimate (after_tokens)
        plus what was added since -- until the next response is counted.
        Projecting from the stale count is what stopped a session on
        context_budget right after /compact had made room. Before any count,
        a cold estimate of the whole request `view`, so the first request is
        held to the budget too.
        """
        if self.anchor >= 2 and self.compacted_since_anchor:
            return project(None, self.appended, cold=self.after_tokens or 0)
        if self.last is not None:
            return project(self.last, self.appended, reply=self.last_reply)
        return cold_size(view, self.session_specs) if view is not None else 0

    def cached_share(self) -> float:
        u = self.last
        return (u.cached_tokens / u.input_tokens) if u is not None and u.input_tokens else 0.0

    async def compact_now(self, focus: str = "") -> dict:
        """M16 (CTX-5): /compact [focus]. Between exchanges only (a control, K3).
        The same compaction as M5's, trigger "manual"; recorded with the
        exchange it followed, so replay lands it there."""
        if self.busy:
            raise RuntimeError("/compact waits for the exchange to end")
        if not self.started or self.last is None and not self.history[1:]:
            raise NothingToCompact("nothing to compact yet")
        # Recorded at the turn it PRECEDES, as automatic compactions are (the
        # top of round N): replay's summariser finds it there.
        self.turn = turn_index(self.history) + 1
        return await self._compact(self.view_now(), "manual", projected=self.projected_now(),
                                   focus=focus, after_exchange=self.exchange)

    async def switch_model(self, name: str, model=None, build=None) -> dict:
        """M16 (MOD-1): /model. Between exchanges only. The prompt and tools do
        not change; the provider's cache does -- no model reads another's -- so
        the next request is cold, and its price is computed now from the anchor
        (K6). The budget follows the new window, and is recorded."""
        if self.busy:
            raise RuntimeError("/model waits for the exchange to end")
        info = models.lookup(name)
        if info.tools is False:
            raise ValueError(f"{name} cannot call tools; hx needs a model that can")
        if model is None:
            from .model import build as build_model
            model = (build or build_model)(self.provider or config.PROVIDER, name, deferred=True)
        T = self.projected_now()
        old = self.model.name
        cold = models.table_price(name, T)
        warm = models.table_price(old, T, cached=round(self.cached_share() * T))
        tokens, frm = models.budget_tokens(self.configured_budget, info,
                                           getattr(model, "max_tokens", None))
        budget = replace(self.budget, tokens=tokens) if tokens else self.budget
        ev = dict(old=old, new=model.name, after_exchange=self.exchange, cold_tokens=T,
                  est_cold_usd=cold, est_warm_usd=warm, budget=budget.to_json(),
                  budget_from=frm, tools_known=info.tools is not None)
        self.model, self.budget, self.budget_from = model, budget, frm
        self.summarize = Summarizer(model) if isinstance(self.summarize, Summarizer) else self.summarize
        if self.started:
            self.trace.emit("model_switch", **ev)
        return ev

    def apply_recorded_switch(self, ev: dict) -> None:
        """Replay (RecordedControls): the recorded budget, at the recorded point.
        The recorded doubles answer whatever the model is called."""
        self.budget = Budget.from_json(ev["budget"])
        self.budget_from = ev.get("budget_from", "setting")
        self.trace.emit("model_switch", **{k: v for k, v in ev.items()
                                           if k not in ("seq", "ts", "session", "type")})

    # ---------- M17: rewind (CKP-2..4, walkthrough sections 09-12) --------------

    def checkpoint_list(self) -> list[dict]:
        """The checkpoints of the current conversation, newest first, with
        what a code restore to each would do. Restore points come first when
        the newest change was a restore. For the menu and /rewind's listing."""
        from .checkpoints import fingerprint
        cps = self.checkpoints
        fp = fingerprint(self.workspace) if cps is not None else None
        rows = []
        if cps is not None:
            for m in reversed(cps.manifests):
                if m.kind != "restore":
                    break
                plan = cps.plan(m, fp)
                rows.append({"exchange": m.exchange, "undo": True, "prompt": m.prompt,
                             "files": [st.rel for st in plan.steps], "outside": plan.outside,
                             "outside_known": plan.outside_known, "summary": plan.summary(),
                             "external": [st.rel for st in plan.external]})
                break
        for n in reversed(self.path):
            st = self.states[n]
            row = {"exchange": n, "undo": False, "prompt": st.prompt, "files": [],
                   "outside": [], "outside_known": cps is not None, "summary": "",
                   "external": [], "code": cps is not None and cps.get(n) is not None}
            if row["code"]:
                plan = cps.plan(cps.get(n), fp)
                row.update(files=[x.rel for x in plan.steps], outside=plan.outside,
                           outside_known=plan.outside_known, summary=plan.summary(),
                           external=[x.rel for x in plan.external])
            rows.append(row)
        return rows

    async def rewind(self, to: int, mode: str, *, overwrite=(), undo: bool = False,
                     recorded: dict | None = None) -> dict:
        """CKP-2. A control (M16's K3): between exchanges only, recorded where
        it acts, and applied again by replay at the same place. `undo`: the
        target is the restore point after exchange `to` (code only, R7).
        `recorded`: replay -- the code half is taken from the record, because
        nothing executes there."""
        if self.busy:
            raise RuntimeError("/rewind waits for the exchange to end")
        if mode not in REWIND_MODES:
            raise ValueError(f"mode is one of {', '.join(REWIND_MODES)}")
        if undo and mode != "code":
            raise ValueError("undoing a restore is code only")
        if not undo and to not in self.path:
            raise ValueError(f"#{to} is not a checkpoint of this conversation")
        ev = {"after_exchange": self.exchange, "to_exchange": to, "mode": mode,
              **({"undo": True} if undo else {})}
        cps = self.checkpoints
        if recorded is not None:
            keys = ("restored", "skipped", "unchanged", "outside", "outside_known",
                    "restore_point", "changed_since")
            ev.update({k: recorded[k] for k in keys if k in recorded})
        elif cps is not None and (mode != "conversation" or cps.get(to) is not None):
            from .checkpoints import fingerprint
            target = cps.get(to, "restore" if undo else "message")
            if target is None:
                raise ValueError(f"no code checkpoint {'r' if undo else '#'}{to} "
                                 "(expired, or the session kept none)")
            fp_now = await asyncio.to_thread(fingerprint, self.workspace)
            plan = cps.plan(target, fp_now)
            if mode == "conversation":
                ev["changed_since"] = sorted({x.rel for x in plan.steps} | set(plan.outside))
                cps.observe(fp_now)
            else:
                ev.update(cps.apply(plan, self.exchange, overwrite))
                point = getattr(cps, "last_point", None) if ev.get("restore_point") else None
                cps.observe(fp_now, owner=point)
        if mode in ("both", "conversation"):
            st = self.states[to]
            self.history = list(st.history)
            if self.layer is not None:
                self.layer.read_at = dict(st.read_at)          # section 09's table
            (self.last, self.last_reply, appended, self.compacted_since_anchor,
             self.after_tokens, self.since) = st.anchor
            self.appended = list(appended)
            self.ledger, self.facts = copy.deepcopy(st.ledger), copy.deepcopy(st.facts)
            self.requests = copy.deepcopy(st.requests)
            # M18: the list and the approval as the conversation knew them; a
            # rewind past the plan-mode note announces plan mode again.
            had = bool(self.tasks.items)
            self.tasks = copy.deepcopy(st.tasks) if st.tasks is not None else Tasks()
            if had or self.tasks.items:
                ev["tasks"] = [dict(i) for i in self.tasks.items]   # the footer folds it
            self.mode_told = st.mode_told
            if self.nested is not None:                      # M19: deliveries after #to forgotten
                getattr(self.nested, "restore", lambda _: None)(st.nested)
            self.path = [x for x in self.path if x < to]     # #to and later leave the path
            self.branch += 1
            self.turn = turn_index(self.history)
            ev.update(branch=self.branch, turn_after=self.turn, prompt=st.prompt)
        ev["context_tokens"] = self.projected_now()          # the footer folds this (M15)
        self.notes.settle()           # M18: what the rewind restored is not "someone else"
        if self.started:
            self.trace.emit("rewind", **ev)
        from .checkpoints import note_for
        self.pending_note = note_for(mode, ev)
        return ev

    def rename(self, name: str) -> dict:
        """SES-8. Recorded, so the trace stays the only source of a name: the
        current one is the last in the file."""
        from .store import check_name
        name, old = check_name(name), self.name
        self.name = name
        if self.started:
            self.trace.emit("session_renamed", name=name, old=old)
        return {"name": name, "old": old}

    async def _compact(self, view, trigger: str, *, projected: int,
                       force_eviction: bool = False, focus: str = "",
                       after_exchange: int | None = None) -> dict:
        self.n_compactions += 1
        self._phase = _Phase("compaction")
        # M6: PreCompact -- "persist state that must survive". Fails open: the
        # budget binds, and compaction cannot wait on a broken hook. Its
        # context goes INTO the block, so replay serves it from the trace.
        pre = await self.hooks.run("PreCompact", {"trigger": trigger,
                                                  "projected": projected,
                                                  "ledger": self.ledger.render()},
                                   turn=self.turn)
        extra = "\n".join(f'<hook-context name="{r.hook}">\n{r.context}\n</hook-context>'
                          for r in pre if r.context)
        self.history, ev = await compact(
            self.history, view, turn=self.turn, trigger=trigger, budget=self.budget,
            ledger=self.ledger, facts=self.facts, summarize=self.summarize,
            tools=self.session_specs, n=self.n_compactions,
            force_eviction=force_eviction, extra=extra,
            requests=self.requests.render(self.compaction_version),
            focus=focus, instructions=self.compact_instructions,
            tasks=self.tasks.render(),                 # M18: protected, verbatim
            version=self.compaction_version,
            nonce=self.security.nonce if self.security is not None else None)
        self._phase = _Phase()
        if self.nested is not None:
            self.nested.reset()            # M19: delivered memory was summarised away
        sc = ev["summary_cost_usd"]
        if sc is None and self.table_pricing and ev.get("summary_input_tokens"):
            # M16 (K5): the same rule as a response -- reported, else the table.
            sc = models.table_price(self.model.name, ev["summary_input_tokens"] or 0,
                                    ev.get("summary_cached_tokens") or 0, 0,
                                    ev.get("summary_tokens") or 0)
        self.summary_cost += sc or 0.0
        self.cost_usd += sc or 0.0
        if sc:
            (self.spend.own if self.owns_spend else self.spend.child)(sc)   # M20 (A1)
        b = self.budget
        # M16: /context re-anchors on the next counted response.
        self.compacted_since_anchor, self.after_tokens = True, ev["after_tokens"]
        if self.anchor >= 2:
            self.appended = []             # after_tokens already counts the kept history
        manual = {"after_exchange": after_exchange} if after_exchange is not None else {}
        self.trace.emit("compaction", turn=self.turn, projected=projected,
                        budget=b.tokens,
                        high=b.high_water if b.tokens else None,
                        low=b.low_water if b.tokens else None, **ev, **manual)
        return ev

    async def _complete(self, system, history, plan, previews):
        kw = {"cache": plan}
        if previews is not None:
            fn = self.model.complete
            if _accepts(fn, "on_delta"):
                kw["on_delta"] = previews
            if _accepts(fn, "on_retry"):
                kw["on_retry"] = previews.reset
        return await self.model.complete(system, history, self.session_specs, **kw)

    def _context_assembled(self, assembled) -> None:
        system, history = assembled.system, list(assembled.history)
        self.trace.emit(
            "context_assembled", turn=self.turn, n_steps=len(history),
            # The stable head of the context: identical every turn until a
            # prompt or a tool description changes.
            prefix_sha=digest({"system": system, "tools": self.spec_json}),
            context_sha=digest([step_json(st) for st in history]))

    def _record_model_error(self, exc: ModelError) -> None:
        # Record every attempt before the error leaves, so a failed seed's
        # trace says WHY -- the eval runner only sees the exception.
        for a in exc.attempts:
            self.trace.emit("model_retry", turn=self.turn, **a)
        self.trace.emit("model_error", turn=self.turn, kind=exc.kind,
                        error=str(exc.cause)[:300])

    async def _exchange(self, n: int) -> ExchangeResult:
        x = _Exchange(n)
        trace, budget, env, hooks = self.trace, self.budget, self.env, self.hooks
        try:
            for x.rounds in range(1, self.max_turns + 1):
                # The round number comes from the history, not a loop counter:
                # M10's `turn` exactly for exchange 1. M17: a POSITION -- after a
                # rewind it repeats, and replay keys by (branch, turn).
                self.turn = turn_index(self.history) + 1
                turn = self.turn
                stop = self._cost_stop(turn)
                if stop is not None:
                    # M12. Top of the round: every call of the last round has its
                    # answer (I1), so this is the one place a stop leaves a history
                    # a resume can send. Right after the response that crossed the
                    # line would strand its tool calls. M20 (A1): the parent stops
                    # on what it has been handed (settled); a child on what the
                    # whole session has spent (total).
                    trace.emit("cost_stop", turn=turn, cost_usd=round(self.cost_usd, 6),
                               max_cost_usd=self.max_cost_usd,
                               unpriced_responses=self.unpriced, **stop)
                    x.stop_reason = "max_budget"
                    self.turn -= 1                     # this round never happened
                    x.rounds -= 1
                    break
                if x.rounds > 1:
                    # M15 (H2). The previous round's batch is complete: every call
                    # has its answer (I1) and no request is in flight -- the one
                    # point in the loop where the conversation is whole. After the
                    # cost check (a round that will not happen takes no message),
                    # before compaction (which must see it).
                    self._deliver_steers(x, turn)
                    # M20 (A9): then background notices -- the person first.
                    self._deliver_notices(x, turn)
                system_text = self.session_system
                if (self.wrap_up and x.rounds == self.max_turns and x.rounds > 1):
                    # M7: a subagent's last allowed round. Ask for the answer
                    # while one round remains -- the move M5 made for a
                    # truncated reply.
                    self.history.append(UserStep(self.wrap_up))
                    self.appended.append(self.wrap_up)
                    trace.emit("wrap_up", turn=turn)
                if config.UNSAFE_PREFIX_EXPERIMENT:
                    # The plan's deliberate experiment: a fresh timestamp ahead
                    # of everything, every turn. _loop.assemble() stays pure.
                    system_text = (f"Current time: {datetime.datetime.now().isoformat()}"
                                   f"\n\n{self.session_system}")
                cfg = self._cfg(system_text)
                state = {"history": self.history}

                # M5 -- the trigger. Top of the round: every result of the
                # previous round is appended and no call is in flight.
                if (budget.force_turns and turn in budget.force_turns
                        and budget.enabled and self.last is not None):
                    # The stress arm (M5): compact at a fixed turn, whatever size.
                    try:
                        await self._compact(_loop.assemble(state, env, cfg), "forced",
                                            projected=project(self.last, self.appended,
                                                              reply=self.last_reply))
                        self.since = 0
                        state = {"history": self.history}
                    except NothingToCompact:
                        pass
                if budget.tokens and (self.last is not None or self.anchor >= 2):
                    # Before the first counted response there is nothing to
                    # compact, but the request is still held to the ceiling.
                    counted = self.last is not None
                    projected = self._projection(
                        None if counted or self.compacted_since_anchor and self.anchor >= 2
                        else _loop.assemble(state, env, cfg))
                    if (counted and budget.enabled and projected > budget.high_water
                            and self.handoff_after_compactions is not None
                            and self.n_compactions >= self.handoff_after_compactions):
                        # M8. Prefer a chosen boundary -- a handoff -- to another
                        # lossy rewrite (curriculum 3.1).
                        trace.emit("handoff", turn=turn, projected=projected,
                                   compactions=self.n_compactions)
                        x.stop_reason = "handoff"
                        self.turn -= 1                 # this turn never happened
                        x.rounds -= 1
                        break
                    if counted and budget.enabled and projected > budget.high_water:
                        try:
                            ev = await self._compact(_loop.assemble(state, env, cfg),
                                                     "projected", projected=projected)
                            projected, self.since = ev["after_tokens"], 0
                            state = {"history": self.history}
                        except NothingToCompact:
                            pass                       # the ceiling below decides
                    if projected > budget.tokens:
                        # The token ceiling (curriculum 1.1).
                        trace.emit("budget_stop", turn=turn, projected=projected,
                                   budget=budget.tokens, enabled=budget.enabled)
                        x.stop_reason = "context_budget"
                        self.turn -= 1                 # this turn never happened
                        x.rounds -= 1
                        break

                assembled = _loop.assemble(state, env, cfg)
                system, history = assembled.system, list(assembled.history)
                self._context_assembled(assembled)

                # One call, one normalised Turn.
                t0, t0_mono = time.perf_counter(), time.monotonic()
                previews = Previews(self.bus, turn) if self.stream else None
                self._phase = _Phase("model", previews=previews)
                try:
                    reply = await self._complete(system, history, assembled.plan, previews)
                except ContextExceeded as exc:
                    # The provider's real window disagreed with our estimate. One
                    # emergency compaction -- eviction only -- then ONE retry.
                    for a in exc.attempts:
                        trace.emit("model_retry", turn=turn, **a)
                    trace.emit("model_error", turn=turn, kind=exc.kind,
                               error=str(exc.cause)[:300])
                    try:
                        await self._compact(assembled, "context_length",
                                            projected=project(self.last, self.appended,
                                                              reply=self.last_reply),
                                            force_eviction=True)
                    except NothingToCompact:
                        raise exc from None
                    self.since = 0
                    assembled = _loop.assemble({"history": self.history}, env, cfg)
                    system, history = assembled.system, list(assembled.history)
                    self._context_assembled(assembled)
                    self._phase = _Phase("model", previews=previews)
                    reply = await self._complete(system, history, assembled.plan, previews)
                if previews is not None:
                    previews.flush()             # every preview BEFORE the record (S6)
                self._phase = _Phase()
                latency_ms = round((time.perf_counter() - t0) * 1000)
                for a in reply.meta.get("retries", []):
                    trace.emit("model_retry", turn=turn, **a)

                self.tok_in += reply.usage.input_tokens
                self.tok_out += reply.usage.output_tokens
                # M16 (K5): reported, else the table, else unknown -- never 0.
                cost, cost_source = models.price(self.model.name, reply.usage,
                                                 table_ok=self.table_pricing)
                if cost is None:
                    self.unpriced += 1
                else:
                    self.cost_usd += cost
                    if self.owns_spend:
                        self.spend.own(cost)
                    else:
                        self.spend.child(cost)       # M20: the parent's money
                if reply.usage.input_tokens:
                    self.compacted_since_anchor = False      # counted again: exact
                x.tok_in += reply.usage.input_tokens
                x.tok_out += reply.usage.output_tokens
                trace.emit(
                    "model_response", turn=turn,
                    finish_reason=reply.finish_reason,
                    input_tokens=reply.usage.input_tokens,
                    output_tokens=reply.usage.output_tokens,
                    cached_tokens=reply.usage.cached_tokens,
                    cache_write_tokens=reply.usage.cache_write_tokens,
                    cost_usd=reply.usage.cost_usd,
                    # M16: where the session's cost for this response came from;
                    # cost_usd keeps its meaning ("as billed, when reported").
                    cost_source=cost_source,
                    **({"est_cost_usd": cost} if cost_source == "table" else {}),
                    served_by=reply.meta.get("served_by"),
                    injected=reply.meta.get("injected") or None,
                    resolved_model=reply.meta.get("resolved_model"),
                    wire_prefix_sha=reply.meta.get("wire_prefix_sha"),
                    latency_ms=latency_ms,
                    # M14: the first delta's arrival, when streamed. A fact about the
                    # call like latency_ms: recorded, never compared by replay.
                    ttft_ms=(round((previews.first_at - t0_mono) * 1000)
                             if previews is not None and previews.first_at else None),
                    since_compaction=self.since,
                    text=reply.text,
                    # A call that is never executed -- M3 denies it -- still happened.
                    tool_calls=[call_json(c) for c in reply.tool_calls])

                self.history.append(AssistantStep(reply))
                if reply.text:
                    x.last_text = reply.text
                if reply.usage.input_tokens:
                    self.last, self.last_reply, self.appended = (
                        reply.usage, reply_size(reply), [])
                else:
                    # No reported size: keep the last real anchor; count this
                    # reply as new content on top of it.
                    self.appended.append(reply.text + "".join(c.raw_args
                                                              for c in reply.tool_calls))
                if self.since is not None:
                    self.since += 1

                if not reply.tool_calls:
                    if reply.finish_reason == "length":
                        # M5: a reply cut off at max_tokens with no tool call is
                        # NOT a finished exchange. Ask for one step; twice in a
                        # row, stop and say why.
                        x.truncated_in_a_row += 1
                        trace.emit("reply_truncated", turn=turn,
                                   output_tokens=reply.usage.output_tokens,
                                   text_chars=len(reply.text),
                                   in_a_row=x.truncated_in_a_row)
                        if x.truncated_in_a_row > _loop.MAX_TRUNCATED:
                            x.stop_reason = "output_limit"
                            break
                        self.history.append(UserStep(_loop.TRUNCATED_NUDGE))
                        self.appended.append(_loop.TRUNCATED_NUDGE)
                        continue
                    # M6 -- the Stop gate. A reply with no tool calls is a CLAIM
                    # that the task is done; a Stop hook checks it.
                    self._phase = _Phase("stop")
                    block = await hooks.stop(turn, reply.text, x.rejections)
                    self._phase = _Phase()
                    if block is not None:
                        if x.rejections >= _loop.MAX_STOP_REJECTIONS:
                            trace.emit("stop_rejected", turn=turn, rejections=x.rejections,
                                       hook=block.hook, reason=block.reason)
                            x.stop_reason = "stop_rejected"
                            break
                        x.rejections += 1
                        self.rejections_total += 1
                        # M19 (E6): a project hook's reason reaches the model as data
                        shown = replace(block, reason=hooks.said(block, block.reason))
                        msg = _loop.rejection_message(shown, x.rejections, _loop.MAX_STOP_REJECTIONS)
                        trace.emit("stop_rejection", turn=turn, n=x.rejections,
                                   hook=block.hook, reason=block.reason,
                                   message_sha=digest(msg),
                                   **({"source": block.source} if block.source else {}))
                        self.ledger.observe_stop(turn, block)   # survives compaction
                        self.history.append(UserStep(msg))
                        self.appended.append(msg)               # M5's projection counts it
                        continue
                    x.stop_reason = "end_turn"
                    break
                x.truncated_in_a_row = 0
                await self._run_tools(reply, assembled, x)
                if x.refused_in_a_row >= _loop.MAX_BUDGET_REFUSALS:
                    # M7. A spawn cap that only returns an error is a trap, not a
                    # budget: three refusals in a row end the exchange.
                    trace.emit("tool_budget_stop", turn=turn, refusals=x.refused_in_a_row)
                    x.stop_reason = "tool_budget"
                    break
        except ModelError as exc:
            # A failed call ends the EXCHANGE. The history is untouched (the call
            # produced nothing), so the user can simply send again.
            self._record_model_error(exc)
            x.stop_reason, x.error = "model_error", exc
        except asyncio.CancelledError:
            if not self._interrupt:
                # Somebody else's cancellation -- a parent abandoning a subagent.
                # M7's rule: end the trace, never swallow it.
                await self._abort("cancelled")
                raise
            return await self._on_interrupt(x)
        except _replay_interrupt() as exc:
            return await self._on_interrupt(x, recorded=exc.event)
        return self._end_exchange(x)

    async def _run_tools(self, reply, assembled, x: _Exchange) -> None:
        trace, turn, security = self.trace, self.turn, self.security
        # M7 fix: the room ALL of this turn's results may fill, decided before
        # any is appended.
        room = turn_room(self.history, assembled, self.budget, self.session_specs,
                         projected=project(self.last, self.appended, reply=self.last_reply),
                         reply=reply_size(reply),
                         compact_next=(turn + 1) in self.budget.force_turns)
        # M9: each result is shown inside the boundary's wrapper, whose tokens
        # come out of the same room.
        wrap_cost = (estimate(boundary.mark("", security.nonce)) + 1
                     if security is not None and security.nonce else 0)
        fitter = (TurnClamp(*room, len(reply.tool_calls), overhead=wrap_cost)
                  if room else None)
        for seg in segments(reply.tool_calls, self._together):
            # M20 (A3): a segment's starts in call order, before any of it runs;
            # its ends and results in call order after it has all finished. A
            # segment of one is the M19 loop exactly, so every older trace and
            # every Gym session takes this path unchanged.
            for call in seg:
                trace.emit("tool_call_start", turn=turn, id=call.id,
                           tool=call.name, args=call.args, raw_args=call.raw_args)
            self._phase = _Phase("tools", seg[0].id, time.perf_counter(),
                                 calls=tuple(c.id for c in seg))
            if self._fp_task is not None:
                # M17 (section 08): the checkpoint's fingerprint, before any tool
                # can change a file. Started with the request, so done by now.
                await self._settle_fp()
            try:
                if len(seg) == 1:
                    done = [await self._one_call(seg[0])]
                else:
                    # AGT-3 (A2): read-only agents, together. gather returns in
                    # ARGUMENT order whatever order the children finish in.
                    done = await asyncio.gather(*(self._one_call(c) for c in seg))
            finally:
                if self.proxy is not None:
                    self.proxy.cancel_asks()   # M15: no dialog outlives its command
            self._phase = _Phase()
            for call, (result, ms) in zip(seg, done):
                if result.cost_usd:
                    self.spend.arrived(result.cost_usd)      # M20 (A1): settled on arrival
                # M8: shown as the trace will hold it.
                result = replace(result, output=trace.as_recorded(result.output))
                # M5: the protected evidence, kept as it happens.
                self.ledger.observe(turn, call, result,
                                    data=boundary.should_mark(security, result.error_kind))
                # M18 (P5): the task list and the approved plan, from the call and
                # its result -- which replay serves back, so it rebuilds them too.
                self.tasks.observe(turn, call, result)
                if call.name == "exit_plan" and result.ok:
                    self.mode_told = self.permissions.mode   # the result told it: no note
                seen = clamp(result.output, self.budget)
                if fitter is not None:
                    seen = fitter.fit(call, result.output if seen is None else seen) or seen
                self.facts.observe(turn, call,
                                   result if seen is None else replace(result, output=seen))
                trace.emit("tool_call_end", turn=turn, id=call.id,
                           output_chars=len(result.output), output=result.output,
                           ok=result.ok, error_kind=result.error_kind,
                           exit_code=result.exit_code,
                           truncated=result.truncated or seen is not None,
                           changed=result.changed,
                           # M22: only when `changed` is the shell's estimate
                           **({"changed_known": False} if not result.changed_known else {}),
                           # M22: only when write_file made the file
                           **({"created": True} if result.created else {}),
                           # M14: recorded for the screen, never seen by the model
                           **({"diff": result.diff, "diff_stat": list(result.diff_stat)}
                              if result.diff else {}),
                           output_sha=digest(result.output),
                           ms=ms,
                           **({"cost_usd": result.cost_usd} if result.cost_usd else {}),
                           # M21 (TOOL-8): the whole, as a blob; the file's path
                           **({"spilled": {k: result.spilled[k] for k in ("path", "bytes", "sha")},
                               "spilled_text": result.spilled["text"]}
                              if result.spilled else {}))
                seen = result.output if seen is None else seen
                if self.taint_state is not None:
                    self.taint_state.observe(call.name, call.args, result.ok, result.error_kind)
                # M9: data reaches the model inside the session's wrapper.
                if boundary.should_mark(security, result.error_kind):
                    if boundary.spoof_suspected(seen):
                        trace.emit("spoof_suspected", turn=turn, id=call.id)
                    seen = boundary.mark(seen, security.nonce)
                # M19 (CTX-2): memory for a subtree, outside the data -- it is
                # memory, with the standing of the root HX.md (M13), not tool output.
                if (self.nested is not None and call.args is not None
                        and (result.ok or result.error_kind == "memory_first")):
                    for m in self.nested.take(turn, call):            # RecordedNested in replay
                        m = {**m, "text": trace.as_recorded(m["text"])}
                        trace.emit("memory_loaded", turn=turn, call_id=call.id, path=m["path"],
                                   chars=m["chars"], sha=m["sha"], why=m["why"],
                                   **({"cut": m["cut"]} if m.get("cut") else {}), text=m["text"])
                        seen += memory.memory_block(m)
                self.history.append(ToolStep(call.id, call.name, seen))
                self.appended.append(seen)
                x.refused_in_a_row = (x.refused_in_a_row + 1
                                      if result.error_kind == "budget" else 0)
        if fitter is not None and fitter.cut:
            trace.emit("turn_clamp", turn=turn, **fitter.to_json())

    def _bg_live(self, trace) -> None:
        """M20, on resume. A new registry -- IDs continue where the record
        left off, so b1 is never two tasks -- and every task the record shows
        started but never ended is LOST: hx died with it (or the reaper
        stopped it). It is ended in the trace now, and the next message says so."""
        self.bg, self.notices = None, None
        if not (any(e.name == "background" and e.wrap for e in self.extensions)
                and self.box is not None and self.box.backend != "docker"):
            return
        from .background import Background, BgTask, Notices, root_for
        from .trace import read
        self.bg = Background(self, root_for(trace))
        self.notices = Notices(self.bg)
        self.layer.background_ok = True
        rec = read(trace.path)
        ended = {e["id"] for e in rec.of("task_end")}
        for e in rec.of("task_start"):
            k = "agent" if e["kind"] == "agent" else "bash"
            self.bg.n[k] = max(self.bg.n[k], int(e["id"][1:]))
            if e["id"] not in ended:
                t = BgTask(e["id"], e["kind"], e["what"], e["call_id"],
                           Path(e.get("path") or ""), status="lost")
                self.bg.items[t.id] = t
                self.bg._ended(t)

    def to_background(self) -> str | None:
        """M20 (TUI-6): Ctrl+B. The foreground bash command running now
        becomes a task -- same process group, its output so far and from now
        on in the task's file -- and its call returns at once. None when
        nothing movable is running (no bash, or no registry)."""
        layer = self.layer
        r = getattr(layer, "current", None) if layer is not None else None
        if r is None or self.bg is None or r.detached.is_set():
            return None
        from .background import TaskLimit, _show
        call_id = self._phase.call_id if self._phase.at == "tools" else ""
        try:
            t = self.bg.adopt(r, layer.current_cmd, call_id or "")
        except TaskLimit:
            return None
        layer.moved_to = {"id": t.id, "path": _show(t.path)}
        return t.id

    def _memory_guard(self, workspace) -> "memory.Guard":
        """M22: memory is read as read_file reads -- with the read deny rules
        in force when it is read (the permissions object, looked up then)."""
        from .store import hx_home
        ws = Path(workspace).resolve()
        return memory.Guard(memory.repo_root(ws) or ws,
                            user_roots=(hx_home(), Path.home() / ".hx"),
                            read_denied=lambda p: getattr(self, "permissions", None) is not None
                            and self.permissions.read_denied(p))

    async def _one_call(self, call) -> tuple[ToolResult, int]:
        """One call of a segment: the runner, timed. M19's body, moved."""
        t1 = time.perf_counter()
        if call.args is None:
            # The adapter could not parse the arguments. Hand the failure
            # back as tool output so the model can retry.
            return ToolResult(
                output=("Error: arguments were not valid JSON. Re-issue "
                        "the call with a valid JSON object. Got: "
                        f"{call.raw_args[:200]}"),
                ok=False, error_kind="bad_args"), 0
        # M22 (review 5.4): a write into a directory whose memory the model
        # has not seen is refused once, before any gate or hook, and the
        # memory is delivered with the refusal. Live only (`pending` is
        # Nested's): replay's StubTools serves the recorded refusal, so a
        # record says which writes were held, and an older one holds none.
        held = getattr(self.nested, "pending", None)
        files = held(call) if held is not None else []
        if files:
            return ToolResult(
                output=memory.MEMORY_FIRST.format(
                    files=", ".join(files), path=call.args.get("path"),
                    verb="edit" if call.name == "edit_file" else "write"),
                ok=False, error_kind="memory_first"), 0
        result = await self.tool_runner(call, self.workspace)
        return result, round((time.perf_counter() - t1) * 1000)

    def _together(self, call) -> bool:
        """M20 (A2). A foreground agent whose tools only read. A writer runs
        alone; a background start returns at once, so it gains nothing from
        company. Decided from the recorded entries, so replay agrees."""
        if call.name != "agent" or not isinstance(call.args, dict) or call.args.get("background"):
            return False
        d = self.agent_defs.get(str(call.args.get("type", "")))
        if d is None:
            return False
        from ext.agents import READ_ONLY
        return d.get("tools") is not None and set(d["tools"]) <= READ_ONLY

    def _cost_stop(self, turn: int) -> dict | None:
        """M20 (A1). None, or the extra fields of the cost_stop to record."""
        if self.max_cost_usd is None:
            return None
        if self.owns_spend:
            # The parent: its own responses and what its children's reports
            # brought back -- every term of it is in the parent's own record.
            if self.spend.settled >= self.max_cost_usd:
                kids = round(self.spend.settled - self.cost_usd, 6)
                return {"children_usd": kids} if kids > 0 else {}
            return None
        # A child: its own spending, recomputed by replay ...
        if self.cost_usd >= self.max_cost_usd:
            return {"scope": "own"}
        # ... or its siblings', which is outside this trace: served from the
        # record in replay, like an interrupt.
        if self.shared_stops is not None:
            return {"scope": "shared"} if (self.branch, turn) in self.shared_stops else None
        if self.spend.exhausted():
            return {"scope": "shared", "total_usd": round(self.spend.total, 6)}
        return None

    def _deliver_notices(self, x: "_Exchange", turn: int) -> None:
        """M20 (A8). Live, the registry's finished tasks; in replay, the
        recorded task_notice events. This code runs in both."""
        if self.notices is None:
            return
        from .background import notice_text
        for n in self.notices.take(turn):
            n = {**n, "tail": self.trace.as_recorded(n.get("tail") or ""),
                 "report": self.trace.as_recorded(n.get("report") or "")}
            self.trace.emit("task_notice", exchange=x.n, turn=turn, **n,
                            tail_sha=digest(n["tail"]))
            if n.get("cost_usd"):
                self.spend.arrived(n["cost_usd"])        # A1: a background agent's cost
            sec = self.security
            msg = notice_text(n, nonce=sec.nonce if sec is not None else None)
            self.history.append(UserStep(msg))
            self.appended.append(msg)

    # ---------- interrupt ------------------------------------------------------

    async def _on_interrupt(self, x: _Exchange, recorded: dict | None = None
                            ) -> ExchangeResult:
        """Repair the history for the phase the exchange was in (I1), record
        where it landed (I6), end the exchange. Live and replayed interrupts
        both come here -- replay tests THIS code, not a copy."""
        if recorded is None:
            task = asyncio.current_task()
            if hasattr(task, "uncancel"):         # 3.11+: we consumed OUR cancellation
                task.uncancel()
            p, why = self._phase, self._why
        else:
            p, why = (_Phase(recorded["at"], recorded.get("in_flight"),
                             calls=tuple(recorded.get("in_flight_all") or ())),
                      recorded["why"])
        repaired: list[str] = []
        if p.at == "tools":
            # M20: every call of a segment was in flight, and has a start.
            flying = set(p.calls or (p.call_id,))
            for c in unanswered(self.history):
                text = INTERRUPTED_CALL if c.id in flying else NOT_RUN
                if c.id in flying:                # it has a tool_call_start: give it an end
                    self.trace.emit("tool_call_end", turn=self.turn, id=c.id,
                                    output=text, output_chars=len(text), ok=False,
                                    error_kind="interrupted", exit_code=None,
                                    truncated=False, changed=False,
                                    output_sha=digest(text), ms=p.elapsed_ms())
                self.history.append(ToolStep(c.id, c.name, text))
                self.appended.append(text)
                repaired.append(c.id)
        elif p.at in ("model", "compaction"):
            self.history.append(UserStep(INTERRUPTED_REPLY))
            self.appended.append(INTERRUPTED_REPLY)
        shown = None
        if p.previews is not None:
            p.previews.flush()
            shown = p.previews.shown or None
        self.trace.emit("interrupted", exchange=x.n, turn=self.turn, at=p.at,
                        in_flight=p.call_id if p.at == "tools" else None,
                        **({"in_flight_all": list(p.calls)}
                           if p.at == "tools" and len(p.calls) > 1 else {}),
                        repaired=repaired, why=why,
                        # M14: how much of the dropped reply a person SAW. A number,
                        # never the text: the history keeps M11's placeholder.
                        **({"shown_chars": shown} if shown else {}))
        x.stop_reason = "interrupted"
        self.steers.give_back()                  # M15 (H4): nothing sent on anyone's behalf
        return self._end_exchange(x)

    # ---------- the end of an exchange, and of a session -----------------------

    def _end_exchange(self, x: _Exchange) -> ExchangeResult:
        self.notes.settle()             # M18 (CTX-7): the baseline for the next message
        # M9: the final reply, as an interface may RENDER it. History keeps
        # what the model said; callers that show the reply use this.
        reply = x.last_text
        if self.box is not None and self.box.egress != "off" and reply:
            reply, hits = egress.scrub_reply(reply, self.egress_allow,
                                             egress.Secrets(self.workspace))
            if hits:
                self.trace.emit("reply_scrubbed",
                                images=sum(h != "secret" for h in hits),
                                secrets="secret" in hits,
                                hosts=sorted({egress.host_port(h) for h in hits
                                              if h != "secret"}))
        self.trace.emit("exchange_end", exchange=x.n, stop_reason=x.stop_reason,
                        rounds=x.rounds, turn=turn_index(self.history),
                        input_tokens=x.tok_in, output_tokens=x.tok_out,
                        reply_sha=digest(x.last_text),
                        error=str(x.error)[:300] if x.error else None)
        sync = getattr(self.trace, "sync", None)
        if sync:
            sync()                                  # section 14: one fsync per exchange
        return ExchangeResult(x.n, x.stop_reason, x.rounds, reply, x.tok_in, x.tok_out,
                              x.error)

    async def close(self, stop_reason: str = "closed") -> dict:
        """The teardown phase of M10's run_session: provenance, session_end,
        SessionEnd hooks, the proxy, the lock."""
        if self.closed:
            return self._summary(stop_reason)
        self.closed = True
        if self.bg is not None:
            # M20 (A6, NFR-2): nothing outlives the session -- every task
            # stopped, each with its task_end, before session_end.
            await self.bg.close("session_closed")
        await self._cancel_mcp()               # M22: handshakes still running at the prompt
        if self.mcp is not None:
            await self.mcp.close()             # M21: every server, EOF then its group
        await self._close_warm()               # M22: the session's container
        if self.checkpoints is not None and self.started:
            # M17 (section 08): close the open stretch and keep the fingerprint,
            # so a resumed session knows what changed while hx was not running.
            from .checkpoints import fingerprint
            await self._settle_fp()
            try:
                fp = await asyncio.to_thread(fingerprint, self.workspace)
            except Exception:                                 # noqa: BLE001
                fp = None
            self.checkpoints.close(fp)
        if self.started:
            if self.taint_state is not None:
                self.taint_state.prov.save(self.workspace)  # M9: survives windows
            self.trace.emit("session_end", stop_reason=stop_reason, turns=self.turn,
                            input_tokens=self.tok_in, output_tokens=self.tok_out,
                            compactions=self.n_compactions,
                            stop_rejections=self.rejections_total)
            # Observe-only, fail-open: the session is already over.
            await self.hooks.run("SessionEnd", {"stop_reason": stop_reason,
                                                "turns": self.turn})
            drain = getattr(self.hooks, "drain", None)
            if drain is not None:
                await drain()                      # M19: a Notification still running
        await self._release()
        return self._summary(stop_reason)

    async def _abort(self, stop_reason: str) -> None:
        """M7's path: a foreign cancellation still ends the trace, or this
        session's tokens and cost vanish from every rollup."""
        self.closed = True
        if self.bg is not None:
            await self.bg.close("session_closed")
        await self._cancel_mcp()
        if self.mcp is not None:
            await self.mcp.close()
        await self._close_warm()
        self.trace.emit("session_end", stop_reason=stop_reason, turns=self.turn,
                        input_tokens=self.tok_in, output_tokens=self.tok_out,
                        compactions=self.n_compactions,
                        stop_rejections=self.rejections_total)
        await self._release()

    async def _release(self) -> None:
        if self.proxy is not None:
            await self.proxy.close()
            self.proxy = None
        own = getattr(self, "_web_proxy", None)
        if own is not None:                    # M21: web_fetch's own, when the session had none
            await own.close()
            self._web_proxy = None
        sync = getattr(self.trace, "sync", None)
        if sync:
            sync()
        release = getattr(self.trace, "release", None)
        if release:
            release()
        self.bus.close()

    def _summary(self, stop_reason: str) -> dict:
        return {"stop_reason": stop_reason, "turns": self.turn,
                "input_tokens": self.tok_in, "output_tokens": self.tok_out,
                "compactions": self.n_compactions,
                "stop_rejections": self.rejections_total,
                "summary_cost_usd": round(self.summary_cost, 6),
                "session": self.trace.session_id,
                "trace": str(self.trace.path)}

    # ---------- resume (section 17) -------------------------------------------

    @classmethod
    async def resume(cls, path, model, *, workspace, bus=None, permissions=None,
                     approve=None, add_dirs: tuple = (), stream: bool = False,
                     approve_network=None, ask=None) -> "Session":
        """Replay the trace into a fresh Session, repair an unfinished exchange,
        then go live on the same file. Refuses what it cannot replay."""
        from .replay import compare, rebuild, unfinished_exchange
        from .trace import Trace, read
        path = Path(path)
        rec = read(path, torn_tail_ok=True)
        if not rec.of("session_start"):
            raise CannotResume(f"{path.name} holds no session: the process stopped "
                               "before its first message was recorded")
        start = rec.of("session_start")[0]
        if start.get("agent"):
            # A subagent's own trace, or an M8 shift: driven by its parent,
            # never resumed directly. (Extensions resume live since M12.)
            raise CannotResume(f"{path.stem} ran as the {start['agent']!r} agent; "
                               "agent sessions are resumed through their parent")
        s, replayed = await rebuild(rec, crash_ok=True)
        replayed.divergences = compare(rec, replayed, crashed=unfinished_exchange(rec))
        if replayed.divergences:
            d = replayed.divergences[0]
            raise CannotResume(
                f"today's harness does not replay {path.stem} (turn {d.turn}, {d.kind}). "
                "Resuming would continue from a state it cannot reproduce; "
                "start a new session.")
        # M17: the name is the last one in the file (SES-8); the rewinds tell
        # _go_live which restore points finished.
        s.name = name_of(rec)
        s.trace_rewinds = rec.of("rewind")
        # M19: nested memory delivered since the last compaction is still in
        # the history; a resumed session must not deliver it again.
        last = max((i for i, e in enumerate(rec.events) if e["type"] == "compaction"), default=-1)
        s.recorded_memory = [e for e in rec.events[last + 1:] if e["type"] == "memory_loaded"]
        if bus is not None:
            s.bus = bus           # M12: the caller subscribed first, to see the repair
        # M13: permissions are the operator's CURRENT policy, never recorded
        # configuration -- a rule revoked on Tuesday must not survive in a
        # Monday session resumed on Wednesday (walkthrough section 18).
        from .permissions import Permissions
        s.permissions = permissions or Permissions.builtin()
        s.permissions.workspace = Path(workspace).resolve()
        s.approve, s.add_dirs = approve, tuple(add_dirs)
        s.stream = stream
        s.approve_network = approve_network
        s.ask = s._noticed(ask)                    # M18: this process's person, if any
        await s._go_live(model, Trace.reopen(path), Path(workspace), replayed, start)
        return s

    def _noticed(self, ask):
        """M19: hx is about to wait for a person -- Notification hooks hear of
        it first (fire and forget; the hooks of the moment, live or recorded)."""
        if ask is None:
            return None

        async def asked(kind, payload):
            notify = getattr(self.hooks, "notify", None)
            if notify is not None:
                notify(kind, f"hx is waiting for you: {kind}")
            return await ask(kind, payload)
        return asked

    async def _go_live(self, model, trace, workspace, replayed, start: dict) -> None:
        """Swap the recorded doubles for live parts (walkthrough section 17):
        history and config are kept; sandbox, proxy, hooks, runner, summariser
        and trace writer are rebuilt; the read-before-edit record is dropped on
        purpose; taint is re-derived from the recorded calls."""
        from ext.hooks import spec_from_json
        self.model, self.workspace = model, workspace
        self._attach(trace)
        self.summarize = Summarizer(model)
        specs = tuple(spec_from_json(d) for d in start.get("hooks") or [])
        # M19: a resumed session is live and runs its hooks -- so trust is
        # checked again. A project's hooks do not run in a folder that is no
        # longer trusted at this content.
        trusted = getattr(self.permissions.eff, "trust", "none") in ("trusted", "flag")
        self.hook_specs = tuple(h for h in specs if h.source != "project" or trusted)
        self.egress_allow = tuple((start.get("egress") or {}).get("allow") or ())
        self.places = {}
        await self._build_sandbox()
        self.hooks = self._live_hooks()
        if start.get("extensions"):
            # M12: the runners replay left out, bound to this process. The
            # replay just compared the prefix they produce, so the words match.
            from ext import rebuild as rebuild_ext
            live = dict(workspace=workspace, trace=trace, model=model,
                        backend=config.SANDBOX, hook_specs=self.hook_specs,
                        protect=egress.protected_from(self.hook_specs))
            self.extensions = tuple(rebuild_ext(d, live) for d in start["extensions"])
            for d in start["extensions"]:
                if d.get("name") == "mcp":
                    # M21 (section 15): the prefix as recorded; servers from
                    # today's configuration, behind today's trust.
                    from core.mcp import config as mcp_config
                    from ext import mcp as ext_mcp
                    found = mcp_config.load(workspace, trusted=trusted)
                    await ext_mcp.resume(self, d, found.servers)
        self.taint_state = None
        if self.security is not None and self.security.taint:
            self.taint_state = taint.Taint.for_session(workspace)
            self.taint_state.sources.extend(taint.sources_of(replayed.calls))
        self._wire_mcp()
        if start.get("checkpoints"):
            # M17 (CKP-5): the file half from disk; the conversation half was
            # just rebuilt by replay, one ConversationState per send().
            from .checkpoints import Checkpoints
            self.checkpoints = Checkpoints.for_trace(workspace, trace.path, trace.session_id)
            self._wire_checkpoints()
            names = {e.get("restore_point") for e in self.trace_rewinds}
            self.unfinished_restore = self.checkpoints.interrupted_restore(names)
        self.tool_runner = self._runner_stack()
        self._bg_live(trace)                       # M20: replay's RecordedNotices, swapped out
        self.steers = Steers(self)                 # M15: replay's RecordedSteers, swapped out
        # M18: replay's RecordedNotes, swapped out. read_at starts empty (M11),
        # so there is nothing to remind about until the agent reads again.
        # M19: SessionStart hooks hear "resume".
        self.notes = Notes(self, start="resume")
        if self.nested is not None:
            # M19 (CTX-2): live again, settled as the record says -- the
            # deliveries since the last compaction.
            settled = set()
            for e in getattr(self, "recorded_memory", ()):
                p = Path(e["path"]).parent.as_posix()
                while p not in ("", "."):
                    settled.add(p)
                    p = Path(p).parent.as_posix()
            n = memory.Nested(workspace, agents_md=getattr(self.permissions.eff, "agents_md", True),
                              guard=self._memory_guard(workspace))
            n.restore(settled | set(getattr(self.nested, "settled", ()) or ()))
            self.nested = n
        self.closed = False
        self.bus.reopen()
        for ev in replayed.unfinished or ():       # section 19: a crash, found late
            fields = {k: v for k, v in ev.items() if k not in ("seq", "ts", "session", "type")}
            trace.emit(ev["type"], **fields)
        trace.emit("session_resumed", exchange=self.exchange, turn=turn_index(self.history),
                   model=model.name, harness=_harness(), replay_ms=replayed.ms,
                   torn_tail_bytes=trace.torn_tail_bytes)
        trace.emit("permissions_loaded", **self.permissions.to_json())
        self.turn = turn_index(self.history)


def name_of(rec) -> str | None:
    """M17 (SES-8): a session's current name -- the last one its trace records."""
    name = (rec.of("session_start") or [{}])[0].get("name")
    for e in rec.of("session_renamed", "session_forked"):
        # A fork starts with the name it was given, or none: never its parent's.
        name = e.get("name") if e["type"] == "session_forked" else (e.get("name") or name)
    return name


def _harness() -> str:
    from .trace import harness_sha
    return harness_sha()


def _replay_interrupt():
    """ReplayInterrupt lives in replay.py, which imports this module; resolve
    it late so the two modules do not import each other at load time."""
    from .replay import ReplayInterrupt
    return ReplayInterrupt
