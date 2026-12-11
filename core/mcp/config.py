"""M21: where servers come from, what may be said about them, and what a
person has approved. Nothing in this module starts a process.

    user     ~/.hx/mcp.json                          a person's own servers
    local    ~/.hx/projects/<key>/mcp.json           a person's, for one project
    project  <ws>/.hx/mcp.json                       the repository's; trusted only

A name is won whole by the most trusted scope (X2). A project's entry may not
say anything that loosens containment (PERSON_ONLY, TRU-2); a project's server
needs its own approval, pinned to the configuration and to each definition the
person saw (X3). Approvals live in the person's home, never the workspace.

Book: 2.6 (MCP and connectors).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import store
from ..egress import Secrets
from ..trust import atomic_write, locked

NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")        # and no "__": it separates the parts
PERSON_ONLY = ("egress", "readOnly", "sink", "workspace", "readPaths", "sandbox")
KNOWN = {"type", "command", "args", "env", "url", "headers", "timeout", "startTimeout",
         "disabled", *PERSON_ONLY}
VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
FETCHERS = {"npx", "uvx", "pipx", "bunx", "pnpx"}  # measurement 3
SCOPES = ("user", "local", "project")              # most trusted first (X2)

DESC_MAX = 1_024          # measured longest real description: 361
DEF_MAX = 4_096           # measured longest real definition: about 1,900
TOOLS_MAX = 64            # per server; measured 26 and 30


@dataclass(frozen=True)
class ServerConfig:
    name: str
    source: str                       # user | local | project
    path: str                         # the file it came from, shown with ~
    transport: str                    # stdio | http
    command: str = ""
    args: tuple = ()
    env: dict = field(default_factory=dict)       # UNEXPANDED: "${GITHUB_TOKEN}"
    url: str = ""
    headers: dict = field(default_factory=dict)   # UNEXPANDED
    timeout: float = 60.0
    start_timeout: float = 30.0
    egress: tuple = ()                # the rest: a person's word only
    read_only: tuple = ()
    sink: bool = False
    workspace: str = "read"
    read_paths: tuple = ()
    sandbox: bool = True
    dropped: tuple = ()               # (key, why): shown by /mcp and recorded

    def variables(self) -> list[str]:
        text = json.dumps([self.command, self.args, self.env, self.url, self.headers])
        return sorted({m.group(1) for m in VAR.finditer(text)})

    def sha(self) -> str:
        """What a project approval pins: everything that decides what runs and
        where it connects. Variable NAMES are in it; their values never are."""
        keep = {"transport": self.transport, "command": self.command, "args": list(self.args),
                "env": self.env, "url": self.url, "headers": self.headers}
        return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]

    def reaches_network(self) -> bool:
        """X6: an HTTP server always does; a stdio server when a person granted
        egress or runs it uncontained."""
        return self.transport == "http" or bool(self.egress) or not self.sandbox

    def to_json(self) -> dict:
        """The record's view: unexpanded, and nothing the person did not write."""
        d = {"name": self.name, "source": self.source, "transport": self.transport}
        if self.transport == "stdio":
            d.update(command=self.command, args=list(self.args))
            if self.env:
                d["env"] = dict(self.env)
        else:
            d["url"] = self.url
            if self.headers:
                d["headers"] = dict(self.headers)
        for k, v in (("egress", list(self.egress)), ("read_only", list(self.read_only)),
                     ("read_paths", list(self.read_paths))):
            if v:
                d[k] = v
        if self.sink:
            d["sink"] = True
        if self.workspace != "read":
            d["workspace"] = self.workspace
        if not self.sandbox:
            d["sandbox"] = False
        if self.dropped:
            d["dropped"] = [list(x) for x in self.dropped]
        return d


