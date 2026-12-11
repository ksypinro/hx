"""M21 (CMD-2): `hx mcp` -- add, list, get, remove, approve (walkthrough section 18).

    hx mcp add NAME [--scope S] [--env K=V]... [--egress H:P]... -- COMMAND ARGS...
    hx mcp add NAME --transport http URL [--header 'K: V']...
    hx mcp list            each server, connected contained: era, version, tools, tokens, ms
    hx mcp get NAME        the entry as written (${VAR} unexpanded), its approval and pins
    hx mcp remove NAME     the entry and its pins (--scope when two scopes define it)
    hx mcp approve NAME    section 07's two steps at a terminal

Values are never printed: an entry is shown as written, with ${VAR} in it.

Book: 2.6 (MCP and connectors).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import config as mc


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="hx mcp", description="MCP servers (M21)")
    ap.add_argument("--workspace", help="default: the current directory")
    sub = ap.add_subparsers(dest="what", required=True)
    a = sub.add_parser("add", help="add a server")
    a.add_argument("name")
    a.add_argument("target", nargs="*", help="COMMAND ARGS... after --, or the URL for http")
    a.add_argument("--scope", choices=mc.SCOPES, default="local")
    a.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    a.add_argument("--env", action="append", default=[], metavar="K=V")
    a.add_argument("--header", action="append", default=[], metavar="'K: V'")
    a.add_argument("--egress", action="append", default=[], metavar="HOST:PORT")
    a.add_argument("--read-only", action="append", default=[], metavar="GLOB")
    a.add_argument("--workspace-write", action="store_true",
                   help="let the server write the workspace (default: read only)")
    a.add_argument("--sink", action="store_true",
                   help="the server only receives (taint's mcp rule does not apply)")
    sub.add_parser("list", help="every server, connected contained")
    g = sub.add_parser("get", help="one server as written, with its approval")
    g.add_argument("name")
    r = sub.add_parser("remove", help="remove a server and its pins")
    r.add_argument("name")
    r.add_argument("--scope", choices=mc.SCOPES)
    p = sub.add_parser("approve", help="approve a project server, or a changed one")
    p.add_argument("name")
    return ap


def _ws(args) -> Path:
    return Path(args.workspace or ".").resolve()


def _trusted(ws: Path) -> bool:
    from .. import trust
    return trust.Store().state(ws) in ("trusted", "flag")


def _say(msg: str) -> None:
    print(msg, flush=True)


def _err(msg: str) -> int:
    print(f"hx: {msg}", file=sys.stderr, flush=True)
    return 2


def cmd_add(args) -> int:
    ws = _ws(args)
    if args.scope == "project" and (args.egress or args.read_only or args.workspace_write
                                    or args.sink):
        return _err("egress, read-only, workspace write and sink are a person's word: "
                    "use --scope user or local for them (X3)")
    entry: dict = {}
    if args.transport == "http":
        if len(args.target) != 1:
            return _err("an http server takes one URL")
        entry = {"type": "http", "url": args.target[0]}
        hdrs = {}
        for h in args.header:
            k, sep, v = h.partition(":")
            if not sep:
                return _err(f"a header is 'Name: value', not {h!r}")
            hdrs[k.strip()] = v.strip()
        if hdrs:
            entry["headers"] = hdrs
    else:
        if not args.target:
            return _err("give the command after --, e.g. hx mcp add notes -- node server.js")
        cmd, *rest = args.target
        if Path(cmd).name in mc.FETCHERS:
            pkg = next((x for x in rest if not x.startswith("-")), "PACKAGE")
            return _err(f"{Path(cmd).name} downloads the server at every start, and the sandbox "
                        "gives it no network. Install it once, then point hx at the files:\n"
                        f"  npm install --prefix ~/.hx/servers/{args.name} {pkg}\n"
                        f"  hx mcp add {args.name} -- node "
                        f"~/.hx/servers/{args.name}/node_modules/{pkg}/dist/index.js")
        entry = {"command": cmd, "args": rest}
    env = {}
    for kv in args.env:
        k, sep, v = kv.partition("=")
        if not sep or not k:
            return _err(f"--env is K=V, not {kv!r}")
        env[k] = v
    if env:
        entry["env"] = env
    if args.egress:
        entry["egress"] = list(args.egress)
    if args.read_only:
        entry["readOnly"] = list(args.read_only)
    if args.workspace_write:
        entry["workspace"] = "write"
    if args.sink:
        entry["sink"] = True
    literal = [k for k, v in {**env, **entry.get("headers", {})}.items()
               if v and "${" not in v and len(v) >= 12]
    try:
        path = mc.write_entry(ws, args.scope, args.name, entry)
    except ValueError as exc:
        return _err(str(exc))
    _say(f"added {args.name} to {mc.shown(path)} ({args.scope})")
    if literal:
        _say(f"note: {', '.join(literal)} holds a literal value in the file. "
             "Write ${VAR} and export the value instead: the file is then safe to show.")
    if args.scope == "project":
        _say("a project server starts only after hx mcp approve "
             f"{args.name} (or the dialog in a session), in a trusted folder")
    return 0


class _Quiet:
    """Enough of a session for ext/mcp's starter: no record, no screen."""

    def __init__(self, ws: Path):
        from ..trace import MemoryTrace
        self.workspace = ws
        self.trace = MemoryTrace("hx-mcp")
        self.mcp = None
        self.mcp_secrets: list = []
        self.box = None


