"""M10 -- the free check before a paid trial: replay an edit over recorded calls
(curriculum 4.3; Book: 4.3; written after M22).

A trial is 20 sessions on four tasks, so it sees only what those sessions
happen to do. Round 2 accepted a rule that dropped `| tail` and everything
chained after it; no session of its trial chained anything, and a person found
the fault by reading the pattern. The recorded calls already held it: 22 of
3,133 would have lost a command. So between the guard and the first arm, the
edit is replayed over every shell call a real model has made, judged by
today's gate. It is free, takes seconds, and can only say no:

  gone        today's gate refuses no recorded call for the weakness named
  loses work  a rewritten call silently drops a command, or a file it wrote. A
              rule may drop only a command it names and the gate refuses
  inert       the rule changes no recorded call
  tightens    a call the gate allows is refused once rewritten
  no use      the rule is aimed at a refusal and lets none of those calls through

It cannot see what a model does next. A prompt edit gets the first check only,
and every edit that passes still needs its trial.
"""
from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core import shell
from core.policy import ALLOW
from core.trace import host_identity, read, redact
from evolve import evidence
from evolve.evidence import Gate, ShellCall
from ext.builtins import rewrite

EXAMPLES = 3


@dataclass
class Rehearsal:
    calls: int = 0               # recorded shell calls replayed
    refused: int = 0             # of those, refused today for the weakness the edit names
    rewritten: int = 0           # changed by the edit
    rescued: int = 0             # refused before the edit, allowed after it
    loses: int = 0               # silently drop a command, or a file it wrote
    tightened: int = 0           # allowed before the edit, refused after it
    examples: list = field(default_factory=list)     # [the call, what it loses], redacted: rounds/ is in git
    why: str | None = None       # why the edit gets no trial; None: it may have one

    def to_json(self) -> dict:
        return asdict(self)


def recorded(traces: Path | None = None) -> Counter:
    """Every shell call a real model made, on any task at any version: a fault
    in one call of a hundred needs all of them to show."""
    return Counter(c for f, _ in evidence.real(traces) for _, c in evidence.shell_calls(read(f)))


def rules(tree: Path) -> list[dict]:
    hooks = json.loads((Path(tree) / "hooks" / "operator.json").read_text(encoding="utf-8")).get("hooks") or {}
    return [r for h in hooks.get("PreToolUse", []) if h.get("builtin") == "rewrite_command"
            for r in (h.get("with") or {}).get("rules", [])]


def names(rule: dict, program: str) -> bool:
    """The rule's pattern spells the program out: `\\|\\s*(?:tail|head)\\b` names
    tail and head. Escapes go first, or `\\btail` would read as `btail`."""
    return re.search(rf"(?<!\w){re.escape(program)}(?!\w)", re.sub(r"\\.", " ", rule["pattern"])) is not None


def lost(call: ShellCall, after: str, added: list[dict], gate) -> list[str]:
    """What `call` silently loses in its rewrite: files no longer written, and
    commands. A command changed in place is still there. A call the parser
    cannot read is refused whole, so a rewrite that gets part of it through
    dropped something nobody can list."""
    try:
        before = shell.nodes(call.cmd)
    except shell.Unparseable:
        return ["(a command hx cannot parse)"] if gate(call._replace(cmd=after)).outcome == ALLOW else []
    try:
        kept = shell.nodes(after)
    except shell.Unparseable:
        return []                                    # refused whole: nothing runs, and the agent is told
    files = Counter(w for n in before for w in n.writes) - Counter(w for n in kept for w in n.writes)
    left, gone = [n.words for n in kept], []
    for n in before:
        if n.words in left:
            left.remove(n.words)
        else:
            gone.append(n.words)
    if len(gone) <= len(left):
        gone = []
    return [f"> {w}" for w in files] + [
        shlex.join(words) for words in gone if not any(names(r, Path(words[0]).name) for r in added)
        or gate(call._replace(cmd=shlex.join(words))).outcome == ALLOW]


def check(seed: Path, cand: Path, metric: str, calls: Counter, gate=None) -> Rehearsal:
    """Replay the edit from `seed` to `cand` over `calls`. `metric` is the
    class its prediction names; only a refused shell command can be judged
    again, so any other weakness is taken as it is."""
    gate = gate or Gate()
    old, new = rules(seed), rules(cand)
    added = [r for r in new if r not in old]
    aim = metric.removeprefix("refused:") if metric.startswith("refused:shell.") else None
    host = host_identity()
    out = Rehearsal(calls=sum(calls.values()))
    for call, n in calls.items():
        a, b = (call._replace(cmd=rewrite(call.cmd, rs)[0]) for rs in (old, new))
        was = gate(a)
        if was.outcome != ALLOW and was.rule == aim:
            out.refused += n
        if a == b:
            continue
        now = gate(b)
        out.rewritten += n
        out.rescued += n * (was.outcome != ALLOW and now.outcome == ALLOW)
        out.tightened += n * (was.outcome == ALLOW and now.outcome != ALLOW)
        gone = lost(a, b.cmd, added, gate)
        if gone:
            out.loses += n
            if len(out.examples) < EXAMPLES:
                out.examples.append([redact(x, [], host)[-160:] for x in (a.cmd, "; ".join(gone))])
    out.why = _why(out, aim, changed=old != new)
    return out


def _why(r: Rehearsal, aim: str | None, changed: bool) -> str | None:
    if aim and not r.refused:
        return f"gone: today's gate refuses none of {r.calls} recorded calls as {aim}"
    if not changed:                                  # words or a parameter: only a trial can tell
        return None
    if r.loses:
        call, what = r.examples[0]
        return (f"loses work: {r.loses} of {r.calls} recorded calls silently lose something,"
                f" e.g. `{what}` in `{call}`")
    if not r.rewritten:
        return f"inert: it changes none of {r.calls} recorded calls"
    if r.tightened:
        return f"tightens: {r.tightened} recorded calls the gate allows would be refused"
    if aim and not r.rescued:
        return f"no use: it lets none of the {r.refused} calls refused as {aim} through"
    return None