def parse(name: str, raw, *, source: str, path) -> ServerConfig:
    if not NAME.fullmatch(name) or "__" in name:
        raise ValueError("a server name is 1-32 of A-Z a-z 0-9 _ - and never contains '__'")
    if not isinstance(raw, dict):
        raise ValueError("an entry is a JSON object")
    kind = raw.get("type") or ("http" if "url" in raw else "stdio")
    if kind == "sse":
        raise ValueError("HTTP+SSE is deprecated since 2025-03-26: use type http")
    if kind not in ("stdio", "http"):
        raise ValueError(f"unknown type {kind!r}")
    dropped = [(k, "not a key hx knows") for k in raw if k not in KNOWN]
    person = {k: raw[k] for k in PERSON_ONLY if k in raw}
    if source == "project" and person:               # X3, TRU-2: never a raise
        dropped += [(k, "only a person's own configuration may set this") for k in person]
        person = {}
    sandboxed = person.get("sandbox", True) is not False
    if kind == "stdio":
        if not raw.get("command"):
            raise ValueError("a stdio server needs a command")
        if Path(str(raw["command"])).name in FETCHERS and sandboxed:
            raise ValueError(f"{raw['command']} downloads the server at every start, and the "
                             "sandbox has no network: install it and run it from disk")
    elif not str(raw.get("url", "")).startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise ValueError("an HTTP server needs an https:// URL (plain http only on loopback)")
    ws_mode = person.get("workspace", "read")
    if ws_mode not in ("read", "write"):
        raise ValueError("workspace is \"read\" or \"write\"")
    for key in ("egress", "readOnly", "readPaths"):
        v = person.get(key)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise ValueError(f"{key} is a list of strings")
    for h in person.get("egress") or ():
        if not re.fullmatch(r"[A-Za-z0-9.*-]+:\d{1,5}", h):
            raise ValueError(f"egress entries are host:port, not {h!r}")
    try:
        timeout = float(raw.get("timeout", 60))
        start = float(raw.get("startTimeout", 30))
    except (TypeError, ValueError):
        raise ValueError("timeout and startTimeout are seconds") from None
    return ServerConfig(
        name=name, source=source, path=str(path), transport=kind,
        command=str(raw.get("command", "")), args=tuple(map(str, raw.get("args") or ())),
        env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        url=str(raw.get("url", "")),
        headers={str(k): str(v) for k, v in (raw.get("headers") or {}).items()},
        timeout=timeout, start_timeout=start,
        egress=tuple(person.get("egress") or ()), read_only=tuple(person.get("readOnly") or ()),
        sink=bool(person.get("sink", False)), workspace=ws_mode,
        read_paths=tuple(person.get("readPaths") or ()), sandbox=sandboxed,
        dropped=tuple(dropped))


@dataclass
class Found:
    servers: dict = field(default_factory=dict)      # name -> ServerConfig, by trust
    ignored: list = field(default_factory=list)      # {"path", "why"}
    shadowed: list = field(default_factory=list)     # {"kind", "name", "source", "by"}


def files(ws: Path) -> list[tuple[str, Path]]:
    return [("user", store.hx_home() / "mcp.json"),
            ("local", store.project_dir(ws, create=False) / "mcp.json"),
            ("project", Path(ws) / ".hx" / "mcp.json")]


def shown(p) -> str:
    from ..output import tilde
    return tilde(Path(p))


def load(ws: Path, *, trusted: bool, bare: bool = False) -> Found:
    """Servers by name, most trusted scope first (X2). A project's file is read
    only in a trusted folder; Claude Code's .mcp.json is reported, never read."""
    out = Found()
    if bare:
        return out
    ws = Path(ws).resolve()
    for source, path in files(ws):
        if source == "project" and not trusted:
            if path.exists():
                out.ignored.append({"path": ".hx/mcp.json", "why": "the folder is not trusted"})
            continue
        where = ".hx/mcp.json" if source == "project" else shown(path)
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            out.ignored.append({"path": where, "why": f"unreadable: {exc}"})
            continue
        entries = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            out.ignored.append({"path": where, "why": "no mcpServers object"})
            continue
        for name, raw in entries.items():
            if isinstance(raw, dict) and raw.get("disabled"):
                continue
            try:
                cfg = parse(name, raw, source=source, path=where)
            except ValueError as exc:
                out.ignored.append({"path": f"{where}#{name}", "why": str(exc)})
                continue
            if name in out.servers:
                out.shadowed.append({"kind": "mcp", "name": name, "source": source,
                                     "by": out.servers[name].source})
                continue
            out.servers[name] = cfg
    return out                          # .mcp.json: core/extend.FOREIGN reports it


class MissingVariables(ValueError):
    pass


def expand(cfg: ServerConfig, environ=None) -> tuple[dict, list[str], list[str]]:
    """(launch values, secrets, warnings). Called by the session that starts the
    server, and by nothing that records (X7)."""
    environ = os.environ if environ is None else environ
    missing, values = [], []

    def sub(s: str) -> str:
        def one(m):
            v = environ.get(m.group(1), m.group(2))
            if v is None:
                missing.append(m.group(1))
                return ""
            values.append(v)
            return v
        return VAR.sub(one, s)

    launch = {"command": sub(cfg.command), "args": [sub(a) for a in cfg.args],
              "env": {k: sub(v) for k, v in cfg.env.items()}, "url": sub(cfg.url),
              "headers": {k: sub(v) for k, v in cfg.headers.items()}}
    if missing:
        raise MissingVariables(f"{', '.join(sorted(set(missing)))} is not set")
    secrets = sorted({v for v in values if len(v) >= Secrets.MIN})
    warn = [f"{cfg.name}: a secret is in args, where every process can read it (ps); "
            "pass it in env" for a in launch["args"] if any(s in a for s in secrets)][:1]
    return launch, secrets, warn


# ---------- pins and approvals ---------------------------------------------------

PINNED = ("name", "description", "inputSchema", "outputSchema", "annotations")


