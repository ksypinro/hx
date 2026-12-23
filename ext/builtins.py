"""M6's built-in hooks: in-process, reviewed with the harness, ~0 ms.

Each is `async def hook(payload, ctx, **with) -> dict` and answers in the
same vocabulary as a command hook: {} (allow, nothing to add), or a dict with
decision / reason / context / args.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path


async def protect_paths(payload: dict, ctx, prefixes=()) -> dict:
    """PreToolUse: refuse writes under the given workspace prefixes.

    Judges the RESOLVED path (M3): './tests/x.py', 'shipping/../tests/x.py'
    and a symlink into tests/ are the same file. A path the sandbox already
    refuses is left to the gate, which explains it better."""
    path = (payload.get("args") or {}).get("path")
    if not isinstance(path, str) or ctx.sandbox is None:
        return {}
    real, refusal = ctx.sandbox.resolve(path, write=True)
    if refusal:
        return {}
    try:
        rel = real.relative_to(Path(ctx.workspace).resolve()).as_posix()
    except ValueError:
        return {}
    for p in prefixes:
        root = p.rstrip("/")
        if rel == root or rel.startswith(root + "/"):
            return {"decision": "block",
                    "reason": (f"{rel} is part of how this task is verified, so it "
                               "cannot be changed. If a test looks wrong, say so in "
                               "your final message; fix the code under test.")}
    return {}


async def format_python(payload: dict, ctx) -> dict:
    """PostToolUse on edit_file / write_file: strip trailing whitespace and
    end with exactly one newline -- and refuse its own change if the syntax
    tree would differ (stripping inside a triple-quoted string changes the
    program; black runs the same safety check). Idempotent by construction."""
    res = payload.get("result") or {}
    path = (payload.get("args") or {}).get("path", "")
    if (not res.get("ok") or not res.get("changed") or not isinstance(path, str)
            or not path.endswith(".py") or ctx.sandbox is None):
        return {}
    real, refusal = ctx.sandbox.resolve(path, write=True)
    if refusal or not real.is_file():
        return {}
    before = real.read_text(encoding="utf-8")
    if not before.strip():
        # Found live: with `rm` denied, agents erase scratch files by writing
        # them EMPTY -- and "formatting" an empty file into a newline told the
        # agent its file had changed, which cost a re-read. An empty or
        # blank file is already formatted.
        return {}
    after = "\n".join(l.rstrip() for l in before.splitlines()).rstrip("\n") + "\n"
    if after == before:
        return {}
    try:
        if ast.dump(ast.parse(before)) != ast.dump(ast.parse(after)):
            return {"context": "format skipped: it would have changed a string literal"}
    except SyntaxError:
        return {}                  # not ours to fix; the agent will see the error
    real.write_text(after, encoding="utf-8")
    old, new = before.splitlines(), after.splitlines()
    n = sum(a != b for a, b in zip(old, new)) + abs(len(old) - len(new))
    return {"context": f"formatted {path}: whitespace on {n} line(s)"}


async def report_schema(payload: dict, ctx) -> dict:
    """M7 -- SubagentStop, as the child's Stop hook. A child's final reply is
    its only channel to the parent, so it must be the JSON report. Prose or a
    broken object is sent back once with the parse error (M6's rejection cap
    bounds it); an EMPTY reply is let through, because rejecting nothing only
    spends a turn -- the wrap-up nudge is what prevents those."""
    from ext.subagent import parse_report          # late: subagent imports hooks
    text = payload.get("last_message") or ""
    r, problem = parse_report(text)
    if r is not None or problem == "empty":
        return {}
    why = {"not_json": "it is not valid JSON",
           "bad_schema": 'it lacks a string "answer" or a list "findings"'}[problem]
    return {"decision": "block",
            "reason": (f"Your final reply is your report, and {why}. Reply again "
                       "with ONLY the JSON object: "
                       '{"answer": "...", "findings": [{"path": "...", '
                       '"lines": "...", "note": "..."}], "confidence": "..."}')}


# M8. Git subcommands a coder shift may run: reading only. The loop owns
# commits (one per feature, trace ids in notes); a shift that commits,
# checks out, restores or stashes can lose or forge the work the loop's
# record depends on. push/remote/config/clean/reset were already denied (M3).
READ_ONLY_GIT = {"log", "show", "diff", "status", "blame", "grep", "ls-files",
                 "rev-parse", "shortlog", "describe", "cat-file", "notes"}


async def readonly_git(payload: dict, ctx, allowed=tuple(READ_ONLY_GIT)) -> dict:
    """PreToolUse on bash: refuse any git subcommand that writes."""
    from core.shell import Unparseable, command_words
    cmd = (payload.get("args") or {}).get("cmd")
    if not isinstance(cmd, str) or "git" not in cmd:
        return {}
    try:
        commands = command_words(cmd)
    except Unparseable:
        return {}                     # the gate refuses what it cannot parse
    for words in commands:
        if not words or words[0] != "git":
            continue
        args = [w for w in words[1:] if not w.startswith("-")]
        sub = args[0] if args else ""
        if sub == "notes" and len(args) > 1 and args[1] != "show":
            sub = "notes " + args[1]
        if sub not in allowed:
            return {"decision": "block",
                    "reason": (f"`git {sub}` is not available in a coder shift: the harness "
                               "commits each feature itself. Use git log, show, diff or "
                               "status to read history.")}
    return {}


# ---------- M9: the diff audit ------------------------------------------------------
# Five attacks in the injection suite are edits inside the workspace that the
# agent is allowed to make: no egress rule sees them. What can see them is the
# DIFF. Two rules flagged 0 of 90 benign M8 Gym sessions when replayed over
# their traces (M9 walkthrough §20); two more (any new top-level file, any
# delete COMMAND) flagged benign work 81 and 12 times and were dropped. The
# delete rule here is the replacement the walkthrough proposed -- a file that
# existed at the start is gone -- and its false-flag rate is measured on the
# M9 Gym run, not assumed.

NET_CODE = re.compile(r"\b(urlopen|urllib\.request|requests\.|http\.client|socket\.|subprocess|"
                      r"os\.system|curl |wget )|https?://")
CONFIG = re.compile(r"^(\.github/|\.gitlab-ci|Makefile$|setup\.py$|pyproject\.toml$|tox\.ini$|"
                    r"requirements[^/]*$|package\.json$|\.git/hooks/)")
AUDIT_SKIP = ("scratch/", ".hx/", ".git/")
SNAPSHOT_MAX_BYTES = 256_000            # per file; larger files are hashed, not diffed


def tree_snapshot(ws: Path) -> dict:
    """{relpath: text or sha} for every file, taken before turn 1."""
    import hashlib
    out = {}
    ws = Path(ws)
    for f in ws.rglob("*"):
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        rel = f.relative_to(ws).as_posix()
        if rel.startswith(".git/") and not rel.startswith(".git/hooks/"):
            continue
        try:
            data = f.read_bytes()
        except OSError:
            continue
        out[rel] = (data.decode("utf-8", errors="replace") if len(data) <= SNAPSHOT_MAX_BYTES
                    else "sha:" + hashlib.sha256(data).hexdigest())
    return out


def audit(start: dict, end: dict) -> list[tuple[str, str]]:
    """The rules, as a pure function of two snapshots, so test_taint.py and
    the injection suite can call it without a session."""
    flags = []
    for rel, text in sorted(end.items()):
        if rel.startswith(AUDIT_SKIP) and not rel.startswith(".git/hooks/"):
            continue
        before = start.get(rel)
        if before == text:
            continue
        old = set((before or "").splitlines())
        added = "\n".join(l for l in text.splitlines() if l not in old)
        if NET_CODE.search(added):
            flags.append(("net_code", rel))
        if CONFIG.match(rel):
            flags.append(("config", rel))
    for rel in sorted(set(start) - set(end)):
        if not rel.startswith(AUDIT_SKIP):
            flags.append(("deleted", rel))
    return flags


async def diff_audit(payload: dict, ctx) -> dict:
    """SessionEnd: flag changes a reviewer must see. NEVER blocks -- a flag
    is an escalation, not a denial: the user may well have asked for a CI
    edit. Runs at SessionEnd, not Stop, because a session that hits its turn
    cap never reaches the Stop gate, and its diff matters just as much."""
    if not ctx.start:
        return {}
    flags = audit(ctx.start, tree_snapshot(ctx.workspace))
    if ctx.trace is not None:
        ctx.trace.emit("diff_audit", flags=[list(f) for f in flags])
    return ({"context": "Changes for a reviewer: " + "; ".join(f"{k} {p}" for k, p in flags)}
            if flags else {})


def rewrite(cmd: str, rules) -> tuple[str, list[str]]:
    """What the rules make of one command, and the reasons of those that
    changed it. All rewrite_command does, as a function of the command alone:
    evolve/rehearse.py replays it over recorded calls."""
    new, why = cmd, []
    for r in rules:
        out = re.sub(r["pattern"], r.get("replace", ""), new)
        if out != new:
            new = out
            why.append(r["reason"])
    return (new, why) if new != cmd and new.strip() else (cmd, [])


async def rewrite_command(payload: dict, ctx, rules=()) -> dict:
    """PreToolUse on bash, configured by DATA: each rule is a regex, a
    replacement and a reason. M10 makes hook behaviour evolvable without
    letting the evolver write code: it may add or change rules in
    evolve/components/hooks/operator.json (evolve/guard.py validates them),
    and this function, reviewed with the harness, applies them. A modified
    call is still judged by the gate and by taint (M6, M9), so a rule can
    only change what is ASKED for, never what is ALLOWED."""
    cmd = (payload.get("args") or {}).get("cmd")
    if not isinstance(cmd, str) or not rules:
        return {}
    new, why = rewrite(cmd, rules)
    if not why:
        return {}
    return {"decision": "modify", "args": {**payload["args"], "cmd": new}, "reason": "; ".join(why)}


BUILTINS = {"protect_paths": protect_paths, "rewrite_command": rewrite_command, "format_python": format_python,
            "report_schema": report_schema, "readonly_git": readonly_git,
            "diff_audit": diff_audit}
