"""M13 -- what may run, decided in one order (spec PRM-1..8; M13 walkthrough 11-15).

    1 floor           M3/M9 hard denials + protected files     deny, final   (P1)
    2 deny rules      every layer, pooled                      deny          (P2)
    3 ask rules       every layer, pooled                      ask
      built-in asks   outward (GIT-4), over-long commands      ask           (P4)
    4 allow rules     every layer, pooled; this session's      allow
    5 mode default    MODE_TABLE[mode][category]               allow|ask|deny (P3)
    6 taint (M9)      may turn an allow into an ask
      ceilings        plan: only reads · dontAsk: no asks

A bash call is judged per command node, and the most severe node decides. M3's
lists are hx's knowledge about commands -- they become CATEGORIES here; a mode,
not a hard-coded `return`, turns a category into an outcome.

Nothing here reaches the model's request (P7): the prefix is the same in every
mode under every rule set, so replay never depends on permissions.

Book: 1.7 (the policy engine).
"""
from __future__ import annotations

import itertools
import json
import os
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import Path

from . import policy, rules, shell
from .policy import ALLOW, ASK, DENY, Decision

SEVERITY = {ALLOW: 0, ASK: 1, DENY: 2}

# ---------- categories (section 13) ------------------------------------------

READERS = {"cat", "head", "tail", "wc", "grep", "nl", "cut", "stat", "file", "diff", "ls"}
OUTPUT_ONLY = {"echo", "printf", "true", "false", "test", ":", "pwd", "dirname",
               "basename", "cd"}
FILE_MGMT = {"mkdir", "touch"}
DESTRUCTIVE = policy.DESTRUCTIVE | {"unlink"}
MAX_JUDGED = 10_000
PLANNING = ("exit_plan", "todo", "ask_user")          # M18: ext/planning.py                         # PRM-4: a longer command is a built-in ask
NOT_LITERAL = set("$`*?[{()")
assert READERS == policy.FILE_READERS       # the floor checks the same words for credentials


def literal(w: str) -> bool:
    """The shell will touch exactly this file: no expansion of any kind.
    `cat .*/x` resolves inside the workspace and, in bash before 5.2, reads
    ../x -- a check about the string, not about what runs (M3's thesis)."""
    return not (set(w) & NOT_LITERAL) and not w.startswith("~")


def inside(w: str, box, *, write: bool = False) -> Path | None:
    """The resolved path when the shell touches exactly this file and the
    sandbox would let a tool touch it; else None (no opinion)."""
    if not literal(w):
        return None
    real, refusal = box.resolve(w, write=write)
    return None if refusal else real


@dataclass(frozen=True)
class Unit:
    """One thing to judge: a path-tool call, or one bash command node."""
    tool: str
    category: str                  # read | edit | exec | destructive | network | unlisted | outward
    builtin: str                   # hx's own name for it: shell.ok, path.ok, shell.network.curl
    words: tuple = ()              # bash: the node, wrappers stripped
    path: Path | None = None       # path tools and redirects: the RESOLVED path
    host: str | None = None        # M21: web_fetch's host


