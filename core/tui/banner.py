"""M15 -- the startup banner (spec TUI-9; walkthrough section 17).

Printed once, in cooked mode, before the application starts, from the opened
session's own attributes. Every line has a source that already exists. The
warning line is the point of TUI-9: a host sandbox with egress off is the
configuration in which hx's protections are policy only (M3's HOST_GAPS).
"""
from __future__ import annotations

import sys
from pathlib import Path

from ..output import tilde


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
    e = s.permissions.eff
    trust = e.trust
    detail = {"none": "no workspace configuration", "untrusted": "workspace settings NOT loaded",
              "changed": "settings changed since trusted: NOT loaded",
              "trusted": "workspace settings loaded (capped)", "flag": "loaded for this run",
              "bare": "--bare"}.get(trust, "")
    if e.ignored:
        detail += f" · {len(e.ignored)} key(s) dropped by the cap"
    out.append(f"trust    {trust}" + (f" · {detail}" if detail else ""))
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
