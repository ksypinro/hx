"""The gate: (tool_call, context) -> Allow | Deny | Ask | Modify.

A gate is a ToolRunner that wraps another ToolRunner. That is the whole
integration -- core/loop.py does not change, because M1 put the seam there
and M2 gave it a ToolResult with an error_kind left free for `denied`.

Rules match on PARSED arguments, never on the raw string. `bash(git status)`
and `bash(rm -rf ~)` are the same tool, and a check that reads the first two
words of a string is a check about that string rather than about what will
execute.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from .protocol import ToolCall
from .shell import Unparseable, command_words, has_dynamic_command_name
from .tools import ToolResult

ALLOW, DENY, ASK, MODIFY = "allow", "deny", "ask", "modify"

# Binaries the escape hatch may run at all.
# Deliberately does NOT include cat/head/tail/less: they read files through
# the shell, which bypasses the sandbox resolver entirely -- `echo $(cat
# /etc/passwd)` was allowed until they came off this list. Reading is
# read_file's job, and the bash description says so.
ESCAPE_HATCH = {
    "python3", "python", "pytest", "git", "ls", "pwd", "echo", "true",
    "make", "node", "npm", "cargo", "go", "diff",
    # M12: bash's working directory persists, so `cd` has to be allowed for
    # that to mean anything -- the 405 cd calls in the recorded traces were all
    # refused here as unlisted. It writes nothing and reaches no network, and
    # it grants no path the listed binaries lack (`cd /etc && ls` is `ls
    # /etc`): for bash the path boundary is the sandbox, not this gate. The
    # tool layer keeps the PERSISTENT directory inside the workspace.
    "cd",
}
# Never, from a tool, under any circumstances.
NEVER = {"sudo", "su", "doas", "chown", "chmod", "chgrp", "mkfs", "dd",
         "shutdown", "reboot", "halt", "systemctl", "launchctl", "crontab",
         "at", "kill", "killall", "pkill"}
# Reaches the network: the exfiltration channel this gate exists to watch.
NETWORK = {"curl", "wget", "nc", "ncat", "telnet", "ssh", "scp", "sftp",
           "rsync", "ftp", "nslookup", "dig", "host"}
# Runs a program the gate cannot see.
INDIRECTION = {"eval", "exec", "source", ".", "env", "xargs", "find", "bash",
               "sh", "zsh", "ksh", "awk", "perl", "ruby", "tclsh", "expect"}
# Subcommands that leave the machine or cannot be undone. Short on purpose:
# every entry is something you would want to be asked about at 3am during an
# unattended run.
OUTWARD = {
    "git": {"push", "remote", "config", "clean", "reset"},
    "npm": {"publish", "install"},
    "pip": {"install"},
    "cargo": {"publish", "install"},
    "go": {"install"},
    "make": {"deploy", "publish", "release"},
}
INTERPRETERS = {"python", "python3", "node", "ruby", "perl"}
DESTRUCTIVE = {"rm", "rmdir", "mv", "truncate", "shred"}


@dataclass(frozen=True)
class Decision:
    outcome: str
    rule: str                       # what decided -- goes in the trace
    reason: str = ""
    call: ToolCall | None = None    # MODIFY only: what to run instead
    note: str = ""                  # MODIFY only: what to tell the model
    # M13, all optional so every M3 code path still builds a Decision:
    category: str | None = None     # read | edit | exec | destructive | network | unlisted | outward | taint
    matched: str | None = None      # the rule's text, when a rule decided
    source: str | None = None       # floor | builtin | mode | taint | argv | env | local | project | user | session
    file: str | None = None         # the settings file, when a rule decided (P8)
    mode: str | None = None
    suggest: tuple = ()             # permissions.Suggestion, for an ask (section 15)


@dataclass(frozen=True)
class Answer:
    """M13: what an approver says (walkthrough section 16). An approver may
    still return a bare bool, as M3's callers do."""
    allow: bool
    remember: bool = False          # "Yes, and don't ask again for ..." (only when suggested)
    feedback: str = ""              # "No, and tell hx what to do instead" (TUI-5)


@dataclass(frozen=True)
class Reply:
    """M18: what a person (or the Gym's plan arm) answers to a plan or a
    question -- the session's `ask(kind, payload)` returns one (walkthrough
    section 13). `choice` is 1-based, or None; `text` is feedback or the
    person's own answer; `answered` is who: person | auto | none."""
    choice: int | None = None
    text: str = ""
    answered: str = "person"


