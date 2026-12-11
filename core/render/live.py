"""M14 -- the renderer: events in, a terminal out (walkthrough sections 13-17).

An append-only screen with one live tail. Committed output is never touched
again; only the tail -- the line of text still arriving, the tool lines of a
reply still streaming, the tool currently running, the spinner -- is redrawn,
and only with three cursor codes: CR, erase-line (\\x1b[2K), cursor-up
(\\x1b[1A). Colour is SGR. Nothing else, ever: evals/vt.py emulates exactly
this vocabulary and raises on anything more (rule S8).

The screen converges to the record (rule S5). When model_response arrives,
the text previewed since the last reset is compared with the recorded text;
equal (the normal case), the tail is finalised where it stands; different
(only a bug can cause it), the recorded text is printed after a marker and
`redraws` counts it. The tests assert it stays 0.

It reads events only (M11's rule): whatever it shows, the trace holds or a
display-only event previewed.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import re
import time
from typing import Protocol

from . import diff as D
from . import markdown
from .style import Style, width_of
from .tools import brief, done_line, fold_output, size, status

SGR = re.compile(r"\x1b\[[0-9;]*m")
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def text_of(value) -> str:
    """Bus events carry full text; a replay sink may carry a blob ref."""
    if isinstance(value, dict):
        return value.get("preview", "") + " [...]"
    return value or ""


class Tail:
    """The redrawable rows at the bottom. draw() replaces them; commit() writes
    lines above them that are never touched again."""

    def __init__(self, out, s: Style):
        self.out, self.s, self.rows = out, s, 0

    def _rows(self, lines) -> int:
        cols = max(1, self.s.width)
        return sum(max(1, -(-width_of(SGR.sub("", x)) // cols)) for x in lines)

    def erase(self) -> None:
        if self.rows:
            # The cursor is on the tail's LAST row; up rows-1, never rows -- one
            # too many would eat a committed line the person already read.
            self.out.write("\r\x1b[2K" + "\x1b[1A\x1b[2K" * (self.rows - 1))
            self.rows = 0

    def draw(self, lines: list[str]) -> None:
        if not self.s.live:
            return
        self.erase()
        if lines:
            self.out.write("\n".join(lines))
            self.rows = self._rows(lines)
        self.out.flush()

    def commit(self, lines: list[str]) -> None:
        self.erase()
        for x in lines:
            self.out.write(x + "\n")
        self.out.flush()


class Screen(Protocol):
    """M15: where a LiveRenderer's output goes. M14's Tail writes three escape
    codes to a stream; core/tui/screen.AppScreen hands lines to prompt_toolkit.
    The renderer does not know which one it has (walkthrough section 08)."""
    def draw(self, lines: list[str]) -> None: ...     # replace the live tail
    def commit(self, lines: list[str]) -> None: ...   # final lines, above the tail
    def erase(self) -> None: ...


class LiveRenderer:
    def __init__(self, out, s: Style | None = None, *, text_of=text_of, clock=time.monotonic,
                 spinner: bool = False, screen: Screen | None = None):
        self.out = out
        self.s = s or Style.detect(out)
        self.text_of = text_of
        self.clock = clock
        self.spinner_on = spinner and self.s.live
        self.tail = screen or Tail(out, self.s)          # M14's when none is given
        self.md = markdown.MdState()
        self.partial = ""             # live: text of the current line, not yet committed
        self.open_line = False        # plain: the last raw text did not end with "\n"
        self.previewed = ""           # text previewed since the last reset (convergence)
        self.pending: dict[int, dict] = {}
        self.running: dict | None = None
        self.flying: dict[str, dict] = {}   # M20: every call of a segment, by id
        self.progress: dict[str, dict] = {}  # M20: a child's turn and tool, by call id
        self.decision: dict | None = None
        self.waiting_since: float | None = None
        self.redraws = 0
        self.paused = False

    # ---- the tail ----

    def _tail_lines(self) -> list[str]:
        s, lines = self.s, []
        if self.partial:
            lines.append(self.partial)
        for i in sorted(self.pending):
            p = self.pending[i]
            words = size(p["chars"]) + "…"
            lines.append(f"{s.paint(SPIN[0], 'warn')} {p['name']}  "
                         + (s.paint(p["key"], "bold") + "  " if p.get("key") else "")
                         + s.paint(f"· {words}", "dim"))
        for r in (list(self.flying.values()) or ([self.running] if self.running else [])):
            line = f"{s.paint('▸', 'warn')} {r['tool']}  {s.paint(brief(r['tool'], r.get('args')), 'bold')}"
            p = self.progress.get(r.get("id"))
            if p is not None:                           # M20: what the child is doing
                what = f"turn {p.get('turn') or 1}"
                if p.get("tool"):
                    what += f" · {p['tool']} {p.get('arg') or ''}".rstrip()
                line += "  " + s.paint(f"· {what}", "dim")
            lines.append(line)
        if not lines and self.waiting_since is not None and self.spinner_on:
            el = (self.clock() - self.waiting_since) if self.clock else 0.0
            frame = SPIN[int(el * 10) % len(SPIN)]
            lines.append(f"{s.paint(frame, 'warn')} {s.paint(f'thinking · {el:.1f} s', 'dim')}")
        return lines

    def _redraw(self) -> None:
        if not self.paused:
            self.tail.draw(self._tail_lines())

    def pause(self) -> None:
        """Hand the terminal to someone else (hx chat's line-mode ask): the tail
        is erased and not redrawn until resume()."""
        self.paused = True
        self.tail.erase()
        self.out.flush()

    def resume(self) -> None:
        self.paused = False
        self._redraw()

    def _commit(self, lines: list[str]) -> None:
        if not self.s.live and self.open_line:
            self.out.write("\n")
            self.open_line = False
        self.tail.commit(lines)
        self._redraw()

    def tick(self) -> None:
        """The spinner's clock: hx chat calls it every 100 ms."""
        if self.waiting_since is not None and self.spinner_on and not self.partial \
                and not self.pending and self.running is None:
            self._redraw()

    # ---- text ----

    def _add_text(self, text: str) -> None:
        if not self.s.live:
            self.out.write(text)                       # plain: raw, as it arrives
            self.open_line = not text.endswith("\n") if text else self.open_line
            self.out.flush()
            return
        *done, self.partial = (self.partial + text).split("\n")
        if done:
            self.tail.commit([markdown.line(x, self.md, self.s) for x in done])
        self._redraw()

    def _finish_text(self) -> None:
        if self.s.live:
            if self.partial:
                last, self.partial = self.partial, ""
                self.tail.commit([markdown.line(last, self.md, self.s)])
        elif self.open_line:
            self.out.write("\n")
            self.open_line = False

    # ---- events ----

    def event(self, ev: dict) -> None:
        t = ev.get("type")
        h = getattr(self, "_on_" + t, None) if t else None
        if h is not None:
            h(ev)

    def _on_context_assembled(self, ev):
        self.waiting_since = self.clock() if self.clock else 0.0
        self._redraw()

    def _on_assistant_delta(self, ev):
        self.waiting_since = None
        text = ev.get("text") or ""
        self.previewed += text
        self._add_text(text)

    def _on_tool_progress(self, ev):
        self.waiting_since = None
        if not self.s.live:
            return
        if self.partial:                               # text then calls: the line is done
            self._finish_text()
        self.pending[ev.get("index", 0)] = {"name": ev.get("name"), "key": ev.get("key"),
                                            "chars": ev.get("chars", 0)}
        self._redraw()

    def _on_model_response(self, ev):
        self.waiting_since = None
        text = self.text_of(ev.get("text"))
        if self.previewed and self.previewed != text:
            # Rule S5 broken upstream: show the record, and count it.
            self.redraws += 1
            self.partial, self.open_line = "", False
            self.pending = {}
            self._commit([self.s.paint("(redrawn from the record)", "dim")])
            self._add_text(text)
        elif not self.previewed and text:
            self._add_text(text)
        self._finish_text()
        self.previewed, self.pending = "", {}
        self._redraw()

    def _on_model_retrying(self, ev):
        self._finish_text()
        n = ev.get("discarded_chars") or 0
        lines = [self.s.paint(f"↻ {ev.get('kind')} · retrying in {ev.get('delay_s', 0)} s "
                              f"(attempt {ev.get('attempt')})", "warn")]
        if n:
            lines.append(self.s.paint("— discarded by the retry —", "dim"))
        self.previewed, self.pending = "", {}
        self._commit(lines)

    def _on_tool_call_start(self, ev):
        self.pending = {}
        self.running = ev
        if ev.get("id"):
            self.flying[ev["id"]] = ev
        self.decision = None
        if ev.get("tool") == "exit_plan" and isinstance(ev.get("args"), dict):
            # M18 (section 17): the plan goes into the scrollback, where it
            # stays, BEFORE any dialog asks about it.
            plan = str(ev["args"].get("plan") or "").strip()
            if plan:
                self._finish_text()
                md = markdown.MdState()           # its own fences: never the reply's
                self._commit([self.s.paint("plan", "bold")]
                             + [markdown.line("  " + x, md, self.s) if self.s.live
                                else "  " + x for x in plan.splitlines()])
        self._redraw()

    def _on_policy_decision(self, ev):
        if ev.get("outcome") not in (None, "allow"):
            self.decision = ev

    def _on_tool_call_end(self, ev):
        start = self.flying.pop(ev.get("id"), None) or self.running or {}
        self.progress.pop(ev.get("id"), None)
        self.running = next(reversed(self.flying.values()), None) if self.flying else None
        tool, args = start.get("tool", "?"), start.get("args")
        ok, words = status(ev, self.decision)
        diff = self.text_of(ev.get("diff")) if ev.get("diff") else ""
        extra = D.stat(ev.get("diff_stat")) if ev.get("diff_stat") else ""
        if tool == "exit_plan" and ev.get("error_kind") in (None, "plan_rejected", "unattended"):
            self.decision = None                  # M18: plan_decided says what happened
            self._redraw()
            return
        if tool == "todo" and ok:
            out = self.text_of(ev.get("output")).removeprefix("Task list updated: ").rstrip(".")
            self.decision = None
            self._commit([f"{self.s.paint('✓', 'ok')} todo  {self.s.paint(out, 'dim')}"])
            return
        lines = [done_line(tool, args, ok, words if not extra else words, self.s, extra)]
        if diff and ok:
            lines += D.render(diff, self.s)
        elif ev.get("error_kind") not in ("denied", "interrupted"):
            lines += fold_output(tool, self.text_of(ev.get("output")), self.s)
        self.decision = None
        self._commit(lines)

    def _on_permission_request(self, ev):
        s = self.s
        lines = [s.paint(f"? {ev.get('tool')} needs approval", "warn"),
                 f"  {brief(ev.get('tool'), ev.get('args'))}",
                 s.paint(f"  {ev.get('rule')}: {ev.get('reason', '')}", "dim")]
        sug = ", ".join(x.get("rule", "") for x in ev.get("suggest") or ())
        if sug:
            lines.append(s.paint(f"  always allow: {sug}", "dim"))
        self._finish_text()
        self._commit(lines)

    def _on_interrupted(self, ev):
        self._finish_text()
        saw = self.previewed or ev.get("shown_chars")
        if ev.get("at") == "model" and saw:
            msg = "⎋ interrupted · the model will not see this partial reply"
        else:
            msg = f"⎋ interrupted during {ev.get('at')}"
            n = len(ev.get("repaired") or [])
            if n:
                msg += f"; {n} call(s) answered"
        self.previewed, self.pending, self.running, self.waiting_since = "", {}, None, None
        self.flying, self.progress = {}, {}
        self._commit([self.s.paint(msg, "warn")])

    def _on_exchange_end(self, ev):
        self.waiting_since = None
        self._finish_text()
        self._commit([self.s.paint(
            f"· {ev.get('stop_reason')} · {ev.get('rounds', 0)} rounds · "
            f"{ev.get('input_tokens', 0):,} in / {ev.get('output_tokens', 0):,} out", "dim")])

    def _dim(self, text: str):
        self._finish_text()
        self._commit([self.s.paint(text, "dim")])

    def _on_plan_decided(self, ev):
        # M18: one line for the person's decision; the mode follows from it.
        o = ev.get("outcome")
        if o == "approved":
            self._dim(f"· plan approved · mode: {ev.get('mode')}")
        elif o == "rejected":
            self._dim("· not approved: still in plan mode")
        else:
            self._dim("· nobody here to approve: the plan is the answer")

    def _on_exchange_start(self, ev):
        # M18: what the harness told the model at the start of this message.
        for n in ev.get("notes") or ():
            if n.get("kind") == "mode":
                self._dim("· told the agent: " + ("plan mode is on" if n.get("mode") == "plan"
                                                  else f"plan mode is off ({n.get('mode')})"))
            elif n.get("kind") == "files_changed":
                self._dim("· told the agent: " + ", ".join(n.get("paths") or ())
                          + " changed since your last message")

    def _on_compaction(self, ev):
        self._dim(f"~ compacted: {ev.get('folded_turns', 0)} rounds folded ({ev.get('strategy')})")

    def _on_stop_rejection(self, ev):
        self._dim(f"! stop rejected by {ev.get('hook')} ({ev.get('n')})")

    def _on_model_error(self, ev):
        self.waiting_since = None
        self._dim(f"! model error: {ev.get('kind')}")

    def _on_rewind(self, ev):
        # M17: what moved and what could not, where it happened (OBS-1).
        from ..checkpoints import describe_rewind
        self._finish_text()
        self._commit([self.s.paint(x, "dim") for x in describe_rewind(ev).splitlines()])

    def _on_model_switch(self, ev):
        # M22 (OBS-1; the audit found it undrawn): which model answers from here.
        self._finish_text()
        self._dim(f"~ model {ev.get('old')} -> {ev.get('new')}")

    def _on_session_renamed(self, ev):
        self._dim(f"~ named {ev.get('name')}")

    def _on_session_forked(self, ev):
        self._dim(f"~ forked from {ev.get('session')}" + (f" as {ev['name']}" if ev.get("name") else ""))

    # ---- M20: children and background tasks ----

    def _on_agent_progress(self, ev):
        if self.s.live and ev.get("call_id") in self.flying:
            self.progress[ev["call_id"]] = ev
            self._redraw()

    def _on_task_start(self, ev):
        if ev.get("via") == "ctrl_b":
            self._dim(f"[moved to the background as {ev.get('id')}]")

    def _on_task_notice(self, ev):
        how = {"completed": "finished", "failed": f"failed (exit {ev.get('exit_code')})",
               "stopped": "was stopped", "lost": "was lost"}.get(ev.get("status"), ev.get("status"))
        self._dim(f"[task {ev.get('id')} {how} · its notice went to the model]")

    def _on_session_resumed(self, ev):
        self._dim(f"[resumed at exchange {ev.get('exchange')} · replayed in {ev.get('replay_ms')} ms]")

    def close(self) -> None:
        self.waiting_since = None
        self._finish_text()
        self.running, self.pending = None, {}
        self.flying, self.progress = {}, {}
        self.tail.draw([])
        self.out.flush()
