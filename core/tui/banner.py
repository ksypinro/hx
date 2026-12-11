"""M15 -- the startup banner (spec TUI-9; walkthrough section 17).

Printed once, in cooked mode, before the application starts, from the opened
session's own attributes. Every line has a source that already exists. The
warning line is the point of TUI-9: a host sandbox with egress off is the
configuration in which hx's protections are policy only (M3's HOST_GAPS).

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import sys
from pathlib import Path

from ..output import tilde


def contain_line(s, eg: str) -> str:
    """M22 (security review, finding 3): what each part runs inside. Choosing
    docker moves bash into a container; project hooks, local MCP servers and
    hx's own git stay on this machine under the host profile -- said here,
    where the person choosing the backend looks."""
    from .. import config, egress
    try:
        host = egress.backend()
    except egress.EgressUnavailable:
        host = "off"
    host = "unconfined (HX_EGRESS=off)" if host == "off" else host
    others = "project hooks, MCP servers, hx's git"
    if config.SANDBOX == "docker":
        line = f"bash in docker · {others}: {host} on this machine"
    elif eg == host or (eg == "off" and host.startswith("unconfined")):
        line = f"bash, {others}: {host}"
    else:
        line = f"bash: {eg} · {others}: {host}"
    if any(getattr(h, "source", None) in ("user", "operator")
           for h in getattr(s, "hook_specs", ()) or ()):
        line += " · your own hooks: unconfined, as your programs"
    return line


def lines(s, *, provider: str, version: str, resumed: str | None = None) -> list[str]:
    from .. import config, memory
    out = [f"{version} · {tilde(s.workspace)}"]
    if resumed:
        out.append(f"resumed  {resumed}")
    out.append(f"model    {s.model.name} via {provider}")
    box = s.box
    eg = getattr(box, "egress", "?")
    if config.SANDBOX == "docker":
        net = "no network (docker --network none)"
    elif eg == "off":
        net = "egress off"
    elif s.proxy is not None:
        n = len(s.egress_allow)
        net = f"egress: {n} allowed host{'s' if n != 1 else ''}" + \
            (", asks for others" if s.proxy.ask is not None else "")
    else:
        net = "egress: no network (no allowlist, nobody to ask)"
    out.append(f"sandbox  {config.SANDBOX} · {eg} · {net}")
    out.append(f"contain  {contain_line(s, eg)}")
    e = s.permissions.eff
    trust = e.trust
    detail = {"none": "no workspace configuration", "untrusted": "workspace settings NOT loaded",
              "changed": "settings changed since trusted: NOT loaded",
              "trusted": "workspace settings loaded (capped)", "flag": "loaded for this run",
              "bare": "--bare"}.get(trust, "")
    if e.ignored:
        capped = sum(1 for i in e.ignored if i.get("key"))
        if capped:
            detail += f" · {capped} key(s) dropped by the cap"
    out.append(f"trust    {trust}" + (f" · {detail}" if detail else ""))
    # M19: what loaded, by source, and what did not
    specs = list(getattr(s.hooks, "specs", ()))
    proj_h = sum(1 for h in specs if h.source == "project")
    sk = [x for ex in s.extensions if ex.name == "skills" for x in ex.config.get("skills") or ()]
    proj_s = sum(1 for x in sk if x.get("source") == "project")
    cmds = sum(1 for c in getattr(s, "commands", {}).values() if c.kind == "command")
    if specs or sk or cmds:
        out.append(f"extend   hooks {len(specs)}" + (f" ({proj_h} project, contained)" if proj_h else "")
                   + f" · skills {len(sk)}" + (f" ({proj_s} project)" if proj_s else "")
                   + f" · commands {cmds}")
    # M21: each server and what it gave, and what is waiting on a person.
    m = getattr(s, "mcp", None)
    if m is not None and m.by_server:
        parts = []
        for name, c in sorted(m.by_server.items()):
            n = sum(1 for tl in m.tools.values() if tl["server"] == name)
            bit = (f"{name} {n}" if c.status == "connected" else
                   f"{name} connecting" if c.status == "pending" else f"{name} {c.status}")
            if c.quarantined:
                bit += f" ({len(c.quarantined)} held)"
            parts.append(bit)
        out.append("mcp      " + " · ".join(parts) + " · /mcp for details")
        held = [n for n, c in sorted(m.by_server.items()) if c.quarantined]
        if held:
            out.append("⚠ tools changed since you approved them are left out: "
                       + ", ".join(held) + " (hx mcp approve NAME)")
    if any(i.get("path") == ".hx/" for i in getattr(s, "extensions_ignored", ())):
        if trust == "changed":
            from ..trust import Store
            ch = Store().changes(s.workspace)
            out.append("⚠ this folder's configuration changed since you trusted it, so none of it "
                       "loads: " + ", ".join(f"{h} {r}" for r, h in ch[:4])
                       + (" …" if len(ch) > 4 else "") + " (hx trust to review it)")
        else:
            out.append("⚠ this folder has hooks, skills or commands that are not loaded: it is "
                       f"{trust} (hx trust to review them)")
    # M16: what the session actually loaded (the hierarchy), and the snapshot.
    mem = " · ".join(f"{m['path']} {m['chars']} chars" for m in getattr(s, "memory_files", ()))
    out.append(f"memory   {mem or 'none'}")
    g = getattr(s, "git", None)
    if g is not None:
        changed = len(g.status) + g.more
        last = g.log[0].split(" ", 1)[1] if g.log and " " in g.log[0] else ""
        out.append(f"git      {g.branch} · {changed} changed" + (f' · last: "{last[:60]}"' if last else ""))
    from .. import models
    info = models.lookup(s.model.name)
    if info.tools is None:
        out.append(f"note     {s.model.name} is not in core/models.json: window and tool "
                   "calling not verified, cost unknown unless the provider reports it")
    out.append(f"mode     {s.permissions.mode} · Shift+Tab to change · /help for keys")
    if config.SANDBOX == "host" and eg == "off":
        out.append("⚠ sandbox host with HX_EGRESS=off: commands run unconfined, "
                   "with your files and your network")
    elif config.SANDBOX == "host" and eg == "bwrap":
        out.append("⚠ network approval is unavailable here: bubblewrap cannot reach "
                   "the proxy (M9's known gap)")
    return out


def show(s, style, **kw) -> None:
    ls = lines(s, **kw)
    for i, x in enumerate(ls):
        if x.startswith("⚠"):
            x = style.paint(x, "warn")
        elif i and "  " in x:
            k, v = x.split("  ", 1)
            x = style.paint(k, "dim") + "  " + v
        else:
            x = style.paint(x, "bold")
        print(x, file=sys.stdout)
    sys.stdout.flush()
