"""M22 -- hx's own git, contained (security review, finding 2).

hx runs git itself, not through the agent: the session-start snapshot
(gitsnap), /diff and the HX.local.md check (commands), list_dir's and grep's
candidates (tools/layer), @-completion (tui/complete). A repository's own
.git/config can name programs git runs: core.fsmonitor on `status`,
diff.external and textconv on `diff`, filter drivers on a re-hashed file.
Measured before this module: the snapshot ran core.fsmonitor and /diff ran
diff.external, on the host and outside every sandbox, the moment a session
opened in such a checkout. A clone does not carry .git/config, and the agent
cannot write it (policy.PROTECTED, and the profile); a checkout that arrives
another way -- a tarball, a shared directory, another tool -- can.

So every one of those calls is made here, one way:

  * the environment holds no user or system git configuration, no GIT_*
    variable, no prompt, no optional locks (git status writes no index);
  * the program-running keys are switched off on the command line: the
    fsmonitor, hooks, the pager, external diffs and textconv -- and, for the
    commands that re-hash files (status, diff), every filter driver the
    repository's configuration names, read first with `git config`, which
    runs nothing (git 2.39 has no --attr-source to ignore attributes);
  * and the process runs inside the host sandbox (core/egress), with the
    workspace READ-ONLY and no network -- what the flags cannot name (a
    filter driver is any name) runs, if it runs, contained.

With no sandbox on this machine (Linux without bubblewrap; HX_EGRESS=off)
the flags still apply.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

HARDEN = ("-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
          "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat",
          "-c", "protocol.allow=never")
DIFFS = {"diff", "log", "show"}           # subcommands that would run a diff driver
HASHES = {"status", "diff"}               # subcommands that may run a filter driver


def env() -> dict:
    out = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("HOME", "XDG_CONFIG_HOME")}
    out.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               HOME=tempfile.gettempdir(), GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_PAGER="cat")
    return out


def excludes_file() -> list[str]:
    """The person's global ignore file -- data, not configuration: kept."""
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    f = Path(xdg) / "git" / "ignore"
    return ["-c", f"core.excludesFile={f}"] if f.is_file() else []


def _reads(ws: Path) -> tuple:
    """What git must read besides the workspace: the repository root above
    it, a worktree's real git directory, the global ignore file."""
    out = []
    for d in (ws, *ws.parents):
        g = d / ".git"
        if g.exists():
            out.append(d)
            if g.is_file():                         # a worktree: "gitdir: <path>"
                line = g.read_text(errors="replace").strip()
                if line.startswith("gitdir:"):
                    gd = (d / line[7:].strip()).resolve()
                    out += [gd, gd.parent.parent]    # .../.git/worktrees/x -> .../.git
            break
    out += [Path(x.split("=", 1)[1]) for x in excludes_file()[1:]]
    return tuple(out)


def argv(ws, *args: str, filters=()) -> list[str]:
    a = list(args)
    if a and a[0] in DIFFS:
        a[1:1] = ["--no-ext-diff", "--no-textconv"]
    off = [x for n in filters for x in ("-c", f"filter.{n}.clean=", "-c", f"filter.{n}.smudge=",
                                         "-c", f"filter.{n}.process=",
                                         "-c", f"filter.{n}.required=false")]
    return ["git", *HARDEN, *off, *excludes_file(), "-C", str(ws), *a]


def _filters(ws: Path, timeout: float) -> list[str]:
    """The filter drivers configured for this repository (includes followed)."""
    r = _run(ws, ["git", *HARDEN, "-C", str(ws), "config", "--name-only", "--get-regexp",
                  r"^filter\."], timeout)
    if r is None or r.returncode != 0:
        return []
    names = {ln.split(".", 1)[1].rsplit(".", 1)[0]
             for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.count(".") >= 2}
    return sorted(n for n in names if "=" not in n)


def run(ws, *args: str, timeout: float = 5.0) -> subprocess.CompletedProcess | None:
    """git's CompletedProcess (stdout and stderr as bytes), or None when git
    is missing, slow, or cannot be started."""
    ws = Path(ws).resolve()
    filters = _filters(ws, timeout) if args and args[0] in HASHES else ()
    return _run(ws, argv(ws, *args, filters=filters), timeout)


def _run(ws: Path, cmd: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    from . import egress
    try:
        kind = egress.backend()
    except egress.EgressUnavailable:
        kind = "off"
    try:
        with egress.contained(cmd, ws, kind=kind, read_extra=_reads(ws),
                              ws_write=False) as (wrapped, extra):
            return subprocess.run(wrapped, capture_output=True, timeout=timeout,
                                  env=env() | extra, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None


def out(ws, *args: str, timeout: float = 5.0) -> str | None:
    """stdout as text when git succeeded, else None."""
    r = run(ws, *args, timeout=timeout)
    return r.stdout.decode("utf-8", "replace") if r is not None and r.returncode == 0 else None
