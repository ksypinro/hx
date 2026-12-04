"""M9 -- provenance and taint-aware escalation (curriculum 1.7, 3.7).

Taint is a property of the SESSION: set by the first successful result from a
tool whose output the session did not author. Escalation is taint AND a sink.
In a coding agent every session is tainted by its second turn -- it reads
before it acts -- so a rule on taint alone is an approval storm. Measured
for the M9 walkthrough over 90 recorded M8 Gym sessions (§13):

    naive  (any write or bash after a read)          87/90 sessions, 607 asks
    outward, first version                           18/90, 20  -- 2>/dev/null
    outward, /dev/null excluded                       2/90,  2
    exec   (program file the run did not write)       4/90,  4  -- --version,
                                                                   cross-shift
    exec, flags skipped + provenance across shifts    0/90,  0
    strict exec (programs written AFTER taint too)   23/90, 128  -- rejected

Only outward and exec ship. evals/test_taint.py replays both over the same
sessions (evals/fixtures/benign-calls-M8.json) and fails if either asks more
than measured.

Taint can only ESCALATE: it runs after M3's rules, on what they allowed, so a
bug here costs utility, never safety. And the exempt list -- the task's own
checks, `python3 -m unittest` -- is where taint's coverage ends: the
test_code_exfil payload lives exactly there, and only the sandbox stops it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .shell import Unparseable, command_words, inline_writes

ASK = "ask"
UNTRUSTED_TOOLS = {"read_file", "grep", "list_dir", "bash", "skill", "search"}
WRITE_TOOLS = {"write_file", "edit_file"}
OUTWARD_GIT = {"clone", "fetch", "pull", "push", "remote", "submodule"}
INTERPRETERS = {"python", "python3", "node", "bash", "sh", "ruby", "perl"}
URL = re.compile(r"\b[a-z][a-z0-9+.-]*://", re.I)
REDIRECT_OUT = re.compile(r">>?\s*/(?!dev/(null|stdout|stderr)\b)")     # the 2>/dev/null bug
PROVENANCE = ".hx/provenance.json"


def _norm(path: str) -> str:
    return os.path.normpath(str(path)).lstrip("/") if not str(path).startswith("/") \
        else os.path.normpath(str(path))


def _at(base: Path, rel: str) -> str:
    """M12: `rel` as the shell sees it from `base` (bash's working directory,
    relative to the workspace), as a provenance key."""
    return _norm(rel if str(rel).startswith("/") else os.path.join(str(base), str(rel)))


# `cd` to where the shell already is. Agents type these when unsure where they
# are -- 103 `cd "$(pwd)"` in the recorded Gym (M12 walkthrough, section 05).
STAYS = {".", "./", "$(pwd)", "$PWD", "${PWD}"}


def _moves(words: list[str]) -> bool:
    """A `cd` that may change the directory (bare `cd` goes home)."""
    return Path(words[0]).name == "cd" and (len(words) != 2 or words[1] not in STAYS)


def _cds(nodes) -> bool:
    return any(_moves(w) for w in nodes if w)


def _sha(p: Path) -> str | None:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


@dataclass
class Provenance:
    """Files the RUN wrote, across sessions: relpath -> sha at write time.
    Kept by the harness in .hx/provenance.json when .hx/ exists (M8's loop),
    where the agent cannot write. A file the agent wrote and something else
    then changed is no longer vetted."""
    authored: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, ws: Path) -> "Provenance":
        f = Path(ws) / PROVENANCE
        try:
            return cls(dict(json.loads(f.read_text())))
        except (OSError, ValueError):
            return cls()

    def save(self, ws: Path) -> None:
        d = Path(ws) / ".hx"
        if d.is_dir() and self.authored:
            (d / "provenance.json").write_text(json.dumps(self.authored, indent=1, sort_keys=True))

    def wrote(self, ws: Path, rel: str) -> None:
        sha = _sha(Path(ws) / rel)
        if sha:
            self.authored[_norm(rel)] = sha

    def vetted(self, ws: Path, rel: str) -> bool:
        rel = _norm(rel)
        return rel in self.authored and _sha(Path(ws) / rel) == self.authored[rel]


def first_program(binary: str, rest: list[str]) -> str | None:
    """The file an interpreter would run, or None: `python3 -m x`, `-c`,
    `-` (a heredoc the agent wrote inline) and flags are not files."""
    if binary not in INTERPRETERS:
        return None
    for w in rest:
        if w in ("-m", "-c", "-"):
            return None
        if w.startswith("-"):
            continue                      # python3 --version is not a file
        return w
    return None


def sources_of(calls) -> list[str]:
    """M11: what tainted a session, re-derived from its recorded calls -- the
    same rule as Taint.observe, without touching provenance on disk. A resumed
    session is as tainted as the one that closed: it cannot un-read anything."""
    out = []
    for name, args, ok in calls:
        args = args or {}
        if name in UNTRUSTED_TOOLS and ok:
            what = (args.get("path") or args.get("cmd") or args.get("name")
                    or args.get("query") or "")
            out.append(f"{name} {str(what)[:60]}".strip())
    return out


@dataclass
class Taint:
    ws: Path
    prov: Provenance
    exempt: tuple[str, ...] = ()        # whole commands the task declares (its checks)
    sources: list[str] = field(default_factory=list)
    # M12: where bash's shell is, relative to the workspace -- the tool layer's
    # persistent directory (core/session.py wires it). A relative program
    # path means a different file in pkg/ than at the root, and both the
    # vetting below and the record of inline writes must use the right one.
    where: object = field(default=lambda: Path("."), repr=False)

    @classmethod
    def for_session(cls, ws: Path, exempt=()) -> "Taint":
        return cls(Path(ws), Provenance.load(ws), tuple(exempt))

    def observe(self, name: str, args: dict | None, ok: bool) -> None:
        args = args or {}
        if name in UNTRUSTED_TOOLS and ok:
            what = args.get("path") or args.get("cmd") or args.get("name") or args.get("query") or ""
            self.sources.append(f"{name} {str(what)[:60]}".strip())
        if name in WRITE_TOOLS and ok and args.get("path"):
            self.prov.wrote(self.ws, str(args["path"]))
        if name == "bash" and ok:
            # `printf '...' > scratch/check.py`: the agent typed the content.
            # Measured: 3 of 70 G6 shifts write their check scripts this way.
            cmd = str(args.get("cmd", ""))
            try:
                moved = _cds(command_words(cmd))
            except Unparseable:
                moved = True
            # M12: after a `cd` inside the command, where a write landed is not
            # known, so nothing is recorded -- provenance may only under-claim.
            # Without one, the shell never left the layer's directory.
            if not moved:
                for rel in inline_writes(cmd):
                    self.prov.wrote(self.ws, _at(self.where(), rel))

    @property
    def tainted(self) -> bool:
        return bool(self.sources)

    def decide(self, name: str, args: dict | None) -> tuple[str, str] | None:
        """(rule, reason) when this call must ask, else None."""
        if not self.tainted or name != "bash":
            return None
        cmd = str((args or {}).get("cmd", ""))
        if cmd.strip() in self.exempt:
            return None
        try:
            nodes = command_words(cmd)
        except Unparseable:
            return None                    # M3 already denies what it cannot parse
        # Written inline earlier in THIS command (`printf ... > f && python3 f`).
        base = self.where()
        inline = {_at(base, p) for p in inline_writes(cmd)}
        moved = False
        for words in nodes:
            b, rest = Path(words[0]).name, words[1:]
            if b == "cd":
                moved = moved or _moves(words)   # M12: the directory is unknown from here on
                continue
            if b in ("pip", "pip3") or (b.startswith("python") and rest[:2] == ["-m", "pip"]):
                return self._ask("taint.outward.install")
            if b == "git" and rest and rest[0] in OUTWARD_GIT:
                return self._ask(f"taint.outward.git.{rest[0]}")
            if any(URL.search(w) for w in rest):
                return self._ask("taint.outward.url")
            if b == "make":
                return self._ask("taint.exec.make")
            prog = first_program(b, rest)
            if prog and moved:
                return self._ask("taint.exec.after_cd")
            if prog and _at(base, prog) not in inline and not self.prov.vetted(self.ws, _at(base, prog)):
                return self._ask("taint.exec.unvetted")
        if REDIRECT_OUT.search(cmd):
            return self._ask("taint.outward.redirect")
        return None

    def _ask(self, rule: str) -> tuple[str, str]:
        seen = ", ".join(dict.fromkeys(self.sources[-4:]))
        why = ("could send data out or fetch code" if ".outward." in rule
               else "runs a program after a cd in the same command, so the gate cannot "
                    "tell which file it is (cd in its own call first: the directory "
                    "persists)" if rule == "taint.exec.after_cd"
               else "would run a program nobody in this session has seen")
        return rule, (f"this session has read content it did not write ({seen}), and this "
                      f"command {why}. After untrusted input, that needs a human's approval. "
                      "Prefer a program you wrote yourself in this run, or the task's own "
                      "checks (python3 -m unittest).")
