"""M12 -- one configuration for every front end (spec principle PR-1).

Through M10 the Gym ran the FULL harness -- operator hooks (M10's accepted
tail rewrite among them) and operator skills -- while `hx run` and `hx chat`
ran none of it: two harnesses under one name. `hx -p`, `hx chat` and M15's
prompt now all ask this module, and the Gym's Arm uses the same sources.

--bare is the same profile with every CUSTOMISATION removed: operator hooks,
skills, HX.md. Security is not a customisation: the boundary nonce, taint, the
policy gate, the sandbox and egress default-deny stay on in a bare session.

Book: 1.7 (the policy engine: one configuration for every front end).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import components, config, egress


@dataclass(frozen=True)
class Profile:
    bare: bool = False
    max_turns: int = config.MAX_ROUNDS          # 200: a conversation, not a Gym task
    max_cost_usd: float | None = None
    system_append: str = ""
    # M13: the permission flags (walkthrough section 17)
    mode: str | None = None                     # --permission-mode
    allowed: tuple = ()                         # --allowedTools
    disallowed: tuple = ()                      # --disallowedTools
    settings_arg: str | None = None             # --settings FILE|JSON
    add_dirs: tuple = ()                        # --add-dir
    trust_flag: bool = False                    # --trust-workspace
    backend: str | None = None                  # --sandbox

    @property
    def name(self) -> str:
        return "bare" if self.bare else "full"


def permissions_for(p: Profile, ws: Path):
    """M13. Every front end's permissions, from the same layers in the same
    order (PR-1): argv, --settings, env, local, project (if trusted), user.
    --bare reads no files: the run depends on its argv and hx's version only.
    Raises settings.SettingsError for a file the run must not start with."""
    from . import settings, store, trust
    from .permissions import LocalFile, Permissions
    ws = Path(ws).resolve()
    layers = [settings.argv_layer(mode=p.mode, allow=p.allowed, deny=p.disallowed,
                                  dirs=p.add_dirs, backend=p.backend)]
    if p.settings_arg:
        layers.append(settings.from_arg(p.settings_arg))
    layers.append(settings.env_layer())
    state = "bare"
    if not p.bare:
        state = trust.Store().state(ws, flag=p.trust_flag)
        layers.append(settings.read(LocalFile(ws).path, "local"))
        if state in ("trusted", "flag"):
            layers.append(settings.read(ws / ".hx" / "settings.json", "project"))
        layers.append(settings.read(store.hx_home() / "settings.json", "user"))
    eff = settings.resolve([L for L in layers if L], ws)
    eff.trust = state
    if not p.bare and (ws / ".hx" / "settings.local.json").exists():
        eff.ignored.append({"path": ".hx/settings.local.json", "key": "",
                            "why": "moved: hx reads local settings from "
                                   "~/.hx/projects/<key>/settings.local.json"})
    if state in ("untrusted", "changed"):
        # Name what was skipped: a folder with only .hx/commands/ was told
        # ".hx/settings.json not loaded" -- a file it did not have (live run, L20).
        files = trust.config_files(ws)
        what = files[0] if len(files) == 1 else f"{files[0]} and {len(files) - 1} more .hx file{'s' if len(files) > 2 else ''}"
        eff.ignored.append({"path": what, "key": "", "why": state})
    return Permissions(eff, learn=None if p.bare else LocalFile(ws)), state


def notes(perms) -> list[str]:
    """What a person must know about a run's permissions -- for stderr."""
    out = []
    for i in perms.eff.ignored:
        why = i["why"]
        if i["key"]:
            continue                                   # capped keys: in permissions_loaded
        if why == "untrusted":
            out.append(f"{i['path']} not loaded: this folder is untrusted (hx trust)")
        elif why == "changed":
            out.append(f"{i['path']} not loaded: it changed since you trusted this "
                       "folder (hx trust)")
        else:
            out.append(f"{i['path']} not loaded: {why}")
    capped = [i for i in perms.eff.ignored if i["key"]]
    if capped:
        out.append(f".hx/settings.json: {len(capped)} key(s) dropped as privilege raises "
                   "(hx permissions shows them)")
    return out + list(perms.eff.warnings)


def planning_tools(can_ask: bool) -> tuple[str, ...]:
    """M18 (P6, walkthrough section 11): exit_plan and todo in every CLI
    session; ask_user only where someone can answer -- the TUI, line mode,
    print mode with --permission-prompt stdio. Decided once, at open."""
    return ("exit_plan", "todo", "ask_user") if can_ask else ("exit_plan", "todo")


def attribution_text(attribution: dict) -> str:
    """M22 (CFG-3): the sentence the `attribution` setting puts after the
    system prompt -- "" when nothing is set, so a session without it opens
    byte-identical to one from before it existed."""
    parts = []
    for key, what in (("commit", "a git commit message"), ("pr", "a pull request description")):
        text = (attribution.get(key) or "").strip()
        if text:
            parts.append(f"When you write {what}, end it with these lines, exactly:\n{text}")
    return "\n\n".join(parts)


