"""M20 (SES-10, TOOL-2) -- background tasks: work that outlives the call that
started it.

A task is a process group hx owns -- a bash command started with
run_in_background, or moved there with Ctrl+B -- or a read-only child session
(agent(..., background=true)). Each has an ID (b1, b2 for bash; a1 for
agents), an output file outside the workspace, a status, and exactly one
notice when it ends. It ends by itself, by stop_task or /tasks, or when the
session closes; a crashed hx's groups are reaped at the next start (A6).

Live only. Replay never builds one: it serves the call that started a task
from its recorded result, and each notice from task_notice, where it entered
(A8). WHEN a task ended is the wall clock's (task_end), and nothing compares
it.

In code the registry is `session.bg`: `session.tasks` is M18's task list.

Book: 1.6 (the execution environment: commands that outlive a call).
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import boundary
from .sandbox import DRAIN_S, FileSink, Running, group_alive, kill_group

LIMIT = 8                          # tasks running at once, per session: a loop guard
TAIL_LINES, TAIL_CHARS = 20, 2_000  # measurement 5: covers p90 output whole
CPU_S = 24 * 3600                  # a background command's CPU limit (a foreground one: 30 s)
STARTED = ("Started in the background as task {id}. Its output is written to {path}; "
           "read it with read_file. You will get a notice when it ends. Stop it with "
           "stop_task(id=\"{id}\") when you no longer need it.")
NO_TIMEOUT = (" (timeout does not apply in the background: a task runs until it ends "
              "or is stopped.)")
NOTICE = ("[hx: background task {id} ({what}) {how} after {secs} s. Output: {path}. "
          "The last lines:]\n{tail}")
NOTICE_AGENT = "[hx: background agent {id} ({what}) {how}. Its report:]\n{report}"
HOW = {"completed": "finished (exit 0)", "failed": "failed (exit {code})",
       "stopped": "was stopped ({why})", "lost": "stopped when hx exited"}
WHY = {"stop_task": "by stop_task", "/tasks": "by the person", "session_closed":
       "the session closed", "print_wait": "print mode stopped waiting"}
LOST = ("[hx: background task {id} ({what}) stopped when hx exited; start it again "
        "if you still need it.]")
FACTS = ("id", "kind", "what", "status", "exit_code", "ms", "path", "tail", "report",
         "cost_usd", "why")


class TaskLimit(RuntimeError):
    pass


@dataclass
class BgTask:
    id: str                         # b1, b2, ... for bash; a1, a2, ... for agents
    kind: str                       # "bash" | "agent"
    what: str                       # the command, or "explore: <brief>"
    call_id: str                    # the call that started it
    path: Path                      # the output file
    via: str = "tool"               # "tool" | "ctrl_b"
    status: str = "running"         # running | completed | failed | stopped | lost
    exit_code: int | None = None
    started: float = field(default_factory=time.monotonic)
    ms: int | None = None
    why: str | None = None          # for stopped
    report: str | None = None       # an agent's
    cost_usd: float | None = None   # an agent's (A1)
    told: bool = False              # its notice has entered the conversation
    ended_at: float | None = None
    pgid: int | None = None

    def elapsed_s(self) -> int:
        end = self.ended_at or time.monotonic()
        return round(end - self.started)


def tail_of(path: Path) -> str:
    try:
        lines = Path(path).read_text(errors="replace").splitlines()[-TAIL_LINES:]
    except OSError:
        return ""
    return "\n".join(lines)[-TAIL_CHARS:]


def notice_text(n: dict, nonce: str | None = None) -> str:
    """P7: a pure function of what task_notice records, so replay says the
    same words. The tail and the report are what a command or a child
    produced from the workspace: data, inside the session's wrapper (E6, A5)."""
    if n.get("status") == "lost":
        return LOST.format(id=n["id"], what=n.get("what", ""))
    how = HOW[n["status"]].format(code=n.get("exit_code"),
                                  why=WHY.get(n.get("why") or "", n.get("why") or ""))
    if n.get("kind") == "agent":
        rep = n.get("report") or "(no report)"
        return NOTICE_AGENT.format(id=n["id"], what=n.get("what", ""), how=how,
                                   report=boundary.mark(rep, nonce) if nonce else rep)
    tail = n.get("tail") or "(no output)"
    return NOTICE.format(id=n["id"], what=n.get("what", ""), how=how,
                         secs=round((n.get("ms") or 0) / 1000), path=n.get("path", ""),
                         tail=boundary.mark(tail, nonce) if nonce else tail)


