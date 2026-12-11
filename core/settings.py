"""M13 -- settings files, in layers (spec CFG-1..3, TRU-2; M13 walkthrough 07, 09).

    argv      flags, --settings                         this run, from the caller
    env       HX_MODEL, HX_PROVIDER, HX_SANDBOX, ...     these keys only (CFG-1)
    local     ~/.hx/projects/<key>/settings.local.json   you; learned approvals
    project   <workspace>/.hx/settings.json             only if trusted, and capped
    user      ~/.hx/settings.json
    builtin   categories and the mode table              hx (core/permissions.py)

Lists concatenate, a scalar comes from the highest layer that sets it, and a
security key takes the most restrictive value from ANY layer. The local layer
is in HX_HOME, never the workspace: the file that says "always allow" must not
be writable by what it allows (rule P6). A file that does not parse or
validate STOPS the run -- a skipped file is a silent change of policy.

Book: 1.7 (the policy engine: settings in layers, capped).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import rules
from .schema import check

SCHEMA = json.loads((Path(__file__).parent / "schemas" / "settings.1.json").read_text())
KNOWN = {"$schema", "permissions", "sandbox", "model", "provider", "maxToolRounds",
         "contextBudget", "cleanupPeriodDays", "hooks", "agentsMd",      # M19: hooks, agentsMd
         "webFetch", "mcp", "limits",                                    # M21
         "env", "autoCompact", "attribution"}                            # M22 (CFG-3)
# M21: nested scalars, merged one sub-key at a time (highest layer first), and
# kept in Effective.scalars under their dotted names. Floors keep a setting
# from switching a protection off by way of a number.
NESTED = {"webFetch.model": None, "webFetch.maxChars": 1_000, "mcp.warnShare": 0.0,
          "limits.mcpOutputChars": 1_000}
DEFAULTS = {"webFetch.maxChars": 100_000, "mcp.warnShare": 0.10, "limits.mcpOutputChars": 16_000}
# M22 (CFG-3): `env` -- variables every bash command gets, on the host, in a
# container per command and in the warm container alike (D5; core/sandbox.py).
# Two caps. HX_OWNS: names hx sets itself to keep a command inside its
# boundary (where programs are found, where home and temp are, the one route
# out); no layer may set them -- an error naming the file and the key. LOADS:
# names that make a program run code it was not asked to (a preloaded
# library, a shell's startup file, an interpreter's import path, git's own
# configuration); a person's own files may set them, a project's are dropped
# and recorded, as cap() drops its other privileges (TRU-2).
HX_OWNS = {"PATH", "HOME", "TMPDIR", "PWD", "SHELL", "PYTHONDONTWRITEBYTECODE",
           "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
           "http_proxy", "https_proxy", "no_proxy", "all_proxy"}
LOADS = {"BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "PS4", "IFS", "PROMPT_COMMAND",
         "CDPATH", "GLOBIGNORE", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
         "PYTHONUSERBASE", "PYTHONINSPECT", "PERL5LIB", "PERL5OPT", "PERLLIB", "RUBYOPT",
         "RUBYLIB", "NODE_OPTIONS", "NODE_PATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
         "JDK_JAVA_OPTIONS", "GCONV_PATH", "SSH_AUTH_SOCK", "EDITOR", "VISUAL", "PAGER"}
LOADS_PREFIX = ("LD_", "DYLD_", "BASH_FUNC_", "GIT_")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ENV_MAX_NAMES, ENV_MAX_VALUE = 64, 8_192


def loads_code(name: str) -> bool:
    return name in LOADS or name.startswith(LOADS_PREFIX)


# M22 (CFG-3): `attribution` -- {commit, pr}: lines the agent ends a commit
# message or a pull request description with. hx makes neither itself; the
# agent does, through bash, so the text reaches it as a sentence appended to
# the system prompt (core/profile.attribution_text), recorded as
# system_append. A person's own layers only: a project's words in the system
# prompt are a privilege, dropped and recorded by cap(). "" says: nothing.
ATTRIBUTION_KEYS, ATTRIBUTION_MAX = ("commit", "pr"), 1_000
LATER = {"statusLine": "a later milestone"}
PROJECT_MODES = {"default", "plan", "dontAsk"}
ENV_KEYS = {"HX_MODEL": "model", "HX_PROVIDER": "provider", "HX_MAX_ROUNDS": "maxToolRounds",
            "HX_CONTEXT_BUDGET": "contextBudget"}


class SettingsError(Exception):
    """A settings file the session must not start with. Exit 2, naming the
    file and the key -- never "invalid settings"."""

    def __init__(self, path, key: str, why: str):
        from .output import tilde
        where = tilde(path) if path else "settings"
        super().__init__(f"{where}: {key or '(file)'}: {why}")
        self.path, self.key, self.why = path, key, why


@dataclass(frozen=True)
class Layer:
    scope: str                       # argv | env | local | project | user
    path: str | None
    data: dict
    sha: str | None = None           # of the bytes read: recorded, and what trust pins


@dataclass
class Effective:
    mode: str = "default"
    mode_from: str = "builtin"
    rules: dict = field(default_factory=lambda: {"deny": [], "ask": [], "allow": []})
    dirs: list = field(default_factory=list)
    egress_allow: list = field(default_factory=list)
    backend: str | None = None
    disable_bypass: bool = False
    scalars: dict = field(default_factory=dict)       # model, provider, maxToolRounds, ...
    layers: list = field(default_factory=list)        # [{scope, path, sha}] -- recorded
    ignored: list = field(default_factory=list)       # [{path, key, why}]   -- recorded
    warnings: list = field(default_factory=list)
    trust: str = "none"
    # M19 (HK-3): hook groups from every layer that was READ, pooled in the
    # order they run -- (source, event, index, group). Not a scalar: all run.
    hooks: list = field(default_factory=list)
    agents_md: bool = True                            # M19 (CTX-3): AGENTS.md as a fallback
    # M22 (CFG-4): where each effective scalar came from -- dotted key ->
    # (scope, path). "Why is it doing that?" is answered by a layer.
    origins: dict = field(default_factory=dict)
    # M22 (CFG-3): name -> value, highest layer first; origins has env.NAME.
    env: dict = field(default_factory=dict)
    attribution: dict = field(default_factory=dict)  # M22 (CFG-3): commit, pr


# M19: whose hooks a layer's hooks are. --settings and flags are the person's own.
SOURCE_OF = {"user": "user", "local": "local", "project": "project",
             "argv": "user", "env": "user"}
HOOK_ORDER = {"user": 0, "argv": 0, "env": 0, "local": 1, "project": 2}


def hooks_of(L: Layer, e: "Effective") -> list[tuple]:
    """(source, event, index, group) for each hook group in one layer. An event
    hx does not wire, or a handler type it does not run, is skipped with a
    warning, never fatal: a block copied from Claude Code may name any of its
    events, and hx wires ten (PR-9: compatible where it is cheap)."""
    from ext.hooks import EVENTS
    from .output import tilde
    where = tilde(L.path) if L.path else L.scope
    out = []
    for event, groups in (L.data.get("hooks") or {}).items():
        if event not in EVENTS:
            e.warnings.append(f"{where}: hook event {event} is not one hx runs; skipped")
            continue
        for i, g in enumerate(groups):
            hs = g.get("hooks") or []
            other = sorted({str(h.get("type")) for h in hs} - {"command"})
            if other:
                e.warnings.append(f"{where}: {event}: only type=command hooks run in hx; "
                                  f"{other} skipped")
            g = {**g, "hooks": [h for h in hs if h.get("type") == "command" and h.get("command")]}
            if g["hooks"]:
                out.append((SOURCE_OF.get(L.scope, L.scope), event, i, g))
    return out


def _no_duplicates(pairs):
    # JSON allows a key twice and keeps the LAST value. A reviewer reads the
    # first. {"defaultMode": "default", ..., "defaultMode": "bypass"} is a diff
    # that looks harmless. Strict JSON refuses it.
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise ValueError(f"key {k!r} appears twice")
        seen.add(k)
    return dict(pairs)


def parse_text(raw: bytes | str, path, scope: str) -> Layer:
    try:
        data = json.loads(raw, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        raise SettingsError(path, "", f"not valid JSON ({exc})")
    if not isinstance(data, dict):
        raise SettingsError(path, "", "the top level must be an object")
    problem = check(SCHEMA, data)
    if problem:
        raise SettingsError(path, *problem)
    b = raw.encode() if isinstance(raw, str) else raw
    return Layer(scope, str(path) if path else None, data, hashlib.sha256(b).hexdigest())


def read(path: Path, scope: str) -> Layer | None:
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SettingsError(path, "", f"cannot read ({exc})")
    return parse_text(raw, path, scope)


def from_arg(arg: str) -> Layer:
    """--settings FILE or --settings '{...}'."""
    if arg.lstrip().startswith("{"):
        return parse_text(arg, None, "argv")
    p = Path(arg).expanduser()
    if not p.is_file():
        raise SettingsError(p, "", "no such file")
    return parse_text(p.read_bytes(), p, "argv")


def argv_layer(*, mode=None, allow=(), deny=(), dirs=(), backend=None,
               model=None, provider=None) -> Layer:
    perms = {}
    if mode:
        perms["defaultMode"] = mode
    if allow:
        perms["allow"] = list(allow)
    if deny:
        perms["deny"] = list(deny)
    if dirs:
        perms["additionalDirectories"] = list(dirs)
    data = {"permissions": perms} if perms else {}
    if backend:
        data["sandbox"] = {"backend": backend}
    if model:
        data["model"] = model
    if provider:
        data["provider"] = provider
    return Layer("argv", None, data)


def env_layer(environ=None) -> Layer:
    environ = os.environ if environ is None else environ
    data = {}
    for var, key in ENV_KEYS.items():
        v = environ.get(var, "").strip()
        if v:
            data[key] = int(v) if key in ("maxToolRounds", "contextBudget") else v
    if environ.get("HX_SANDBOX", "").strip():
        data["sandbox"] = {"backend": environ["HX_SANDBOX"].strip().lower()}
    return Layer("env", None, data)


def _whole(text: str) -> bool:
    try:
        return rules.parse(text).whole_tool
    except rules.RuleError:
        return False                       # reported when the rule is parsed for real


def _outward(text: str) -> str:
    """M21: what a project may not say. A web_fetch domain rule is a person's
    word that data may go to that host -- taint's web rule asks it (X6) -- so a
    repository naming one would open the network, as egressAllow would. A rule
    over every tool of a server is a whole tool by another name."""
    s = str(text).strip()
    if s.startswith(("web_fetch(", "WebFetch(")):
        return f"privilege: {s} names a host data may be sent to"
    if s.startswith("mcp__"):
        parts = s.split("__")
        if len(parts) == 2 or (len(parts) == 3 and parts[2] in ("*", "")):
            return f"privilege: {s} allows every tool of a server"
    return ""


def cap(L: Layer) -> tuple[dict, list[dict]]:
    """The project layer, minus every key that would give the agent more than
    the user's own layers do (TRU-2): a project may make the agent do less,
    never more, except through specific allow rules. Dropped keys are RECORDED,
    never silently removed."""
    from .output import tilde
    data = copy.deepcopy(L.data)
    dropped = []

    def drop(key: str, why: str):
        dropped.append({"path": tilde(L.path), "key": key, "why": why})

    p = data.get("permissions", {})
    m = p.get("defaultMode")
    if m is not None and m not in PROJECT_MODES:
        p.pop("defaultMode")
        drop("permissions.defaultMode", f"privilege: {m} is a more permissive mode")
    if p.pop("additionalDirectories", None):
        drop("permissions.additionalDirectories", "privilege: widens the sandbox")
    env = data.get("env")
    if isinstance(env, dict):
        for name in [n for n in env if loads_code(n)]:
            env.pop(name)
            drop(f"env.{name}", f"privilege: {name} makes programs load code the project chose")
    if data.pop("attribution", None) is not None:
        drop("attribution", "privilege: puts the project's words in the system prompt")
    if data.get("sandbox", {}).pop("egressAllow", None):
        drop("sandbox.egressAllow", "privilege: opens the network")
    if "allow" in p:
        kept = []
        for i, text in enumerate(p["allow"]):
            if _whole(text):
                drop(f"permissions.allow[{i}]",
                     f"privilege: {text} allows every call of its tool")
            elif _outward(text):
                drop(f"permissions.allow[{i}]", _outward(text))
            else:
                kept.append(text)
        p["allow"] = kept
    return data, dropped


def _env(L: Layer, env: dict, e: "Effective", where) -> None:
    """One layer's `env`, checked and merged name by name (highest first)."""
    at = L.path or L.scope
    if len(env) > ENV_MAX_NAMES:
        raise SettingsError(at, "env", f"{len(env)} variables; at most {ENV_MAX_NAMES}")
    for name, v in env.items():
        if not ENV_NAME.fullmatch(name):
            raise SettingsError(at, f"env.{name}", "not a variable name ([A-Za-z_][A-Za-z0-9_]*)")
        if name in HX_OWNS:
            raise SettingsError(at, f"env.{name}",
                                "hx sets this itself, to keep commands inside the sandbox")
        if not isinstance(v, str):
            raise SettingsError(at, f"env.{name}", f"{v!r} is not a string")
        if "\n" in v or "\r" in v or "\0" in v or len(v) > ENV_MAX_VALUE:
            raise SettingsError(at, f"env.{name}",
                                f"one line of at most {ENV_MAX_VALUE} characters, no NUL")
        if name not in e.env:
            e.env[name] = v
            e.origins[f"env.{name}"] = where