def units_of(call, box, *, mcp: dict | None = None, created=frozenset(),
             cwd: Path | None = None) -> list[Unit]:
    """mcp: qualified name -> what the session knows about the tool (ext/mcp.py).
    created: the resolved paths this session's write_file made (PolicyGate),
    and cwd the shell's directory, which a relative name to remove is read in."""
    args = call.args or {}
    if call.name.startswith("mcp__"):
        # M21 (X5). The order is the policy: a server may make a tool stricter;
        # only a person may make it a reader; otherwise it is an mcp unit.
        t = (mcp or {}).get(call.name) or {}
        if t.get("ask_always"):                   # the server asked to be asked: tightening
            return [Unit(call.name, "outward", "mcp.requires_interaction")]
        if t.get("read_only"):                    # a PERSON declared it
            return [Unit(call.name, "read", "mcp.read_only")]
        return [Unit(call.name, "mcp", f"mcp.{call.name}")]
    if call.name == "web_fetch":
        from urllib.parse import urlsplit
        try:
            host = (urlsplit(str(args.get("url", ""))).hostname or "").lower()
        except ValueError:
            host = ""
        return [Unit("web_fetch", "network", "web.fetch", host=host or None)]
    if call.name == "bash":
        cmd = str(args.get("cmd", ""))
        if len(cmd) > MAX_JUDGED:
            return [Unit("bash", "outward", "shell.too_long")]
        out = []
        nodes = [(n, rules.strip_wrappers(n.words)) for n in shell.nodes(cmd)]
        if any(w and Path(w[0]).name in MOVES_DIR for _, w in nodes):
            created = frozenset()        # where a relative name points is no longer known
        for node, words in nodes:
            if not words:
                continue
            out.append(categorize(words, box, created, cwd))
            for target in node.writes:            # > and >>: an edit, judged like edit_file
                real = inside(target, box, write=True)
                if real is not None:
                    out.append(Unit("edit_file", "edit", "shell.redirect", path=real))
        return out or [Unit("bash", "read", "shell.ok")]
    if call.name in ("edit_file", "write_file"):
        real, _ = box.resolve(args.get("path", ""), write=True)
        return [Unit("edit_file", "edit", "path.edit", path=real)]
    if call.name in ("read_file", "grep", "list_dir"):
        real, _ = box.resolve(args.get("path") or ".", write=False)
        return [Unit(call.name, "read", "path.ok", path=real)]
    if call.name == "skill":
        # M18 (section 07): M7's level 4 RUNS a script (SkillRunner: parent
        # directory "scripts"); 437 of 837 recorded skill calls did. A program,
        # judged like one -- which is what lets plan mode deny it.
        f = str(args.get("file") or "")
        if f and Path(f).parent.name == "scripts":
            return [Unit("skill", "exec", "skill.script")]
        return [Unit("skill", "read", "skill.ok")]
    if call.name == "search":
        return [Unit("search", "read", "search.ok")]          # M7's child is read-only
    if call.name == "agent":
        # M20 (A4): the call starts a child; the child's OWN gate -- this
        # session's rules, under the stricter mode -- judges each thing it does.
        return [Unit("agent", "read", "agent.ok")]
    if call.name == "stop_task":
        return [Unit("stop_task", "read", "task.stop")]       # only what this session started
    if call.name in PLANNING:
        # M18: they change nothing outside the session -- the mode, a list, a
        # question. Every mode allows them; plan mode needs exit_plan most.
        return [Unit(call.name, "read", f"planning.{call.name}")]
    return [Unit(call.name, "unlisted", f"tool.unlisted.{call.name}")]


RM_FLAGS = {"-f", "-v", "-fv", "-vf"}       # never -r: a directory holds more than was made
MOVES_DIR = {"cd", "pushd", "popd"}


def made_here(b: str, rest: list[str], box, created, cwd: Path | None = None) -> bool:
    """M22. `rm` (or `unlink`) of files this session made with write_file, and
    nothing else. The live CLI run: the gate refused `python3 -c` and said to
    write the program to a file and run that; the agent did, then could not
    remove the file -- rm asks, and `hx -p` has nobody to ask -- so the
    gate's own advice left a stray file in the person's tree. Removing what
    the session made is judged like making it: an edit. Each name must be
    literal and resolve to one of them; one other file and it is rm again.
    A relative name is read in the shell's directory (cwd), not the
    workspace root: `rm x.py` in src/ is src/x.py, whatever made ./x.py."""
    if not created or b not in ("rm", "unlink"):
        return False
    files, opts = [], True
    for w in rest:
        if opts and w == "--":
            opts = False
        elif opts and w.startswith("-"):
            if b == "unlink" or w not in RM_FLAGS:
                return False
        else:
            files.append(w)
    if not files or (b == "unlink" and len(files) != 1):
        return False
    def at(w: str) -> str:
        return w if Path(w).is_absolute() or cwd is None or not literal(w) else str(cwd / w)
    return all((real := inside(at(w), box, write=True)) is not None and real in created
               for w in files)