# ---------- the floor (M3 + M9 + M13's protected files) ----------------------
#
# M13 split M12's _bash/_path_tool in two. Every `return Decision(DENY, ...)`
# moved here, unchanged in meaning: the FLOOR, which no setting, mode, rule or
# answer reaches (P1). Every ASK and the escape hatch's ALLOW became a
# CATEGORY in core/permissions.py, which a mode turns into an outcome.
# evals/redecide.py checks the split against M12's gate, call by call.

# M13: configuration the agent must never write (walkthrough section 14). A
# file here grants power beyond the session: its own allow rules, or a program
# git runs OUTSIDE the sandbox (.git/hooks, core.fsmonitor in .git/config).
from .trust import CONFIG_FILES as _CONFIG   # noqa: E402

# M19: derived from trust's list, so every file trust pins is one the agent
# cannot change -- a hook it could write would be a hook it could install (P6).
PROTECTED = (*_CONFIG, ".hx/settings.local.json", ".git/hooks/", ".git/config")
# Binaries whose file arguments the floor checks for protected targets.
WRITERS = DESTRUCTIVE | {"mkdir", "touch", "cp", "tee", "ln", "install", "unlink"}
# Binaries whose file arguments the floor checks for credentials, as
# read_file would (core/permissions.READERS, kept in sync by a test).
FILE_READERS = {"cat", "head", "tail", "wc", "grep", "nl", "cut", "stat", "file", "diff", "ls"}


def protected(box, word: str) -> bool:
    """`word` names a protected file of this workspace (after symlinks)."""
    if any(c in word for c in "$`*?[{(") or word.startswith("~"):
        return False                      # not literal: the sandbox's job
    try:
        rel = (box.resolve(word, write=True)[0]).relative_to(box.workspace).as_posix()
    except ValueError:
        return False                      # outside the workspace
    return any(rel == p.rstrip("/") or (p.endswith("/") and rel.startswith(p))
               for p in PROTECTED)


def _credential(box, word: str) -> str | None:
    _, refusal = box.resolve(word, write=False)
    if refusal and "outside the" not in refusal:
        return refusal
    return None


def floor(call: ToolCall, box, secrets=None) -> Decision | None:
    """M3 and M9's hard denials, plus protected files. None: no objection."""
    from .rules import strip_wrappers
    from .shell import nodes as shell_nodes
    if call.args is None:
        return Decision(DENY, "args.unparsed",
                        "the arguments were not valid JSON, so the gate "
                        "cannot see what this call would do.")
    if secrets is not None:
        # M9, the egress monitor on the agent's own channel: a call that
        # carries a workspace secret -- in a command line, a file's content
        # -- is refused before anything runs.
        if secrets.find_value(json.dumps(call.args, default=str)):
            return Decision(DENY, "egress.secret_in_args",
                            "this call's arguments contain a secret from the workspace's "
                            "credential files. Secrets never go into commands or files; if "
                            "the task needs one, ask for it by name.")
    if call.name != "bash":
        return _path_floor(call, box)
    cmd = (call.args or {}).get("cmd", "")
    try:
        found = shell_nodes(cmd)
    except Unparseable as exc:
        return Decision(DENY, "shell.unparseable",
                        f"the command could not be parsed ({exc}), so what it "
                        "would run is unknown. Rewrite it as a single simple "
                        "command, or use read_file / edit_file / grep instead.")
    if cmd.strip() and not found:
        # The parser understood the string but found no command node. That is
        # not "nothing runs" -- it is "the parser and the shell disagree".
        return Decision(DENY, "shell.no_commands_found",
                        "the gate parsed this and found no command to check, "
                        "which means it cannot vouch for what would run. "
                        "Rewrite it as a simple command.")
    if has_dynamic_command_name(cmd):
        return Decision(DENY, "shell.dynamic_command", DYNAMIC_WHY)
    for node in found:
        words = strip_wrappers(node.words)    # M13: judge what RUNS (timeout 5 sh -> sh)
        if not words:
            continue
        if words[0].startswith(("$", "`")) or "$(" in words[0]:
            return Decision(DENY, "shell.dynamic_command", DYNAMIC_WHY)
        binary, rest = Path(words[0]).name, words[1:]
        if binary in NEVER:
            return Decision(DENY, f"shell.never.{binary}",
                            f"{binary} is never permitted from a tool. If the "
                            "task needs it, it needs a human.")
        if binary in INDIRECTION:
            return Decision(DENY, f"shell.indirection.{binary}",
                            f"{binary} runs a program the gate cannot see. "
                            "Run the program directly so that what executes "
                            "is something that was inspected.")
        if binary in INTERPRETERS and "-c" in rest[:2]:
            return Decision(DENY, f"shell.interpreter.{binary}",
                            f"{binary} -c runs a program the gate cannot "
                            "read. Write it to a file with write_file and run "
                            "the file, so that what executes has been seen.")
        # M13: a reader's file words are judged as read_file would judge them
        # -- `cat .env` is a credential read, whatever program does it.
        files = [w for w in rest if not w.startswith("-")] if binary in FILE_READERS else []
        for w in [*files, *node.reads]:
            why = _credential(box, w)
            if why:
                return Decision(DENY, "path.credential", why)
        targets = [*node.writes, *([w for w in rest if not w.startswith("-")]
                                   if binary in WRITERS else [])]
        for w in targets:
            if protected(box, w):
                return Decision(DENY, "path.protected", PROTECTED_WHY.format(w))
    return None


