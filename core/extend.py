"""M19 -- one loader for every extension a session can have (hooks, skills,
commands) from every source (operator, user, local, project).

Trust is checked HERE and nowhere else, so no front end can forget it (E1).
Names are resolved here, in order of trust (E7). What was found and not
loaded is returned too: never silently ignored (M6).

    operator   evolve/components/hooks/operator.json, skills/      hx's own
    user       ~/.hx/settings.json hooks, ~/.hx/skills, ~/.hx/commands
    local      ~/.hx/projects/<key>/settings.local.json hooks
    project    <ws>/.hx/settings.json hooks, .hx/skills, .hx/commands,
               .hx/agents (M20)                                       trusted only

Project hooks arrive through settings, so trust is already applied:
core/profile.permissions_for reads the project layer only in a trusted
folder, and Effective.hooks pools the layers that were READ. `.claude/` is
reported and never read (PR-9: the same shapes under hx's own names).

Book: 2.7 (plugins: one loader for every extension, behind trust).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import components, store
from . import commands as cm
from . import trust as tr

SOURCES = ("operator", "user", "local", "project")           # most trusted first
FOREIGN = (".claude/settings.json", ".claude/settings.local.json", ".claude/skills",
           ".claude/commands", ".claude/agents", ".mcp.json")
TRUSTED = ("trusted", "flag")


@dataclass
class Loaded:
    hooks: list = field(default_factory=list)        # HookSpec, in the order they run
    skills: list = field(default_factory=list)       # Skill, each with .source
    commands: dict = field(default_factory=dict)     # "/name" -> Custom
    ignored: list = field(default_factory=list)      # {"path", "why"}
    shadowed: list = field(default_factory=list)     # {"kind", "name", "source", "by"}
    agents: dict = field(default_factory=dict)       # M20: name -> AgentDef, built-ins first
    trust: str = "none"

    def summary(self) -> dict:
        """The banner's and /status's counts."""
        return {"hooks": len(self.hooks),
                "project_hooks": sum(1 for h in self.hooks if h.source == "project"),
                "skills": len(self.skills),
                "project_skills": sum(1 for s in self.skills if s.source == "project"),
                "commands": sum(1 for c in self.commands.values() if c.kind == "command"),
                "user_agents": sum(1 for a in self.agents.values() if a.source == "user"),
                "project_agents": sum(1 for a in self.agents.values() if a.source == "project")}


def skill_roots(ws: Path, trusted: bool) -> list[tuple[str, Path]]:
    from ext import skills as sk
    roots = [("operator", sk.OPERATOR_DIR), ("user", store.hx_home() / "skills")]
    if trusted:
        roots.append(("project", Path(ws) / ".hx" / "skills"))
    return roots


def command_roots(ws: Path, trusted: bool) -> list[tuple[str, Path]]:
    roots = [("user", store.hx_home() / "commands")]
    if trusted:
        roots.append(("project", Path(ws) / ".hx" / "commands"))
    return roots


def agent_roots(ws: Path, trusted: bool) -> list[tuple[str, Path]]:
    roots = [("user", store.hx_home() / "agents")]
    if trusted:
        roots.append(("project", Path(ws) / ".hx" / "agents"))
    return roots


def load_agents(ws: Path, trusted: bool, out: "Loaded") -> None:
    """M20 (AGT-1): built-ins hold their names first, then yours, then a
    trusted project's (E7). A file that cannot load is reported in `ignored`,
    where /agents shows it now and `hx doctor` will (M22)."""
    from ext import agents as ag
    out.agents = dict(ag.BUILTINS)
    for source, root in agent_roots(ws, trusted):
        for f in (sorted(root.glob("*.md")) if root.is_dir() else ()):
            try:
                d = ag.parse(f, source)
            except (ag.AgentError, OSError, UnicodeDecodeError) as exc:
                shown = f".hx/agents/{f.name}" if source == "project" else f"~/.hx/agents/{f.name}"
                out.ignored.append({"path": shown, "kind": "agent", "why": str(exc)})
                continue
            if d.name in out.agents:
                out.shadowed.append({"kind": "agent", "name": d.name, "source": source,
                                     "by": out.agents[d.name].source})
                continue
            out.agents[d.name] = d


def load(ws: Path, eff, trust_state: str, *, bare: bool = False,
         operator_hooks: Path | None = None) -> Loaded:
    """`eff` is M13's resolved settings: its `hooks` are already pooled from
    the layers that were READ -- the project layer only in a trusted folder."""
    from ext import hooks as hk
    from ext import skills as sk
    out = Loaded(trust=trust_state)
    if bare:                                  # --bare: hx's planning tools only (M12)
        from ext import agents as ag
        out.agents = dict(ag.BUILTINS)        # M20: hx's own agents, never a file
        return out
    ws = Path(ws).resolve()
    trusted = trust_state in TRUSTED

    # hooks: hx's own first (hx's dialect), then each settings layer in order
    op = operator_hooks if operator_hooks is not None else components.root() / "hooks" / "operator.json"
    out.hooks = hk.load(op, {}, {})
    for source, event, i, group in (getattr(eff, "hooks", None) or ()):
        out.hooks += hk.from_settings(source, event, i, group)

    # skills and commands: roots in order of trust; the project's only if trusted
    if not trusted and any(r.startswith((".hx/hooks/", ".hx/skills/", ".hx/commands/", ".hx/agents/",
                                         ".hx/mcp.json"))
                           for r in tr.config_files(ws)):
        out.ignored.append({"path": ".hx/", "why": trust_state})   # untrusted | changed
    out.skills, shadowed = sk.discover_sources(skill_roots(ws, trusted))
    out.shadowed += shadowed
    out.commands, shadowed = cm.discover(command_roots(ws, trusted), skills=out.skills)
    out.shadowed += shadowed
    load_agents(ws, trusted, out)

    for rel in FOREIGN:                       # reported, never read (PR-9: hx's names)
        if (ws / rel).exists():
            out.ignored.append({"path": rel, "why": "not read: hx reads .hx/"
                                + ("mcp.json" if rel == ".mcp.json" else "")})
    return out


def describe(ws: Path) -> list[str]:
    """What `hx trust` shows before asking: every hook, skill and command the
    folder would load if trusted, read without running or loading anything."""
    import json
    from ext import skills as sk
    ws = Path(ws).resolve()
    lines = []
    f = ws / ".hx" / "settings.json"
    try:
        data = json.loads(f.read_text()) if f.is_file() else {}
    except (OSError, ValueError):
        data = {}
    hooks = []
    for event, groups in (data.get("hooks") or {}).items() if isinstance(data, dict) else ():
        for i, g in enumerate(groups if isinstance(groups, list) else ()):
            for h in (g.get("hooks") or []) if isinstance(g, dict) else ():
                if isinstance(h, dict) and h.get("type") == "command" and h.get("command"):
                    hooks.append((event, g.get("matcher") or "*", h["command"]))
    for k, (event, matcher, command) in enumerate(hooks):
        head = "  hooks    " if k == 0 else "           "
        lines.append(f"{head}{event:<17} {matcher[:12]:<12} {command[:44]:<44} contained")
    skills = []
    try:
        if (ws / ".hx" / "skills").is_dir():
            skills = sk.discover([ws / ".hx" / "skills"])
    except sk.SkillError as exc:
        lines.append(f"  skills   error: {exc}")
    for k, s in enumerate(skills):
        head = "  skills   " if k == 0 else "           "
        lines.append(f"{head}{s.name[:22]:<22} {s.description[:56]}")
    from ext import agents as ag
    adir = ws / ".hx" / "agents"
    for k, f in enumerate(sorted(adir.glob("*.md")) if adir.is_dir() else ()):
        head = "  agents   " if k == 0 else "           "
        try:
            d = ag.parse(f, "project")
            note = (" (shadowed: hx's built-in keeps the name)" if d.name in ag.BUILTINS
                    else "")
            lines.append(f"{head}{d.name[:22]:<22} {d.description[:56]}{note}")
            for x in d.dropped:
                lines.append(f"           {'':<22} {x[:70]}")
        except (ag.AgentError, OSError, UnicodeDecodeError) as exc:
            lines.append(f"{head}{f.name[:22]:<22} not loadable: {exc}")
    cmds, _ = cm.discover([("project", ws / ".hx" / "commands")], skills=[])
    for k, (name, c) in enumerate(sorted(cmds.items())):
        head = "  commands " if k == 0 else "           "
        lines.append(f"{head}{name[:22]:<22} {c.description[:56]}")
    return lines
