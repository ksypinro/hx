"""M13 -- M12's gate, frozen: the reference evals/redecide.py compares against.

A verbatim copy of core/policy.py's decision rules at tag m12 (d2efd5c), so the
M13 refactor can be checked decision by decision against the code it
replaced, on every recorded call. Never edit this file to make a comparison
pass: it is the "before".
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.protocol import ToolCall
from core.shell import Unparseable, command_words, has_dynamic_command_name

ALLOW, DENY, ASK, MODIFY = "allow", "deny", "ask", "modify"


@dataclass(frozen=True)
class Decision:
    outcome: str
    rule: str
    reason: str = ""


def decide(call: ToolCall, sandbox) -> Decision:
    """M12's PolicyGate.decide without taint and secrets (redecide compares
    the M3 rules; M9's stages are unchanged code in both)."""
    if call.args is None:
        return Decision(DENY, "args.unparsed")
    return _bash(call, sandbox) if call.name == "bash" else _path_tool(call, sandbox)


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