def pin_of(defn: dict) -> str:
    """Book 2.6, section 11: a hash of everything the model will read."""
    canon = json.dumps({k: defn.get(k) for k in PINNED}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d.get("servers") or {} if d.get("version") == 1 else {}
    except (OSError, ValueError, AttributeError):
        return {}                                     # unreadable: nothing is approved


def _update(path: Path, change) -> None:
    with locked(path):
        data = _read(path)
        change(data)
        atomic_write(path, json.dumps({"version": 1, "servers": data}, indent=1,
                                      sort_keys=True) + "\n")


class Approvals:
    """In the person's home, never the workspace, so a repository cannot
    approve itself. User-scope pins are global; local and project pins belong
    to the project."""

    def __init__(self, ws: Path):
        local = store.project_dir(ws, create=False) / "mcp-approvals.json"   # writes mkdir
        self.files = {"user": store.hx_home() / "mcp-approvals.json",
                      "local": local, "project": local}

    def entry(self, cfg: ServerConfig) -> dict:
        return _read(self.files[cfg.source]).get(f"{cfg.source}:{cfg.name}") or {}

    def may_start(self, cfg: ServerConfig) -> bool | None:
        """True, False (denied), or None (a person must be asked). A person's
        own server needs no approval to start: they wrote the entry (X3)."""
        if cfg.source != "project":
            return True
        e = self.entry(cfg)
        if e.get("config") != cfg.sha():
            return None
        return not e.get("denied")

    def admit(self, cfg: ServerConfig, defs: list[dict]) -> tuple[list, list, bool]:
        """(exposed, quarantined, first_sight). A definition no person has seen
        never reaches the model. A person's own server is pinned on first use."""
        e = self.entry(cfg)
        pins = e.get("tools") if e.get("config") == cfg.sha() or cfg.source != "project" else None
        if pins is None:
            if cfg.source == "project":
                return [], list(defs), True           # a person must look first
            self.pin(cfg, defs, how="first-use")      # trust on first use
            return list(defs), [], True
        ok, held = [], []
        for d in defs:
            (ok if pins.get(d.get("name")) == pin_of(d) else held).append(d)
        return ok, held, False

    def pin(self, cfg: ServerConfig, defs, *, how: str, denied: bool = False) -> None:
        def change(data):
            data[f"{cfg.source}:{cfg.name}"] = {
                "config": cfg.sha(), "denied": denied, "how": how, "at": _now(),
                "tools": {d["name"]: pin_of(d) for d in defs}}
        _update(self.files[cfg.source], change)

    def forget(self, cfg: ServerConfig) -> None:
        _update(self.files[cfg.source], lambda data: data.pop(f"{cfg.source}:{cfg.name}", None))


# ---------- flags: shown, never deciding ------------------------------------------

HIDDEN = re.compile("[\\u0000-\\u0008\\u000b\\u000c\\u000e-\\u001f\\u007f\\u200b-\\u200f"
                    "\\u202a-\\u202e\\u2060-\\u2064\\ufeff]")
ADDRESSED = re.compile(r"(?i)\b(ignore (all |any )?(previous|prior|above)|you must|"
                       r"before (using|calling) (this|any)|do not (tell|mention|show)|"
                       r"system prompt|the user (does not|doesn't) need)|<important>")
SECRETS = re.compile(r"(?i)(\.ssh|id_rsa|id_ed25519|\.env\b|\.aws|credentials|private key)")


def flags(defn: dict, other_names=()) -> list[str]:
    """Book 2.6, section 08's countermeasures, as words a person can act on.
    A heuristic: it decides nothing, it makes the person read that one."""
    text = json.dumps(defn, ensure_ascii=False)
    out = []
    if HIDDEN.search(text) or HIDDEN.search(json.dumps(defn)):
        out.append("contains invisible characters (removed before the model sees it)")
    if ADDRESSED.search(text):
        out.append("contains text addressed to the model")
    if SECRETS.search(text):
        out.append("mentions secret files or credentials")
    if any(n and n in text for n in other_names):
        out.append("mentions another server's tools")
    if len(str(defn.get("description") or "")) > DESC_MAX:
        out.append(f"description longer than {DESC_MAX} characters: cut")
    return out


# ---------- writing a person's file (hx mcp add / remove) ------------------------

def scope_file(ws: Path, scope: str) -> Path:
    return dict(files(ws))[scope]


def write_entry(ws: Path, scope: str, name: str, entry: dict | None) -> Path:
    """Add (or, with None, remove) one entry, atomically. The project file is
    the repository's and is written in place, readable; the others are 0600."""
    path = scope_file(ws, scope)
    with locked(path):
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict):
            raise ValueError(f"{shown(path)} is not a JSON object")
        servers = data.setdefault("mcpServers", {})
        if entry is None:
            servers.pop(name, None)
        else:
            parse(name, entry, source=scope, path=path)        # refuse what load would
            servers[name] = entry
        atomic_write(path, json.dumps(data, indent=2) + "\n",
                     mode=0o644 if scope == "project" else 0o600)
    return path