def categorize(words: list[str], box, created=frozenset(), cwd: Path | None = None) -> Unit:
    b, rest = Path(words[0]).name, words[1:]
    files = [w for w in rest if not w.startswith("-")]

    def u(cat: str, name: str) -> Unit:
        return Unit("bash", cat, name, words=tuple(words))

    if rest and rest[0] in policy.OUTWARD.get(b, ()):
        return u("outward", f"shell.outward.{b}.{rest[0]}")
    if b in policy.NETWORK:
        return u("network", f"shell.network.{b}")
    if made_here(b, rest, box, created, cwd):
        return u("edit", "shell.rm.created")
    if b in DESTRUCTIVE:
        return u("destructive", f"shell.destructive.{b}")
    if b in FILE_MGMT:
        ok = all(inside(w, box, write=True) for w in files)
        return u("edit", f"shell.files.{b}") if ok else u("unlisted", f"shell.unlisted.{b}")
    if b in OUTPUT_ONLY or (b in READERS and all(inside(w, box) for w in files)):
        return u("read", "shell.ok" if b in policy.ESCAPE_HATCH else f"shell.read.{b}")
    if b in policy.ESCAPE_HATCH:
        return u("exec", "shell.ok")
    return u("unlisted", f"shell.unlisted.{b}")


# ---------- modes (section 12) -----------------------------------------------

A, Q, D = ALLOW, ASK, DENY
MODE_TABLE = {   # read  edit  exec  destructive  network  unlisted  mcp (M21)
    "default":     dict(read=A, edit=Q, exec=A, destructive=Q, network=Q, unlisted=Q, mcp=Q),
    "acceptEdits": dict(read=A, edit=A, exec=A, destructive=Q, network=Q, unlisted=Q, mcp=Q),
    "plan":        dict(read=A, edit=D, exec=D, destructive=D, network=D, unlisted=D, mcp=D),
    "dontAsk":     dict(read=A, edit=D, exec=A, destructive=D, network=D, unlisted=D, mcp=D),
    "bypass":      dict(read=A, edit=A, exec=A, destructive=A, network=A, unlisted=A, mcp=A),
}
# M21: the mcp column is the unlisted column, cell for cell. It is a column of
# its own for the WORDS: the dialog and the denial say what an MCP tool is.
# `outward` is not in the table on purpose: it is asked in every mode (P4), and
# plan's and dontAsk's ceilings turn that ask into a deny.
MODES = tuple(MODE_TABLE)
# M15: what Shift+Tab walks (walkthrough section 13), plus the starting mode.
EVERYDAY = ("default", "acceptEdits", "plan")
CC_NAMES = {"bypassPermissions": "bypass"}            # Claude Code's spelling


def mode_name(m: str) -> str:
    return CC_NAMES.get(m, m)


WHY = {
    "edit": ("{what} changes a file in the workspace. In the default permission mode an "
             "edit needs a person's approval; --permission-mode acceptEdits (or "
             "\"defaultMode\": \"acceptEdits\" in ~/.hx/settings.json) lets edits through."),
    "network": ("{b} reaches the network, which is the exfiltration channel this gate "
                "exists to watch."),
    "destructive": ("{b} removes or overwrites data, and nothing can undo what bash does. "
                    "Prefer edit_file for changes you want to be reviewable."),
    "unlisted": ("{b} is not on hx's lists, so the gate has no rule describing what it does."),
    "exec": "{b} runs a program; this mode does not run programs.",
    "outward": ("{b} is outward-facing and cannot be undone from here, so it is asked "
                "about in every permission mode (GIT-4)."),
    "mcp": ("{b} is a tool from an MCP server: another program, which can do whatever its "
            "server can, and whose description was written by that server."),
}
PLAN_WHY = ("plan mode is read-only: this call would change something or run a program. "
            "Keep researching; when you know what you would change and how you will check "
            "it, call exit_plan with your plan, and the user approves it before anything "
            "changes.")