def session_kwargs(p: Profile, workspace: Path, trace, model, perms=None,
                   can_ask: bool = False) -> dict:
    """Session.open keyword arguments for this profile in this workspace."""
    from ext import planning
    # M18: plan mode's exit, the task list, questions. Not a customisation --
    # --bare keeps them, as it keeps the gate. The Gym never comes through
    # here, so its prefix is unchanged (K8).
    plan_ext = planning.extension(planning_tools(can_ask), live=True)
    # M20: background work and one agent tool, in every CLI session (--bare
    # keeps the built-in agents: they are hx's, not a customisation). Bash on
    # shape 3 (run_in_background). The Gym stays on shape 2 and none of this.
    from ext import background, subagent
    from ext.agents import BUILTINS
    from .tools.specs import build
    bg_ext = background.extension(live=True)
    # M21 (TOOL-6): web_fetch, in every CLI session (--bare keeps it: it is
    # hx's tool, not a customisation). The Gym never comes through here (K8).
    from ext import web
    web_ext = web.extension(live=True)
    kw0 = dict(tool_shapes=3, specs=build(shapes=3))
    # M22 (CFG-3): attribution after --append-system-prompt; both recorded
    # as system_append, so replay rebuilds the prefix (not a component: the
    # person's own text, like the flag's, never evolution's).
    attr = attribution_text(getattr(perms.eff, "attribution", {}) if perms is not None else {})
    append = "\n\n".join(t for t in (p.system_append, attr) if t)
    from . import loop
    kw = dict(max_turns=p.max_turns, max_cost_usd=p.max_cost_usd, **kw0,
              system_append=append, profile=p.name,
              # The CLI's own prompt (loop.CLI_SYSTEM), --bare included: the
              # Gym's tells a person's agent to leave tests alone.
              prompt=loop.PROMPT,
              # M17 (CKP-1): the CLI keeps checkpoints, --bare included: undo
              # is a protection, and --bare keeps every protection on.
              checkpoints=True)
    if perms is not None:
        # M13: permissions, --add-dir, and the egress allowlist from the
        # user's own layers (a project's additions were dropped by the cap).
        kw.update(permissions=perms, add_dirs=tuple(perms.eff.dirs),
                  egress_allow=tuple(perms.eff.egress_allow))
    if p.bare:
        agents_ext = subagent.agents_extension(dict(BUILTINS), live=True)
        return {**kw, "project_memory": "", "hook_specs": (),
                "extensions": (plan_ext, agents_ext, bg_ext, web_ext), "git": False}
    # M16 (CTX-1, CTX-4): the CLI profile reads the memory hierarchy, the
    # user's own ~/.hx/HX.md included, and takes a git snapshot. The Gym does
    # not come through here, so its openings stay byte-identical (K8).
    kw.update(user_memory=True, git=True)
    from ext import skills as ext_skills
    from . import extend
    # M19: one loader for every extension from every source -- operator, user,
    # local, and a TRUSTED project (core/extend.py checks trust; nothing else
    # does). The Gym reads operator configuration only (evals/run.py's Arm).
    eff = perms.eff if perms is not None else None
    state = getattr(eff, "trust", "none") if eff is not None else "none"
    loaded = extend.load(workspace, eff, state)
    specs = loaded.hooks
    exts = ((ext_skills.extension(loaded.skills, workspace=workspace, trace=trace,
                                  backend=config.SANDBOX,
                                  protect=egress.protected_from(specs),
                                  shadowed=[x for x in loaded.shadowed if x["kind"] == "skill"]),)
            if loaded.skills else ())
    # HX.md: Session.open loads it when project_memory is None (M4); M19 adds
    # AGENTS.md as a fallback (CTX-3) and memory below the workspace on demand
    # (CTX-2). The search subagent stays off: the Gym enables it per task, and
    # M20 replaces it with a general agent tool.
    agents_md = getattr(eff, "agents_md", True) if eff is not None else True
    agents_ext = subagent.agents_extension(loaded.agents or dict(BUILTINS), live=True,
                                           max_parallel=getattr(eff, "max_parallel", None)
                                           or subagent.MAX_PARALLEL)
    # M21 (MCP-1, X2): the person's servers -- user, local, and a TRUSTED
    # project's .hx/mcp.json. --bare starts none (returned above).
    from .mcp import config as mcp_config
    found = mcp_config.load(workspace, trusted=state in ("trusted", "flag"))
    return {**kw, "hook_specs": specs,
            "extensions": (*exts, plan_ext, agents_ext, bg_ext, web_ext),
            "mcp_servers": found.servers,
            "commands": loaded.commands,
            "extensions_ignored": (*loaded.ignored, *found.ignored),
            "nested": True, "agents_md": agents_md}


def loaded_for(p: Profile, workspace: Path, perms) -> "object":
    """M19: what the loader finds for this profile -- the banner's and
    `hx trust`'s view, without opening a session."""
    from . import extend
    eff = perms.eff if perms is not None else None
    return extend.load(workspace, eff, getattr(eff, "trust", "none"), bare=p.bare)