def _lstart(pid: int) -> str:
    """A process's start time, as ps prints it: the guard against a recycled
    PGID (a reaper that kills by number alone will one day kill yours)."""
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _atomic_write(p: Path, text: str) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, p)


class Background:
    """The session's registry of background tasks (`session.bg`)."""

    def __init__(self, session, root: Path, *, limit: int = LIMIT):
        self.s, self.root, self.limit = session, Path(root), limit
        self.items: dict[str, BgTask] = {}
        self.running: dict[str, object] = {}        # id -> Running | asyncio.Task
        self.n = {"bash": 0, "agent": 0}
        self.listeners: list = []                   # front ends: fn(task) on each end
        self.watchers: list[asyncio.Task] = []
        self.watch_of: dict[str, asyncio.Task] = {}  # id -> the watcher that records its end
        self.cap = session.box.limits.file_mb << 20 if session.box is not None else 64 << 20

    # ---------- bookkeeping ---------------------------------------------------

    def _scrub(self):
        """M22: a task's file is redacted as its trace is."""
        tr = getattr(self.s, "trace", None)
        return getattr(tr, "as_recorded", None)

    def _prepare(self) -> None:
        if not self.root.exists():
            self.root.mkdir(parents=True, exist_ok=True)
        box = self.s.box
        root = self.root.resolve()
        if box is not None and root not in box.read_roots:
            # read_file may read a task's output; nothing may write it (A6).
            box.read_roots = (*box.read_roots, root)

    def ids(self) -> str:
        return ", ".join(self.items) or ""

    def running_count(self) -> int:
        return sum(t.status == "running" for t in self.items.values())

    def _new(self, kind: str, what: str, call_id: str, via: str = "tool") -> BgTask:
        if self.running_count() >= self.limit:
            raise TaskLimit(f"{self.limit} tasks are already running; stop one first")
        self._prepare()
        self.n[kind] += 1
        tid = f"{'b' if kind == 'bash' else 'a'}{self.n[kind]}"
        t = BgTask(tid, kind, " ".join(what.split())[:200], call_id,
                   self.root / f"{tid}.log", via)
        self.items[tid] = t
        self.s.trace.emit("task_start", id=tid, kind=kind, what=t.what, call_id=call_id,
                          path=_show(t.path), via=via)
        return t

    def _pids_write(self) -> None:
        owned = {tid: {"pgid": r.pgid, "lstart": getattr(r, "lstart", "")}
                 for tid, r in self.running.items() if isinstance(r, Running)}
        try:
            if owned:
                _atomic_write(self.root / "pids.json", json.dumps(owned))
            else:
                (self.root / "pids.json").unlink(missing_ok=True)
        except OSError:
            pass

    # ---------- starting --------------------------------------------------------

    async def start_bash(self, cmd: str, cwd: Path, call_id: str) -> BgTask:
        box = self.s.box
        if box is None or box.backend == "docker":
            raise RuntimeError("background commands need the host sandbox backend")
        t = self._new("bash", cmd, call_id)
        try:
            r = await box.spawn(cmd, cwd, sink=FileSink(t.path, self.cap, scrub=self._scrub()),
                                limits=replace(box.limits, cpu_s=CPU_S),
                                env_extra={"PYTHONUNBUFFERED": "1"})
        except BaseException:
            t.status, t.ms = "failed", 0
            raise
        self._adopted(t, r)
        return t

    def adopt(self, r: Running, cmd: str, call_id: str) -> BgTask:
        """Ctrl+B: a foreground call's Running becomes a task. Same process
        group; only where its output goes changes."""
        t = self._new("bash", cmd, call_id, via="ctrl_b")
        r.to_file(t.path, self.cap, scrub=self._scrub())
        self._adopted(t, r)
        return t

    def _adopted(self, t: BgTask, r: Running) -> None:
        r.lstart = _lstart(r.pgid)
        t.pgid = r.pgid
        self.running[t.id] = r
        self._pids_write()
        w = asyncio.ensure_future(self._watch(t, r))
        self.watchers.append(w)
        self.watch_of[t.id] = w

    async def start_agent(self, agents, d, prompt: str, call_id: str):
        from .tools import ToolResult
        try:
            t = self._new("agent", f"{d.name}: {prompt}", call_id)
        except TaskLimit as exc:
            return ToolResult(output=f"Error: {exc}.", ok=False, error_kind="budget")

        async def run():
            try:
                r = await agents.run(d, prompt, call_id, background=True)
                if t.status == "running":
                    t.status = "completed" if r.ok else "failed"
                t.report, t.cost_usd = r.output, r.cost_usd
            except asyncio.CancelledError:
                if t.status == "running":
                    t.status, t.why = "stopped", t.why or "session_closed"
            except Exception as exc:                          # noqa: BLE001
                t.status, t.report = "failed", f"(the agent failed: {exc})"
            self._ended(t)

        self.running[t.id] = asyncio.ensure_future(run())
        self.watchers.append(self.running[t.id])
        self.watch_of[t.id] = self.running[t.id]
        return ToolResult(output=f"Started agent {d.name} in the background as task {t.id}. "
                                 "Its report will arrive as a notice; keep working.",
                          changed=False)

    # ---------- ending ----------------------------------------------------------

    async def _watch(self, t: BgTask, r: Running) -> None:
        await r.proto.exited.wait()
        try:
            await asyncio.wait_for(r.proto.eof.wait(), timeout=DRAIN_S)
        except asyncio.TimeoutError:
            pass
        # A task never outlives itself either: what it backgrounded goes too.
        if group_alive(r.pgid):
            await asyncio.to_thread(kill_group, r.pgid)
        rc = r.returncode
        r.close()
        try:
            r.sink.close()
        except AttributeError:
            pass
        shutil.rmtree(r.tmp, ignore_errors=True)
        if t.status == "running":
            t.status, t.exit_code = ("completed" if rc == 0 else "failed"), rc
        elif t.exit_code is None:
            t.exit_code = rc
        self._ended(t, bytes_=getattr(r.sink, "n", None))

    def _ended(self, t: BgTask, bytes_: int | None = None) -> None:
        t.ended_at = time.monotonic()
        t.ms = round((t.ended_at - t.started) * 1000)
        self.running.pop(t.id, None)
        self._pids_write()
        if True:
            try:
                self.s.trace.emit("task_end", id=t.id, status=t.status,
                                  exit_code=t.exit_code, ms=t.ms,     # WHEN: never compared
                                  **({"bytes": bytes_} if bytes_ is not None else {}),
                                  **({"why": t.why} if t.why else {}),
                                  **({"cost_usd": t.cost_usd} if t.cost_usd else {}))
            except Exception:                                 # noqa: BLE001
                pass                                          # a closed trace: nothing to add
        for fn in list(self.listeners):
            try:
                fn(t)
            except Exception:                                 # noqa: BLE001
                pass

    async def stop(self, tid: str, why: str) -> BgTask:
        t = self.items[tid]
        if t.status != "running":
            return t
        t.status, t.why = "stopped", why
        r = self.running.get(tid)
        if isinstance(r, Running):
            await asyncio.to_thread(kill_group, r.pgid)     # SIGTERM, 0.15 s, SIGKILL
            try:
                await asyncio.wait_for(r.proto.exited.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
        elif r is not None:
            r.cancel()                                      # an agent: M7's cancellation
        await self.settle(tid)
        return t

    async def settle(self, tid: str | None = None, timeout: float = 5) -> None:
        """Wait (briefly) for watchers to record their ends."""
        if tid is not None:
            pend = [w for w in (self.watch_of.get(tid),) if w is not None and not w.done()]
        else:
            pend = [w for w in self.watchers if not w.done()]
        if pend:
            await asyncio.wait(pend, timeout=timeout)

    async def close(self, why: str = "session_closed") -> list[BgTask]:
        """Every running task stopped, each with its task_end, before the
        session's end (A6, NFR-2)."""
        stopped = []
        for tid, t in list(self.items.items()):
            if t.status == "running":
                await self.stop(tid, why)
                stopped.append(t)
        await self.settle()
        self._pids_write()
        return stopped

    async def wait_idle(self, idle_s: float) -> bool:
        """Print mode (A9): wait for running tasks. True when none is left;
        False after `idle_s` seconds with no task ending."""
        while self.running_count():
            pend = [w for w in self.watchers if not w.done()]
            if not pend:
                return not self.running_count()
            done, _ = await asyncio.wait(pend, timeout=idle_s,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                return False
        return True

    # ---------- notices ----------------------------------------------------------

    def unannounced(self) -> list[BgTask]:
        return sorted((t for t in self.items.values()
                       if t.status != "running" and not t.told),
                      key=lambda t: (t.ended_at or 0, t.id))

    def facts(self, t: BgTask) -> dict:
        return {"id": t.id, "kind": t.kind, "what": t.what, "status": t.status,
                "exit_code": t.exit_code, "ms": t.ms, "path": _show(t.path),
                "tail": tail_of(t.path) if t.kind == "bash" else "",
                "report": t.report or "", "cost_usd": t.cost_usd,
                **({"why": t.why} if t.why else {})}

    def take_facts(self) -> list[dict]:
        out = []
        for t in self.unannounced():
            t.told = True
            out.append(self.facts(t))
        return out


class Notices:
    """Live: the registry's finished tasks, for _deliver_notices. Replay
    passes core/replay.RecordedNotices instead."""

    def __init__(self, bg: Background):
        self.bg = bg

    def take(self, turn: int) -> list[dict]:
        return self.bg.take_facts()


def _show(p: Path) -> str:
    """A path as the model and the trace see it: ~ for the home directory."""
    try:
        from .output import tilde
        return tilde(Path(p))
    except Exception:                                      # noqa: BLE001
        return str(p)


def root_for(trace) -> Path:
    d = getattr(trace, "dir", None)
    if d is None:
        import tempfile
        return Path(tempfile.mkdtemp(prefix="hx-tasks-")) / trace.session_id
    return Path(d) / "tasks" / trace.session_id


def reap_stale(home: Path) -> list[tuple[str, int]]:
    """Run at start-up. A pids.json whose session no live hx holds belongs to
    a crashed hx: kill each group whose leader is the one recorded (start
    time checked), then forget it.

    M21: servers.json beside it holds the session's MCP servers' groups
    (ext/mcp.py), keyed "mcp:NAME" -- the same check, the same kill."""
    from .store import lock_alive
    reaped = []
    home = Path(home)
    for f in [*home.glob("projects/*/tasks/*/pids.json"),
              *home.glob("projects/*/tasks/*/servers.json")]:
        sid = f.parent.name
        trace_file = f.parent.parent.parent / f"{sid}.jsonl"
        try:
            if lock_alive(trace_file.with_suffix(".lock")):
                continue                                  # a live session: not ours
            owned = json.loads(f.read_text() or "{}")
        except (OSError, ValueError):
            continue
        for tid, p in owned.items():
            pg = int(p.get("pgid", 0))
            if pg > 1 and group_alive(pg) and (not p.get("lstart")
                                               or _lstart(pg) == p["lstart"]):
                kill_group(pg)
                reaped.append((tid, pg))
        f.unlink(missing_ok=True)
    return reaped