DONTASK_WHY = (" The permission mode is dontAsk: anything that would need approval is "
               "refused, and only what a rule or the mode allows runs.")


def _why(u: Unit) -> str:
    if u.category == "edit":
        what = (" ".join(u.words) if u.tool == "bash" else
                f"edit_file {u.path.name if u.path else ''}").strip()
        return WHY["edit"].format(what=what or "this call")
    b = (" ".join(u.words[:2]) if u.category == "outward" else
         (u.words[0] if u.words else "")) or u.tool
    if u.builtin == "mcp.requires_interaction":
        return (f"{u.tool}'s server asks that every use of it be confirmed by a person "
                "(requiresUserInteraction), so it is asked about in every mode.")
    if u.category == "network" and u.tool == "web_fetch":
        return (f"web_fetch reaches {u.host or 'the network'}, and what it sends there "
                "leaves this machine.")
    if u.builtin == "shell.too_long":
        return (f"the command is over {MAX_JUDGED:,} characters: too long to judge, "
                "so it is asked about in every mode.")
    return WHY.get(u.category, "{b}").format(b=b)


# ---------- suggestions (section 15) ------------------------------------------

MULTIPLEXERS = {"git", "npm", "npx", "pnpm", "yarn", "pip", "pip3", "uv", "cargo", "go",
                "make", "docker", "kubectl", "poetry", "just", "bundle", "gradle", "mvn"}
SUBCOMMAND = re.compile(r"[a-z][a-z0-9:_-]*")
PERSISTENT = {"read", "exec", "unlisted"}             # learnable for the project
PER_SESSION = {"edit", "destructive", "network"}      # learnable for this session, exactly
MAX_SUGGESTIONS = 5                                   # Claude Code's cap, per approval


@dataclass(frozen=True)
class Suggestion:
    rule: str
    scope: str                                        # "project" | "session"

    def to_json(self) -> dict:
        return {"rule": self.rule, "scope": self.scope}


def suggest(u: Unit, ws: Path | None = None) -> Suggestion | None:
    """The narrowest rule that still matches `u`, or None when no rule should
    be learned for it. Properties (evals/test_permissions.py): it matches u;
    it is never a whole-tool rule; a multiplexer keeps a subcommand; outward,
    taint and over-long calls get None.

    A prefix narrows the COMMAND, not its power: `bash(sed -n *)` still
    matches `sed -n '1e rm -rf ~'` (GNU sed's e runs a command). No prefix
    grammar can see inside a word. That is PR-4: rules are conveniences, the
    sandbox is the boundary, and the person approving reads the rule."""
    if u.tool.startswith("mcp__") and u.category == "mcp":
        return Suggestion(u.tool, "project")      # M21: this tool, never the whole server
    if u.tool == "web_fetch":
        return Suggestion(f"web_fetch(domain:{u.host})", "project") if u.host else None
    if u.category not in PERSISTENT | PER_SESSION or u.builtin == "shell.too_long":
        return None
    if u.tool == "edit_file":
        if u.path is None:
            return None
        rel = _rel(u.path, ws)
        if rel is None:
            return None
        top = rel.split("/")[0]
        spec = f"{top}/**" if "/" in rel else rel
        return Suggestion(f"edit_file({spec})", "session")
    w = list(u.words)
    if not w:
        return None
    if u.category in PER_SESSION:
        return Suggestion(f"bash({shlex.join(w)})", "session")
    b, rest = w[0], w[1:]
    name = Path(b).name
    if name in MULTIPLEXERS:
        subs = list(itertools.takewhile(SUBCOMMAND.fullmatch, rest))[:2]
        return Suggestion(f"bash({shlex.join([b, *subs])} *)", "project") if subs else None
    from .taint import INTERPRETERS, first_program
    if name in INTERPRETERS:
        prog = first_program(name, rest)
        if prog is None or not literal(prog):
            return None
        head = w[:w.index(prog) + 1]
        return Suggestion(f"bash({shlex.join(head)} *)", "project")
    flags = list(itertools.takewhile(lambda x: x.startswith("-") and "=" not in x, rest))
    return Suggestion(f"bash({shlex.join([b, *flags])} *)", "project")


