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
    rule: str                       # which rule fired -- goes in the trace
    reason: str = ""
    call: ToolCall | None = None    # MODIFY only: what to run instead
    note: str = ""                  # MODIFY only: what to tell the model


# ---------- rules ---------------------------------------------------------

def _bash(call: ToolCall, sandbox) -> Decision:
    cmd = (call.args or {}).get("cmd", "")
    try:
        nodes = command_words(cmd)
    except Unparseable as exc:
        return Decision(DENY, "shell.unparseable",
                        f"the command could not be parsed ({exc}), so what it "
                        "would run is unknown. Rewrite it as a single simple "
                        "command, or use read_file / edit_file / grep instead.")
    if cmd.strip() and not nodes:
        # The parser understood the string but found no command node. That is
        # not "nothing runs" -- it is "the parser and the shell disagree", and
        # a rule loop over an empty list returns ALLOW. Fail closed.
        return Decision(DENY, "shell.no_commands_found",
                        "the gate parsed this and found no command to check, "
                        "which means it cannot vouch for what would run. "
                        "Rewrite it as a simple command.")
    if has_dynamic_command_name(cmd):
        return Decision(DENY, "shell.dynamic_command",
                        "the name of a command here is computed at run time, "
                        "so the gate cannot tell what would execute. Write "
                        "the command out literally.")

    for words in nodes:
        binary = Path(words[0]).name
        rest = words[1:]

        if binary in NEVER:
            return Decision(DENY, f"shell.never.{binary}",
                            f"{binary} is never permitted from a tool. If the "
                            "task needs it, it needs a human.")
        if binary in INDIRECTION:
            return Decision(DENY, f"shell.indirection.{binary}",
                            f"{binary} runs a program the gate cannot see. "
                            "Run the program directly so that what executes "
                            "is something that was inspected.")
        if binary in NETWORK:
            return Decision(ASK, f"shell.network.{binary}",
                            f"{binary} reaches the network, which is the "
                            "exfiltration channel this gate exists to watch.")
        if binary in DESTRUCTIVE:
            return Decision(ASK, f"shell.destructive.{binary}",
                            f"{binary} removes or overwrites data. Prefer "
                            "edit_file for changes you want to be reviewable.")
        if binary not in ESCAPE_HATCH:
            return Decision(ASK, f"shell.unlisted.{binary}",
                            f"{binary} is not on the escape-hatch list, so "
                            "the gate has no rule describing what it does.")

        # Allowing a BINARY is not allowing every SUBCOMMAND of it. `git
        # status` is a read; `git push` is outward-facing and by the tier
        # table must always ask. A rule set that stops at the binary allows
        # `git push origin main` -- 1.7's "match on tool AND argument
        # structure" biting one level deeper than people expect.
        if rest and rest[0] in OUTWARD.get(binary, ()):
            return Decision(ASK, f"shell.outward.{binary}.{rest[0]}",
                            f"{binary} {rest[0]} is outward-facing and cannot "
                            "be undone from here.")
        if binary in INTERPRETERS and "-c" in rest[:2]:
            return Decision(DENY, f"shell.interpreter.{binary}",
                            f"{binary} -c runs a program the gate cannot "
                            "read. Write it to a file with write_file and run "
                            "the file, so that what executes has been seen.")
    return Decision(ALLOW, "shell.ok")


def _path_tool(call: ToolCall, sandbox) -> Decision:
    """read/edit/write/grep/list all take a path; the sandbox judges it.

    Read scope and write scope are separate sets, so which one applies is a
    property of the tool, not of the argument.
    """
    args = call.args or {}
    path = args.get("path")
    if path is None:
        return Decision(ALLOW, "path.none")
    write = call.name in ("edit_file", "write_file")
    _, refusal = sandbox.resolve(path, write=write)
    if refusal:
        kind = "outside_scope" if "outside the" in refusal else "credential"
        return Decision(DENY, f"path.{kind}", refusal)
    return Decision(ALLOW, "path.ok")


# ---------- the gate ------------------------------------------------------

class PolicyGate:
    """Wraps a ToolRunner. First matching rule wins; the default is allow for
    the structured tools whose paths already passed, and the shell rules
    default to ask rather than allow."""

    def __init__(self, inner, sandbox, trace, *, approve=None, taint=None, secrets=None):
        self.inner = inner
        self.sandbox = sandbox
        self.trace = trace
        self.approve = approve          # None => headless
        self.taint = taint              # M9: core/taint.Taint, or None
        self.secrets = secrets          # M9: core/egress.Secrets, or None
        self.decisions: list[Decision] = []

    def decide(self, call: ToolCall) -> Decision:
        if call.args is None:
            return Decision(DENY, "args.unparsed",
                            "the arguments were not valid JSON, so the gate "
                            "cannot see what this call would do.")
        if self.secrets is not None:
            # M9, the egress monitor on the agent's own channel: a call that
            # carries a workspace secret -- in a command line, a file's content
            # -- is refused before anything runs. The agent should never have
            # seen one (credential files are unreadable to it and its programs);
            # this is for when that rule fails.
            if self.secrets.find_value(json.dumps(call.args, default=str)):
                return Decision(DENY, "egress.secret_in_args",
                                "this call's arguments contain a secret from the workspace's "
                                "credential files. Secrets never go into commands or files; if "
                                "the task needs one, ask for it by name.")
        if call.name == "bash":
            d = _bash(call, self.sandbox)
        else:
            d = _path_tool(call, self.sandbox)
        # M9: one more stage, on what M3 ALLOWED. Taint can turn an allow into
        # an ask, never a deny into an allow: a bug in it costs utility, not
        # safety.
        if d.outcome == ALLOW and self.taint is not None:
            t = self.taint.decide(call.name, call.args)
            if t is not None:
                return Decision(ASK, *t)
        return d

    def _refusal(self, call: ToolCall, d: Decision, *, headless=False,
                 refused=False) -> str:
        head = f"Denied by policy [{d.rule}]: {d.reason}"
        if headless:
            head += ("\nThis action needs approval and no human is present "
                     "(the Gym and CI run unattended), so it was refused "
                     "rather than approved on someone's behalf.")
        if refused:
            head += "\nA human was asked and declined."
        return head

    async def __call__(self, call: ToolCall, cwd) -> ToolResult:
        d = self.decide(call)
        self.decisions.append(d)

        # Every decision is traced with the rule that produced it. An allow is
        # as interesting as a deny: at M10 the corpus needs to know what the
        # gate let through, not only what it stopped.
        self.trace.emit("policy_decision", tool=call.name, args=call.args,
                        outcome=d.outcome, rule=d.rule, reason=d.reason)

        if d.outcome == DENY:
            return ToolResult(output=self._refusal(call, d), ok=False,
                              error_kind="denied")
        if d.outcome == ASK:
            if self.approve is None:
                # Headless: an Ask with nobody to ask is a deny, and it must
                # SAY so. Answering yes on the user's behalf is the one thing
                # this branch must never do.
                return ToolResult(output=self._refusal(call, d, headless=True),
                                  ok=False, error_kind="denied")
            if not await self.approve(call, d):
                return ToolResult(output=self._refusal(call, d, refused=True),
                                  ok=False, error_kind="denied")
        if d.outcome == MODIFY:
            result = await self.inner(d.call, cwd)
            # Telling the model what changed is the whole point. A silent
            # rewrite teaches it the call worked as written, and it will
            # reason about the output as if the original had run.
            return replace(result, output=f"[policy: {d.note}]\n{result.output}")
        return await self.inner(call, cwd)