async def _probe(ws: Path, cfg) -> dict:
    from ext import mcp as em
    s = _Quiet(ws)
    c = em.Connected(cfg)
    await em._start_one(s, c)
    out = {"status": c.status, "ms": c.ms, "error": c.error, "era": c.era,
           "version": c.version, "tools": len(c.defs), "defs": c.defs,
           "tokens": sum(em._tokens(cfg.name, d) for d in c.defs),
           "stderr": c.stderr_tail()}
    if c.client is not None:
        await c.client.close()
    if c.proxy is not None:
        await c.proxy.close()
    return out


def cmd_list(args) -> int:
    ws = _ws(args)
    found = mc.load(ws, trusted=_trusted(ws))
    if not found.servers:
        _say("no MCP servers (hx mcp add NAME -- COMMAND)")
    approvals = mc.Approvals(ws)

    async def go():
        names = sorted(found.servers)
        starts = []
        for n in names:
            cfg = found.servers[n]
            ok = approvals.may_start(cfg)
            starts.append(_probe(ws, cfg) if ok else _held(ok))
        return dict(zip(names, await asyncio.gather(*starts)))
    res = asyncio.run(go())
    for n, r in res.items():
        cfg = found.servers[n]
        where = f"{cfg.source:<7} {cfg.transport:<5}"
        if r["status"] == "connected":
            _say(f"{n:<20} {where} connected · {r['era']} {r['version']} · {r['tools']} tools "
                 f"· ~{r['tokens']:,} tokens · {r['ms']} ms")
        else:
            _say(f"{n:<20} {where} {r['status']}" + (f" · {r['error']}" if r.get("error") else ""))
    for i in found.ignored:
        _say(f"ignored  {i['path']}: {i['why']}")
    for s in found.shadowed:
        _say(f"shadowed {s['name']} ({s['source']}) by {s['by']}")
    return 0


async def _held(ok) -> dict:
    return {"status": "denied" if ok is False else "needs_approval", "ms": 0,
            "error": "hx mcp approve NAME" if ok is None else "", "tools": 0}


def _find(ws: Path, name: str, scope: str | None = None):
    """[(scope, raw entry, path)] for every scope that defines the name."""
    out = []
    for source, path in mc.files(ws):
        if scope and source != scope:
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        e = (data.get("mcpServers") or {}).get(name) if isinstance(data, dict) else None
        if e is not None:
            out.append((source, e, path))
    return out