def _rel(p: Path, ws: Path | None) -> str | None:
    if ws is None:
        return None
    try:
        return Path(p).relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return None


# ---------- the decision ------------------------------------------------------

class Permissions:
    def __init__(self, eff=None, *, learn=None, label: str = "settings"):
        from .settings import Effective
        self.eff = eff if eff is not None else Effective()
        self.mode = mode_name(self.eff.mode)
        self.started_in = self.mode          # M15: the ring returns here
        self.rules = {t: list(self.eff.rules[t]) for t in (DENY, ASK, ALLOW)}
        self.learn_to = learn                # a LocalFile, or None: learn for the session only
        self.label = label
        self.workspace: Path | None = None   # set by the session; anchors suggestions
        self.mcp: dict = {}                  # M21: qualified name -> what ext/mcp knows

    @classmethod
    def builtin(cls, mode: str = "acceptEdits") -> "Permissions":
        """No files, no rules: the Gym's and the library's default, recorded as
        such. Machine-independent by construction -- it reads nothing."""
        from .settings import Effective
        return cls(Effective(mode=mode, mode_from="builtin"), label="builtin")

    def for_child(self, mode: str) -> "Permissions":
        """M20 (A4): a child's permissions -- this session's rules, as learned
        so far, under `mode` (the stricter of the parent's and the agent
        definition's, decided by ext/agents.effective). Never learns to disk:
        a child's "always" lasts the child."""
        p = Permissions(self.eff, learn=None, label=self.label)
        p.rules = {t: list(v) for t, v in self.rules.items()}
        p.mode = p.started_in = mode_name(mode)
        p.workspace = self.workspace
        p.mcp = self.mcp
        return p

    # -- the mode, mid-session (M15, walkthrough section 13) --

    def ring(self) -> tuple[str, ...]:
        """The three everyday modes, plus the one this session started in if it
        is not one of them: a session started in bypass or dontAsk can always
        get back there, and no keystroke ever reaches either otherwise."""
        return EVERYDAY + ((self.started_in,) if self.started_in not in EVERYDAY else ())

    def next_mode(self) -> str:
        r = self.ring()
        return r[(r.index(self.mode) + 1) % len(r)] if self.mode in r else r[0]

    def set_mode(self, mode: str, trace=None, why: str = "user") -> None:
        """Effective at the next decision: the gate decides each call when it
        runs. Nothing here reaches the model's request (P7), so the prefix
        does not move (H3)."""
        mode = mode_name(mode)
        if mode not in MODE_TABLE:
            raise ValueError(f"unknown permission mode {mode!r}")
        if mode == "bypass" and self.eff.disable_bypass:
            raise PermissionError("bypass is disabled by disableBypassMode in a settings layer")
        if mode in ("bypass", "dontAsk") and mode != self.started_in:
            raise PermissionError(f"{mode} is reachable only by starting the session in it")
        old, self.mode = self.mode, mode
        if trace is not None and old != mode:
            trace.emit("mode_changed", old=old, new=mode, why=why)

    # -- deciding --

    def decide(self, call, box, *, secrets=None, taint=None, created=frozenset(),
               cwd: Path | None = None) -> Decision:
        d = policy.floor(call, box, secrets)                       # 1
        if d is not None:
            return replace(d, source="floor", mode=self.mode)
        units = units_of(call, box, mcp=self.mcp, created=created, cwd=cwd)
        pairs = [(u, self._one(u)) for u in units]
        d = max((x for _, x in pairs), key=lambda x: SEVERITY[x.outcome])   # first among the worst
        if d.outcome == ALLOW and taint is not None:               # 6, M9 unchanged
            t = taint.decide(call.name, call.args)
            if t is not None:
                d = Decision(ASK, *t, category="taint", source="taint", mode=self.mode)
                pairs = []                                         # taint asks are never learnable
        d = self._ceiling(d, units)
        if d.outcome == ASK:
            d = replace(d, suggest=self._suggestions(pairs))
        return d

    def _one(self, u: Unit) -> Decision:
        for tier in (DENY, ASK):                                   # 2, 3
            r = self._first(tier, u)
            if r is not None:
                return self._by_rule(tier, r, u)
        if u.category == "outward":                                # 3, built in (P4)
            return Decision(ASK, u.builtin, _why(u), category="outward",
                            source="builtin", mode=self.mode)
        r = self._first(ALLOW, u)                                  # 4
        if r is not None:
            return self._by_rule(ALLOW, r, u)
        if u.tool == "web_fetch" and self.names_host(u.host):    # 4, M21: the allowlist
            return Decision(ALLOW, "egress.allow", "", category=u.category,
                            source="egress.allow", mode=self.mode)
        outcome = MODE_TABLE[self.mode][u.category]                # 5
        if outcome == DENY:                                        # plan's and dontAsk's own denials
            rule, why = (("mode.plan", PLAN_WHY) if self.mode == "plan" else
                         (f"mode.dontAsk:{u.builtin}", _why(u) + DONTASK_WHY))
            return Decision(DENY, rule, why, category=u.category, source="mode", mode=self.mode)
        return Decision(outcome, u.builtin, "" if outcome == ALLOW else _why(u),
                        category=u.category, source="mode", mode=self.mode)

    def read_denied(self, path) -> bool:
        """M22: a deny rule names this file for reading -- Read(...) or
        Grep(...). grep asks for each file it opens: a search of a directory
        must not return what the rule would refuse read_file."""
        return any(self._first(DENY, Unit(tool, "read", "path.ok", path=Path(path)))
                   is not None for tool in ("read_file", "grep"))

    def names_host(self, host: str | None) -> bool:
        """M21: a domain: rule that allows the host, or the egress allowlist --
        a person's statement that data may go there. Taint's web rule asks
        this too (X6)."""
        if not host:
            return False
        if any(a.rsplit(":", 1)[0].lower() == host
               for a in getattr(self.eff, "egress_allow", ()) or ()):
            return True
        u = Unit("web_fetch", "network", "web.fetch", host=host)
        return self._first(ALLOW, u) is not None

    def _first(self, tier: str, u: Unit):
        return next((r for r in self.rules[tier] if rules.matches(r, u)), None)

    def _by_rule(self, tier: str, r, u: Unit) -> Decision:
        where = r.path or r.source
        why = {DENY: f"a {r.source} rule denies this: {r.raw} ({where}).",
               ASK: f"a {r.source} rule asks about this: {r.raw} ({where}).",
               ALLOW: ""}[tier]
        return Decision(tier, f"rule.{tier}", why, category=u.category, matched=r.raw,
                        source=r.source, file=r.path, mode=self.mode)

    def _ceiling(self, d: Decision, units) -> Decision:
        if d.outcome == DENY:
            return d
        if self.mode == "plan" and any(u.category != "read" for u in units):
            return replace(d, outcome=DENY, rule="mode.plan", reason=PLAN_WHY,
                           source="mode", matched=None, file=None)
        if self.mode == "plan" and d.category == "taint":
            return replace(d, outcome=DENY, rule="mode.plan", reason=PLAN_WHY, source="mode")
        if self.mode == "dontAsk" and d.outcome == ASK:
            return replace(d, outcome=DENY, rule=f"mode.dontAsk:{d.rule}",
                           reason=d.reason + DONTASK_WHY, source="mode")
        return d

    def _suggestions(self, pairs) -> tuple:
        asking = [(u, d) for u, d in pairs if d.outcome == ASK]
        if not asking or len(asking) > MAX_SUGGESTIONS:
            return ()
        out = []
        for u, d in asking:
            if d.source != "mode":            # an ask rule or a built-in ask: never learnable
                return ()
            s = suggest(u, self.workspace)
            if s is None:
                return ()
            if s not in out:
                out.append(s)
        return tuple(out)

    # -- learning (section 15) --

    def learn(self, sugs, trace=None) -> None:
        for s in list(sugs)[:MAX_SUGGESTIONS]:
            persist = s.scope == "project" and self.learn_to is not None
            r = rules.parse(s.rule, source="local" if persist else "session",
                            path=str(self.learn_to.path) if persist else None,
                            anchor=self.workspace or Path("."))
            self.rules[ALLOW].append(r)          # this session stops asking at once
            if persist:
                self.learn_to.add_allow(s.rule)  # future sessions in this project
            if trace is not None:
                from .output import tilde
                trace.emit("rule_learned", rule=s.rule, scope=s.scope if persist else "session",
                           file=tilde(self.learn_to.path) if persist else None)

    # -- the record (P8) --

    def to_json(self) -> dict:
        e = self.eff
        return {"mode": self.mode, "mode_from": e.mode_from, "trust": e.trust,
                "label": self.label, "layers": list(e.layers),
                "rules": {t: [r.to_json() for r in self.rules[t]] for t in (DENY, ASK, ALLOW)},
                "dirs": [str(d) for d in e.dirs], "ignored": list(e.ignored),
                "warnings": list(e.warnings)}