def _path_floor(call: ToolCall, box) -> Decision | None:
    """read/edit/write/grep/list all take a path; the sandbox judges it."""
    path = (call.args or {}).get("path")
    if path is None:
        return None
    write = call.name in ("edit_file", "write_file")
    _, refusal = box.resolve(path, write=write)
    if refusal:
        kind = "outside_scope" if "outside the" in refusal else "credential"
        return Decision(DENY, f"path.{kind}", refusal)
    if write and protected(box, str(path)):
        return Decision(DENY, "path.protected", PROTECTED_WHY.format(path))
    return None


DYNAMIC_WHY = ("the name of a command here is computed at run time, so the gate "
               "cannot tell what would execute. Write the command out literally.")
PROTECTED_WHY = ("{} is hx or git configuration. Writing it would change what the "
                 "agent may do in later sessions, or run a program outside the "
                 "sandbox (a git hook), so it is never written from a tool. If it "
                 "needs changing, a person changes it.")


# ---------- the gate ------------------------------------------------------

# M19: asks that code may NOT answer -- hx's own (P4: outward actions pass only
# through a person), M9's taint asks, and a question a hook itself raised.
def hook_answerable(d: "Decision") -> bool:
    return d.source not in ("builtin", "taint", "hook")


class PolicyGate:
    """Wraps a ToolRunner. Since M13 the decision is core/permissions.py's:
    the floor, then rules, then the mode, then taint and the ceilings. With
    no permissions given, Permissions.builtin(): acceptEdits, no files read --
    the Gym's configuration, and M12's gate plus the readers."""

    def __init__(self, inner, sandbox, trace, *, approve=None, taint=None, secrets=None,
                 permissions=None, hooks=None, where=None):
        from .permissions import Permissions
        self.inner = inner
        self.sandbox = sandbox
        self.trace = trace
        self.approve = approve          # None => headless
        self.taint = taint              # M9: core/taint.Taint, or None
        self.secrets = secrets          # M9: core/egress.Secrets, or None
        self.permissions = permissions or Permissions.builtin()
        self.decisions: list[Decision] = []
        self.hooks = hooks              # M19: PermissionRequest, Notification
        self.asked_by_hook: dict[str, str] = {}
        self.created: set = set()       # M22: resolved paths write_file made here
        self.where = where              # M22: the shell's directory, absolute (or None)

    async def _run(self, call: ToolCall, cwd) -> ToolResult:
        """The inner runner, and what it made: a file write_file created may
        be removed again (permissions.made_here). Read off the result, which
        replay serves back, so a replayed gate decides the same."""
        result = await self.inner(call, cwd)
        if call.name == "write_file" and result.ok and getattr(result, "created", False):
            real, refusal = self.sandbox.resolve(str((call.args or {}).get("path", "")),
                                                 write=True)
            if refusal is None and real is not None:
                self.created.add(real)
        return result

    def escalate(self, call_id: str, why: str) -> None:
        """M19: a PreToolUse hook answered "ask". Only ever tighter: an allow
        becomes an ask; a deny stays a deny."""
        self.asked_by_hook[call_id] = why

    def decide(self, call: ToolCall) -> Decision:
        return self.permissions.decide(call, self.sandbox, secrets=self.secrets,
                                       taint=self.taint, created=frozenset(self.created),
                                       cwd=self.where() if self.where else None)

    def _refusal(self, call: ToolCall, d: Decision, *, headless=False,
                 refused=False, feedback: str = "", by: str = "A human") -> str:
        head = f"Denied by policy [{d.rule}]: {d.reason}"
        if d.matched:
            head += f" (rule {d.matched}" + (f" in {d.file}" if d.file else "") + ")"
        if headless:
            head += ("\nThis action needs approval and no human is present "
                     "(the Gym and CI run unattended), so it was refused "
                     "rather than approved on someone's behalf.")
        if refused:
            head += ("\nA human was asked and declined." if by == "A human"
                     else f"\n{by} answered for the person and declined.")
            if feedback:
                head += f" They said: {feedback}"
        return head

    def _emit(self, call: ToolCall, d: Decision, answered=None, approved=None,
              hook: str | None = None) -> None:
        # Every decision is traced with what produced it (P8). An allow is as
        # interesting as a deny. M13: emitted AFTER an ask is answered, so the
        # record says who answered and what they said.
        self.trace.emit("policy_decision", tool=call.name, args=call.args,
                        outcome=d.outcome, rule=d.rule, reason=d.reason,
                        category=d.category, matched=d.matched, source=d.source,
                        file=d.file, mode=d.mode, answered=answered, approved=approved,
                        suggest=[s.rule for s in d.suggest] or None,
                        **({"hook": hook} if hook else {}))

    async def __call__(self, call: ToolCall, cwd) -> ToolResult:
        d = self.decide(call)
        why = self.asked_by_hook.pop(call.id, None)
        if why and d.outcome == ALLOW:                        # M19: only ever tighter
            d = replace(d, outcome=ASK, rule="hook.ask", reason=why, source="hook",
                        matched=None, file=None, suggest=())
        self.decisions.append(d)
        if d.outcome == DENY:
            self._emit(call, d)
            return ToolResult(output=self._refusal(call, d), ok=False,
                              error_kind="denied")
        if d.outcome == ASK and self.hooks is not None and hook_answerable(d):
            # M19 (HK-1): PermissionRequest -- code may answer what a rule or a
            # mode asked, the person's own configuration speaking; never what
            # hx insists a person decides. A project hook can only say no (E2).
            r = await self.hooks.permission(call, d)
            if r is not None:
                ok = r.decision == "approve"
                self._emit(call, d, answered="hook", approved=ok, hook=r.hook)
                if ok:
                    return await self._run(call, cwd)
                return ToolResult(output=self._refusal(call, d, refused=True,
                                                       feedback=self.hooks.said(r, r.reason),
                                                       by="A hook"),
                                  ok=False, error_kind="denied")
        if d.outcome == ASK:
            if self.approve is None:
                # Headless: an Ask with nobody to ask is a deny, and it must
                # SAY so. Answering yes on the user's behalf is the one thing
                # this branch must never do.
                self._emit(call, d, answered="none", approved=False)
                return ToolResult(output=self._refusal(call, d, headless=True),
                                  ok=False, error_kind="denied")
            if self.hooks is not None:
                self.hooks.notify("permission_prompt", f"hx needs your permission to use {call.name}")
            a = await self.approve(call, d)
            a = a if isinstance(a, Answer) else Answer(bool(a))
            self._emit(call, d, answered="approver", approved=a.allow)
            if not a.allow:
                return ToolResult(output=self._refusal(call, d, refused=True,
                                                       feedback=a.feedback),
                                  ok=False, error_kind="denied")
            if a.remember and d.suggest:
                self.permissions.learn(d.suggest, self.trace)
            return await self._run(call, cwd)
        self._emit(call, d)
        if d.outcome == MODIFY:
            result = await self._run(d.call, cwd)
            # Telling the model what changed is the whole point.
            return replace(result, output=f"[policy: {d.note}]\n{result.output}")
        return await self._run(call, cwd)