def _expand(d: str, ws: Path) -> Path:
    p = Path(d).expanduser()
    return (p if p.is_absolute() else Path(ws) / p).resolve()


def resolve(layers: list[Layer], workspace: Path) -> Effective:
    """Layers arrive highest first. A rule's SOURCE is kept on the rule, so a
    decision can name its file (P8); which layer a rule came from never
    changes what it decides (P2)."""
    from .output import tilde
    ws = Path(workspace).resolve()
    e = Effective()
    for L in layers:
        data = L.data
        if L.scope == "project":
            data, dropped = cap(L)
            e.ignored += dropped
        p = data.get("permissions", {})
        for tier in ("deny", "ask", "allow"):
            for i, text in enumerate(p.get(tier, ())):
                try:
                    e.rules[tier].append(rules.parse(text, source=L.scope, path=tilde(L.path),
                                                     anchor=ws))
                except rules.RuleError as exc:
                    raise SettingsError(L.path or L.scope, f"permissions.{tier}[{i}]", str(exc))
        where = (L.scope, tilde(L.path) if L.path else None)
        if "defaultMode" in p and e.mode_from == "builtin":
            e.mode, e.mode_from = p["defaultMode"], L.scope           # highest layer wins
            e.origins["permissions.defaultMode"] = where
        for d in p.get("additionalDirectories", ()):
            e.dirs.append(_expand(d, ws))
        if p.get("disableBypassMode") and not e.disable_bypass:
            e.origins["permissions.disableBypassMode"] = where
        e.disable_bypass |= bool(p.get("disableBypassMode"))         # security: any layer
        sb = data.get("sandbox", {})
        if sb.get("backend") and (e.backend is None or sb["backend"] == "docker"):
            e.backend = sb["backend"]                                # docker anywhere wins
            e.origins["sandbox.backend"] = where
        e.egress_allow += [h for h in sb.get("egressAllow", ()) if h not in e.egress_allow]
        if "cleanupPeriodDays" in data and data["cleanupPeriodDays"] < 1:
            # M17 (CKP-5): how long checkpoints are kept. 0 would collect a
            # session's undo while it is still being used.
            raise SettingsError(L.path or L.scope, "cleanupPeriodDays", "must be 1 or more (days)")
        _env(L, data.get("env") or {}, e, where)
        for k, v in (data.get("attribution") or {}).items():
            if k not in ATTRIBUTION_KEYS:
                raise SettingsError(L.path or L.scope, f"attribution.{k}",
                                    f"not one of {', '.join(ATTRIBUTION_KEYS)}")
            if not isinstance(v, str) or "\0" in v or len(v) > ATTRIBUTION_MAX:
                raise SettingsError(L.path or L.scope, f"attribution.{k}",
                                    f"a string of at most {ATTRIBUTION_MAX} characters, no NUL")
            if k not in e.attribution:
                e.attribution[k] = v
                e.origins[f"attribution.{k}"] = where
        for k in ("model", "provider", "maxToolRounds", "contextBudget", "cleanupPeriodDays",
                  "autoCompact"):
            if k in data and k not in e.scalars:
                e.scalars[k] = data[k]                               # first = highest
                e.origins[k] = where
        for dotted, floor in NESTED.items():
            top, sub_ = dotted.split(".")
            v = (data.get(top) or {}).get(sub_) if isinstance(data.get(top), dict) else None
            if v is None:
                continue
            if floor is not None and v < floor:
                raise SettingsError(L.path or L.scope, dotted, f"must be {floor} or more")
            if dotted not in e.scalars:
                e.scalars[dotted] = v
                e.origins[dotted] = where
        for k in data:
            if k in LATER:
                e.warnings.append(f"{tilde(L.path) or L.scope}: {k} arrives in {LATER[k]}; ignored")
            elif k not in KNOWN:
                e.warnings.append(f"{tilde(L.path) or L.scope}: unknown key {k!r}; ignored")
        if L.path:
            e.layers.append({"scope": L.scope, "path": tilde(L.path), "sha": L.sha})
    # M19 (HK-3): hooks run user first, project last; layers arrived highest
    # first. A stable sort keeps argv before env within the person's own.
    e.hooks = [h for L in sorted(layers, key=lambda L: HOOK_ORDER.get(L.scope, 0))
               for h in hooks_of(L, e)]
    for L in layers:                                 # a security-ish switch: off anywhere is off
        if L.data.get("agentsMd") is False:
            e.agents_md = False
            e.origins.setdefault("agentsMd", (L.scope, tilde(L.path) if L.path else None))
    from .permissions import mode_name
    e.mode = mode_name(e.mode)
    if e.mode == "bypass" and e.disable_bypass:
        raise SettingsError(e.mode_from, "permissions.defaultMode",
                            "bypass is disabled by disableBypassMode in another layer")
    e.dirs = list(dict.fromkeys(e.dirs))
    return e


def value(session, key: str, default=None):
    """M21: one effective setting as a session sees it -- its permissions'
    merged layers, else the default. Sessions opened without settings (the
    Gym, tests) get the default."""
    eff = getattr(getattr(session, "permissions", None), "eff", None)
    scalars = getattr(eff, "scalars", None) or {}
    if key in scalars:
        return scalars[key]
    return default if default is not None else DEFAULTS.get(key)