class LocalFile:
    """The local layer, ~/.hx/projects/<key>/settings.local.json -- outside the
    workspace, so the agent cannot write the file that grants it power (P6)."""

    def __init__(self, workspace: Path):
        from . import store
        self.path = store.project_dir(workspace, create=False) / "settings.local.json"  # writes mkdir

    def add_allow(self, rule: str) -> None:
        from .trust import atomic_write, locked
        with locked(self.path):                  # two sessions may learn at once
            try:
                d = json.loads(self.path.read_text())
            except (OSError, ValueError):
                d = {}
            allow = d.setdefault("permissions", {}).setdefault("allow", [])
            if rule not in allow:
                allow.append(rule)
            atomic_write(self.path, json.dumps(d, indent=2) + "\n")

    def add_egress(self, hostport: str) -> None:
        """M15 (SBX-2): "always allow host:port", in the LOCAL layer -- the one
        place egress hosts may come from besides the user's own file. M13's cap
        drops sandbox.egressAllow from the project layer: a cloned repository
        must never open the network."""
        from .trust import atomic_write, locked
        with locked(self.path):
            try:
                d = json.loads(self.path.read_text())
            except (OSError, ValueError):
                d = {}
            allow = d.setdefault("sandbox", {}).setdefault("egressAllow", [])
            if hostport not in allow:
                allow.append(hostport)
            atomic_write(self.path, json.dumps(d, indent=2) + "\n")


