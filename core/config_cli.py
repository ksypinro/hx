"""M22 -- hx config: one key, one scope, validated as a session validates it
(spec CFG-4, CLI-4; walkthrough M22 section 09; rules D2 and D4).

    hx config list [--scope S] [--json]          effective values, each with its origin
    hx config get KEY [--scope S] [--json]       one value, and where it came from
    hx config set KEY VALUE [--scope S]          default scope: user
    hx config unset KEY [--scope S]
    hx config add KEY VALUE [--scope S]          list keys: permissions.allow, sandbox.egressAllow, ...
    hx config remove KEY VALUE [--scope S]

Since M13 a settings file that does not parse or validate STOPS the next run --
right, and it makes hand-editing expensive. This moves the check to the moment
of writing, using the session's own functions: the new file is parsed with
settings.parse_text and resolved with settings.resolve before it replaces the
old one, so the refusal a person sees is the error a session would print. A
project write that cap() would drop is refused, naming the scope that can hold
it. A value that looks like a secret is refused. Writes are locked and atomic,
like LocalFile.add_allow.

The agent cannot use this to grant itself power: the user and local files are
in HX_HOME, outside every sandbox's write scope (M13's P6), and .hx/settings.json
is protected (read-only to every process).

Book: 1.7 (the policy engine).
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

from . import settings, store

SCOPES = ("user", "local", "project")
# Exit codes: 0 done; 1 refused (the value, the key or the scope); 2 usage.
REFUSED, USAGE = 1, 2


class Refused(Exception):
    """A write a session would not accept, or must not see. Exit 1."""


def _keys() -> dict[str, dict]:
    """Every settable key: the schema's leaves, by dotted name. Objects that
    are not a fixed set of scalars (hooks) are edited by hand."""
    out: dict[str, dict] = {}

    def walk(node: dict, prefix: str):
        for k, v in node.get("properties", {}).items():
            name = f"{prefix}{k}"
            if v.get("type") == "object" and "properties" in v:
                walk(v, name + ".")
            elif k != "$schema" and v.get("type") != "object":
                out[name] = v
    walk(settings.SCHEMA, "")
    return out


KEYS = _keys()
LISTS = {k for k, v in KEYS.items() if v.get("type") == "array"}


def scope_path(scope: str, ws: Path) -> Path:
    if scope == "user":
        return store.hx_home() / "settings.json"
    if scope == "local":
        return store.hx_home() / "projects" / store.project_key(ws) / "settings.local.json"
    return Path(ws) / ".hx" / "settings.json"


def parse_value(raw: str):
    """JSON if it parses as JSON, otherwise the string: `true`, `16000` and
    `["bash(npm test *)"]` are typed; `deepseek/deepseek-v4-flash` is a string."""
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def check_key(key: str) -> dict:
    if key in KEYS:
        return KEYS[key]
    if key == "hooks" or key.startswith("hooks."):
        raise Refused("hooks are objects, not one value: edit the file (see /hooks for the shape)")
    if key in settings.LATER:
        raise Refused(f"{key} arrives in {settings.LATER[key]}")
    near = difflib.get_close_matches(key, list(KEYS), n=1)
    raise Refused(f"unknown key {key!r}" + (f"; did you mean {near[0]}?" if near else "")
                  + "  (hx config list shows every key)")


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise Refused(f"{path} is not valid JSON ({exc}); fix it by hand first")


def _get(d: dict, parts: list[str]):
    for p in parts:
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _put(d: dict, parts: list[str], value) -> None:
    for p in parts[:-1]:
        d = d.setdefault(p, {})
        if not isinstance(d, dict):
            raise Refused(f"{'.'.join(parts)}: {p} is not an object in this file")
    d[parts[-1]] = value


def _drop(d: dict, parts: list[str]) -> bool:
    chain = [d]
    for p in parts[:-1]:
        nxt = chain[-1].get(p)
        if not isinstance(nxt, dict):
            return False
        chain.append(nxt)
    if parts[-1] not in chain[-1]:
        return False
    del chain[-1][parts[-1]]
    for parent, p in zip(reversed(chain[:-1]), reversed(parts[:-1])):   # prune empty objects
        if parent[p] == {}:
            del parent[p]
    return True


def validate(text: str, path: Path, scope: str, ws: Path, key: str) -> None:
    """The session's own checks, on the file as it would be written (D2): the
    strict parser and schema, then resolve() for floors and rule grammar, then
    cap() for what a project layer would silently lose."""
    try:
        layer = settings.parse_text(text, path, scope)
        settings.resolve([layer], ws)
    except settings.SettingsError as exc:
        raise Refused(str(exc))
    if scope == "project":
        _, dropped = settings.cap(layer)
        hit = [d for d in dropped if d["key"] == key or d["key"].startswith(key + "[")]
        if hit:
            raise Refused(f"a project cannot raise privilege (TRU-2): {hit[0]['key']}: "
                          f"{hit[0]['why']}. It would be dropped when .hx/settings.json is read. "
                          "To set it for yourself in this project: --scope local")


def write(ws: Path, scope: str, key: str, change) -> tuple[Path, dict]:
    """Read-modify-validate-write under the file's lock. `change(data)` edits
    the parsed file in place and may raise Refused."""
    from .trust import atomic_write, locked
    check_key(key)
    path = scope_path(scope, ws)
    with locked(path):
        data = _load(path)
        change(data)
        text = json.dumps(data, indent=2) + "\n"
        validate(text, path, scope, ws, key)
        # a project file is committed and read by collaborators; the others are private
        atomic_write(path, text, mode=0o644 if scope == "project" else 0o600)
    return path, data


def _no_secret(value) -> None:
    from .egress import Secrets
    if Secrets.looks_like(value):
        raise Refused("that value looks like a secret. Keys live in the environment or "
                      "~/.hx/.env, never in a settings file (files are read by tools, quoted "
                      "in traces, and in the project scope, committed)")


def set_key(ws: Path, scope: str, key: str, raw: str) -> Path:
    spec = check_key(key)
    value = parse_value(raw) if spec.get("type") != "string" else raw
    if key in LISTS and not isinstance(value, list):
        raise Refused(f"{key} is a list: use hx config add {key} VALUE, or give a JSON list")
    _no_secret(value)
    return write(ws, scope, key, lambda d: _put(d, key.split("."), value))[0]


def unset_key(ws: Path, scope: str, key: str) -> tuple[Path, bool]:
    found = []
    path, _ = write(ws, scope, key, lambda d: found.append(_drop(d, key.split("."))))
    return path, bool(found and found[0])


def add_value(ws: Path, scope: str, key: str, raw: str) -> tuple[Path, int]:
    if key not in LISTS:
        check_key(key)
        raise Refused(f"{key} is not a list: use hx config set")
    _no_secret(raw)

    def change(d):
        cur = _get(d, key.split(".")) or []
        if raw not in cur:
            _put(d, key.split("."), [*cur, raw])
    path, data = write(ws, scope, key, change)
    return path, len(_get(data, key.split(".")) or [])


def remove_value(ws: Path, scope: str, key: str, raw: str) -> tuple[Path, bool]:
    if key not in LISTS:
        check_key(key)
        raise Refused(f"{key} is not a list: use hx config unset")
    hit = []

    def change(d):
        cur = list(_get(d, key.split(".")) or [])
        hit.append(raw in cur)
        if raw in cur:
            cur.remove(raw)
            if cur:
                _put(d, key.split("."), cur)
            else:
                _drop(d, key.split("."))
    path, _ = write(ws, scope, key, change)
    return path, hit[0]


# ---------- reading: effective values and their origins -----------------------------

def effective(ws: Path, only: str | None = None):
    """The session's own layers (core/profile.py), resolved. With `only`, that
    one file alone."""
    from .permissions import LocalFile                  # noqa: F401 -- same path as LocalFile
    from .profile import Profile, permissions_for
    if only:
        path = scope_path(only, ws)
        layer = settings.read(path, only)
        return settings.resolve([layer] if layer else [], ws), [layer] if layer else []
    perms, _ = permissions_for(Profile(), Path(ws))
    return perms.eff, None


def rows(ws: Path, only: str | None = None) -> list[dict]:
    """One row per key with a value: {key, value, scope, path}. Lists list every
    entry with the file it came from."""
    from . import config as cfg
    eff, layers = effective(ws, only)
    out = []
    builtin = {"model": cfg.MODEL if not only else None, "provider": cfg.PROVIDER if not only else None,
               "permissions.defaultMode": "default", **settings.DEFAULTS}
    for key in KEYS:
        if key in LISTS:
            continue
        if key == "permissions.defaultMode":
            v = eff.mode if eff.mode_from != "builtin" else None
        elif key == "sandbox.backend":
            v = eff.backend
        elif key == "permissions.disableBypassMode":
            v = True if eff.disable_bypass else None
        elif key == "agentsMd":
            v = False if not eff.agents_md else None
        else:
            v = eff.scalars.get(key)
        if v is not None:
            scope, path = eff.origins.get(key, ("?", None))
            out.append({"key": key, "value": v, "scope": scope, "path": path})
        elif builtin.get(key) is not None and not only:
            out.append({"key": key, "value": builtin[key], "scope": "default", "path": None})
    tiers = {"permissions.allow": "allow", "permissions.ask": "ask", "permissions.deny": "deny"}
    for key, tier in tiers.items():
        for r in eff.rules[tier]:
            out.append({"key": key, "value": r.raw, "scope": r.source, "path": r.path})
    for d in eff.dirs:
        out.append({"key": "permissions.additionalDirectories", "value": str(d), "scope": "", "path": None})
    for h in eff.egress_allow:
        out.append({"key": "sandbox.egressAllow", "value": h, "scope": "", "path": None})
    return out


def _show(v) -> str:
    return v if isinstance(v, str) else json.dumps(v)


def main(argv: list[str], out=None, err=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    ap = argparse.ArgumentParser(prog="hx config", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=("list", "get", "set", "unset", "add", "remove"))
    ap.add_argument("key", nargs="?")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--scope", choices=SCOPES)
    ap.add_argument("--workspace", default=".")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        return USAGE if exc.code else 0
    ws = Path(a.workspace).resolve()
    need = {"list": 0, "get": 1, "unset": 1, "set": 2, "add": 2, "remove": 2}[a.action]
    given = sum(x is not None for x in (a.key, a.value))
    if given != need:
        print(f"hx config {a.action}: needs {['no arguments', 'KEY', 'KEY VALUE'][need]}", file=err)
        return USAGE
    try:
        if a.action in ("list", "get"):
            try:
                rs = rows(ws, a.scope)
            except settings.SettingsError as exc:
                print(f"hx config: {exc}", file=err)
                return REFUSED
            if a.action == "get":
                check_key(a.key)
                rs = [r for r in rs if r["key"] == a.key]
            if a.json:
                print(json.dumps({"schema": "hx.config/1", "values": rs}), file=out)
                return 0
            if a.action == "get" and not rs:
                print(f"{a.key} is not set" + (f" in the {a.scope} scope" if a.scope else ""), file=out)
                return 0
            w = max([len(r["key"]) for r in rs] + [3])
            for r in rs:
                origin = r["scope"] + (f"  {r['path']}" if r["path"] else "")
                print(f"{r['key']:<{w}}  {_show(r['value']):<32}  {origin}".rstrip(), file=out)
            return 0
        scope = a.scope or "user"
        if a.action == "set":
            path = set_key(ws, scope, a.key, a.value)
            print(f"set {a.key} = {json.dumps(parse_value(a.value) if KEYS[a.key].get('type') != 'string' else a.value)}"
                  f" in {_tilde(path)}", file=out)
        elif a.action == "unset":
            path, was = unset_key(ws, scope, a.key)
            print(f"unset {a.key} in {_tilde(path)}" if was else
                  f"{a.key} was not set in {_tilde(path)}", file=out)
        elif a.action == "add":
            path, n = add_value(ws, scope, a.key, a.value)
            print(f"added to {_tilde(path)}  ({a.key}: {n} in this file)", file=out)
        else:
            path, was = remove_value(ws, scope, a.key, a.value)
            print(f"removed from {_tilde(path)}" if was else f"not in {_tilde(path)}", file=out)
        if scope == "project":
            print("  .hx/settings.json changed: the next session asks to trust this folder again "
                  "(hx trust)", file=out)
        if a.key == "model":
            print("  applies to new sessions; /model switches a running one", file=out)
        return 0
    except Refused as exc:
        print(f"hx config: refused. {exc}", file=err)
        return REFUSED


def _tilde(p: Path) -> str:
    from .output import tilde
    return tilde(str(p))
