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
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import rules
from .schema import check

SCHEMA = json.loads((Path(__file__).parent / "schemas" / "settings.1.json").read_text())
KNOWN = {"$schema", "permissions", "sandbox", "model", "provider", "maxToolRounds",
         "contextBudget", "cleanupPeriodDays"}
LATER = {"hooks": "M19", "autoCompact": "M16", "env": "M22",
         "attribution": "a later milestone", "statusLine": "a later milestone"}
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
    if data.get("sandbox", {}).pop("egressAllow", None):
        drop("sandbox.egressAllow", "privilege: opens the network")
    if "allow" in p:
        kept = []
        for i, text in enumerate(p["allow"]):
            if _whole(text):
                drop(f"permissions.allow[{i}]",
                     f"privilege: {text} allows every call of its tool")
            else:
                kept.append(text)
        p["allow"] = kept
    return data, dropped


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
        if "defaultMode" in p and e.mode_from == "builtin":
            e.mode, e.mode_from = p["defaultMode"], L.scope           # highest layer wins
        for d in p.get("additionalDirectories", ()):
            e.dirs.append(_expand(d, ws))
        e.disable_bypass |= bool(p.get("disableBypassMode"))         # security: any layer
        sb = data.get("sandbox", {})
        if sb.get("backend") and (e.backend is None or sb["backend"] == "docker"):
            e.backend = sb["backend"]                                # docker anywhere wins
        e.egress_allow += [h for h in sb.get("egressAllow", ()) if h not in e.egress_allow]
        if "cleanupPeriodDays" in data and data["cleanupPeriodDays"] < 1:
            # M17 (CKP-5): how long checkpoints are kept. 0 would collect a
            # session's undo while it is still being used.
            raise SettingsError(L.path or L.scope, "cleanupPeriodDays", "must be 1 or more (days)")
        for k in ("model", "provider", "maxToolRounds", "contextBudget", "cleanupPeriodDays"):
            if k in data:
                e.scalars.setdefault(k, data[k])                     # first = highest
        for k in data:
            if k in LATER:
                e.warnings.append(f"{tilde(L.path) or L.scope}: {k} arrives in {LATER[k]}; ignored")
            elif k not in KNOWN:
                e.warnings.append(f"{tilde(L.path) or L.scope}: unknown key {k!r}; ignored")
        if L.path:
            e.layers.append({"scope": L.scope, "path": tilde(L.path), "sha": L.sha})
    from .permissions import mode_name
    e.mode = mode_name(e.mode)
    if e.mode == "bypass" and e.disable_bypass:
        raise SettingsError(e.mode_from, "permissions.defaultMode",
                            "bypass is disabled by disableBypassMode in another layer")
    e.dirs = list(dict.fromkeys(e.dirs))
    return e