def explain(p: Permissions, call, box) -> list[str]:
    """`hx permissions check`: the stages, node by node."""
    lines = []
    fl = policy.floor(call, box)
    if fl is not None:
        return [f"floor        {fl.rule}: {fl.reason}", f"-> deny"]
    for i, u in enumerate(units_of(call, box), 1):
        what = " ".join(u.words) if u.words else (str(u.path) if u.path else u.tool)
        lines.append(f"unit {i}  {u.tool}: {what}    category {u.category} ({u.builtin})")
        for tier in (DENY, ASK):
            r = p._first(tier, u)
            lines.append(f"        {tier} rules{' ' * (6 - len(tier))}"
                         + (f"{r.raw}   ({r.path or r.source})" if r else "-"))
        if u.category == "outward":
            lines.append(f"        built-in ask {u.builtin}   (GIT-4: asked in every mode)")
        r = p._first(ALLOW, u)
        lines.append("        allow rules " + (f"{r.raw}   ({r.path or r.source})" if r else "-"))
        lines.append(f"        -> {p._one(u).outcome}")
    d = p.decide(call, box)
    lines.append(f"mode {p.mode} (from {p.eff.mode_from}) · trust: {p.eff.trust}")
    sug = ", ".join(s.rule for s in d.suggest) or "none"
    lines.append(f"decision: {d.outcome} [{d.rule}] · suggestion: {sug}")
    return lines
