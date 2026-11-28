"""M6's built-in hooks: in-process, reviewed with the harness, ~0 ms.

Each is `async def hook(payload, ctx, **with) -> dict` and answers in the
same vocabulary as a command hook: {} (allow, nothing to add), or a dict with
decision / reason / context / args.
"""
from __future__ import annotations

import ast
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


BUILTINS = {"protect_paths": protect_paths, "format_python": format_python,
            "report_schema": report_schema, "readonly_git": readonly_git}