def cmd_get(args) -> int:
    ws = _ws(args)
    hits = _find(ws, args.name)
    if not hits:
        return _err(f"no server named {args.name}")
    approvals = mc.Approvals(ws)
    for i, (source, raw, path) in enumerate(hits):
        _say(f"{args.name} · {source} · {mc.shown(path)}" + ("" if i == 0 else " (shadowed)"))
        _say(json.dumps(raw, indent=2))
        try:
            cfg = mc.parse(args.name, raw, source=source, path=path)
        except ValueError as exc:
            _say(f"  not loaded: {exc}")
            continue
        for k, why in cfg.dropped:
            _say(f"  ignored key {k}: {why}")
        e = approvals.entry(cfg)
        if not e:
            _say("  approval: none" + (" (needed: hx mcp approve)" if source == "project"
                                        else " (pinned on first use)"))
        else:
            state = ("denied" if e.get("denied") else e.get("how", "?"))
            same = "current" if e.get("config") == cfg.sha() else "for an OLDER configuration"
            _say(f"  approval: {state}, {e.get('at', '')}, {same}")
            for t, pin in sorted((e.get("tools") or {}).items()):
                _say(f"    {t:<32} {pin}")
    return 0


def cmd_remove(args) -> int:
    ws = _ws(args)
    hits = _find(ws, args.name, args.scope)
    if not hits:
        return _err(f"no server named {args.name}" + (f" in {args.scope}" if args.scope else ""))
    if len(hits) > 1:
        return _err(f"{args.name} is defined in {', '.join(h[0] for h in hits)}: "
                    "say which with --scope")
    source, raw, path = hits[0]
    mc.write_entry(ws, source, args.name, None)
    try:
        mc.Approvals(ws).forget(mc.parse(args.name, raw, source=source, path=path))
    except ValueError:
        pass
    _say(f"removed {args.name} from {mc.shown(path)} and its pins")
    return 0


def cmd_approve(args) -> int:
    if not sys.stdin.isatty():
        return _err("hx mcp approve asks a person: run it at a terminal")
    ws = _ws(args)
    found = mc.load(ws, trusted=_trusted(ws))
    cfg = found.servers.get(args.name)
    if cfg is None:
        hint = (" (the folder is not trusted: hx trust)"
                if any(i["path"] == ".hx/mcp.json" for i in found.ignored) else "")
        return _err(f"no server named {args.name}{hint}")
    from core.tui.dialog import mcp_answer, mcp_text
    from ext import mcp as em
    approvals = mc.Approvals(ws)

    def ask(step, payload):
        text, opts = mcp_text(step, payload)
        print(f"? {text}")
        for i, o in enumerate(opts, 1):
            print(f"  {i}. {o}")
        try:
            a = input("> ").strip()
        except EOFError:
            a = ""
        return mcp_answer(step, int(a) if a.isdigit() else None)

    if cfg.source == "project":
        a = ask("start", em._describe_start(cfg))
        if a == "never":
            approvals.pin(cfg, [], how="person", denied=True)
            _say(f"{args.name}: denied until its configuration changes")
            return 0
        if a != "yes":
            _say("nothing approved")
            return 1
    r = asyncio.run(_probe(ws, cfg))
    if r["status"] != "connected":
        return _err(f"{args.name} did not start: {r['error']}")
    defs = [d for d in r["defs"] if isinstance(d.get("name"), str)]
    others = {em.qualify(cfg.name, d["name"]) for d in defs}
    pins = approvals.entry(cfg).get("tools") or {}
    held = [d for d in defs if pins.get(d["name"]) != mc.pin_of(d)]
    if not held and approvals.entry(cfg).get("config") == cfg.sha():
        _say(f"{args.name}: every definition is already approved")
        return 0
    payload = {**em._describe_start(cfg),
               "tools": [{"name": d["name"], "description": str(d.get("description") or ""),
                          "flags": mc.flags(d, others - {em.qualify(cfg.name, d["name"])}),
                          "new": d["name"] not in pins, "tokens": em._tokens(cfg.name, d)}
                         for d in (held or defs)]}
    if ask("tools", payload) != "all":
        _say("nothing approved")
        return 1
    approvals.pin(cfg, defs, how="person")
    _say(f"{args.name}: {len(defs)} tools approved and pinned")
    return 0


def main(argv: list[str]) -> int:
    # Everything after "--" is the server's command line, verbatim.
    tail: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, tail = argv[:i], argv[i + 1:]
    args = parser().parse_args(argv)
    if args.what == "add":
        args.target = [*args.target, *tail]
    return {"add": cmd_add, "list": cmd_list, "get": cmd_get, "remove": cmd_remove,
            "approve": cmd_approve}[args.what](args)
